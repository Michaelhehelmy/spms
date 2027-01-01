"""Platform operator console served at admin.spmsos.com.

The console is the central place to manage every tenant and the platform-level
surfaces that hosted tenants no longer see (assistant models/training, app
updates, backups, platform settings).

Access rules:
- every route requires an unlocked browser session (``deps.require_unlock``);
  there is no anonymous access;
- the console only exists on the hosted platform: outside demo/cloud the
  routes answer 404 (local installs have no multi-tenant control plane);
- in production the admin host is additionally protected by Cloudflare Access
  at the edge (external to this app).

Host routing itself (which paths admin.spmsos.com serves) lives in
``ui/web/server.py``.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app_core import entitlements, mode, paths, services, tenant, updater
from ui.web import deps
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

logger = logging.getLogger(__name__)

router = APIRouter(tags=["admin"])

# Every operator action is audited under this actor in the control DB.
ADMIN_ACTOR = "platform-admin"
ADMIN_ACTOR_ROLE = "platform_admin"

_PENDING_STATUSES = ("pending", "pending_verification")
_MAX_TENANTS = 1000
_MAX_LISTED_TENANTS = 200
_MAX_DIR_ENTRIES = 800


# ── Guards and shared helpers ────────────────────────────────────────────


def _require_platform_admin(request: Request) -> None:
    """Unlock is mandatory on every admin route; the console is hosted-only.

    ``require_unlock`` runs first so an anonymous request is always redirected
    to /unlock (never told whether a tenant/path exists). The edition check
    afterwards hides the console entirely on a local install.
    """
    deps.require_unlock(request)
    if not (mode.is_hosted() or mode.is_demo() or mode.is_cloud()):
        raise HTTPException(status_code=404, detail="Not found")


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept and "text/html" not in accept.split(",")[0]


def _action_key(slug: str) -> str:
    key = tenant.normalize_tenant_key(slug, default="")
    if not key:
        raise HTTPException(status_code=404, detail="Unknown tenant")
    return key


def _detail_url(key: str) -> str:
    return f"/admin/tenants/{key}"


def _admin_host_label() -> str:
    configured = str(os.environ.get("SPMS_ADMIN_HOST", "") or "").strip().lower()
    if configured:
        return configured.split(":", 1)[0]
    try:
        return f"admin.{tenant.tenant_base_domain()}"
    except Exception:
        return "admin.spmsos.com"


def _audit(action: str, tenant_key: str, details: str = "") -> None:
    """Record one operator action in the control DB's audit log.

    The admin host resolves to the control (default) tenant, and the context is
    pinned explicitly here so the row lands in the control DB even if the
    request carried an ambient tenant header.
    """
    try:
        with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
            services._m._audit(
                action,
                "tenant",
                tenant_key,
                str(details or "")[:500],
                actor=ADMIN_ACTOR,
                actor_role=ADMIN_ACTOR_ROLE,
            )
    except Exception:  # an audit failure must not hide the action result
        logger.exception("admin_audit_failed action=%s tenant=%s", action, tenant_key)


def _action_response(
    request: Request,
    url: str,
    *,
    ok: bool,
    message: str,
    level: str,
    extra: dict[str, Any] | None = None,
):
    """JSON for API-style clients, flash + redirect for the HTML console."""
    if _wants_json(request):
        payload: dict[str, Any] = {"ok": bool(ok), "message": message}
        if extra:
            payload.update(extra)
        return JSONResponse(payload, status_code=200 if ok else 400)
    deps.add_flash(request, message, level)
    return flash_redirect(request, url)


def _page(request: Request, template: str, context: dict[str, Any]):
    data: dict[str, Any] = {
        "admin_host": _admin_host_label(),
        "plans": [
            {"name": name, "label": str(defn.get("label") or name), "unlimited": bool(defn.get("unlimited"))}
            for name, defn in sorted(entitlements.PLAN_DEFINITIONS.items())
        ],
        "subscription_statuses": list(entitlements.SUBSCRIPTION_STATUSES),
    }
    data.update(context)
    return render(request, template, data)


# ── Cheap filesystem/registry summaries ─────────────────────────────────


def _registry_rows() -> list[dict[str, Any]]:
    """Tenant registry rows; the control-plane tenant is always represented."""
    rows = tenant.list_tenants(limit=_MAX_TENANTS)
    if not any(str(r.get("tenant_key") or "") == tenant.DEFAULT_TENANT_ID for r in rows):
        rows.insert(
            0,
            {
                "tenant_key": tenant.DEFAULT_TENANT_ID,
                "name": "Local Default (control plane)",
                "plan_name": "local_free",
                "status": "active",
                "metadata": {},
            },
        )
    return rows


def _count_by(rows: list[dict[str, Any]], field: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        value = str(row.get(field) or "unknown").strip().lower() or "unknown"
        out[value] = out.get(value, 0) + 1
    return dict(sorted(out.items()))


def _tenant_db_path(key: str) -> Path:
    try:
        return Path(paths.tenant_db_path(key))
    except Exception:
        return Path(paths.DATA_DIR) / "tenants" / key / "property_manager.db"


def _tenant_data_root(key: str) -> Path | None:
    """Per-tenant data root, or None (the control plane shares DATA_DIR)."""
    if key == tenant.DEFAULT_TENANT_ID:
        return None
    try:
        return Path(paths.tenant_data_dir(key))
    except Exception:
        return None


def _human_bytes(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "?"
    if num < 0:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def _dir_size_human(root: Path | None) -> str:
    """Bounded directory size ('' when it would not be cheap)."""
    if root is None:
        return ""
    try:
        if not root.is_dir():
            return ""
        total = 0
        seen = 0
        for entry in root.rglob("*"):
            seen += 1
            if seen > _MAX_DIR_ENTRIES:
                return ""
            try:
                if entry.is_file() and not entry.is_symlink():
                    total += entry.stat().st_size
            except OSError:
                continue
        return _human_bytes(total)
    except OSError:
        return ""


def _disk_info() -> dict[str, Any]:
    try:
        usage = shutil.disk_usage(str(paths.DATA_DIR))
    except OSError:
        return {}
    return {
        "total": _human_bytes(usage.total),
        "used": _human_bytes(usage.used),
        "free": _human_bytes(usage.free),
        "free_bytes": usage.free,
    }


def _version_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "version": str(getattr(updater, "APP_VERSION", "") or ""),
        "commit": "",
        "branch": "",
        "dirty": None,
        "error": "",
    }
    try:
        state = updater.get_local_state()
        info.update(
            {
                "version": str(state.get("app_version") or info["version"]),
                "commit": str(state.get("commit_short") or ""),
                "branch": str(state.get("branch") or ""),
                "dirty": state.get("dirty"),
            }
        )
    except Exception as exc:
        info["error"] = str(exc)[:200]
    return info


def _backup_files_for(key: str) -> list[dict[str, Any]]:
    data_dir = Path(paths.DATA_DIR)
    files: list[Path] = []
    tenant_backups = data_dir / "backups" / key
    if tenant_backups.is_dir():
        files.extend(tenant_backups.glob("backup-*.db"))
    if key == tenant.DEFAULT_TENANT_ID:
        files.extend(data_dir.glob("property_manager.backup.*.db"))
    out: list[dict[str, Any]] = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        out.append(
            {
                "name": p.name,
                "path": str(p),
                "size_human": _human_bytes(st.st_size),
                "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime": st.st_mtime,
            }
        )
    out.sort(key=lambda item: item["mtime"], reverse=True)
    return out


def _backup_summary() -> dict[str, Any]:
    """Cheap top-level backup scan (never opens tenant databases)."""
    data_dir = Path(paths.DATA_DIR)
    files: list[Path] = []
    try:
        files.extend(data_dir.glob("property_manager.backup.*.db"))
        backups_root = data_dir / "backups"
        if backups_root.is_dir():
            files.extend(backups_root.rglob("backup-*.db"))
        pre_migration = data_dir / "pre-migration"
        if pre_migration.is_dir():
            files.extend(pre_migration.glob("*.db"))
    except OSError:
        files = []
    newest: dict[str, Any] | None = None
    if files:
        try:
            latest = max(files, key=lambda p: p.stat().st_mtime)
            st = latest.stat()
            newest = {
                "name": latest.name,
                "path": str(latest),
                "age_hours": round(max(0.0, (time.time() - st.st_mtime) / 3600.0), 1),
            }
        except OSError:
            newest = None
    return {"count": len(files), "newest": newest}


def _tenant_domains(key: str, row: dict[str, Any] | None) -> list[str]:
    """Every hostname serving a tenant: slug host, registry hosts and aliases."""
    domains: list[str] = []
    base = tenant.tenant_base_domain()
    if key and key != tenant.DEFAULT_TENANT_ID and base:
        domains.append(f"{key}.{base}")
    meta = (row or {}).get("metadata") if isinstance(row, dict) else None
    for raw in list((meta or {}).get("hostnames") or []):
        host = str(raw or "").strip().lower()
        if host and host not in domains:
            domains.append(host)
    try:
        for host, owner in tenant.tenant_alias_map().items():
            if owner == key and host not in domains:
                domains.append(host)
    except Exception:
        pass
    return domains


# ── Overview ─────────────────────────────────────────────────────────────


@router.get("/admin")
def admin_overview(request: Request):
    _require_platform_admin(request)
    rows = _registry_rows()
    missing_db: list[str] = []
    for row in rows:
        key = str(row.get("tenant_key") or "")
        if key and not _tenant_db_path(key).is_file():
            missing_db.append(key)
    pending = [row for row in rows if str(row.get("status") or "").strip().lower() in _PENDING_STATUSES]
    return _page(
        request,
        "admin/index.html",
        {
            "title": "Overview",
            "tenant_total": len(rows),
            "by_status": _count_by(rows, "status"),
            "by_plan": _count_by(rows, "plan_name"),
            "pending_registrations": pending,
            "missing_db": missing_db,
            "disk": _disk_info(),
            "version": _version_info(),
            "backups": _backup_summary(),
            "base_domain": tenant.tenant_base_domain(),
        },
    )


# ── Tenant list ─────────────────────────────────────────────────────────


@router.get("/admin/tenants")
def admin_tenants(request: Request, q: str = ""):
    _require_platform_admin(request)
    query = str(q or "").strip().lower()
    base = tenant.tenant_base_domain()
    items: list[dict[str, Any]] = []
    for row in _registry_rows():
        key = str(row.get("tenant_key") or "")
        if not key:
            continue
        if query and query not in key.lower() and query not in str(row.get("name") or "").lower():
            continue
        try:
            plan_info = tenant.get_tenant_plan(key)
            plan_error = ""
        except Exception as exc:
            plan_info = {}
            plan_error = str(exc)
        db_path = _tenant_db_path(key)
        try:
            db_exists = db_path.is_file()
            db_size = db_path.stat().st_size if db_exists else 0
        except OSError:
            db_exists, db_size = False, 0
        plan = plan_info.get("plan") or {}
        subscription = plan_info.get("subscription") or {}
        items.append(
            {
                "tenant_key": key,
                "name": str(row.get("name") or ""),
                "status": str(row.get("status") or ""),
                "plan_name": str(plan_info.get("plan_name") or row.get("plan_name") or ""),
                "plan_label": str(plan.get("label") or row.get("plan_name") or ""),
                "subscription_status": str(subscription.get("status") or "active"),
                "domain": "" if key == tenant.DEFAULT_TENANT_ID else f"{key}.{base}",
                "db_path": str(db_path),
                "db_exists": db_exists,
                "db_size_human": _human_bytes(db_size),
                "data_size_human": _dir_size_human(_tenant_data_root(key)),
                "plan_error": plan_error,
            }
        )
        if len(items) >= _MAX_LISTED_TENANTS:
            break
    return _page(
        request,
        "admin/tenants.html",
        {"title": "Tenants", "tenants": items, "q": str(q or ""), "base_domain": base},
    )


# ── Tenant detail ───────────────────────────────────────────────────────


@router.get("/admin/tenants/{slug}")
def admin_tenant_detail(request: Request, slug: str):
    _require_platform_admin(request)
    key = _action_key(slug)
    try:
        plan_info = tenant.get_tenant_plan(key)
    except (LookupError, ValueError):
        raise HTTPException(status_code=404, detail="Unknown tenant")
    row = tenant.get_tenant(key) or {}
    try:
        usage_info = tenant.tenant_usage(key)
    except Exception as exc:
        usage_info = {"warning": str(exc), "usage": {}, "limits": {}, "over_limit": []}
    try:
        registration = tenant.tenant_registration_state(key)
    except Exception as exc:
        registration = {"error": str(exc)}
    db_path = _tenant_db_path(key)
    try:
        db_exists = db_path.is_file()
        db_size = db_path.stat().st_size if db_exists else 0
    except OSError:
        db_exists, db_size = False, 0
    data_root = _tenant_data_root(key)
    try:
        from app_core.services import custom_domains as _cdsvc

        _cdsvc.refresh_pending_custom_domains(key)
        custom_domains = _custom_domain_groups(_cdsvc.list_custom_domains(key))
    except Exception:
        custom_domains = []
    return _page(
        request,
        "admin/tenant_detail.html",
        {
            "title": f"Tenant {key}",
            "tenant_key": key,
            "tenant_row": row,
            "plan_info": plan_info,
            "usage_info": usage_info,
            "registration": registration,
            "domains": _tenant_domains(key, row),
            "custom_domains": custom_domains,
            "db_info": {"path": str(db_path), "exists": db_exists, "size_human": _human_bytes(db_size)},
            "data_root": str(data_root) if data_root is not None else "",
            "data_size_human": _dir_size_human(data_root),
            "backup_files": _backup_files_for(key),
            "is_default": key == tenant.DEFAULT_TENANT_ID,
            "base_domain": tenant.tenant_base_domain(),
        },
    )


# ── Tenant custom domains (admin-managed, same service as tenant-side) ──

_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def _custom_domain_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group alias rows into per-apex domain views with derived status."""
    from app_core.services import custom_domains as cdsvc

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for row in rows or []:
        host = str(row.get("hostname") or "").strip().lower().rstrip(".")
        if not host:
            continue
        is_app = str(row.get("surface") or "") == "app"
        apex = host[len("spms.") :] if is_app and host.startswith("spms.") else host
        owner = str(row.get("tenant_id") or "")
        gkey = (owner, apex)
        group = groups.get(gkey)
        if group is None:
            group = {
                "domain": apex,
                "tenant_id": owner,
                "provision_mode": None,
                "hostnames": [],
                "verified": False,
                "status": "pending",
                "dns_records": [],
            }
            groups[gkey] = group
            order.append(gkey)
        group["hostnames"].append(
            {
                "hostname": host,
                "surface": row.get("surface"),
                "verified_at": row.get("verified_at"),
                "cf_hostname_id": row.get("cf_hostname_id"),
                "provision_mode": row.get("provision_mode"),
            }
        )
        if not group.get("provision_mode"):
            group["provision_mode"] = row.get("provision_mode")
    out: list[dict[str, Any]] = []
    for gkey in order:
        group = groups[gkey]
        verified = bool(group["hostnames"]) and all(h.get("verified_at") for h in group["hostnames"])
        group["verified"] = verified
        if verified:
            group["status"] = "active"
        elif str(group.get("provision_mode") or "") == "auto":
            group["status"] = "provisioning"
        elif str(group.get("provision_mode") or "") == "manual":
            group["status"] = "manual_dns_required"
            group["dns_records"] = cdsvc.expected_dns_records(group["domain"])
        else:
            group["status"] = "pending"
        out.append(group)
    return out


