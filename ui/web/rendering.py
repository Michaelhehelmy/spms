from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse

import time as _time

from app_core import mode, paths, services
from ui.web import deps


def _unlock_until_str(request: Request) -> str:
    try:
        sess = deps.get_session(request)
        last = sess.get(deps._WEB_UNLOCK_LAST) if hasattr(deps, "_WEB_UNLOCK_LAST") else sess.get("web_unlock_last")
        if not last:
            return ""
        timeout_min = deps._session_timeout_minutes() if hasattr(deps, "_session_timeout_minutes") else 30
        until = int(last) + int(timeout_min) * 60
        return _time.strftime("%H:%M", _time.localtime(until))
    except Exception:
        return ""

try:
    from app_core import cloudflare as _cloudflare
except Exception:
    _cloudflare = None


def _to_template_data(obj: Any) -> Any:
    """Recursively convert sqlite3.Row (and Row-like mappings) to plain dicts for Jinja."""
    if isinstance(obj, sqlite3.Row):
        return {k: _to_template_data(obj[k]) for k in obj.keys()}
    if isinstance(obj, dict):
        return {k: _to_template_data(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_template_data(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_to_template_data(v) for v in obj)
    return obj


def _update_notice_key(update_notice: dict | None) -> str:
    if not isinstance(update_notice, dict):
        return ""
    try:
        git = update_notice.get("git") or {}
        latest = git.get("latest") or {}
        for key in (latest.get("commit"), latest.get("commit_short")):
            if key:
                return f"git:{key}"
        rel = update_notice.get("latest_release") or {}
        for key in (rel.get("tag_name"), rel.get("name")):
            if key:
                return f"release:{key}"
        if update_notice.get("message"):
            return f"msg:{update_notice.get('message')}"
        if update_notice.get("url"):
            return f"url:{update_notice.get('url')}"
    except Exception:
        return ""
    return ""


def datetimeformat(value: Any) -> str:
    """Human-scannable timestamp: '2h ago · 14 Mar, 10:12' (or date only if old)."""
    if value in (None, ""):
        return ""
    from datetime import datetime, timezone

    s = str(value).strip()
    dt = None
    for cand in (s, s.replace("Z", "+00:00")):
        try:
            dt = datetime.fromisoformat(cand)
            break
        except Exception:
            continue
    if dt is None:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except Exception:
            from app_core.domain.dates import format_date

            return format_date(s) or s
    try:
        from app_core.domain.dates import format_datetime

        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        delta = (now - dt).total_seconds()
        absolute = format_datetime(dt, "%d %b, %H:%M")
        if delta < 60:
            return "just now"
        if delta < 3600:
            return f"{int(delta // 60)}m ago · {absolute}"
        if delta < 86400:
            return f"{int(delta // 3600)}h ago · {absolute}"
        return absolute
    except Exception:
        return s


def _cached_update_notice() -> dict | None:
    """Return the last cached update notice with no git/network I/O (P6-13).

    ``updater.get_cached_update_notice(force=False)`` still refreshes when the
    cache is empty or stale, which can block a request render on git commands
    or network calls. Page renders therefore only read the cache; the
    background/periodic callers remain responsible for refreshing it.
    """
    try:
        from app_core import updater

        cache = getattr(updater, "_UPDATE_CACHE", None)
        if isinstance(cache, dict):
            result = cache.get("result")
            return result if isinstance(result, dict) else None
    except Exception:
        return None
    return None


def _brand_media_url(setting_key: str) -> str:
    """Resolve a branding media setting to a browser URL ('' when unset).

    Values are media storage keys (served under /media/) but may also be an
    absolute path or full URL for externally hosted assets.
    """
    try:
        raw = str(services.get_setting(setting_key, "") or "").strip()
    except Exception:
        return ""
    if not raw:
        return ""
    if raw.startswith(("http://", "https://", "/")):
        return raw
    return f"/media/{raw}"


def render(request: Request, name: str, ctx: dict | None = None, status: int = 200) -> HTMLResponse:
    templates = request.app.state.templates
    # Edition-aware capability set (local keeps everything; hosted hides
    # platform-level surfaces). Templates use it to hide gated sections.
    admin_console = bool(getattr(getattr(request, "state", None), "admin_console", False))
    try:
        edition = mode.get_edition()
        # The platform operator console at admin.<base> manages all tenants, so
        # it sees the full (local-equivalent) capability set.
        capabilities = sorted(mode.KNOWN_CAPABILITIES if admin_console else mode.capabilities())
    except Exception:
        edition = "local"
        capabilities = sorted(mode.KNOWN_CAPABILITIES)
    app_updates_enabled = "app_updates" in capabilities
    training_data_share_enabled = "training_data_share" in capabilities
    # Cached update notice only: never run update checks inside a render.
    update_notice = _cached_update_notice() if app_updates_enabled else None
    update_notice_key = _update_notice_key(update_notice)
    show_update_modal = False
    data_contribution_enabled = False
    show_data_contribution_notice = False
    try:
        sess = deps.get_session(request)
        dismissed_key = sess.get("dismissed_update_key") if isinstance(sess, dict) else None
        show_update_modal = bool(
            update_notice
            and update_notice.get("update_available")
            and update_notice_key
            and dismissed_key != update_notice_key
        )
        data_contribution_enabled = training_data_share_enabled and (
            str(services.get_setting("app_data_contribution_enabled", "false")).lower() == "true"
            or str(services.get_setting("assistant_training_share_enabled", "false")).lower() == "true"
        )
        dismissed_contrib = sess.get("dismissed_data_contribution_notice") if isinstance(sess, dict) else None
        show_data_contribution_notice = (
            training_data_share_enabled and (not data_contribution_enabled) and (not bool(dismissed_contrib))
        )
    except Exception:
        show_update_modal = bool(update_notice and update_notice.get("update_available"))
    try:
        spms_mode = mode.get_mode()
        demo_mode = bool(mode.is_demo())
    except Exception:
        spms_mode = "local"
        demo_mode = False
    # Cash-shift gate: when the owner enables cash shifts, an unlocked
    # session with no open shift gets the forced open-shift modal (base.html).
    cash_shifts_enabled = False
    shift_modal_required = False
    try:
        cash_shifts_enabled = str(services.get_setting("cash_shifts_enabled", "false")).strip().lower() == "true"
        if cash_shifts_enabled and deps.is_unlocked(request):
            shift_modal_required = services.get_open_cash_shift() is None
    except Exception:
        cash_shifts_enabled = False
        shift_modal_required = False
    try:
        turnstile_enabled = bool(_cloudflare and _cloudflare.turnstile_enabled())
        turnstile_site_key = str(_cloudflare.turnstile_site_key()) if turnstile_enabled and _cloudflare else ""
    except Exception:
        turnstile_enabled = False
        turnstile_site_key = ""
    context: dict[str, Any] = {
        "request": request,
        "services": services,
        "paths": paths,
        "csrf_token": deps.csrf_token(request),
        "flashes": deps.pop_flashes(request),
        "unlocked": deps.is_unlocked(request),
        "unlock_until": _unlock_until_str(request),
        # The operator console is platform-branded: never a tenant's name/logo.
        "brand_name": "SPMS Admin" if admin_console else services.get_app_display_name(),
        "brand_logo": "" if admin_console else _brand_media_url("property_logo"),
        "brand_favicon": "" if admin_console else _brand_media_url("property_favicon"),
        "gift": "" if admin_console else services.get_gift_attribution(),
        "admin_console": admin_console,
        "update_notice": update_notice,
        "update_notice_key": update_notice_key,
        "show_update_modal": show_update_modal,
        "data_contribution_enabled": data_contribution_enabled,
        "show_data_contribution_notice": show_data_contribution_notice,
        "current_user": deps.get_current_user(request) if hasattr(deps, "get_current_user") else None,
        "current_actor": deps.current_actor(request) if hasattr(deps, "current_actor") else None,
        "spms_mode": spms_mode,
        "demo_mode": demo_mode,
        "edition": edition,
        "capabilities": capabilities,
        "turnstile_enabled": turnstile_enabled,
        "turnstile_site_key": turnstile_site_key,
        "cash_shifts_enabled": cash_shifts_enabled,
        "shift_modal_required": shift_modal_required,
        "language": services.get_language(),
    }
    if ctx:
        context.update(ctx)
    context = _to_template_data(context)
    # Preserve request/services/paths objects (converted dict wrapper would break), re-inject originals
    context["request"] = request
    context["services"] = services
    context["paths"] = paths
    response = templates.TemplateResponse(request=request, name=name, context=context, status_code=status)
    deps.save_session(response, deps.get_session(request))
    return response


def _request_base_url(request: Any) -> str:
    """Best-effort absolute base URL (scheme://host) for a request."""
    host = ""
    try:
        host = str(getattr(request, "headers", {}).get("host") or "").strip()
    except Exception:
        host = ""
    if not host:
        try:
            host = str(getattr(getattr(request, "url", None), "netloc", "") or "").strip()
        except Exception:
            host = ""
    scheme = "http"
    try:
        scheme = str(getattr(getattr(request, "url", None), "scheme", "") or scheme).strip() or scheme
    except Exception:
        pass
    if not host:
        return ""
    return f"{scheme}://{host}".rstrip("/")


def _clean_link_path(path: Any) -> str:
    """Normalize a path argument into a slash-prefixed path (query preserved)."""
    text = str(path if path is not None else "").strip()
    if not text:
        return ""
    query = ""
    if "?" in text:
        text, query = text.split("?", 1)
        query = "?" + query
    if not text.startswith("/"):
        text = "/" + text
    while "//" in text:
        text = text.replace("//", "/")
    if text == "/":
        text = ""
    return text + query


def _normalized_host(request: Any) -> str:
    try:
        host = str(getattr(getattr(request, "headers", None), "get", lambda *_a, **_k: "")("host") or "").strip().lower()
    except Exception:
        host = ""
    if not host:
        try:
            host = str(getattr(getattr(request, "url", None), "netloc", "") or "")
        except Exception:
            host = ""
    return host.split(":", 1)[0].rstrip(".").strip()


def _strip_surface_prefix(core: str, prefix: str) -> str:
    """Internal path without the surface prefix (/spms or /public); "" for the surface root."""
    if core == prefix:
        return ""
    if core.startswith(prefix + "/"):
        return core[len(prefix) :]
    return core


def app_url(path: Any, request: Any) -> str:
    """Absolute canonical URL for an app-surface path, host-aware.

    - Verified custom domain: ``https://spms.<custom>{path}`` (canonical app host).
    - App-root host (``spms.<custom>``): ``{base}{path}`` with no ``/spms`` prefix.
    - Slug/default hosts: ``{base}/spms{path}`` (canonical routing prefix).
    """
    base = _request_base_url(request)
    cleaned = _clean_link_path(path)
    core, _, _q = cleaned.partition("?")
    suffix = f"?{_q}" if _q else ""
    rest = _strip_surface_prefix(core, "/spms")
    try:
        from app_core import tenant as _tenant

        custom = _tenant.resolve_verified_custom_domain()
    except Exception:
        custom = None
    if custom:
        return f"https://spms.{custom}{rest or '/'}{suffix}"
    host = _normalized_host(request)
    if host.startswith("spms."):
        return f"{base}{rest or '/'}{suffix}"
    return f"{base}/spms{rest}{suffix}" if rest else f"{base}/spms{suffix}"


def public_url(path: Any, request: Any) -> str:
    """Absolute canonical URL for a public-surface path, host-aware.

    - Verified custom domain: ``https://<custom>{rest}`` (no ``/public`` prefix).
    - App-root host (``spms.<custom>``): absolute URL on the apex custom domain.
    - Slug/default hosts: ``{base}{rest}`` (public content is root-served).
    """
    base = _request_base_url(request)
    cleaned = _clean_link_path(path)
    core, _, _q = cleaned.partition("?")
    suffix = f"?{_q}" if _q else ""
    rest = _strip_surface_prefix(core, "/public") or "/"
    try:
        from app_core import tenant as _tenant

        custom = _tenant.resolve_verified_custom_domain()
    except Exception:
        custom = None
    if custom:
        return f"https://{custom}{rest}{suffix}"
    host = _normalized_host(request)
    if host.startswith("spms."):
        scheme = "https"
        try:
            scheme = str(getattr(getattr(request, "url", None), "scheme", "") or scheme) or scheme
        except Exception:
            pass
        return f"{scheme}://{host[len('spms.'):]}" + rest + suffix
    return f"{base}{rest}{suffix}"
