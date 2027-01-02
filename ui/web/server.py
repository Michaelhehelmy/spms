"""FastAPI + HTMX web UI (localhost MVP, single worker)."""

from __future__ import annotations

import logging
import os
import re
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if not (bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()):
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse,  JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware

from app_core import cloudflare, db, demo, paths, services, tenant
from ui.web import deps

logger = logging.getLogger(__name__)


def _safe_detail(detail: object) -> str:
    text = str(detail or "")
    return text if len(text) <= 240 else (text[:237] + "...")


def _runtime_readiness(include_checks: bool = False) -> dict:
    """Read-only readiness summary for health probes (no secrets, no sensitive data)."""
    checks = {}
    try:
        checks = paths.check_runtime_permissions() if hasattr(paths, "check_runtime_permissions") else {}
    except Exception as exc:
        logger.warning("web_readiness_permission_check_failed error=%s", _safe_detail(exc))
        checks = {}
    data_dir = checks.get("data_dir") or {}
    db_info = checks.get("db_path") or {}
    export_dir = checks.get("export_dir") or {}
    invoice_dir = checks.get("invoice_dir") or {}
    data_writable = bool(data_dir.get("writable"))
    db_writable = bool(db_info.get("writable", data_writable))
    ready = bool(
        data_writable and db_writable and export_dir.get("writable", False) and invoice_dir.get("writable", False)
    )
    try:
        db_initialized = bool(db.is_initialized())
    except Exception as exc:
        logger.warning("web_readiness_db_check_failed error=%s", _safe_detail(exc))
        db_initialized = False
    out: dict[str, object] = {
        "ready": ready,
        "db_initialized": db_initialized,
        "data_dir_writable": data_writable,
        "db_writable": db_writable,
    }
    if include_checks:
        out["checks"] = {
            "data_dir_exists": bool(data_dir.get("exists")),
            "export_dir_writable": bool(export_dir.get("writable")),
            "invoice_dir_writable": bool(invoice_dir.get("writable")),
        }
    return out


_DEMO_ACTION_MESSAGES = {
    "update_apply": "App updates are disabled in demo mode.",
    "restore_backup": "Backup restore is disabled in demo mode.",
    "factory_reset": "Factory reset is disabled in demo mode.",
    "secret_rotation": "Secret rotation is disabled in demo mode.",
    "export_data": "Data export/download is disabled in demo mode.",
    "destructive_action": "Destructive actions are disabled in demo mode.",
}


def _demo_blocked_action_for_request(request: Request) -> str | None:
    method = (request.method or "GET").upper()
    try:
        if not demo.is_demo_mode():
            return None
    except Exception:
        return None
    path = str(getattr(request.url, "path", "") or "")
    p = path.lower()

    # Allow safe demo reset endpoint (explicitly protected by route handler).
    if p in ("/api/demo/reset", "/settings/demo/reset"):
        return None

    action = None
    # Mutating/destructive guards
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        # Explicit known endpoints
        if path in ("/settings/updates/apply", "/updates/apply-now"):
            action = "update_apply"
        elif "restore" in p and "backup" in p:
            action = "restore_backup"
        elif "factory" in p and "reset" in p:
            action = "factory_reset"
        elif "secret" in p and ("rotat" in p or "rotation" in p):
            action = "secret_rotation"
        elif "update" in p and ("apply" in p or "git" in p):
            action = "update_apply"
        elif (
            "/export" in p
            or p.endswith("/export")
            or "export" in p
            and ("/settings/" in p or "/reports/" in p or "/support/" in p)
        ):
            action = "export_data"
        elif any(tok in p for tok in ("/backup", "backup/restore", "backup/delete", "backup/clear")):
            action = "restore_backup" if "restore" in p else "destructive_action"
        elif any(tok in p for tok in ("delete-all", "clear-all", "purge", "wipe", "destroy", "drop-all")):
            action = "destructive_action"
        elif (
            p.startswith("/settings/")
            and any(tok in p for tok in ("/delete", "/clear", "/reset"))
            and "demo/reset" not in p
        ):
            # Conservative: most settings deletes/clears/resets are destructive in demo.
            action = "destructive_action"
    else:
        # Block obvious export/download endpoints in demo (GET) to prevent data exfiltration.
        if any(tok in p for tok in ("/export/", "/download/", "/backup/download")):
            action = "export_data"
        elif "/files/export/" in p:
            action = "export_data"

    if action is None:
        return None
    try:
        allowed, _reason = demo.demo_guard(action)
    except Exception:
        allowed = False
    return None if allowed else action


def _demo_guard_response(request: Request, action: str):
    msg = _DEMO_ACTION_MESSAGES.get(action) or f"Action '{action}' is blocked in demo mode."
    accept = (request.headers.get("accept") or "").lower()
    wants_html = "text/html" in accept and "application/json" not in accept.split(",")[0]
    if wants_html:
        target = "/settings?tab=updates" if action == "update_apply" else "/settings"
        ref = (request.headers.get("referer") or "").strip()
        if ref:
            try:
                from urllib.parse import urlsplit

                parts = urlsplit(ref)
                if parts.scheme in ("", "http", "https") and parts.netloc in ("", str(request.headers.get("host"))):
                    cand = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
                    if cand.startswith("/") and not cand.startswith("//"):
                        target = cand
            except Exception:
                pass
        resp = RedirectResponse(url=target, status_code=303)
        deps.add_flash(request, msg, "error")
        deps.save_session(resp, deps.get_session(request))
        return resp
    resp = JSONResponse({"detail": msg, "demo_mode": True, "action": action}, status_code=403)
    try:
        deps.save_session(resp, deps.get_session(request))
    except Exception:
        pass
    return resp


def _plan_gated_export_path(path: str) -> bool:
    """Paths that hand export artifacts to the user (download/CSV export)."""
    p = str(path or "").lower()
    return p.startswith("/files/export/") or p.endswith("/export.csv")


# ── Platform operator console host (admin.spmsos.com) ────────────────────
# The admin host is not a tenant workspace: it serves the operator console and
# the platform-level tools, and nothing else. SPMS_ADMIN_HOST overrides the
# hostname; the default is admin.<tenant base domain>.
ADMIN_HOST_ENV = "SPMS_ADMIN_HOST"


def _normalize_host(value: object) -> str:
    return str(value or "").strip().lower().split(":", 1)[0].rstrip(".")


def admin_console_host() -> str:
    """Hostname of the platform operator console."""
    configured = _normalize_host(os.environ.get(ADMIN_HOST_ENV))
    if configured:
        return configured
    try:
        base = tenant.tenant_base_domain()
    except Exception:
        base = tenant.DEFAULT_TENANT_BASE_DOMAIN
    return f"admin.{base}"


def is_admin_console_host(host: object) -> bool:
    value = _normalize_host(host)
    return bool(value) and value == admin_console_host()


# Exact paths the admin host serves besides the console itself.
_ADMIN_HOST_EXACT_PATHS = frozenset(
    {
        "/unlock",
        "/unlock/recovery",
        "/lock",
        "/favicon.ico",
        "/metrics",
        "/saas/tenants",
        "/settings",
        # Assistant page: the platform UI for model/training tools.
        "/assistant",
        "/assistant/state",
        # Assistant chat endpoints used by the assistant page's htmx forms.
        "/assistant/ask",
        "/assistant/clear",
        "/assistant/writes-toggle",
        "/assistant/feedback",
        "/assistant/action/confirm",
        "/assistant/action/cancel",
    }
)
# Prefixes the admin host serves: console, assets, probes, and the legacy
# operator pages the console links to (registration approvals, subscription).
_ADMIN_HOST_PREFIXES = (
    "/static/",
    "/media/",
    "/health",
    "/readyz",
    "/saas/tenants/",
    "/settings/subscription",
    "/settings/high-risk",
)


def admin_host_path_allowed(path: str) -> bool:
    """True when the admin host may serve ``path``.

    Platform-level surfaces (assistant models/training, app updates, backups,
    demo/seed tools, training share) are allowed too: the capability gate is
    exempted for the admin host, while each route keeps its own unlock gate.
    """
    p = str(path or "/")
    if _admin_console_path(p) or p in _ADMIN_HOST_EXACT_PATHS:
        return True
    if p.startswith(_ADMIN_HOST_PREFIXES):
        return True
    return _capability_for_path(p) is not None


def _admin_console_path(path: str) -> bool:
    p = str(path or "")
    return p == "/admin" or p.startswith("/admin/")


def _hosted_platform() -> bool:
    """True when the deployment is a hosted/cloud platform (admin console surface)."""
    try:
        from app_core import mode as _mode

        return _mode.get_edition() == "hosted" or _mode.get_mode() in ("demo", "cloud")
    except Exception:
        return False