def _require_tenant_domain(key: str, hostname: str) -> str:
    """Return the apex, asserting the domain belongs to this tenant."""
    from app_core.services import custom_domains as cdsvc

    apex = cdsvc.domain_apex(hostname)
    hosts = {str(r.get("hostname") or "").strip().lower() for r in cdsvc.list_custom_domains(key)}
    if apex not in hosts and f"spms.{apex}" not in hosts:
        _audit("custom_domain_unknown_domain", key, f"domain={apex}")
        raise HTTPException(status_code=404, detail="Unknown custom domain for tenant")
    return apex


@router.get("/admin/domains")
def admin_all_domains(request: Request):
    _require_platform_admin(request)
    from app_core.services import custom_domains as cdsvc

    return JSONResponse({"ok": True, "domains": _custom_domain_groups(cdsvc.list_all_custom_domains())})


@router.get("/admin/tenants/{slug}/domains")
def admin_tenant_domains(request: Request, slug: str):
    _require_platform_admin(request)
    key = _action_key(slug)
    from app_core.services import custom_domains as cdsvc

    try:
        cdsvc.refresh_pending_custom_domains(key)
    except Exception:
        pass
    return JSONResponse(
        {"ok": True, "tenant_key": key, "domains": _custom_domain_groups(cdsvc.list_custom_domains(key))}
    )


