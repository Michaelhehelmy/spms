from __future__ import annotations
import hashlib
import logging
import json
from collections.abc import Mapping
from pathlib import Path
from datetime import datetime, timedelta
from typing import cast
from fastapi import APIRouter, Form, HTTPException, Request
from app_core import barcodes, services
from app_core.commands import read_service
from app_core.db import connect
from ui.web import deps
from ui.web.form_utils import form_float, form_int, form_str
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

logger = logging.getLogger(__name__)
router = APIRouter()


def _form_int(form: Mapping[str, object], key: str, default: int = 0, *, required: bool = False) -> int:
    raw = form_str(form, key, "")
    if raw != "" and raw.strip() == "":
        raise ValueError(f"{key} must be an integer")
    return form_int(form, key, default, required=required)


def _form_float(form: Mapping[str, object], key: str, default: float = 0.0, *, required: bool = False) -> float:
    raw = form_str(form, key, "")
    if raw != "" and raw.strip() == "":
        raise ValueError(f"{key} must be numeric")
    return form_float(form, key, default, required=required)


async def _require_folio_unlock(request: Request, rid: int):
    """Unlock-gated form for folio mutations (P6-9).

    On a locked session the unlock redirect points back at this folio instead
    of the generic referer/home fallback, so the operator returns where they
    were after unlocking.
    """
    try:
        return await deps.require_unlocked_form(request, permission="reservations.manage")
    except HTTPException as exc:
        if int(getattr(exc, "status_code", 0) or 0) == 303:
            raise HTTPException(
                status_code=303, headers={"Location": f"/unlock?next=/reservations/{rid}"}
            ) from exc
        raise


def _payment_summary(rid: int):
    try:
        return services.get_reservation_payment_summary(rid)
    except Exception:
        return None


def _enrich_pos_rows(rows):
    """Shared implementation (services.pos_enrich) — kept name for callers."""
    from app_core.services.pos_enrich import enrich_pos_rows

    return enrich_pos_rows(rows)

def _rooms():
    from app_core.commands import read_service

    return read_service("get_all_rooms")


def _plans():
    from app_core.commands import ActionContext, execute_action

    return (
        execute_action("list_rate_plans", {"include_usage": False}, ActionContext(source="web"))
        .unwrap()
        .get("rate_plans", [])
    )


@router.get("/reservations")
def list_res(request: Request, q: str = "", source: str = "", segment: str = "", tab: str = "list"):
    from app_core.commands import ActionContext, execute_action

    rows = (
        execute_action(
            "search_reservations",
            {"query": q, "source": source, "market_segment": segment, "limit": 200, "order": "id_desc"},
            ActionContext(source="web"),
        )
        .unwrap()
        .get("reservations", [])
    )
    now = datetime.now()
    allowed = {"list", "create"}
    tab = (tab or "list").strip().lower()
    if tab not in allowed:
        tab = "list"
    # pricing quote context (create tab)
    quote = None
    quote_error = None
    if request.query_params.get("quote_error"):
        quote_error = request.query_params.get("quote_error")
    if request.query_params.get("quote") == "1":
        try:
            snap = json.loads(request.query_params.get("quote_json") or "{}")
            if snap:
                quote = snap
        except Exception:
            quote = None
    # Filters force the List tab, except a pricing-quote result which must show on Create.
    if (q or source or segment) and not quote:
        tab = "list"
    prefill = {
        k: request.query_params.get(k, "")
        for k in [
            "guest_name",
            "source",
            "source_detail",
            "market_segment",
            "room_id",
            "rate_plan_id",
            "check_in",
            "check_out",
            "rate",
            "deposit",
            "booking_notes",
        ]
    }
    return render(
        request,
        "reservations/list.html",
        {
            "title": "Reservations",
            "rows": rows,
            "q": q,
            "source": source,
            "segment": segment,
            "rooms": _rooms(),
            "plans": _plans(),
            "today": now.strftime("%Y-%m-%d"),
            "tomorrow": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
            "active_tab": tab,
            "quote": quote,
            "quote_error": quote_error,
            "prefill": prefill,
        },
    )


