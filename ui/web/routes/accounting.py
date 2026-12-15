from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Request

from app_core import services
from app_core.db import connect
from ui.web import deps
from ui.web.form_utils import form_float, form_int, form_optional_float, form_str
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

router = APIRouter()


def _form_float(form: Mapping[str, object], key: str, default: float = 0.0) -> float:
    raw = form_str(form, key, "")
    if raw != "" and raw.strip() == "":
        raise ValueError(f"{key} must be numeric")
    return form_float(form, key, default)


def _form_optional_float(form: Mapping[str, object], key: str, default: float | None = None) -> float | None:
    raw = form_str(form, key, "")
    if raw != "" and raw.strip() == "":
        raise ValueError(f"{key} must be numeric")
    return form_optional_float(form, key, default)


@router.get("/accounting")
def accounting(request: Request, tab: str = "overview", shift_id: int | None = None):
    from app_core.commands import read_service

    cats = read_service("get_expense_categories")
    expenses = read_service("get_recent_expenses", 50)
    ledger = read_service("get_recent_ledger", 100)
    summary = read_service("get_general_ledger_summary")
    res = (
        connect()
        .execute(
            "SELECT id, guest_name FROM reservations WHERE status IN ('Reserved','Checked In','Checked Out') ORDER BY id DESC LIMIT 100"
        )
        .fetchall()
    )
    try:
        cash_shifts = read_service("list_cash_shifts", 50)
        open_shift = read_service("get_open_cash_shift")
        shift_movements = read_service("list_cash_movements", open_shift["id"]) if open_shift else []
        open_shift_recon = (
            read_service("get_cash_shift_reconciliation", open_shift["id"])
            if open_shift and hasattr(services, "get_cash_shift_reconciliation")
            else None
        )
    except Exception:
        cash_shifts, open_shift, shift_movements, open_shift_recon = [], None, [], None
    selected_shift = None
    selected_shift_recon = None
    selected_shift_movements = []
    if shift_id is not None:
        try:
            sid = int(shift_id)
            selected_shift_recon = (
                read_service("get_cash_shift_reconciliation", sid)
                if hasattr(services, "get_cash_shift_reconciliation")
                else None
            )
            if selected_shift_recon:
                selected_shift = dict(selected_shift_recon)
            selected_shift_movements = read_service("list_cash_movements", sid)
        except Exception:
            selected_shift = None
            selected_shift_recon = None
            selected_shift_movements = []
    try:
        night_audits = read_service("list_night_audit_runs", 30)
    except Exception:
        night_audits = []
    try:
        recent_payments = read_service("get_recent_payments", 50)
    except Exception:
        recent_payments = []
    try:
        cash_shifts_enabled = str(services.get_setting("cash_shifts_enabled", "false")).strip().lower() == "true"
    except Exception:
        cash_shifts_enabled = False
    allowed = {"overview", "expenses", "payments", "ledger", "shifts", "night_audit"}
    tab = (tab or "overview").strip().lower()
    if tab not in allowed:
        tab = "overview"
    return render(
        request,
        "accounting/index.html",
        {
            "title": "Accounting",
            "cats": cats,
            "expenses": expenses,
            "ledger": ledger,
            "summary": summary,
            "reservations": res,
            "cash_shifts": cash_shifts,
            "open_shift": open_shift,
            "open_shift_recon": open_shift_recon,
            "shift_movements": shift_movements,
            "selected_shift": selected_shift,
            "selected_shift_recon": selected_shift_recon,
            "selected_shift_movements": selected_shift_movements,
            "night_audits": night_audits,
            "recent_payments": recent_payments,
            "cash_shifts_enabled": cash_shifts_enabled,
            "active_tab": tab,
        },
    )


@router.post("/accounting/expense")
async def expense(request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.record_operational_expense(
            form_int(form, "cat_id", required=True),
            form_str(form, "param", "Expense"),
            _form_float(form, "amount", 0.0),
            _form_float(form, "vat", 0.0),
            form_str(form, "notes", ""),
            form_str(form, "method", "Cash"),
        )
        return flash_redirect(request, "/accounting?tab=expenses", "Expense recorded", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=expenses", str(e), "error")


@router.post("/accounting/expense/{eid}/void")
async def void_expense(eid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.void_expense(eid, deps.service_password(request, form))
        return flash_redirect(request, "/accounting?tab=expenses", "Expense voided", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=expenses", str(e), "error")


@router.post("/accounting/payment")
async def payment(request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        from app_core.commands import ActionContext, execute_action

        reservation_id_raw = form_str(form, "reservation_id", "")
        outcome = execute_action(
            "record_payment",
            {
                "reservation_id": form_int(form, "reservation_id", required=True) if reservation_id_raw else None,
                "amount": form_str(form, "amount", ""),
                "method": form_str(form, "method", "Cash"),
                "notes": form_str(form, "notes", ""),
                "payment_type": form_str(form, "payment_type", "Payment"),
                "idempotency_key": form_str(form, "idempotency_key", "", strip=True),
                "reference": form_str(form, "reference", "", strip=True),
                "allocation_json": form_str(form, "allocation_json", "{}") or "{}",
            },
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        outcome.unwrap()
        return flash_redirect(request, "/accounting?tab=payments", "Payment recorded", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=payments", str(e), "error")


@router.post("/accounting/refund")
async def refund(request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.record_refund(
            form_int(form, "reservation_id", required=True),
            _form_float(form, "amount", 0.0),
            form_str(form, "method", "Cash"),
            form_str(form, "notes", ""),
            deps.service_password(request, form),
            idempotency_key=form_str(form, "idempotency_key", "", strip=True),
            reference=form_str(form, "reference", "", strip=True),
            allocation_json=form_str(form, "allocation_json", "{}") or "{}",
        )
        return flash_redirect(request, "/accounting?tab=payments", "Refund recorded", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=payments", str(e), "error")


@router.post("/accounting/shifts/open")
async def shift_open(request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.open_cash_shift(
            name=form_str(form, "name", ""),
            opening_float=_form_float(form, "opening_float", 0.0),
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(request, "/accounting?tab=shifts", "Cash shift opened", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=shifts", str(e), "error")


@router.post("/accounting/shifts/{shift_id}/movement")
async def shift_movement(shift_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.add_cash_movement(
            shift_id,
            form_str(form, "movement_type", "adjustment"),
            _form_float(form, "amount", 0.0),
            method=form_str(form, "method", "Cash"),
            reference=form_str(form, "reference", ""),
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(
            request, f"/accounting?tab=shifts&shift_id={shift_id}", "Cash movement recorded", "success"
        )
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=shifts", str(e), "error")


@router.post("/accounting/shifts/{shift_id}/close")
async def shift_close(shift_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.close_cash_shift(
            shift_id,
            counted_cash=_form_optional_float(form, "counted_cash"),
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(request, f"/accounting?tab=shifts&shift_id={shift_id}", "Cash shift closed", "success")
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=shifts", str(e), "error")


@router.post("/accounting/night-audit/run")
async def night_audit_run(request: Request):
    form = await deps.require_unlocked_form(request, permission="accounting.manage")
    try:
        services.run_night_audit(
            business_date=form_str(form, "business_date", "") or None,
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(
            request, "/accounting?tab=night_audit", "Night audit snapshot recorded (advisory)", "success"
        )
    except Exception as e:
        return flash_redirect(request, "/accounting?tab=night_audit", str(e), "error")