@router.post("/admin/tenants/{slug}/domains")
async def admin_tenant_domain_add(request: Request, slug: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    from app_core.services import custom_domains as cdsvc

    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower().rstrip(".")
    if not _DOMAIN_RE.match(domain):
        _audit("custom_domain_add_failed", key, f"domain={domain} error=invalid domain format")
        return _action_response(
            request, _detail_url(key), ok=False, message=f"Invalid domain: {domain!r}", level="error"
        )
    try:
        result = cdsvc.register_custom_domain(key, domain)
        mode = str(result.get("provision_mode") or "manual")
        _audit("custom_domain_add", key, f"domain={domain} mode={mode} same_account={bool(result.get('same_account'))}")
        if mode == "auto":
            message = f"Custom domain {domain} added for {key} — DNS configured automatically. Waiting for certificates…"
        elif result.get("dns_error"):
            message = (
                f"Custom domain {domain} added for {key}, but automatic DNS setup failed "
                f"({result.get('dns_error')}); manual DNS records are required."
            )
        else:
            message = f"Custom domain {domain} added for {key} (manual DNS). Add the DNS records shown for this domain, then verify."
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=message,
            level="success",
            extra={
                "tenant_key": key,
                "domain": domain,
                "provision_mode": mode,
                "same_account": bool(result.get("same_account")),
                "dns_error": result.get("dns_error"),
            },
        )
    except Exception as exc:
        _audit("custom_domain_add_failed", key, f"domain={domain} error={exc}")
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/domains/{hostname}/verify")
async def admin_tenant_domain_verify(request: Request, slug: str, hostname: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    from app_core.services import custom_domains as cdsvc

    apex = _require_tenant_domain(key, hostname)
    try:
        cdsvc.refresh_custom_domain_status(apex)
        verified = tenant.resolve_verified_custom_domain(key) == apex
        _audit("custom_domain_verify", key, f"domain={apex} verified={verified}")
        message = f"Domain {apex} is verified for {key}." if verified else f"Domain {apex} is still pending verification."
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=message,
            level="success",
            extra={"tenant_key": key, "domain": apex, "verified": verified},
        )
    except Exception as exc:
        _audit("custom_domain_verify_failed", key, f"domain={apex} error={exc}")
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/domains/{hostname}/provision")
async def admin_tenant_domain_provision(request: Request, slug: str, hostname: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    from app_core.services import custom_domains as cdsvc

    apex = _require_tenant_domain(key, hostname)
    try:
        result = cdsvc.reprovision_custom_domain(key, apex)
        mode = str(result.get("provision_mode") or "manual")
        _audit("custom_domain_provision", key, f"domain={apex} mode={mode} same_account={bool(result.get('same_account'))}")
        if mode == "auto":
            message = f"Domain {apex} re-provisioned for {key} — DNS configured automatically."
        elif result.get("dns_error"):
            message = f"Domain {apex} re-provision attempted for {key}; automatic DNS failed ({result.get('dns_error')}); manual records required."
        else:
            message = f"Domain {apex} re-provisioned for {key} (manual DNS). Records: see this domain's DNS instructions."
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=message,
            level="success",
            extra={
                "tenant_key": key,
                "domain": apex,
                "provision_mode": mode,
                "same_account": bool(result.get("same_account")),
                "dns_error": result.get("dns_error"),
            },
        )
    except Exception as exc:
        _audit("custom_domain_provision_failed", key, f"domain={apex} error={exc}")
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/domains/{hostname}/remove")
async def admin_tenant_domain_remove(request: Request, slug: str, hostname: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    from app_core.services import custom_domains as cdsvc

    apex = _require_tenant_domain(key, hostname)
    try:
        cdsvc.remove_custom_domain(apex)
        _audit("custom_domain_remove", key, f"domain={apex}")
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Custom domain {apex} removed from {key} (Cloudflare hostnames deleted).",
            level="success",
            extra={"tenant_key": key, "domain": apex},
        )
    except Exception as exc:
        _audit("custom_domain_remove_failed", key, f"domain={apex} error={exc}")
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


