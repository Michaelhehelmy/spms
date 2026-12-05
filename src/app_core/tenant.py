"""Tenant context scaffold (additive, local-default).

Provides a request-scoped tenant identifier via contextvars so future
multi-tenant work can thread tenant context without changing local behavior.

Also provides opt-in request-header tenant resolution and basic tenant
provisioning helpers backed by the `saas_tenants` table.
"""

from __future__ import annotations

import json
import os
from contextvars import ContextVar, Token
from typing import Any, Mapping

DEFAULT_TENANT_ID = "local-default"
TENANT_HEADER_NAME = "X-SPMS-Tenant"
TENANT_HEADER_ENABLED_ENV = "SPMS_TENANT_HEADER_ENABLED"

_current_tenant_id: ContextVar[str] = ContextVar("spms_current_tenant_id", default=DEFAULT_TENANT_ID)


def _truthy_env(name: str) -> bool:
    return str(os.environ.get(name, "") or "").strip().lower() in {"1", "true", "yes", "on"}


def tenant_header_enabled() -> bool:
    """Return True only when explicit header-based tenant resolution is enabled."""
    return _truthy_env(TENANT_HEADER_ENABLED_ENV)


def normalize_tenant_key(value: Any, *, default: str = DEFAULT_TENANT_ID) -> str:
    """Normalize tenant key to a safe, stable string identifier."""
    raw = str(value or "").strip()
    if not raw:
        return default
    # Keep conservative: allow alnum, dot, underscore, colon, dash.
    cleaned = []
    for ch in raw:
        if ch.isalnum() or ch in "._:-":
            cleaned.append(ch)
        else:
            cleaned.append("-")
    key = "".join(cleaned).strip("-_.:")
    # Collapse repeated separators lightly
    while "--" in key:
        key = key.replace("--", "-")
    return key or default


def get_current_tenant_id() -> str:
    """Return the current tenant id for this context (defaults to local-default)."""
    value = str(_current_tenant_id.get() or "").strip()
    return value or DEFAULT_TENANT_ID


def set_current_tenant_id(tenant_id: str | None) -> Token[str]:
    """Set the current tenant id for this context; returns a reset token."""
    value = normalize_tenant_key(tenant_id, default=DEFAULT_TENANT_ID)
    return _current_tenant_id.set(value)


def reset_current_tenant_id(token: Token[str]) -> None:
    """Reset tenant context using a token from set_current_tenant_id."""
    try:
        _current_tenant_id.reset(token)
    except Exception:
        # Best-effort: never break request handling on context reset.
        _current_tenant_id.set(DEFAULT_TENANT_ID)


def resolve_tenant_from_headers(headers: Mapping[str, Any] | None = None) -> str:
    """Resolve tenant from request headers/config.

    Header resolution is opt-in only: when `SPMS_TENANT_HEADER_ENABLED` is not
    explicitly enabled, this always returns the local default tenant. When enabled,
    reads `X-SPMS-Tenant`; invalid/empty values fall back to local default.
    """
    if not tenant_header_enabled():
        return DEFAULT_TENANT_ID
    hdrs = headers or {}
    try:
        # Mapping-like (Starlette Headers are case-insensitive)
        raw = hdrs.get(TENANT_HEADER_NAME)
        if raw is None:
            raw = hdrs.get(TENANT_HEADER_NAME.lower())
    except Exception:
        raw = None
    return normalize_tenant_key(raw, default=DEFAULT_TENANT_ID)


def resolve_tenant_from_request(request: Any = None) -> str:
    """Resolve tenant from a request-like object (expects `.headers`)."""
    headers = None
    try:
        headers = getattr(request, "headers", None) if request is not None else None
    except Exception:
        headers = None
    return resolve_tenant_from_headers(headers)


def tenant_diagnostics() -> dict[str, Any]:
    """Small, safe diagnostics snapshot for tenant context."""
    return {
        "tenant_id": get_current_tenant_id(),
        "default_tenant_id": DEFAULT_TENANT_ID,
        "source": "contextvar",
        "header_resolution_enabled": tenant_header_enabled(),
        "header_name": TENANT_HEADER_NAME,
    }


# ── Provisioning helpers (saas_tenants) ──────────────────────────────────