# Hosted-edition capability gates: path prefix -> capability name. Only
# enforced when get_edition() == "hosted"; a local install keeps every route.
# Platform-level surfaces are managed centrally by the operator
# (admin.spmsos.com) on hosted multi-tenant deployments.
_CAPABILITY_GATED_PATHS: tuple[tuple[str, str], ...] = (
    # Assistant model/training/bundle/eval/pull surfaces.
    ("/assistant/models", "model_ops"),
    ("/assistant/training", "assistant_training"),
    ("/assistant/smart", "model_ops"),
    ("/assistant/eval", "model_ops"),
    ("/assistant/bundles", "assistant_bundles"),
    ("/settings/assistant-bundle", "assistant_bundles"),
    # Updates (check/apply and the apply-now link target).
    ("/settings/updates", "app_updates"),
    ("/updates/apply-now", "app_updates"),
    # Demo data preset and settings reset.
    ("/settings/demo-preset", "demo_data"),
    ("/settings/reset", "demo_data"),
    # Seed import is platform-level; seed export stays (read-only portability).
    ("/settings/seed/import", "seed_import"),
    # Backups are an operator concern on hosted deployments.
    ("/settings/backup", "backups"),
    # Training-data sharing opt-in.
    ("/settings/training-share", "training_data_share"),
)


def _capability_for_path(path: str) -> str | None:
    """Return the capability gating ``path`` (prefix map), if any.

    Canonical routing rewrites ``/spms/*`` to ``/*`` internally, so ``path`` may
    arrive with or without the ``/spms`` prefix. Normalize both forms.
    """
    p = str(path or "").lower()
    if p.startswith("/spms/"):
        p = p[len("/spms"):]
    for prefix, capability in _CAPABILITY_GATED_PATHS:
        if p == prefix or p.startswith(prefix + "/"):
            return capability
    return None


def _canonical_redirect_target(path: str, custom_domain: str) -> str | None:
    """Map a slug-host path to its canonical custom-domain URL (301 target).

    Public paths map to the apex custom host with the ``/public`` prefix
    stripped; app paths map to ``spms.<custom>`` with the ``/spms`` prefix
    stripped; everything else is app-side and maps to the app host at the
    same path. Static assets are never redirected (None).
    """
    p = str(path or "/")
    if p.startswith("/static/"):
        return None
    if p == "/public":
        return f"https://{custom_domain}/"
    if p.startswith("/public/"):
        return f"https://{custom_domain}{p[len('/public'):]}"
    if p == "/spms" or p == "/spms/":
        return f"https://spms.{custom_domain}/"
    if p.startswith("/spms/"):
        return f"https://spms.{custom_domain}{p[len('/spms'):]}"
    if p == "/":
        return f"https://{custom_domain}/"
    return f"https://spms.{custom_domain}{p}"


def _request_surface_path(request: Request) -> str:
    """Internal routing path for surface classification.

    Middleware rewrites (``/spms/*`` and the public-root rewrite) mutate
    ``scope["path"]`` but not the raw path, and ``request.url.path`` still
    reflects the raw path — so surface checks must read the scope path.
    """
    try:
        scope_path = str((getattr(request, "scope", None) or {}).get("path") or "")
    except Exception:
        scope_path = ""
    if scope_path:
        return scope_path
    try:
        return str(getattr(getattr(request, "url", None), "path", "") or "/")
    except Exception:
        return "/"


def determine_surface(request: Request) -> str:
    """Return ``'public' | 'app' | 'admin' | 'apex' | 'unknown'`` for a request.

    Single source of truth for "what surface is this request", computed once
    in middleware after tenant resolution and the ``/spms`` + public-root
    rewrites, and stored on ``request.state.surface``. The unlock gate keys
    off this instead of a path list, so moving a surface (e.g. the public
    storefront from ``/public`` to ``/``) cannot silently break the gate.

    Host classification reuses the existing helpers: the admin console host,
    the base-domain apex / reserved subdomains (platform hosts on the
    default tenant), a fully verified custom domain
    (``tenant.resolve_verified_custom_domain`` — both apex and ``spms.``
    hostnames verified), and tenant slug/alias resolution. A custom-domain
    apex (verified or still pending) serves the public surface at ``/``
    whenever the tenant's public page is enabled; app paths on the apex
    stay app surface so host gates reject them there. Verification only
    affects the slug-host canonical redirect and canonical URL preference.
    """
    try:
        host = _normalize_host(request.headers.get("host"))
    except Exception:
        host = ""
    path = _request_surface_path(request)
    try:
        entry = bool(getattr(getattr(request, "state", None), "spms_entry", False))
    except Exception:
        entry = False
    # Admin console host: Cloudflare Access gates it at the edge; the app's
    # admin gating is separate (added later in middleware) and unchanged.
    try:
        if host and is_admin_console_host(host):
            return "admin"
    except Exception:
        pass
    # Base-domain apex (spmsos.com): platform host, no tenant workspace.
    # Reached only via the registered FastAPI routes (registration, auth
    # flows); the path exemptions in _app_unlock_exempt cover those.
    try:
        base = _normalize_host(tenant.tenant_base_domain())
    except Exception:
        base = ""
    if host and base and host == base:
        return "apex"
    # A /spms entry is always the app surface, whatever the host: the
    # prompt/entry rewrite already stripped the prefix from the scope path.
    if entry:
        return "app"
    try:
        raw_path = str(getattr(getattr(request, "url", None), "path", "") or "")
    except Exception:
        raw_path = ""
    candidates = {raw_path, path}
    _public_on_cache: list[bool | None] = [None]

    def _public_on() -> bool:
        if _public_on_cache[0] is None:
            try:
                _public_on_cache[0] = (
                    str(services.get_setting("public_page_enabled", "false")).strip().lower() == "true"
                )
            except Exception:
                _public_on_cache[0] = False
        return bool(_public_on_cache[0])

    def _explicit_public(p: str) -> bool:
        return (
            p == "/public"
            or p.startswith(("/public/", "/api/public/", "/media/", "/static/"))
            or p
            in ("/robots.txt", "/sitemap.xml", "/favicon.ico", "/health", "/healthz", "/readyz")
        )

    def _root_served_public() -> bool:
        # Root-served public paths: raw path is what the client asked for
        # (/, /catalog, ...); scope path is post-rewrite (/public,
        # /public/catalog, ...). Either shape counts.
        if "/" in candidates or "/public" in candidates:
            return True
        return any(
            c in ("/catalog", "/cart", "/checkout")
            or c.startswith(("/catalog/", "/rooms/", "/cart/", "/checkout/", "/booking/", "/order/"))
            for c in candidates
        )

    # Verified custom domain (current tenant context was installed by
    # tenant resolution): spms.<apex> is always app; the apex is public for
    # public paths and app for app paths (rejected by the host gate there).
    try:
        custom = tenant.resolve_verified_custom_domain()
    except Exception:
        custom = None
    if custom:
        if host == f"spms.{custom}":
            return "app"
        if host == custom:
            if _explicit_public(raw_path) or _explicit_public(path):
                return "public"
            if _public_on() and _root_served_public():
                return "public"
            return "app"
    # Tenant slug / alias host (includes unverified custom domains: their
    # apex serves the public surface at / when the public page is enabled).
    slug = None
    alias = None
    try:
        slug = tenant.resolve_tenant_from_host(host)
    except Exception:
        pass
    try:
        alias = tenant.resolve_tenant_alias(host)
    except Exception:
        pass
    if slug or alias:
        if _explicit_public(raw_path):
            return "public"
        if _public_on() and _root_served_public():
            return "public"
        return "app"
    # Reserved operator subdomains (app., www., ...) serve the default tenant.
    try:
        res = tenant.resolve_tenant(host)
        if isinstance(res, dict) and str(res.get("type") or "") in ("reserved", "base"):
            return "apex"
    except Exception:
        pass
    return "unknown"


def _capability_gated_action_for_request(request: Request) -> str | None:
    """Hosted-edition capability that blocks this request, if any.

    Local edition is never gated. Returns the capability name so the caller can
    log/respond without repeating the path map.
    """
    try:
        from app_core import mode as _mode

        # The admin host is the operator's control surface: platform tools stay
        # usable there (each handler still enforces its own unlock/permission).
        if is_admin_console_host(request.headers.get("host")):
            return None
        if _mode.get_edition() != "hosted":
            return None
        capability = _capability_for_path(str(getattr(request.url, "path", "") or ""))
        if capability and (not _mode.capability_enabled(capability) or not _mode.feature_enabled(capability, True)):
            return capability
    except Exception:
        return None
    return None


def _capability_gate_response(request: Request, capability: str):
    """404 for a hosted-disabled capability surface (never advertise it)."""
    logger.warning(
        "web_capability_block capability=%s method=%s path=%s",
        capability,
        request.method,
        request.url.path,
    )
    return JSONResponse({"detail": "Not found"}, status_code=404)


def _plan_blocked_feature_for_request(request: Request) -> str | None:
    """P3-7: plan-gated feature for this request path, if the plan denies it.

    Enforces the subscription plan (PLAN_FEATURE_DENY), not the SPMS_FEATURE_*
    env flags; local mode is unrestricted by design.
    """
    if not _plan_gated_export_path(str(getattr(request.url, "path", "") or "")):
        return None
    feature = "exports"
    try:
        from app_core import entitlements

        try:
            entitlements.require_feature(feature)
            allowed = True
        except ValueError:
            allowed = False
    except Exception:
        # Fail closed in hosted modes, stay permissive in local mode.
        try:
            from app_core import mode as _mode

            allowed = _mode.get_mode() == "local"
        except Exception:
            allowed = False
    return None if allowed else feature