# ── Tenant actions ──────────────────────────────────────────────────────


@router.post("/admin/tenants/{slug}/plan")
async def admin_tenant_plan(request: Request, slug: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    plan = str(form.get("plan_name") or "").strip().lower()
    reason = str(form.get("reason") or "").strip()
    try:
        if plan not in entitlements.PLAN_DEFINITIONS:
            raise ValueError(f"Unknown plan: {plan!r}")
        info = tenant.set_tenant_plan(key, plan, actor=ADMIN_ACTOR, reason=reason)
        _audit("tenant_plan_change", key, f"plan={plan} reason={reason}".strip())
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Plan for {key} set to {plan}.",
            level="success",
            extra={"tenant_key": key, "plan_name": info.get("plan_name")},
        )
    except Exception as exc:
        _audit("tenant_plan_change_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/subscription")
async def admin_tenant_subscription(request: Request, slug: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    status = str(form.get("status") or "").strip() or None
    billing_email = form.get("billing_email")
    trial_ends_at = form.get("trial_ends_at")
    reason = str(form.get("reason") or "").strip()
    try:
        info = tenant.set_tenant_subscription(
            key,
            status=status,
            billing_email=None if billing_email is None else str(billing_email).strip(),
            trial_ends_at=None if trial_ends_at is None else str(trial_ends_at).strip(),
            actor=ADMIN_ACTOR,
            reason=reason,
        )
        new_status = str((info.get("subscription") or {}).get("status") or "")
        _audit("tenant_subscription_change", key, f"status={new_status} reason={reason}".strip())
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Subscription for {key} updated.",
            level="success",
            extra={"tenant_key": key, "subscription_status": new_status},
        )
    except Exception as exc:
        _audit("tenant_subscription_change_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/suspend")