def _db():
    from app_core import db  # lazy import to avoid cycles

    return db


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        d = dict(row)
    except Exception:
        try:
            d = {k: row[k] for k in row.keys()}  # sqlite3.Row
        except Exception:
            return None
    # normalize metadata_json to dict for convenience, keep original too
    raw_meta = d.get("metadata_json")
    meta: dict[str, Any] = {}
    if isinstance(raw_meta, dict):
        meta = raw_meta
    elif isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                meta = parsed
        except Exception:
            meta = {}
    d["metadata"] = meta
    return d


def ensure_default_tenant() -> dict[str, Any]:
    """Ensure the local-default tenant row exists in saas_tenants."""
    existing = get_tenant(DEFAULT_TENANT_ID)
    if existing:
        return existing
    return provision_tenant(
        tenant_key=DEFAULT_TENANT_ID,
        name="Local Default",
        plan_name="local_free",
        status="active",
        metadata={"source": "ensure_default_tenant"},
        allow_update=False,
    )


def get_tenant(tenant_key: str) -> dict[str, Any] | None:
    """Get a tenant by tenant_key from saas_tenants."""
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        return None
    db = _db()
    row = db.query_one(
        "SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
        "FROM saas_tenants WHERE tenant_key=?",
        (key,),
    )
    return _row_to_dict(row)


def list_tenants(*, limit: int = 200, status: str | None = None) -> list[dict[str, Any]]:
    """List tenants from saas_tenants (scaffold diagnostics/provisioning use)."""
    db = _db()
    try:
        lim = max(1, min(int(limit or 200), 1000))
    except Exception:
        lim = 200
    params: list[Any] = []
    where = ""
    if status is not None and str(status).strip():
        where = "WHERE status=?"
        params.append(str(status).strip())
    params.append(lim)
    rows = db.query_all(
        f"SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
        f"FROM saas_tenants {where} ORDER BY id ASC LIMIT ?",
        tuple(params),
    )
    out: list[dict[str, Any]] = []
    for r in rows or []:
        d = _row_to_dict(r)
        if d:
            out.append(d)
    return out


def provision_tenant(
    tenant_key: str,
    *,
    name: str | None = None,
    plan_name: str | None = None,
    status: str | None = None,
    metadata: dict[str, Any] | None = None,
    allow_update: bool = True,
) -> dict[str, Any]:
    """Create or update a tenant row in saas_tenants (scaffold).

    - Normalizes tenant_key.
    - Creates row if missing.
    - If exists and allow_update is True, updates provided non-None fields.
    - Returns the resulting tenant dict.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    db = _db()
    existing = get_tenant(key)
    meta_obj = metadata if isinstance(metadata, dict) else None
    meta_json = json.dumps(meta_obj, separators=(",", ":"), sort_keys=True) if meta_obj is not None else None

    if existing is None:
        db.execute(
            "INSERT INTO saas_tenants (tenant_key, name, plan_name, status, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))",
            (
                key,
                str(name).strip() if name is not None else key,
                str(plan_name).strip() if plan_name is not None and str(plan_name).strip() else "local_free",
                str(status).strip() if status is not None and str(status).strip() else "active",
                meta_json if meta_json is not None else "{}",
            ),
        )
        created = get_tenant(key)
        if created is None:  # pragma: no cover - defensive
            raise RuntimeError("tenant provisioning failed")
        return created

    if not allow_update:
        return existing

    # Update only provided fields
    sets = ["updated_at=datetime('now','localtime')"]
    params: list[Any] = []
    if name is not None:
        sets.append("name=?")
        params.append(str(name).strip())
    if plan_name is not None and str(plan_name).strip():
        sets.append("plan_name=?")
        params.append(str(plan_name).strip())
    if status is not None and str(status).strip():
        sets.append("status=?")
        params.append(str(status).strip())
    if meta_json is not None:
        sets.append("metadata_json=?")
        params.append(meta_json)
    if len(params) > 0:
        params.append(key)
        set_sql = ", ".join(sets)
        db.execute("UPDATE saas_tenants SET " + set_sql + " WHERE tenant_key=?", tuple(params))  # nosec B608 - fixed column names; values bound
    updated = get_tenant(key)
    return updated or existing