def _plan_feature_response(request: Request, feature: str):
    """403 (or flash+redirect for HTML clients) for a plan-denied feature."""
    label = {"backups": "Backups", "exports": "Exports", "api": "API", "mcp": "MCP"}.get(
        feature, str(feature).capitalize()
    )
    msg = f"{label} are not available on the current plan."
    accept = (request.headers.get("accept") or "").lower()
    wants_html = "text/html" in accept and "application/json" not in accept.split(",")[0]
    if wants_html:
        target = "/reports?tab=downloads" if feature == "exports" else "/"
        ref = (request.headers.get("referer") or "").strip()
        if ref:
            try:
                from urllib.parse import urlsplit

                parts = urlsplit(ref)
                if parts.scheme in ("", "http", "https") and parts.netloc in ("", str(request.headers.get("host"))):
                    cand = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
                    if cand.startswith("/") and not cand.startswith("//"):
                        target = cand
            except Exception:
                pass
        resp = RedirectResponse(url=target, status_code=303)
        try:
            deps.add_flash(request, msg, "error")
            deps.save_session(resp, deps.get_session(request))
        except Exception:
            pass
        return resp
    return JSONResponse(
        {"ok": False, "error": "feature_not_allowed", "feature": feature},
        status_code=403,
    )


def _cloudflare_access_exempt(path: str) -> bool:
    p = str(path or "")
    if p in ("/health", "/healthz", "/readyz", "/favicon.ico", "/robots.txt", "/sitemap.xml"):
        return True
    if p.startswith("/static/") or p.startswith("/media/"):
        return True
    # Public tenant pages are intentionally reachable without Access identity
    # (they only expose opted-in, public-safe data). Tenant provisioning is
    # still enforced by the host-routing guard.
    if p == "/public" or p.startswith("/public/") or p.startswith("/api/public/"):
        return True
    # Paymob webhooks are unauthenticated callbacks.
    if p == "/api/paymob/webhook" or p.startswith("/api/paymob/"):
        return True
    # Public signup/recovery flows must stay anonymous-reachable (the apex
    # registration entry point); they are token/rate-limit/Turnstile guarded
    # in their handlers.
    if p in ("/register", "/verify-email", "/forgot-password", "/reset-password", "/reset-password/done"):
        return True
    return False


def _app_unlock_exempt(path: str) -> bool:
    """Paths never forced behind the single-password app gate."""
    p = str(path or "")
    if p in (
        "/health",
        "/healthz",
        "/readyz",
        "/favicon.ico",
        "/manifest.webmanifest",
        "/robots.txt",
        "/sitemap.xml",
        "/unlock",
        "/unlock/recovery",
        "/setup",
        "/register",
        "/lock",
        "/assistant/state",
        # P6-6: pre-auth flows must stay reachable when the app-wide unlock
        # gate is on (you cannot unlock if you have lost the password).
        "/forgot-password",
        "/reset-password",
        "/reset-password/done",
        "/verify-email",
    ):
        return True
    # P6-12: a configured metrics bearer token keeps /metrics scrapeable even
    # when the single-password app gate protects everything else.
    if p == "/metrics" and str(os.environ.get("SPMS_METRICS_TOKEN", "") or "").strip():
        return True
    # P4-2: MCP HTTP authenticates with its own bearer token on every route
    # (constant-time compare in mcp_server), never with a browser session, so
    # the single-password app gate does not apply. Nothing is mounted here
    # unless SPMS_MCP_HTTP_TOKEN is configured.
    if p == "/mcp" or p.startswith("/mcp/"):
        return True
    if p == "/api/paymob/webhook" or p.startswith("/api/paymob/"):
        return True
    return p.startswith(("/static/", "/public", "/api/public/", "/media/"))


def _cloudflare_access_guard(request: Request):
    """Optional Cloudflare Access guard.

    - SPMS_CF_ACCESS_ENABLED=1: require Access identity (trusted-edge header presence fallback).
    - SPMS_CF_ACCESS_JWT_VERIFY=1 (+ team/aud/JWKS, PyJWT installed): verify JWT assertion.
    Full verification at Cloudflare edge is still recommended.
    """
    path = str(getattr(request.url, "path", "") or "")
    if _cloudflare_access_exempt(path):
        return None
    try:
        if cloudflare.cloudflare_access_host_exempt(request.headers.get("host")):
            return None
    except Exception:
        pass
    try:
        _verdict = getattr(request.state, "cloudflare_access_verdict", None)
        if _verdict is not None:
            ok, reason, details = _verdict
        else:
            ok, reason, details = cloudflare.verify_cloudflare_access_request(request.headers)
    except Exception:
        ok, reason, details = False, "access_check_error", {}
    if ok:
        # Optionally stash identity for downstream audit (no secrets).
        try:
            if isinstance(details, dict) and details.get("email"):
                request.state.cloudflare_access_email = details.get("email")
        except Exception:
            pass
        return None
    logger.warning("web_cloudflare_access_block path=%s reason=%s", path, reason)
    return JSONResponse(
        {
            "detail": "Cloudflare Access authentication required.",
            "cloudflare_access": True,
            "reason": reason,
        },
        status_code=403,
    )