async def admin_tenant_suspend(request: Request, slug: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    reason = str(form.get("reason") or "").strip() or None
    try:
        tenant.suspend_tenant(key, reason=reason)
        _audit("tenant_suspend", key, f"reason={reason or ''}".strip())
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Tenant {key} suspended (data kept).",
            level="success",
            extra={"tenant_key": key},
        )
    except Exception as exc:
        _audit("tenant_suspend_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/resume")
async def admin_tenant_resume(request: Request, slug: str):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    reason = str(form.get("reason") or "").strip() or None
    try:
        row = tenant.resume_tenant(key, reason=reason)
        warning = str((row or {}).get("warning") or "")
        _audit("tenant_resume", key, f"reason={reason or ''} warning={warning}".strip())
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Tenant {key} resumed." + (f" Warning: {warning}" if warning else ""),
            level="warning" if warning else "success",
            extra={"tenant_key": key, "warning": warning},
        )
    except Exception as exc:
        _audit("tenant_resume_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/approve")
async def admin_tenant_approve(request: Request, slug: str):
    await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    try:
        tenant.approve_tenant_registration(key)
        _audit("tenant_registration_approve", key)
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Tenant {key} approved and provisioned.",
            level="success",
            extra={"tenant_key": key},
        )
    except Exception as exc:
        _audit("tenant_registration_approve_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/reject")
