from __future__ import annotations
from datetime import datetime
from fastapi import APIRouter, Request
from app_core import paths, services, storage
from app_core.commands import read_service
from ui.web import deps
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

router = APIRouter()


@router.get("/reports")
def reports(request: Request, tab: str = "generate"):
    today = datetime.now().strftime("%Y-%m-%d")
    month_start = datetime.now().replace(day=1).strftime("%Y-%m-%d")
    exports = []
    seen_exports: set[str] = set()
    paths.ensure_data_dirs()
    # Tenant-scoped artifact dirs (never the shared default dirs on a
    # tenant host): mirrors deps.artifact_base_dir.
    _export_base = deps.artifact_base_dir("export")
    _invoice_base = deps.artifact_base_dir("invoice")
    if _export_base.exists():
        for p in sorted(_export_base.glob("**/*"), reverse=True):
            if p.is_file():
                name = p.relative_to(_export_base).as_posix()
                exports.append({"name": name, "kind": "export"})
                seen_exports.add(name)
    invoices = []
    seen_invoices: set[str] = set()
    if _invoice_base.exists():
        for p in sorted(_invoice_base.glob("*.txt"), reverse=True)[:100]:
            invoices.append({"name": p.name, "kind": "invoice"})
            seen_invoices.add(p.name)
    # Best-effort: include R2/object storage artifacts when configured.
    try:
        if storage._selected_storage_backend() == "r2":
            st = storage.get_storage()
            prefixes = ["exports/", "invoices/"]
            try:
                from app_core import tenant as _tenant

                tid = storage._normalize_key(_tenant.get_current_tenant_id() or _tenant.DEFAULT_TENANT_ID)
                if tid != _tenant.DEFAULT_TENANT_ID:
                    # Tenant hosts list only their own prefixed artifacts.
                    prefixes = [f"tenants/{tid}/exports/", f"tenants/{tid}/invoices/"]
            except Exception:
                pass
            _list_keys = getattr(st, "list_prefix", None) or st.list
            for prefix in prefixes:
                for key in _list_keys(prefix):
                    if prefix.endswith("exports/"):
                        name = key[len(prefix) :] if key.startswith(prefix) else key
                        if name and name not in seen_exports:
                            exports.append({"name": name, "kind": "export"})
                            seen_exports.add(name)
                    elif prefix.endswith("invoices/"):
                        name = key[len(prefix) :] if key.startswith(prefix) else key
                        if name and name not in seen_invoices:
                            invoices.append({"name": name, "kind": "invoice"})
                            seen_invoices.add(name)
    except Exception:
        pass
    tab = (tab or "generate").strip().lower()
    if tab not in {"generate", "downloads"}:
        tab = "generate"
    try:
        occupancy_heatmap = services.get_occupancy_heatmap_data(month_start, today)
    except Exception:
        occupancy_heatmap = None
    return render(
        request,
        "reports/index.html",
        {
            "title": "Reports & Analytics",
            "start": month_start,
            "end": today,
            "presets": read_service("list_analytics_presets"),
            "exports": exports[:100],
            "invoices": invoices,
            "active_tab": tab,
            "occupancy_heatmap": occupancy_heatmap,
        },
    )


@router.post("/reports/run")
async def run_report(request: Request):
    form = await deps.get_form(request)
    deps.require_unlock(request)
    from ..form_utils import form_optional_str, form_str

    kind = form_str(form, "kind", "pl") or "pl"
    start = form_optional_str(form, "start")
    end = form_optional_str(form, "end")
    day = form_optional_str(form, "day") or end or start or datetime.now().strftime("%Y-%m-%d")
    try:
        if kind == "daily_ops":
            text = read_service("report_daily_ops", day)
            label = day
        elif kind == "front_desk":
            text = read_service("report_front_desk_summary", day)
            label = day
        elif kind == "housekeeping_ops":
            text = read_service("report_housekeeping_ops")
            label = "current"
        elif kind == "groups":
            text = read_service("report_reservation_groups")
            label = "current"
        elif kind == "packages":
            text = read_service("report_packages_summary")
            label = "current"
        elif kind == "shifts":
            text = read_service("report_cash_shifts_summary")
            label = "recent"
        elif kind == "night_audit":
            text = read_service("report_night_audit_summary")
            label = "recent"
        else:
            _kinds = {
                "pl": "report_pl_statement",
                "cash": "report_cash_flow",
                "vat": "report_vat",
                "payments": "report_payment_methods",
                "occupancy": "report_occupancy",
            }
            text = read_service(_kinds.get(kind, "report_pl_statement"), start, end)
            label = f"{start} to {end}" if start and end else kind
        deps.add_flash(request, "Report generated", "success")
        return render(
            request, "reports/view.html", {"title": f"Report: {kind}", "text": text, "kind": kind, "period": label}
        )
    except Exception as e:
        return flash_redirect(request, "/reports?tab=generate", str(e), "error")


@router.post("/reports/analytics-export")
async def analytics_export(request: Request):
    form = await deps.get_form(request)
    deps.require_unlock(request)
    from app_core import entitlements as _entitlements

    if not _entitlements.feature_allowed("exports"):
        return flash_redirect(request, "/reports?tab=downloads", "Exports are not available on the current plan.", "error"
        )
    try:
        from ..form_utils import form_optional_str, form_str

        preset = form_str(form, "preset", "management_pack") or "management_pack"
        start = form_optional_str(form, "start")
        end = form_optional_str(form, "end")
        res = services.generate_unified_report(preset, start, end)
        return flash_redirect(request, "/reports?tab=downloads",
            f"Analytics export created: {', '.join(res.get('outputs', {}).keys())}",
            "success",
        )
    except Exception as e:
        return flash_redirect(request, "/reports?tab=downloads", str(e), "error")