def create_app(*, init_db: bool = True, run_startup: bool = True) -> FastAPI:
    if init_db and run_startup:
        paths.ensure_data_dirs()
        # Best-effort startup hygiene warnings (no secrets logged)
        try:
            host_hint = os.environ.get("HOST") or os.environ.get("PM_WEB_HOST") or "127.0.0.1"
            local_host = host_hint in ("127.0.0.1", "localhost", "::1")
            if not local_host and not (os.environ.get("PM_WEB_SECRET_KEY") or "").strip():
                logger.warning("web_startup_config_warning code=missing_web_secret host_scope=non_local")
            perm = paths.check_runtime_permissions() if hasattr(paths, "check_runtime_permissions") else {}
            if perm and not ((perm.get("data_dir") or {}).get("writable")):
                logger.warning("web_startup_permission_warning code=data_dir_not_writable")
            logger.info(
                "web_startup event=init_complete db_initialized=%s",
                bool(db.is_initialized()) if hasattr(db, "is_initialized") else False,
            )
        except Exception as exc:
            logger.exception("web_startup_warning_failed error=%s", _safe_detail(exc))
        services.init_db()
        # Backfill tenant DBs created before recent schema upgrades in a
        # background sweep (best-effort per tenant; failures logged, never
        # fatal). Non-blocking: with many tenants the sweep must not delay
        # the port opening — requests to a still-stale tenant migrate lazily
        # on first access via db.ensure_current_schema() in middleware, and
        # both paths serialize on the db lock.
        try:
            if tenant.tenant_host_routing_enabled():

                def _tenant_migration_sweep() -> None:
                    try:
                        _mig_results = tenant.migrate_all_tenants()
                        _applied = [r for r in _mig_results if r.get("status") == "migrated"]
                        if _applied:
                            logger.info(
                                "web_startup_tenant_migrations applied=%s",
                                [r.get("tenant_key") for r in _applied],
                            )
                        for _r in _mig_results:
                            if _r.get("status") == "error":
                                logger.warning(
                                    "web_startup_tenant_migration_failed tenant=%s error=%s",
                                    _r.get("tenant_key"),
                                    _r.get("error"),
                                )
                    except Exception:
                        logger.exception("web_startup_tenant_migrations_failed")

                threading.Thread(
                    target=_tenant_migration_sweep, name="tenant-migration-sweep", daemon=True
                ).start()
        except Exception:
            logger.exception("web_startup_tenant_migrations_failed")
        services.set_language(services.get_setting("language", "en"))
        # P0-9: assistant model auto-pull is opt-in only (SPMS_ASSISTANT_MODEL_PULL=1).
        # Plain http sources, missing sha256, and partial-path application are rejected
        # in model_pull.py; here we additionally avoid starting it unconditionally.
        if os.environ.get("SPMS_ASSISTANT_MODEL_PULL", "").lower() in ("1", "true", "yes", "on"):
            try:
                from app_core.assistant import model_pull

                model_pull.start_pull_on_startup()
            except Exception:
                logger.debug("assistant model pull startup failed", exc_info=True)
        # Best-effort: opt-in monthly sanitized training-data share (non-blocking).
        try:
            from app_core.assistant import training_data_share

            training_data_share.start_monthly_upload_on_startup()
        except Exception:
            logger.debug("assistant training share startup failed", exc_info=True)
        # Warm the assistant chat stack (imports + tool registry sync) so the
        # first user ask after boot is not penalized by lazy-load latency.
        try:
            from app_core.assistant import runtime as _assistant_runtime
            from app_core.assistant.tool_registry import sync_from_unified

            _assistant_runtime._pkg()
            sync_from_unified()
        except Exception:
            logger.debug("assistant warmup failed", exc_info=True)
        # P4-1: the durable job worker is opt-in (SPMS_JOB_WORKER=1, default
        # off so tests/app factories never leak threads). The web app is the
        # single SQLite writer, so jobs go through SQLiteJobQueue, and the
        # process-wide guard in jobs.start_default_job_worker keeps exactly
        # one daemon worker alive per process.
        if str(os.environ.get("SPMS_JOB_WORKER", "")).strip().lower() in ("1", "true", "yes", "on"):
            try:
                from app_core import jobs as _jobs

                if not db.is_initialized():
                    logger.warning("web_job_worker_skipped reason=db_not_initialized")
                else:
                    _handlers = _jobs.default_job_handlers()
                    _worker = _jobs.start_default_job_worker(
                        queue=_jobs.SQLiteJobQueue(),
                        handlers=_handlers,
                    )
                    if _worker is not None:
                        logger.info(
                            "web_job_worker_started queue=sqlite thread=%s handlers=%s",
                            _worker.name,
                            ",".join(sorted(_handlers)),
                        )
                    else:
                        logger.info("web_job_worker_already_running queue=sqlite")
            except Exception:
                logger.exception("web_job_worker_start_failed")

    app = FastAPI(title=f"{services.get_app_display_name()} Web UI")
    # Origin compression (LT-2): edge proxies may also compress, but self-
    # hosted/LAN installs serve text assets raw without this middleware.
    app.add_middleware(GZipMiddleware, minimum_size=500)
    static_dir = Path(__file__).resolve().parent / "static"
    templates_dir = Path(__file__).resolve().parent / "templates"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    templates = Jinja2Templates(directory=str(templates_dir))
    from ui.web.rendering import datetimeformat as _datetimeformat
    from ui.web.rendering import app_url as _app_url, public_url as _public_url

    templates.env.filters["datetimeformat"] = _datetimeformat
    templates.env.globals["app_url"] = _app_url
    templates.env.globals["public_url"] = _public_url
    app.state.templates = templates

    @app.middleware("http")
    async def session_middleware(request: Request, call_next):
        start = time.monotonic()
        request_id = str(request.headers.get("x-request-id") or uuid.uuid4().hex[:16])
        request.state.request_id = request_id
        request.state.csp_nonce = secrets.token_urlsafe(16)
        from app_core import tracing as _tracing

        _trace_ctx, _trace_token = _tracing.start_span(request.headers.get(_tracing.TRACEPARENT_HEADER))
        _traceparent_out = _tracing.format_traceparent(_trace_ctx)
        request.state.trace_id = _trace_ctx.get("trace_id")
        deps.get_session(request)
        deps.csrf_token(request)
        _tenant_token = None
        # P3-5: a failed tenant resolution must never fall through to the
        # default tenant's database for a hosted request. Hosted deployments
        # are strict-tenant, non-local mode, or host-routed; plain local mode
        # keeps the legacy fallback so a resolution bug cannot brick a
        # self-hosted single-tenant install.
        try:
            _tenant_fail_closed = tenant.tenant_strict_enabled()
        except Exception:
            _tenant_fail_closed = False
        try:
            from app_core import mode as _tenant_mode

            _tenant_fail_closed = _tenant_fail_closed or _tenant_mode.get_mode() != "local"
        except Exception:
            pass
        try:
            _tenant_fail_closed = _tenant_fail_closed or tenant.tenant_host_routing_enabled()
        except Exception:
            pass

        def _tenantless_public_path() -> bool:
            """True for paths that stay reachable when no tenant resolved.

            Probes and packaged assets never read tenant data. Operator/alias
            hosts keep their existing public allow-list behavior.
            """
            _p = str(request.url.path or "/")
            if _p in ("/health", "/healthz", "/readyz", "/favicon.ico", "/robots.txt", "/sitemap.xml"):
                return True
            if _p.startswith("/static/"):
                return True
            try:
                _h = str(request.headers.get("host") or "").strip().lower().split(":", 1)[0]
                if tenant.tenant_host_routing_enabled() and tenant.host_is_operator_or_alias(
                    request.headers.get("host")
                ) and not (_h.startswith("spms.") or (tenant.resolve_tenant_alias(_h) and _h.endswith("." + str(tenant.tenant_base_domain() or "").strip().lower()))):
                    return _p == "/" or _p == "/register" or _p.startswith(("/public", "/api/public/", "/media/"))
            except Exception:
                return False
            return False

        def _tenant_failure_response(_exc: Exception):
            """Reject a request whose tenant could not be resolved (P3-5)."""
            logger.warning(
                "web_tenant_resolution_failed method=%s path=%s error=%s",
                request.method,
                request.url.path,
                _safe_detail(_exc),
            )
            try:
                from app_core import metrics as _metrics

                _metrics.record_tenant_resolution_failure(type(_exc).__name__)
            except Exception:
                pass
            try:
                _tracing.reset_span(_trace_token)
            except Exception:
                pass
            if "application/json" in (request.headers.get("accept") or ""):
                return JSONResponse({"detail": "Tenant resolution failed"}, status_code=503)
            return HTMLResponse(
                "<!doctype html><html lang='en'><head><meta charset='utf-8'/>"
                "<meta name='viewport' content='width=device-width, initial-scale=1'/>"
                "<title>Service unavailable</title></head><body style='font-family:system-ui,sans-serif;"
                "display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;padding:24px'>"
                "<div style='text-align:center;max-width:420px'><h1>Service unavailable</h1>"
                "<p>Tenant routing failed for this request. Please retry shortly.</p></div></body></html>",
                status_code=503,
            )

        try:
            resolved_tenant = "local-default"
            try:
                if hasattr(tenant, "resolve_tenant_from_request"):
                    resolved_tenant = tenant.resolve_tenant_from_request(request)
                elif hasattr(tenant, "resolve_tenant_from_headers"):
                    resolved_tenant = tenant.resolve_tenant_from_headers(request.headers)
            except Exception as _resolve_exc:
                if _tenant_fail_closed and not _tenantless_public_path():
                    return _tenant_failure_response(_resolve_exc)
                logger.warning("web_tenant_resolution_fallback error=%s", _safe_detail(_resolve_exc))
                resolved_tenant = "local-default"
            # Cloudflare Access identity (when enabled) outranks host/header routing,
            # but must agree with a tenant-specific host/alias when both are present.
            # Operator hosts listed in SPMS_CF_ACCESS_EXEMPT_HOSTS skip Access entirely.
            _access_tenant = None
            try:
                if cloudflare.cloudflare_access_enabled() and not cloudflare.cloudflare_access_host_exempt(
                    request.headers.get("host")
                ):
                    _verdict = cloudflare.verify_cloudflare_access_request(request.headers)
                    request.state.cloudflare_access_verdict = _verdict
                    if _verdict[0]:
                        _access_tenant = cloudflare.cloudflare_access_tenant_id(_verdict[2])
                        if _access_tenant:
                            resolved_tenant = _access_tenant
            except Exception:
                pass
            _tenant_mismatch = bool(
                _access_tenant
                and resolved_tenant == _access_tenant
                and tenant.tenant_host_routing_enabled()
                and _access_tenant != tenant.DEFAULT_TENANT_ID
            )
            if _tenant_mismatch:
                try:
                    _host_tenant = tenant.resolve_tenant_alias(request.headers.get("host")) or tenant.resolve_tenant_from_host(
                        request.headers.get("host")
                    )
                except Exception:
                    _host_tenant = None
                _tenant_mismatch = bool(
                    _host_tenant
                    and _host_tenant != tenant.DEFAULT_TENANT_ID
                    and _host_tenant != _access_tenant
                )
            request.state.cloudflare_access_tenant_mismatch = _tenant_mismatch
            _tenant_token = tenant.set_current_tenant_id(resolved_tenant)
            request.state.tenant_id = tenant.get_current_tenant_id()
        except Exception as _tenant_exc:
            # P3-5: after resolution, a failure to install the tenant context
            # must also fail closed in hosted deployments instead of serving
            # the request under whatever tenant context is left behind.
            if _tenant_fail_closed:
                if _tenant_token is not None:
                    try:
                        tenant.reset_current_tenant_id(_tenant_token)
                    except Exception:
                        pass
                return _tenant_failure_response(_tenant_exc)
            _tenant_token = None
        if getattr(request.state, "cloudflare_access_tenant_mismatch", False):
            if _tenant_token is not None:
                try:
                    tenant.reset_current_tenant_id(_tenant_token)
                except Exception:
                    pass
            return JSONResponse({"detail": "Access tenant does not match tenant host"}, status_code=403)
        # Host-routed tenants must be provisioned; never serve (or auto-create) an unknown tenant DB.
        # Effective tenant covers slug, alias, and Access-derived resolution.
        try:
            if tenant.tenant_host_routing_enabled():
                _effective = tenant.get_current_tenant_id()
                if _effective != tenant.DEFAULT_TENANT_ID and not tenant.is_tenant_provisioned(_effective):
                    _tstatus = tenant.tenant_status(_effective)
                    _path = str(request.url.path or "/")
                    _is_health = _path in ("/health", "/healthz", "/readyz")
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    if _tstatus in ("pending", "pending_verification", "rejected") and not _is_health:
                        _msg = (
                            "This tenant registration is pending approval. "
                            "The owner will receive access once it is approved."
                            if _tstatus in ("pending", "pending_verification")
                            else "This tenant registration is not available."
                        )
                        if "application/json" in (request.headers.get("accept") or ""):
                            return JSONResponse({"detail": _msg}, status_code=403)
                        import html as _html

                        _page = (
                            "<!doctype html><html lang='en'><head><meta charset='utf-8'/>"
                            "<meta name='viewport' content='width=device-width, initial-scale=1'/>"
                            "<title>Tenant not ready</title></head><body style='font-family:system-ui,sans-serif;"
                            "display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;padding:24px'>"
                            f"<div style='text-align:center;max-width:420px'><h1>{_html.escape(str(_effective))}.spmsos.com</h1>"
                            f"<p>{_html.escape(_msg)}</p></div></body></html>"
                        )
                        return HTMLResponse(_page, status_code=403)
                    return JSONResponse({"detail": "Unknown tenant"}, status_code=404)
        except Exception:
            pass
        # Lazy per-tenant schema migration: tenant DBs are only initialized
        # at provisioning, so a tenant created before a schema upgrade would
        # otherwise stay stale forever (missing newer tables). The tenant
        # context is already installed above, so this migrates that tenant's
        # DB (with snapshot) before any handler touches it. Best-effort:
        # failures are logged and the request proceeds against the stale DB.
        try:
            if tenant.get_current_tenant_id() != tenant.DEFAULT_TENANT_ID:
                db.ensure_current_schema()
        except Exception:
            logger.exception(
                "web_tenant_schema_ensure_failed tenant=%s",
                getattr(request.state, "tenant_id", "?"),
            )
        # Canonical custom-domain redirect: on a tenant slug host with a
        # fully verified custom domain (apex + spms. both verified), 301 to
        # the canonical custom host before any surface handling. Static
        # assets are never redirected; query strings are preserved.
        try:
            if (
                tenant.tenant_host_routing_enabled()
                and str(request.method or "GET").upper() in ("GET", "HEAD")
                and tenant.resolve_tenant_from_host(request.headers.get("host")) is not None
            ):
                _custom_domain = tenant.resolve_verified_custom_domain()
                if _custom_domain:
                    _target = _canonical_redirect_target(str(request.url.path or "/"), _custom_domain)
                    if _target:
                        if _tenant_token is not None:
                            try:
                                tenant.reset_current_tenant_id(_tenant_token)
                            except Exception:
                                pass
                        _qs = f"?{request.url.query}" if request.url.query else ""
                        return RedirectResponse(url=f"{_target}{_qs}", status_code=301)
        except Exception:
            pass
        # Operator/alias/reserved hosts (custom domains, app.spmsos.com) must
        # never serve the full app UI — only public paths (public pages,
        # media, registration, health/static). Tenant slug hosts and the
        # operator's app subdomain are unaffected. The platform admin host
        # (admin.spmsos.com) is stricter: only the operator console, the
        # unlock/lock flow, assets, probes, and platform tools are served.
        try:
            _host = request.headers.get("host")
            _path = str(request.url.path or "/")
            # Canonical routing: /spms (and /spms/*) is the app entry point.
            # Rewrite internally so the app routers (mounted at root) handle it,
            # while keeping the browser URL as /spms.
            _lower = _path.lower()
            if _lower == "/spms" or _lower.startswith("/spms/"):
                if _lower != _path:
                    request.scope["path"] = _lower
                    _path = _lower
                request.state.spms_entry = True
                _rewritten = _path[len("/spms"):]
                if not _rewritten:
                    _rewritten = "/"
                request.scope["path"] = _rewritten
                _path = _rewritten
            # Public-root serving: on slug/alias hosts with the public page
            # enabled, rewrite root public paths onto /public/* internally
            # so canonical URLs live at the host root (no redirect hop).
            # /spms entries (already rewritten above) are untouched.
            try:
                if not getattr(request.state, "spms_entry", False) and not is_admin_console_host(_host):
                    _is_slug_host = tenant.resolve_tenant_from_host(_host) is not None
                    _is_alias_host = tenant.host_is_operator_or_alias(_host)
                    if (_is_slug_host or _is_alias_host) and str(
                        services.get_setting("public_page_enabled", "false")
                    ).strip().lower() == "true":
                        _pub_exact = ("/catalog", "/cart", "/checkout")
                        _pub_prefixes = ("/catalog/", "/rooms/", "/cart/", "/checkout/", "/booking/", "/order/")
                        if _path == "/":
                            request.scope["path"] = "/public"
                            _path = "/public"
                        elif _path in _pub_exact or _path.startswith(_pub_prefixes):
                            request.scope["path"] = "/public" + _path
                            _path = request.scope["path"]
            except Exception:
                pass
            # Surface classification: single source of truth for downstream
            # gates. Determined after tenant resolution and both rewrites
            # (/spms entry, public-root serving), before admin gating and
            # the unlock gate below.
            try:
                request.state.surface = determine_surface(request)
            except Exception:
                request.state.surface = "app"
            if is_admin_console_host(_host):
                # The platform operator console manages every tenant, so the
                # hosted capability gate does not apply on this host (each
                # surface keeps its own unlock/permission checks).
                request.state.admin_console = True
                if _path == "/":
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    return RedirectResponse(url="/admin", status_code=303)
                if not admin_host_path_allowed(_path):
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    return JSONResponse({"detail": "Not available on this host"}, status_code=404)
            elif _admin_console_path(_path) and (
                tenant.tenant_host_routing_enabled() or _hosted_platform()
            ):
                # The operator console only exists on the admin host.
                if _tenant_token is not None:
                    try:
                        tenant.reset_current_tenant_id(_tenant_token)
                    except Exception:
                        pass
                return JSONResponse({"detail": "Not found"}, status_code=404)
            elif (
                tenant.tenant_host_routing_enabled()
                and not is_admin_console_host(_host)
                and str(_path or "").startswith("/saas/tenants")
            ):
                # Platform tenant registry is admin-host only.
                if _tenant_token is not None:
                    try:
                        tenant.reset_current_tenant_id(_tenant_token)
                    except Exception:
                        pass
                return JSONResponse({"detail": "Not found"}, status_code=404)
            elif tenant.tenant_host_routing_enabled() and tenant.host_is_operator_or_alias(_host) and not (str(_host or "").strip().lower().split(":", 1)[0].startswith("spms.") or (tenant.resolve_tenant_alias(str(_host or "").strip().lower().split(":", 1)[0]) and str(_host or "").strip().lower().split(":", 1)[0].endswith("." + str(tenant.tenant_base_domain() or "").strip().lower()))):
                # Surface-based operator/alias-host gate: the public surface
                # is always allowed on these hosts (custom-domain apexes
                # serve the storefront at / whether verified or not); the
                # app surface is rejected here (the app lives on slug /spms
                # and spms.<custom> hosts, never on a custom apex or a
                # reserved host); admin/apex/unknown surfaces keep the
                # legacy allowlist below unchanged.
                _surface = getattr(request.state, "surface", None)
                if _surface == "public":
                    pass
                elif _surface == "app":
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    return JSONResponse({"detail": "Not available on this host"}, status_code=404)
                else:
                    _public_on = (
                        str(services.get_setting("public_page_enabled", "false")).strip().lower() == "true"
                    )
                    if _path == "/":
                        if _tenant_token is not None:
                            try:
                                tenant.reset_current_tenant_id(_tenant_token)
                            except Exception:
                                pass
                        if _public_on:
                            return RedirectResponse(url="/public", status_code=303)
                        return JSONResponse({"detail": "Not available on this host"}, status_code=404)
                    _allowed = _path in (
                        "/register",
                        "/robots.txt",
                        "/sitemap.xml",
                        "/favicon.ico",
                        "/health",
                        "/healthz",
                        "/readyz",
                    ) or _path.startswith(("/public", "/api/public/", "/media/", "/static/"))
                    if not _allowed:
                        if _tenant_token is not None:
                            try:
                                tenant.reset_current_tenant_id(_tenant_token)
                            except Exception:
                                pass
                        return JSONResponse({"detail": "Not available on this host"}, status_code=404)
        except Exception:
            pass
        # Single-password gate mode (SPMS_REQUIRE_UNLOCK_FOR_APP=1): the
        # per-browser super-password unlock is the only gate for app pages.
        # The gate is surface-aware: the public surface (storefront at / on
        # public-enabled slug hosts and verified custom-domain apexes, and
        # /public/*) is never gated — request.state.surface is determined in
        # middleware above, so moving the public surface cannot re-break this
        # (the old path list predated the /public -> / surface move, and
        # request.url.path still reflects the pre-rewrite raw path). The
        # path exemptions in _app_unlock_exempt are preserved for non-public
        # paths (/unlock, /login flows, /static, health, reset-password...);
        # admin/apex behavior is unchanged.
        # P0-2: do NOT swallow non-HTTP exceptions — a gate error must fail closed,
        # not silently pass the request through unlocked.
        if (
            deps.require_unlock_for_app_enabled()
            and not _app_unlock_exempt(str(request.url.path or "/"))
            and getattr(request.state, "surface", None) != "public"
        ):
            try:
                deps.require_unlock(request)
            except HTTPException as _unlock_exc:
                if _tenant_token is not None:
                    try:
                        tenant.reset_current_tenant_id(_tenant_token)
                    except Exception:
                        pass
                if "application/json" in (request.headers.get("accept") or ""):
                    return JSONResponse({"detail": "Unlock required"}, status_code=401)
                _hdrs = _unlock_exc.headers or {}
                _loc = _hdrs.get("Location") or _hdrs.get("location") or "/unlock"
                return RedirectResponse(
                    url=_loc, status_code=int(getattr(_unlock_exc, "status_code", 303) or 303)
                )
        # Evaluate per-browser unlock expiry and slide activity for unlocked sessions.
        # P6-2: the floating assistant widget polls /assistant/state in the
        # background; that poll is not user activity, so it must not slide the
        # idle timeout (otherwise the timeout never fires while a tab is open).
        _activity_path = str(request.url.path or "")
        if _activity_path != "/assistant/state" and deps.is_unlocked(request):
            deps.touch_web_unlock(request)
            deps.sync_backend_session_if_possible()
        # Sensitive read/admin surfaces always require unlock (and, in strict
        # RBAC mode, settings.manage). This covers assistant model/training/
        # policy administration and master-data settings pages that are
        # otherwise reachable with CSRF only on shared deployments. The basic
        # /assistant page and /assistant/state poll keep their locked-state
        # behaviour; public/storefront paths are not affected.
        _sensitive_admin_path = str(request.url.path or "")
        _assistant_admin_path = _sensitive_admin_path.startswith(
            ("/assistant/training", "/assistant/models", "/assistant/smart", "/assistant/eval", "/assistant/bundles", "/assistant/policy")
        )
        _settings_read_path = (
            str(request.method or "GET").upper() == "GET"
            and _sensitive_admin_path
            in {
                "/settings/rate-plans",
                "/settings/vouchers",
                "/settings/service-catalog",
                "/settings/packages",
                "/settings/mfa",
                "/recovery-codes",
            }
        )
        # The one-time recovery-codes display is reached right after setup /
        # password change, before any unlock exists; exempt it only while a
        # freshly generated codes payload is pending in this session.
        if _settings_read_path and _sensitive_admin_path == "/recovery-codes":
            try:
                _rc_payload = (deps.get_session(request) or {}).get("recovery_codes_once") or {}
                if _rc_payload.get("codes"):
                    _settings_read_path = False
            except Exception:
                pass
        if _assistant_admin_path or _settings_read_path:
            try:
                deps.require_unlock(request)
                deps.require_permission(request, "settings.manage")
            except HTTPException as _sensitive_exc:
                if _tenant_token is not None:
                    try:
                        tenant.reset_current_tenant_id(_tenant_token)
                    except Exception:
                        pass
                _status = int(getattr(_sensitive_exc, "status_code", 403) or 403)
                if _assistant_admin_path or "application/json" in (request.headers.get("accept") or ""):
                    return JSONResponse(
                        {"ok": False, "error": "unlock_required" if _status != 403 else "permission_denied"},
                        status_code=403 if _assistant_admin_path else _status,
                    )
                _hdrs = _sensitive_exc.headers or {}
                _loc = _hdrs.get("Location") or _hdrs.get("location") or "/unlock"
                return RedirectResponse(url=_loc, status_code=_status if _status == 303 else 303)
        # Strict RBAC mode: app pages require an authenticated local user
        # (legacy/hybrid modes keep the unlock-only behavior unchanged).
        if deps.web_auth_mode() == "strict":
            _strict_path = str(request.url.path or "")
            if not _app_unlock_exempt(_strict_path) and not _strict_path.startswith(("/public", "/api/public/")):
                try:
                    deps.require_authenticated_user(request)
                except HTTPException:
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    if "application/json" in (request.headers.get("accept") or ""):
                        return JSONResponse({"detail": "Authenticated user required"}, status_code=403)
                    return RedirectResponse(url="/settings/users", status_code=303)
        # RBAC groundwork: propagate request actor into service context for auditing (best-effort)
        _actor_token = None
        try:
            actor = deps.current_actor(request)
            if hasattr(services, "set_current_actor"):
                _actor_token = services.set_current_actor(
                    actor.get("actor"), actor.get("actor_user_id"), actor.get("actor_role") or ""
                )
            request.state.current_user = deps.get_current_user(request)
            request.state.current_actor = actor
        except Exception:
            _actor_token = None
        # Optional Cloudflare Access guard (trusted-edge model; see docs).
        try:
            _access_resp = _cloudflare_access_guard(request)
        except Exception:
            _access_resp = None
        if _access_resp is not None:
            try:
                _access_resp.headers["x-request-id"] = request_id
            except Exception:
                pass
            try:
                deps.save_session(_access_resp, deps.get_session(request))
            except Exception:
                pass
            try:
                if _actor_token is not None and hasattr(services, "reset_current_actor"):
                    services.reset_current_actor(_actor_token)
            except Exception:
                pass
            if _tenant_token is not None:
                try:
                    tenant.reset_current_tenant_id(_tenant_token)
                except Exception:
                    pass
            return _access_resp
        # Enforce CSRF for state-changing requests. Form posts must include a form token
        # (or header fallback); JSON/unsafe API-style requests must include x-csrf-token.
        if request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            path = request.url.path
            # P4-2: MCP HTTP requests authenticate with the MCP bearer token
            # (enforced by the router on every route), not a browser session,
            # so they carry no CSRF token and must not be blocked here.
            _is_mcp_path = path == "/mcp" or path.startswith("/mcp/")
            _is_paymob_webhook_path = "/paymob/webhook" in path
            if path not in ("/health", "/healthz") and not _is_mcp_path and not _is_paymob_webhook_path:
                try:
                    ct = (request.headers.get("content-type") or "").lower()
                    token = request.headers.get("x-csrf-token")
                    if "application/json" in ct or token is not None:
                        deps.verify_csrf(request, token)
                    elif "multipart/form-data" in ct or "application/x-www-form-urlencoded" in ct or ct == "":
                        form = await request.form()
                        raw_form_token = form.get("csrf")
                        form_token = raw_form_token if isinstance(raw_form_token, str) else None
                        token = form_token or request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken")
                        verified_token = token if isinstance(token, str) else None
                        deps.verify_csrf(request, verified_token)
                        request.state.cached_form = form
                    else:
                        # P6-3: never skip CSRF for an unrecognized content type
                        # (JSON parsers accept text/plain bodies too). Require a
                        # header token instead of silently allowing the request.
                        raise HTTPException(status_code=400, detail="Invalid CSRF token")
                except HTTPException as e:
                    logger.warning(
                        "web_csrf_reject method=%s path=%s status=%s detail=%s",
                        request.method,
                        request.url.path,
                        e.status_code,
                        _safe_detail(getattr(e, "detail", "invalid")),
                    )
                    resp = JSONResponse({"detail": e.detail}, status_code=e.status_code)
                    try:
                        resp.headers["x-request-id"] = request_id
                    except Exception:
                        pass
                    deps.save_session(resp, deps.get_session(request))
                    try:
                        if _actor_token is not None and hasattr(services, "reset_current_actor"):
                            services.reset_current_actor(_actor_token)
                    except Exception:
                        pass
                    if _tenant_token is not None:
                        try:
                            tenant.reset_current_tenant_id(_tenant_token)
                        except Exception:
                            pass
                    return resp
        # Demo-mode guard: block dangerous endpoints/actions before they execute.
        try:
            _blocked_action = _demo_blocked_action_for_request(request)
        except Exception:
            _blocked_action = None
        if _blocked_action:
            logger.warning(
                "web_demo_guard_block action=%s method=%s path=%s",
                _blocked_action,
                request.method,
                request.url.path,
            )
            resp = _demo_guard_response(request, _blocked_action)
            try:
                resp.headers["x-request-id"] = request_id
            except Exception:
                pass
            try:
                if _actor_token is not None and hasattr(services, "reset_current_actor"):
                    services.reset_current_actor(_actor_token)
            except Exception:
                pass
            if _tenant_token is not None:
                try:
                    tenant.reset_current_tenant_id(_tenant_token)
                except Exception:
                    pass
            return resp
        # P3-7: plan-gated features at production entry points (exports
        # downloads here; api/mcp/backups are guarded in their routes).
        _plan_feature = _plan_blocked_feature_for_request(request)
        if _plan_feature:
            logger.warning(
                "web_plan_feature_block feature=%s method=%s path=%s",
                _plan_feature,
                request.method,
                request.url.path,
            )
            resp = _plan_feature_response(request, _plan_feature)
            try:
                resp.headers["x-request-id"] = request_id
            except Exception:
                pass
            try:
                if _actor_token is not None and hasattr(services, "reset_current_actor"):
                    services.reset_current_actor(_actor_token)
            except Exception:
                pass
            if _tenant_token is not None:
                try:
                    tenant.reset_current_tenant_id(_tenant_token)
                except Exception:
                    pass
            return resp
        # Middleware simplification note: auth/capability checks are only
        # enforced for /spms/* and /admin/* surfaces (plus the explicitly
        # gated routes above). Public/static/api/health paths keep their own
        # gates; do not broaden these checks to other prefixes.
        # Edition-aware capability gate: on hosted deployments, platform-level
        # surfaces (models/training/updates/demo/seed import/backups/...) are
        # managed centrally and answer 404. Local edition is never gated.
        _capability = _capability_gated_action_for_request(request)
        if _capability:
            resp = _capability_gate_response(request, _capability)
            try:
                resp.headers["x-request-id"] = request_id
            except Exception:
                pass
            try:
                if _actor_token is not None and hasattr(services, "reset_current_actor"):
                    services.reset_current_actor(_actor_token)
            except Exception:
                pass
            if _tenant_token is not None:
                try:
                    tenant.reset_current_tenant_id(_tenant_token)
                except Exception:
                    pass
            return resp
        try:
            try:
                response = await call_next(request)
            except HTTPException as e:
                logger.info(
                    "web_http_exception method=%s path=%s status=%s detail=%s",
                    request.method,
                    request.url.path,
                    e.status_code,
                    _safe_detail(getattr(e, "detail", "")),
                )
                raise
            except Exception as exc:
                error_ref = f"err-{int(time.time())}"
                err_type = type(exc).__name__
                try:
                    err_msg = _safe_detail(
                        paths.redact_sensitive(exc, max_len=240) if hasattr(paths, "redact_sensitive") else str(exc)
                    )
                except Exception:
                    err_msg = "Unhandled exception"
                logger.exception(
                    "web_unhandled_exception ref=%s method=%s path=%s error_type=%s",
                    error_ref,
                    request.method,
                    request.url.path,
                    err_type,
                )
                session = deps.get_session(request)
                session["last_error_report"] = {
                    "ref": error_ref,
                    "method": request.method,
                    "path": request.url.path,
                    "error_type": err_type,
                    "error_message": err_msg,
                    "time": int(time.time()),
                }
                accept = (request.headers.get("accept") or "").lower()
                wants_html = "text/html" in accept and "application/json" not in accept.split(",")[0]
                if wants_html:
                    try:
                        from ui.web.rendering import render

                        hint = f"ref: {error_ref}\nmethod: {request.method}\npath: {request.url.path}\nerror: {err_type}: {err_msg}"
                        resp = render(
                            request,
                            "errors/500.html",
                            {"title": "Error", "error_hint": hint, "error_ref": error_ref},
                            status=500,
                        )
                    except Exception:
                        resp = JSONResponse(
                            {"detail": "Internal Server Error", "error_ref": error_ref}, status_code=500
                        )
                else:
                    resp = JSONResponse({"detail": "Internal Server Error", "error_ref": error_ref}, status_code=500)
                try:
                    resp.headers["x-request-id"] = request_id
                    if _traceparent_out:
                        resp.headers[_tracing.TRACEPARENT_HEADER] = _traceparent_out
                except Exception:
                    pass
                deps.save_session(resp, session)
                return resp
        finally:
            try:
                await request.close()
            except Exception:
                pass
            try:
                _tracing.reset_span(_trace_token)
            except Exception:
                pass
            try:
                if _actor_token is not None and hasattr(services, "reset_current_actor"):
                    services.reset_current_actor(_actor_token)
            except Exception:
                pass
            try:
                if _tenant_token is not None:
                    tenant.reset_current_tenant_id(_tenant_token)
            except Exception:
                pass
        # Avoid duplicating session cookie if endpoint/earlier handler already set it.
        has_session_cookie = any(
            k.lower() == b"set-cookie" and v.startswith((deps.SESSION_COOKIE + "=").encode())
            for k, v in response.headers.raw
        )
        # The assistant widget polls /assistant/state frequently; re-saving the
        # session on that read-only GET can clobber a concurrent POST's
        # session writes (stateless cookie sessions race last-writer-wins).
        if not has_session_cookie and str(request.url.path or "") != "/assistant/state":
            deps.save_session(response, deps.get_session(request))
        try:
            # Authenticated app pages must never be served from back/forward
            # cache after lock/logout (stale unlocked UI revival). Public
            # paths stay cacheable.
            _path = str(request.url.path or "/")
            _ct = str(response.headers.get("content-type") or "")
            if "text/html" in _ct and not _path.startswith(
                ("/public", "/api/public/", "/media/", "/static/", "/health", "/robots.txt", "/sitemap.xml")
            ):
                response.headers["Cache-Control"] = "no-store, max-age=0"
                response.headers["Pragma"] = "no-cache"
        except Exception:
            pass
        try:
            response.headers["x-request-id"] = request_id
            if _traceparent_out:
                response.headers[_tracing.TRACEPARENT_HEADER] = _traceparent_out
        except Exception:
            pass
        try:
            dur_ms = int((time.monotonic() - start) * 1000)
            try:
                from app_core import metrics as _metrics

                _metrics.observe_request(
                    request.method,
                    request.url.path,
                    getattr(response, "status_code", 0),
                    time.monotonic() - start,
                )
            except Exception:
                pass
            if request.url.path not in ("/health", "/healthz"):
                logger.info(
                    "web_request method=%s path=%s status=%s dur_ms=%s request_id=%s trace_id=%s unlocked=%s",
                    request.method,
                    request.url.path,
                    getattr(response, "status_code", 0),
                    dur_ms,
                    request_id,
                    (_trace_ctx or {}).get("trace_id", ""),
                    bool(deps.is_unlocked(request)),
                )
        except Exception:
            logger.debug("web_request_log_failed", exc_info=True)
        return response

    # ---------------------------------------------------------------------------
    # P0-11 — Security headers middleware (clickjacking / CSP / HSTS / referrer / MIME-sniff)
    # ---------------------------------------------------------------------------
    # Inserted after session_middleware so it wraps every response from call_next.
    # CSP default-src 'self' is a baseline; tune SECURITY_HEADERS["Content-Security-Policy"]
    # after testing the UI if inline scripts/styles or third-party assets are needed.
    # Security headers are applied on every host (tenant, admin, operator, alias).
    _csp_collector = None
    for _env_name in (
        "CSP_REPORT_URI",
        "SPMS_CSP_REPORT_URI",
        "CSP_REPORT_TO",
        "SPMS_CSP_REPORT_TO",
        "CSP_COLLECTOR",
        "SPMS_CSP_COLLECTOR",
        "CSP_REPORT_ENDPOINT",
        "SPMS_CSP_REPORT_ENDPOINT",
        "CONTENT_SECURITY_POLICY_REPORT_URI",
        "SPMS_CONTENT_SECURITY_POLICY_REPORT_URI",
    ):
        _val = str(os.environ.get(_env_name) or "").strip()
        if _val:
            _csp_collector = _val
            break

    _paymob_script_src = "https://*.paymob.com https://*.paymobsolutions.com https://accept.paymob.com"
    _relaxed = os.environ.get("SPMS_CSP_RELAXED", "").strip().lower() in ("1", "true", "yes", "on")
    _script_extra = " 'unsafe-inline' 'unsafe-eval'" if _relaxed else ""
    _csp = (
        "default-src 'self'; "
        "script-src 'self' https://www.googletagmanager.com https://static.cloudflareinsights.com "
        + _paymob_script_src
        + _script_extra
        + "; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; "
        "font-src 'self' data:; "
        "connect-src 'self' https://www.google-analytics.com https://region1.google-analytics.com https://static.cloudflareinsights.com https://cloudflareinsights.com; "
        "object-src 'none'; base-uri 'self'; "
        "form-action 'self' "
        + _paymob_script_src
        + "; frame-ancestors 'none'"
    )
    if _csp_collector:
        _csp = _csp + "; report-uri " + _csp_collector + "; report-to " + _csp_collector

    _SECURITY_HEADERS: dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        # Inline <script>/<style> blocks and style attributes are used throughout the
        # templates, so 'unsafe-inline' is required for now; the directives that matter
        # most for this app (frame-ancestors, object-src, base-uri, form-action) stay strict.
        "Content-Security-Policy": _csp,
    }


    # ---------------------------------------------------------------------------
    # Caching headers middleware
    # ---------------------------------------------------------------------------
    # Hashed static assets are immutable; public HTML (/ and /public/*) may be
    # shared-cached (s-maxage); app/admin/api surfaces are private no-store.
    _HASHED_STATIC_RE = re.compile(r"[.-][0-9a-f]{6,}(?=\.[a-z0-9]+$|$)", re.IGNORECASE)

    def _is_hashed_static_asset(path: str, request: Request) -> bool:
        if not str(path or "").startswith("/static/"):
            return False
        if _HASHED_STATIC_RE.search(str(path or "")):
            return True
        try:
            from urllib.parse import parse_qs

            query = parse_qs(str(request.url.query or ""))
        except Exception:
            query = {}
        return any(k in query for k in ("v", "ver", "version", "hash", "h", "rev"))

    @app.middleware("http")
    async def caching_headers_middleware(request: Request, call_next):
        path = str(request.url.path or "/")
        response = await call_next(request)
        try:
            if _is_hashed_static_asset(path, request):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif path == "/" or path.startswith("/public") or path.startswith("/public/"):
                # Public HTML surfaces carry a per-request CSP nonce, so they
                # must not be shared-cached (a cached page would ship a stale
                # nonce and break inline scripts). Keep them private no-store.
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["Pragma"] = "no-cache"
            elif (
                path == "/spms"
                or path.startswith("/spms/")
                or path == "/admin"
                or path.startswith("/admin/")
                or path == "/api"
                or path.startswith("/api/")
            ):
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["Pragma"] = "no-cache"
        except Exception:
            pass
        return response

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)

        def _set_once(name: str, value: str) -> None:
            # Headers are non-critical metadata: never turn an otherwise good
            # response into a 500 because a header could not be applied.
            try:
                if response.headers.get(name) is None:
                    response.headers[name] = value
            except Exception:
                pass

        for _name, _value in _SECURITY_HEADERS.items():
            if _name == "Content-Security-Policy":
                _nonce = getattr(request.state, "csp_nonce", None)
                if _nonce:
                    # Only nonce script-src; keep style-src 'unsafe-inline' (templates use inline styles).
                    if "'nonce-" + _nonce + "'" not in _value:
                        _value = _value.replace("script-src 'self'", "script-src 'self' 'nonce-" + _nonce + "'", 1)
            _set_once(_name, _value)

        # CSP reporting endpoint mapping (group name == collector URI for
        # compatibility with simple collectors).
        if _csp_collector:
            _set_once("Reporting-Endpoints", 'csp-endpoint="' + _csp_collector + '"')

        # P6-15: the service worker is served from /static/sw.js but registers
        # with scope "/", which browsers only allow with this header. Keep the
        # script itself uncached so SW updates are picked up promptly.
        if str(request.url.path or "") == "/static/sw.js":
            _set_once("Service-Worker-Allowed", "/")
            _set_once("Cache-Control", "no-cache")

        if request.url.scheme == "https" or (request.headers.get("x-forwarded-proto") or "").lower() == "https":
            _set_once("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

        # Noindex app/admin surfaces (canonical routing: /spms/* is the app
        # entry; /admin/* is the operator console). Public pages stay indexable.
        try:
            _path = str(request.url.path or "")
            if getattr(request.state, "spms_entry", False) or _path == "/admin" or _path.startswith("/admin/"):
                _set_once("X-Robots-Tag", "noindex, nofollow")
        except Exception:
            pass

        return response

    from ui.web.routes import (
        accounting,
        dashboard,
        files,
        guests,
        housekeeping,
        orders,
        paymob,
        pos_inventory,
        public_pages,
        reports_analytics,
        reservations,
        settings_branding,
        support,
    )

    app.include_router(dashboard.router)
    app.include_router(reservations.router)
    app.include_router(guests.router)
    app.include_router(pos_inventory.router)
    app.include_router(orders.router)
    app.include_router(paymob.router)
    app.include_router(housekeeping.router)
    app.include_router(accounting.router)
    app.include_router(reports_analytics.router)
    try:
        from ui.web.routes import assistant as assistant_routes

        app.include_router(assistant_routes.router)
    except Exception:
        logger.warning("Assistant module unavailable; /assistant routes disabled", exc_info=True)
    app.include_router(settings_branding.router)
    app.include_router(public_pages.router)
    app.include_router(files.router)
    try:
        from ui.web.routes import saas as saas_routes

        app.include_router(saas_routes.router)
    except Exception:
        pass
    try:
        from ui.web.routes import admin as admin_routes

        app.include_router(admin_routes.router)
    except Exception:
        logger.warning("Admin console routes unavailable; /admin disabled", exc_info=True)
    app.include_router(support.router)

    # P4-2: mount the MCP HTTP surface only when a token is configured. The
    # router itself requires the token (Authorization: Bearer / X-MCP-Token,
    # constant-time compare) on every route, so an unauthenticated surface is
    # never exposed and there is no permanently-401 endpoint when unset.
    if str(os.environ.get("SPMS_MCP_HTTP_TOKEN", "")).strip():
        try:
            from app_core import mcp_server as _mcp_server

            app.include_router(_mcp_server.create_fastapi_router())
            # Optional FastMCP-native surface when the fastmcp package is
            # installed; the HTTP router above remains the mounted surface.
            try:
                app.state.fastmcp_server = _mcp_server.create_fastmcp_server()
            except Exception:
                app.state.fastmcp_server = None
            logger.info("web_mcp_http_mounted path=/mcp auth=bearer_token")
        except Exception:
            logger.warning("MCP HTTP router unavailable; /mcp disabled", exc_info=True)
    else:
        logger.debug("web_mcp_http_disabled reason=no_token")

    @app.get("/health")
    @app.get("/healthz")
    def health_probe():
        readiness = _runtime_readiness(include_checks=False)
        payload = {
            "ok": bool(readiness.get("ready")),
            "status": "healthy" if readiness.get("ready") else "degraded",
            "service": "property-manager-web",
            "time": int(time.time()),
            "readiness": readiness,
        }
        return payload

    @app.get("/readyz")
    def readiness_probe():
        readiness = _runtime_readiness(include_checks=True)
        return {
            "ok": bool(readiness.get("ready")),
            "status": "ready" if readiness.get("ready") else "not_ready",
            "service": "property-manager-web",
            "readiness": readiness,
        }

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint(request: Request):
        # Aggregate-only counters/gauges (no identifiers or customer data).
        # P6-12: metrics expose operational detail, so require auth. A bearer
        # token (SPMS_METRICS_TOKEN) keeps scrapers working; otherwise an
        # unlocked browser session is required whenever the deployment
        # enforces auth (app-wide unlock gate or non-local mode). A plain
        # local install keeps the historical public probe.
        _expected = str(os.environ.get("SPMS_METRICS_TOKEN", "") or "").strip()
        if _expected:
            import hmac

            _auth = str(request.headers.get("authorization") or "")
            _provided = _auth[7:].strip() if _auth.lower().startswith("bearer ") else ""
            if not _provided:
                _provided = str(request.headers.get("x-metrics-token") or "").strip()
            if not _provided or not hmac.compare_digest(_provided, _expected):
                raise HTTPException(
                    status_code=401,
                    detail="Metrics authentication required",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        else:
            _auth_enforced = deps.require_unlock_for_app_enabled()
            if not _auth_enforced:
                try:
                    from app_core import mode as _mode

                    _auth_enforced = _mode.get_mode() != "local"
                except Exception:
                    _auth_enforced = False
            if _auth_enforced and not deps.has_privileged_access(request):
                raise HTTPException(status_code=401, detail="Metrics authentication required")
        from app_core import metrics as _metrics

        return Response(content=_metrics.render_prometheus(), media_type="text/plain; version=0.0.4")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def web_manifest():
        # Per-tenant PWA manifest: the installed app shows the tenant brand and
        # logo/favicon when configured, falling back to the packaged assets.
        try:
            from app_core import services as _services

            name = str(_services.get_app_display_name() or "").strip() or "SPMS"
            logo = str(_services.get_setting("property_logo", "") or "").strip()
            favicon = str(_services.get_setting("property_favicon", "") or "").strip()
        except Exception:
            name, logo, favicon = "SPMS", "", ""

        def _media_url(key: str) -> str:
            if not key:
                return ""
            if key.startswith(("http://", "https://", "/")):
                return key
            return f"/media/{key}"

        icons = []
        for src in (_media_url(logo), _media_url(favicon)):
            if src:
                icons.append({"src": src, "sizes": "any", "purpose": "any"})
        icons.extend(
            [
                {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ]
        )
        manifest = {
            "name": name,
            "short_name": name[:12],
            "description": f"{name} workspace",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#0b1020",
            "theme_color": "#121a33",
            "orientation": "portrait-primary",
            "icons": icons,
        }
        return JSONResponse(manifest, media_type="application/manifest+json")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        # Browsers request /favicon.ico by default; a tenant-configured favicon
        # wins over the packaged app icon (per-tenant branding).
        try:
            from app_core import services as _services

            key = str(_services.get_setting("property_favicon", "") or "").strip()
        except Exception:
            key = ""
        if key:
            url = key if key.startswith(("http://", "https://", "/")) else f"/media/{key}"
            return RedirectResponse(url=url, status_code=307)
        return RedirectResponse(url="/static/icons/icon-192.png", status_code=307)

    @app.get("/v1/models", include_in_schema=False)
    def openai_models_probe():
        # Compatibility response for local probes; this app is not an OpenAI-compatible API.
        return JSONResponse(
            status_code=200,
            content={"object": "list", "data": []},
        )

    return app


app = create_app()