@router.post("/reservations/quote")
async def quote(request: Request):
    form = await deps.get_form(request)
    try:
        room_id = _form_int(form, "room_id", 0)
        rate_plan_raw = form_str(form, "rate_plan_id", "")
        rate_plan_id = int(rate_plan_raw) if rate_plan_raw else None
        check_in = form_str(form, "check_in", "")
        check_out = form_str(form, "check_out", "")
        rate_in = form_str(form, "rate", "")
        rate = float(rate_in) if rate_in != "" else None
        _guests_raw = form_str(form, "guests", "")
        snap = services.quote_reservation_pricing(
            room_id,
            rate_plan_id,
            check_in,
            check_out,
            rate=rate,
            source=form_str(form, "source", ""),
            market_segment=form_str(form, "market_segment", ""),
            guests=int(_guests_raw) if _guests_raw else None,
        )
        params = {
            "tab": "create",
            "quote": "1",
            "quote_json": json.dumps(snap, ensure_ascii=False, default=str),
            "guest_name": form.get("guest_name", ""),
            "source": form.get("source", "Direct"),
            "source_detail": form.get("source_detail", ""),
            "market_segment": form.get("market_segment", ""),
            "room_id": str(room_id),
            "rate_plan_id": str(rate_plan_id or ""),
            "check_in": check_in,
            "check_out": check_out,
            "rate": str(
                (snap.get("pricing") or {}).get("quoted_nightly_rate")
                or (snap.get("pricing") or {}).get("rule_resolved_nightly")
                or rate
                or ""
            ),
            "deposit": form.get("deposit", "0"),
            "booking_notes": form.get("booking_notes", ""),
        }
        from urllib.parse import urlencode

        return deps.redirect("/reservations?" + urlencode(params))
    except Exception as e:
        params = {
            "tab": "create",
            "quote_error": str(e),
            "guest_name": form.get("guest_name", ""),
            "source": form.get("source", "Direct"),
            "source_detail": form.get("source_detail", ""),
            "market_segment": form.get("market_segment", ""),
            "room_id": form.get("room_id", ""),
            "rate_plan_id": form.get("rate_plan_id", ""),
            "check_in": form.get("check_in", ""),
            "check_out": form.get("check_out", ""),
            "rate": form.get("rate", ""),
            "deposit": form.get("deposit", "0"),
            "booking_notes": form.get("booking_notes", ""),
        }
        from urllib.parse import urlencode

        return deps.redirect("/reservations?" + urlencode(params))


@router.post("/reservations/create")
async def create(request: Request):
    form = await deps.get_form(request)
    try:
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "create_reservation",
            {
                "guest_name": form.get("guest_name", ""),
                "source": form.get("source", "Direct"),
                "room_id": form.get("room_id"),
                "rate_plan_id": form.get("rate_plan_id"),
                "rate": form.get("rate"),
                "check_in": form.get("check_in", ""),
                "check_out": form.get("check_out", ""),
                "deposit": form.get("deposit") or 0,
                "source_detail": form.get("source_detail", ""),
                "market_segment": form.get("market_segment", ""),
                "booking_notes": form.get("booking_notes", ""),
            },
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        rid = outcome.unwrap()
        return flash_redirect(request, "/reservations?tab=list", f"Reservation #{rid} created", "success")
    except Exception as e:
        from urllib.parse import urlencode
        params = {"tab": "create"}
        for k in ("guest_name", "source", "source_detail", "market_segment", "room_id", "rate_plan_id", "check_in", "check_out", "rate", "deposit", "booking_notes"):
            v = form.get(k)
            if isinstance(v, str) and v not in ("",):
                params[k] = v
        url = "/reservations?" + urlencode(params)
        return flash_redirect(request, url, str(e), "error")


# --- Reservation groups (P5 foundation) ---
@router.get("/reservations/groups")
def groups(request: Request):
    try:
        groups = read_service("list_reservation_groups", status="")
    except Exception:
        groups = []
    recent = read_service("search_reservations", limit=200, order="id_desc")["reservations"]
    return render(
        request,
        "reservations/groups.html",
        {"title": "Reservation Groups", "groups": groups, "recent_reservations": recent},
    )