async def admin_tenant_reject(request: Request, slug: str):
    await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    try:
        tenant.reject_tenant_registration(key)
        _audit("tenant_registration_reject", key)
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Tenant {key} rejected.",
            level="success",
            extra={"tenant_key": key},
        )
    except Exception as exc:
        _audit("tenant_registration_reject_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


@router.post("/admin/tenants/{slug}/backup")
async def admin_tenant_backup(request: Request, slug: str):
    await deps.get_form(request)
    _require_platform_admin(request)
    key = _action_key(slug)
    try:
        if key != tenant.DEFAULT_TENANT_ID:
            with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
                known = tenant.get_tenant(key)
            if known is None:
                raise LookupError(f"Unknown tenant: {key!r}")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = Path(paths.DATA_DIR) / "backups" / key / f"backup-{stamp}.db"
        counter = 2
        while target.exists():
            target = Path(paths.DATA_DIR) / "backups" / key / f"backup-{stamp}-{counter}.db"
            counter += 1
        from app_core import doctor

        with tenant.tenant_context(key):
            result = doctor.create_backup(target)
        if not result.get("ok"):
            raise ValueError(str(result.get("error") or "Backup failed."))
        backup_path = str(result.get("backup_path") or target)
        _audit("tenant_backup", key, f"path={backup_path}")
        return _action_response(
            request,
            _detail_url(key),
            ok=True,
            message=f"Backup created: {Path(backup_path).name}",
            level="success",
            extra={"tenant_key": key, "backup_path": backup_path},
        )
    except Exception as exc:
        _audit("tenant_backup_failed", key, str(exc))
        return _action_response(request, _detail_url(key), ok=False, message=str(exc), level="error")


# ── Commission & payouts dashboard ───────────────────────────────────────


def _admin_payments_context(request: Request) -> dict[str, Any]:
    invoice_status = str(request.query_params.get("invoice_status") or "").strip() or None
    payout_status = str(request.query_params.get("payout_status") or "").strip() or None
    tenant_filter = str(request.query_params.get("tenant") or "").strip() or None

    # Platform-wide aggregation: commission invoices and payouts live in each
    # tenant's own database, so walk every provisioned tenant (and the control
    # plane) under its tenant context.
    keys: list[str] = []
    if tenant_filter:
        keys.append(tenant_filter)
    else:
        keys.append(tenant.DEFAULT_TENANT_ID)
        try:
            for row in tenant.list_tenants(limit=1000) or []:
                k = str(row.get("tenant_key") or "").strip()
                if k and k not in keys:
                    keys.append(k)
        except Exception:
            pass

    invoices: list[dict[str, Any]] = []
    payouts_list: list[dict[str, Any]] = []
    for key in keys:
        try:
            with tenant.tenant_context(key):
                try:
                    invoices.extend(
                        services.commission.list_commission_invoices(status=invoice_status)
                    )
                except Exception:
                    pass
                try:
                    payouts_list.extend(
                        services.payouts.list_payouts(status=payout_status)
                    )
                except Exception:
                    pass
        except Exception:
            continue

    invoices.sort(key=lambda r: int((r or {}).get("id") or 0), reverse=True)
    payouts_list.sort(key=lambda r: int((r or {}).get("id") or 0), reverse=True)

    # Optional status filter for payouts when a single combined status was given.
    combined_status = str(request.query_params.get("status") or "").strip()
    if combined_status:
        invoices = [inv for inv in invoices if str((inv or {}).get("status") or "").lower() == combined_status.lower()]
        payouts_list = [p for p in payouts_list if str((p or {}).get("status") or "").lower() == combined_status.lower()]

    invoice_total_cents = sum(int((inv or {}).get("amount_cents") or 0) for inv in invoices)
    payout_total_cents = sum(int((p or {}).get("amount_cents") or 0) for p in payouts_list)

    def _count(rows):
        out: dict[str, int] = {}
        for row in rows:
            value = str((row or {}).get("status") or "unknown").strip().lower() or "unknown"
            out[value] = out.get(value, 0) + 1
        return dict(sorted(out.items()))

    return {
        "title": "Payments — Commission & Payouts",
        "commission_invoices": invoices,
        "invoices": invoices,
        "payouts": payouts_list,
        "invoice_count": len(invoices),
        "payout_count": len(payouts_list),
        "invoice_total": invoice_total_cents / 100.0,
        "invoice_total_cents": invoice_total_cents,
        "payout_total": payout_total_cents / 100.0,
        "payout_total_cents": payout_total_cents,
        "invoices_by_status": _count(invoices),
        "payouts_by_status": _count(payouts_list),
        "tenant_filter": tenant_filter or "",
        "status_filter": invoice_status or combined_status or "",
    }


@router.get("/admin/payments")
def admin_payments(request: Request):
    _require_platform_admin(request)
    return _page(request, "admin/payments.html", _admin_payments_context(request))


@router.get("/admin/commission")
def admin_commission(request: Request):
    _require_platform_admin(request)
    return _page(request, "admin/commission.html", _admin_payments_context(request))


@router.post("/admin/commission/{invoice_id}/bill")
async def admin_commission_bill(request: Request, invoice_id: int):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    tenant_key = _action_key(str(form.get("tenant_id") or ""))
    try:
        with tenant.tenant_context(tenant_key):
            billed = services.commission.bill_commission_invoice(invoice_id)
        _audit("commission_bill", tenant_key, f"invoice={invoice_id} link={billed.get('payment_link') or ''}")
        return _action_response(
            request,
            "/admin/commission",
            ok=True,
            message=f"Commission invoice {invoice_id} billed for {tenant_key}.",
            level="success",
            extra={"invoice_id": invoice_id, "payment_link": billed.get("payment_link")},
        )
    except Exception as exc:
        _audit("commission_bill_failed", tenant_key, str(exc))
        return _action_response(request, "/admin/commission", ok=False, message=str(exc), level="error")


@router.post("/admin/payouts/request")
async def admin_payout_request(request: Request):
    form = await deps.get_form(request)
    _require_platform_admin(request)
    tenant_key = _action_key(str(form.get("tenant_id") or ""))
    try:
        amount_cents = int(round(float(str(form.get("amount") or "0")) * 100))
        if amount_cents <= 0:
            raise ValueError("Amount must be positive.")
        with tenant.tenant_context(tenant_key):
            payout_id = services.payouts.create_payout_ledger_entry(
                tenant_key, amount_cents, str(form.get("payout_type") or "commission")
            )
        _audit("payout_request", tenant_key, f"payout={payout_id} amount_cents={amount_cents}")
        return _action_response(
            request,
            "/admin/commission",
            ok=True,
            message=f"Payout #{payout_id} requested for {tenant_key}.",
            level="success",
            extra={"payout_id": payout_id, "tenant_key": tenant_key},
        )
    except Exception as exc:
        _audit("payout_request_failed", tenant_key, str(exc))
        return _action_response(request, "/admin/commission", ok=False, message=str(exc), level="error")
