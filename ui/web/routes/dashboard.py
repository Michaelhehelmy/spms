from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request

from app_core import services, tenant
from ui.web.rendering import render

router = APIRouter()


def _is_unlocked(request: Request) -> bool:
    try:
        from ui.web import deps

        return bool(deps.is_unlocked(request))
    except Exception:
        return False


@router.get("/")
def dashboard(request: Request, day: str | None = None):
    if not services.is_branding_configured():
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/setup", status_code=303)
    # Tenant hosts: when the public page is enabled, locked (anonymous)
    # visitors land on the public site; unlocked owners get the dashboard.
    try:
        _host = str(request.headers.get("host") or "").strip().lower().split(":", 1)[0]
        _is_tenant_host = bool(
            tenant.resolve_tenant_alias(_host) or tenant.resolve_tenant_from_host(_host)
        )
        _spms_entry = bool(getattr(request.state, "spms_entry", False))
        if (
            _is_tenant_host
            and not _spms_entry
            and str(services.get_setting("public_page_enabled", "false")).strip().lower() == "true"
            and not _is_unlocked(request)
        ):
            from fastapi.responses import RedirectResponse

            return RedirectResponse(url="/public", status_code=303)
    except Exception:
        pass
    from app_core.commands import ActionContext, execute_action

    ops_day = (day or "").strip() or datetime.now().strftime(services.DATE_FMT)
    read_ctx = ActionContext(source="web")
    try:
        ops = execute_action("get_front_desk_ops", {"day": ops_day}, read_ctx).unwrap()
    except Exception:
        ops = {"date": ops_day, "arrivals": [], "in_house": [], "departures": [], "counts": {}, "exceptions": []}
    ctx = {
        "title": "Dashboard",
        "front": execute_action("service_read", {"service": "get_front_desk_summary"}, read_ctx).unwrap(),
        "ledger": execute_action("service_read", {"service": "get_general_ledger_summary"}, read_ctx).unwrap(),
        "ops": ops,
        "ops_day": ops_day,
        "arrivals": ops.get("arrivals", []),
        "departures": ops.get("departures", []),
        "in_house": ops.get("in_house", []),
    }
    return render(request, "dashboard.html", ctx)


@router.get("/spms")
def spms_entry(request: Request):
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/", status_code=302)


@router.get("/spms/{path:path}")
def spms_path_entry(path: str):
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/" + path, status_code=302)