@router.post("/reservations/groups/create")
async def groups_create(request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        gid = services.create_reservation_group(
            form_str(form, "name", ""),
            group_type=form_str(form, "group_type", "group"),
            contact_name=form_str(form, "contact_name", ""),
            contact_phone=form_str(form, "contact_phone", ""),
            contact_email=form_str(form, "contact_email", ""),
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(request, "/reservations/groups", f"Group #{gid} created", "success")
    except Exception as e:
        return flash_redirect(request, "/reservations/groups", str(e), "error")


@router.post("/reservations/groups/{gid}/add")
async def groups_add(gid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.add_reservation_to_group(
            gid,
            _form_int(form, "reservation_id", required=True),
            role=form_str(form, "role", "member"),
            notes=form_str(form, "notes", ""),
        )
        return flash_redirect(request, "/reservations/groups", "Reservation added to group", "success")
    except Exception as e:
        return flash_redirect(request, "/reservations/groups", str(e), "error")


@router.post("/reservations/groups/{gid}/remove/{rid}")
async def groups_remove(gid: int, rid: int, request: Request):
    await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.remove_reservation_from_group(gid, rid)
        return flash_redirect(request, "/reservations/groups", "Reservation removed from group", "success")
    except Exception as e:
        return flash_redirect(request, "/reservations/groups", str(e), "error")


@router.post("/reservations/groups/{gid}/update")
async def groups_update(gid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.update_reservation_group(
            gid,
            name=form.get("name"),
            group_type=form.get("group_type"),
            contact_name=form.get("contact_name"),
            contact_phone=form.get("contact_phone"),
            contact_email=form.get("contact_email"),
            notes=form.get("notes"),
            status=form.get("status"),
        )
        return flash_redirect(request, "/reservations/groups", "Group updated", "success")
    except Exception as e:
        return flash_redirect(request, "/reservations/groups", str(e), "error")


@router.post("/reservations/groups/{gid}/payment")
async def group_record_payment(gid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="payments.record")
    try:
        rid = _form_int(form, "reservation_id", 0)
        if not rid:
            raise ValueError("Select a group member reservation.")
        amount = _form_float(form, "amount", 0)
        method = form.get("method", "Cash")
        payment_type = form.get("payment_type", "Payment")
        notes = form.get("notes", "")
        reference = form_str(form, "reference", "", strip=True)
        # ensure member belongs to group (coordinated action safety)
        g = read_service("get_reservation_group", gid)
        if not g:
            raise ValueError("Reservation group not found.")
        member_ids = {
            int(m.get("reservation_id")) for m in (g.get("members") or []) if m.get("reservation_id") is not None
        }
        if rid not in member_ids:
            raise ValueError("Selected reservation is not a member of this group.")
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "record_payment",
            {
                "reservation_id": rid,
                "amount": amount,
                "method": method,
                "notes": notes,
                "payment_type": payment_type,
                "idempotency_key": form_str(form, "idempotency_key", "", strip=True),
                "reference": reference,
                "allocation_json": form_str(form, "allocation_json", "{}") or "{}",
            },
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        pid = outcome.unwrap()
        deps.add_flash(request, f"Payment recorded for reservation #{rid} (payment #{pid}).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/reservations/groups")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/reservations/groups/{gid}/folio")
def group_folio(gid: int, request: Request):
    try:
        g = read_service("get_reservation_group", gid)
        if not g:
            deps.add_flash(request, "Group not found", "error")
            return deps.redirect("/reservations/groups")
        text = read_service("report_reservation_group_folio", gid)
        return render(
            request,
            "reports/view.html",
            {
                "title": f"Group Folio #{gid} - {g.get('name')}",
                "text": text,
                "kind": "group_folio",
                "period": "current",
            },
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        return deps.redirect("/reservations/groups")


def _reservation_version_token(res) -> str:
    """Optimistic-concurrency token over the fields the modify form can change.

    Rendered into the modify form when the detail page is opened; the POST
    handler recomputes it from the current row and rejects the submit when it
    no longer matches (another user modified the reservation meanwhile).
    """
    if res is None:
        return ""
    try:
        data = {k: res[k] for k in res.keys()}  # sqlite3.Row or Mapping
    except Exception:
        return ""
    parts = []
    for key in (
        "room_id",
        "check_in_date",
        "check_out_date",
        "agreed_nightly_rate",
        "rate",
        "status",
        "source",
        "source_detail",
        "market_segment",
        "booking_notes",
        "notes",
    ):
        parts.append(str(data.get(key, "")))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


@router.get("/reservations/{rid}")
def detail(rid: int, request: Request):
    res = read_service("get_reservation", rid)
    if not res:
        deps.add_flash(request, "Not found", "error")
        return deps.redirect("/reservations?tab=list")
    folio = read_service("get_balance_breakdown", rid) or {}
    pos = read_service("get_pos_items_for_reservation", rid)
    pos = _enrich_pos_rows(pos)
    pays = list(reversed(read_service("get_payments_for_reservation", rid)))
    try:
        activities = read_service("list_activities", active_only=True)
    except Exception:
        logger.exception("web.reservations: failed to load active activities")
        activities = []
    try:
        inventory = read_service("get_inventory_items", "")
    except Exception:
        logger.exception("web.reservations: failed to load inventory items")
        inventory = []
    try:
        active_batches = read_service("list_inventory_batches", include_depleted=False)
    except Exception:
        logger.exception("web.reservations: failed to load active batches")
        active_batches = []
    try:
        reservation_services = read_service("list_reservation_services", rid)
    except Exception:
        logger.exception("web.reservations: failed to load reservation services")
        reservation_services = []
    try:
        service_catalog = read_service("list_service_catalog", active_only=True)
    except Exception:
        logger.exception("web.reservations: failed to load service catalog")
        service_catalog = []
    try:
        reservation_discounts = read_service("list_reservation_discounts", rid)
    except Exception:
        logger.exception("web.reservations: failed to load reservation discounts")
        reservation_discounts = []
    try:
        packages = read_service("list_packages", active_only=True)
    except Exception:
        packages = []
    try:
        reservation_packages = read_service("list_reservation_packages", rid)
    except Exception:
        reservation_packages = []
    try:
        reservation_group = read_service("get_reservation_group_membership", rid)
    except Exception:
        reservation_group = None
    modify_quote = None
    modify_quote_error = request.query_params.get("modify_quote_error")
    if request.query_params.get("modify_quote") == "1":
        try:
            modify_quote = json.loads(request.query_params.get("modify_quote_json") or "{}") or None
        except Exception:
            modify_quote = None
    modify_prefill = {
        k: request.query_params.get("m_" + k, "")
        for k in [
            "room_id",
            "check_in",
            "check_out",
            "rate",
            "source",
            "source_detail",
            "market_segment",
            "booking_notes",
        ]
    }
    try:
        cancel_estimate = services.estimate_cancellation_outcome(rid, "cancel")
    except Exception:
        cancel_estimate = None
    try:
        noshow_estimate = services.estimate_cancellation_outcome(rid, "noshow")
    except Exception:
        noshow_estimate = None
    return render(
        request,
        "reservations/detail.html",
        {
            "title": f"Reservation #{rid}",
            "r": res,
            "folio": folio,
            "pos": pos,
            "pays": pays,
            "rooms": _rooms(),
            "activities": activities,
            "inventory": inventory,
            "active_batches": active_batches,
            "reservation_services": reservation_services,
            "service_catalog": service_catalog,
            "reservation_discounts": reservation_discounts,
            "packages": packages,
            "reservation_packages": reservation_packages,
            "reservation_group": reservation_group,
            "modify_quote": modify_quote,
            "modify_quote_error": modify_quote_error,
            "modify_prefill": modify_prefill,
            "cancel_estimate": cancel_estimate,
            "noshow_estimate": noshow_estimate,
            "payment_summary": _payment_summary(rid),
            "res_row_version": _reservation_version_token(res),
            "today": datetime.now().strftime("%Y-%m-%d"),
        },
    )


async def _act(request, rid, fn, ok):
    form = await deps.get_form(request)
    try:
        fn(form)
        return flash_redirect(request, f"/reservations/{rid}", ok, "success")
    except Exception as e:
        return flash_redirect(request, f"/reservations/{rid}", str(e), "error")


@router.post("/reservations/{rid}/checkin")
async def checkin(rid: int, request: Request):
    return await _act(request, rid, lambda f: services.update_reservation_status(rid, "Checked In"), "Checked in")


@router.post("/reservations/{rid}/checkout")
async def checkout(rid: int, request: Request):
    form = await deps.get_form(request)
    try:
        needs, bal, _ = services.checkout_requires_override(rid)
        if needs:
            deps.add_flash(
                request, f"Unpaid balance {services.fmt(bal)}. Use override checkout with password.", "error"
            )
        else:
            services.checkout_reservation(rid)
            deps.add_flash(request, "Checked out", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/checkout-override")
async def checkout_override(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.checkout_reservation(rid, override=True, password=deps.service_password(request, form))
        deps.add_flash(request, "Checked out (override)", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/cancel")
async def cancel(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.cancel_reservation(rid, deps.service_password(request, form))
        deps.add_flash(request, "Cancelled", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/noshow")
async def noshow(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.mark_no_show(rid, deps.service_password(request, form))
        deps.add_flash(request, "Marked no-show", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/delete")
async def delete(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.delete_reservation(rid, deps.service_password(request, form))
        deps.add_flash(request, "Deleted", "success")
        dest = "/reservations?tab=list"
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        dest = f"/reservations/{rid}"
    r = deps.redirect(dest)
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/quote-modify")
async def quote_modify(rid: int, request: Request):
    form = await deps.get_form(request)
    try:
        room_id = _form_int(form, "room_id", 0)
        check_in = form_str(form, "check_in", "")
        check_out = form_str(form, "check_out", "")
        rate_in = form_str(form, "rate", "")
        rate = float(rate_in) if rate_in != "" else None
        # use existing reservation rate_plan if available
        try:
            res = read_service("get_reservation", rid)
        except Exception:
            res = None
        rate_plan_id = None
        try:
            if res is not None:
                rate_plan_id = res["rate_plan_id"]
        except Exception:
            rate_plan_id = None
        _guests_raw = form_str(form, "guests", "")
        snap = services.quote_reservation_pricing(
            room_id,
            rate_plan_id,
            check_in,
            check_out,
            rate=rate,
            source=form_str(form, "source", ""),
            market_segment=form_str(form, "market_segment", ""),
            guests=int(_guests_raw) if _guests_raw else None,
        )
        from urllib.parse import urlencode

        params = {
            "modify_quote": "1",
            "modify_quote_json": json.dumps(snap, ensure_ascii=False, default=str),
            "m_room_id": str(room_id),
            "m_check_in": check_in,
            "m_check_out": check_out,
            "m_rate": str(
                (snap.get("pricing") or {}).get("quoted_nightly_rate")
                or (snap.get("pricing") or {}).get("rule_resolved_nightly")
                or rate
                or ""
            ),
            "m_source": form.get("source", ""),
            "m_source_detail": form.get("source_detail", ""),
            "m_market_segment": form.get("market_segment", ""),
            "m_booking_notes": form.get("booking_notes", ""),
        }
        return deps.redirect(f"/reservations/{rid}?" + urlencode(params))
    except Exception as e:
        from urllib.parse import urlencode

        params = {
            "modify_quote_error": str(e),
            "m_room_id": form.get("room_id", ""),
            "m_check_in": form.get("check_in", ""),
            "m_check_out": form.get("check_out", ""),
            "m_rate": form.get("rate", ""),
            "m_source": form.get("source", ""),
            "m_source_detail": form.get("source_detail", ""),
            "m_market_segment": form.get("market_segment", ""),
            "m_booking_notes": form.get("booking_notes", ""),
        }
        return deps.redirect(f"/reservations/{rid}?" + urlencode(params))


@router.post("/reservations/{rid}/modify")
async def modify(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    _row_version = str(form.get("row_version") or "")
    if _row_version:
        _current = read_service("get_reservation", rid) or {}
        if _reservation_version_token(_current) != _row_version:
            deps.add_flash(
                request,
                "This reservation was changed since you opened this page (concurrent modification). "
                "Reload the page and try again.",
                "error",
            )
            r = deps.redirect(f"/reservations/{rid}")
            deps.save_session(r, deps.get_session(request))
            return r
    try:
        _preview = services.preview_reservation_modification(
            rid,
            _form_float(form, "rate", 0),
            form_str(form, "check_in", ""),
            form_str(form, "check_out", ""),
            _form_int(form, "room_id", required=True),
            source=form.get("source"),
            source_detail=form.get("source_detail"),
            market_segment=form.get("market_segment"),
            booking_notes=form.get("booking_notes"),
        )
        if not _preview.get("ok"):
            raise ValueError(str(_preview.get("error") or "Reservation cannot be modified."))
        services.modify_reservation(
            rid,
            _form_float(form, "rate", 0),
            form_str(form, "check_in", ""),
            form_str(form, "check_out", ""),
            _form_int(form, "room_id", required=True),
            deps.service_password(request, form),
            source=form.get("source"),
            source_detail=form.get("source_detail"),
            market_segment=form.get("market_segment"),
            booking_notes=form.get("booking_notes"),
        )
        deps.add_flash(request, "Reservation modified", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/pay")
async def pay(rid: int, request: Request):
    form = await deps.get_form(request)
    try:
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "record_payment",
            {
                "reservation_id": rid,
                "amount": form.get("amount"),
                "method": form.get("method", "Cash"),
                "notes": form.get("notes", ""),
                "payment_type": form.get("payment_type", "Payment"),
                "idempotency_key": form_str(form, "idempotency_key", "", strip=True),
                "reference": form_str(form, "reference", "", strip=True),
                "allocation_json": form_str(form, "allocation_json", "{}") or "{}",
            },
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        outcome.unwrap()
        deps.add_flash(request, "Payment recorded", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/payments/{payment_id}/void")
async def void_payment_route(rid: int, payment_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="payments.manage")
    try:
        # ensure payment belongs to reservation
        row = read_service("get_payment", payment_id)
        if not row:
            raise ValueError("Payment not found.")
        if int(row["reservation_id"] or 0) != int(rid):
            raise ValueError("Payment does not belong to this reservation.")
        already = bool(row["voided_at"])
        services.void_payment(payment_id, deps.service_password(request, form))
        deps.add_flash(request, "Payment/refund already voided" if already else "Payment/refund voided", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/refund")
async def refund(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="payments.manage")
    try:
        services.record_refund(
            rid,
            _form_float(form, "amount", 0),
            form.get("method", "Cash"),
            form.get("notes", ""),
            deps.service_password(request, form),
            idempotency_key=form_str(form, "idempotency_key", "", strip=True),
            reference=form_str(form, "reference", "", strip=True),
            allocation_json=form_str(form, "allocation_json", "{}") or "{}",
        )
        deps.add_flash(request, "Refund recorded", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/invoice")
async def invoice(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        currency = form_str(form, "currency", "EGP")
        text = services.generate_invoice_text(rid, currency)
        path = services.save_invoice_file(text, rid, currency)
        deps.add_flash(request, f"Invoice saved: {Path(path).name}", "success")
        r = deps.redirect(f"/files/invoice/{Path(path).name}")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/book-activity")
async def book_activity(rid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        act_id = _form_int(form, "activity_id", required=True)
        qty = _form_int(form, "qty", 1)
        scheduled_at = form_str(form, "scheduled_at", "", strip=True) or None
        notes = form_str(form, "notes", "", strip=True)
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "book_activity",
            {
                "reservation_id": rid,
                "activity_id": act_id,
                "quantity": qty,
                "scheduled_at": scheduled_at,
                "notes": notes,
            },
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        res = outcome.unwrap()
        deps.add_flash(
            request,
            f"Activity/trip booked (POS #{res.get('pos_id')}) — added to reservation folio & invoice",
            "success",
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/services/add")
async def add_service(rid: int, request: Request):
    form = await _require_folio_unlock(request, rid)
    try:
        sid = form_str(form, "service_id", "")
        services.add_reservation_service(
            rid,
            service_id=int(sid) if sid not in ("", "0") else None,
            description=form_str(form, "description", "", strip=True) or None,
            # Static type adaptation only: _monolith converts numeric quantity to float; fractions are supported.
            quantity=cast(int, _form_float(form, "quantity", 1)),
            unit_price=float(form_str(form, "unit_price", "")) if form_str(form, "unit_price", "") != "" else None,
            notes=form_str(form, "notes", "", strip=True),
        )
        deps.add_flash(request, "Extra service added to folio", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/services/{service_line_id}/void")
async def void_service(rid: int, service_line_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.void_reservation_service(service_line_id, deps.service_password(request, form))
        deps.add_flash(request, "Extra service voided", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/discounts/apply")
async def apply_discount(rid: int, request: Request):
    form = await _require_folio_unlock(request, rid)
    try:
        services.apply_reservation_discount(
            rid,
            discount_type=form_str(form, "discount_type", "amount") or "amount",
            value=_form_float(form, "value", 0) if form_str(form, "value", "") != "" else None,
            voucher_code=form_str(form, "voucher_code", "", strip=True) or None,
            description=form_str(form, "description", "", strip=True),
            notes=form_str(form, "notes", "", strip=True),
        )
        deps.add_flash(request, "Discount applied", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/discounts/{discount_id}/void")
async def void_discount(rid: int, discount_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.void_reservation_discount(discount_id, deps.service_password(request, form))
        deps.add_flash(request, "Discount voided", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/packages/apply")
async def apply_package(rid: int, request: Request):
    form = await _require_folio_unlock(request, rid)
    try:
        services.apply_package_to_reservation(
            rid,
            _form_int(form, "package_id", required=True),
            notes=form_str(form, "notes", "", strip=True),
        )
        deps.add_flash(request, "Package applied to reservation", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reservations/{rid}/packages/{reservation_package_id}/void")
async def void_package(rid: int, reservation_package_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.void_reservation_package(reservation_package_id, deps.service_password(request, form))
        deps.add_flash(request, "Applied package voided", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/reservations/{rid}")
    deps.save_session(r, deps.get_session(request))
    return r
