"""Entitlement and usage scaffold (additive, local-safe).

Local mode allows everything by default. Demo/cloud modes can use plan limits.
This module is intentionally lightweight and does not change existing behavior.
"""

from __future__ import annotations

from typing import Any

from . import mode

# Simple plan definitions. Limits are integers; None means unlimited.
PLAN_DEFINITIONS: dict[str, dict[str, Any]] = {
    "local_free": {
        "name": "local_free",
        "label": "Local Free",
        "limits": {
            "rooms": None,
            "users": None,
            "guests": None,
            "pos_items": None,
            "reservations": None,
            "inventory_items": None,
            "assistant_requests": None,
            "storage_mb": None,
            "uploads": None,
        },
        "unlimited": True,
    },
    "demo": {
        "name": "demo",
        "label": "Demo",
        "limits": {
            "rooms": 10,
            "users": 3,
            "guests": 100,
            "pos_items": 50,
            "reservations": 200,
            "inventory_items": 100,
            "assistant_requests": 200,
            "storage_mb": 512,
            "uploads": 50,
        },
        "unlimited": False,
    },
    "starter": {
        "name": "starter",
        "label": "Starter",
        "limits": {
            "rooms": 20,
            "users": 5,
            "guests": 500,
            "pos_items": 200,
            "reservations": 1000,
            "inventory_items": 500,
            "assistant_requests": 2000,
            "storage_mb": 2048,
            "uploads": 500,
        },
        "unlimited": False,
    },
    "pro": {
        "name": "pro",
        "label": "Pro",
        "limits": {
            "rooms": 100,
            "users": 25,
            "guests": 5000,
            "pos_items": 2000,
            "reservations": 10000,
            "inventory_items": 5000,
            "assistant_requests": 20000,
            "storage_mb": 10240,
            "uploads": 5000,
        },
        "unlimited": False,
    },
    "enterprise": {
        "name": "enterprise",
        "label": "Enterprise",
        "limits": {
            "rooms": None,
            "users": None,
            "guests": None,
            "pos_items": None,
            "reservations": None,
            "inventory_items": None,
            "assistant_requests": None,
            "storage_mb": None,
            "uploads": None,
        },
        "unlimited": True,
    },
}

MODE_DEFAULT_PLAN = {
    "local": "local_free",
    "demo": "demo",
    "cloud": "starter",
}


def _normalize_mode(mode_value: str | None) -> str:
    if mode_value is None:
        return mode.get_mode()
    value = str(mode_value).strip().lower()
    if value in mode.SUPPORTED_MODES:
        return value
    return mode.get_mode()


def get_plan(mode: str | None = None) -> dict[str, Any]:
    """Return the plan dict for the given/current mode.

    In hosted modes the active tenant's ``plan_name`` (control plane) wins over
    the mode default; unknown plan names fall back to the mode default.
    """
    active_mode = _normalize_mode(mode)
    plan_name = _plan_name_for_context(active_mode) if mode is None else MODE_DEFAULT_PLAN.get(active_mode, "local_free")
    plan = PLAN_DEFINITIONS.get(plan_name, PLAN_DEFINITIONS["local_free"])
    # Return a copy to prevent accidental mutation of module constants.
    return {
        "name": plan["name"],
        "label": plan["label"],
        "limits": dict(plan["limits"]),
        "unlimited": bool(plan["unlimited"]),
        "mode": active_mode,
    }


def _plan_name_for_context(active_mode: str) -> str:
    """Resolve the plan name: tenant plan in hosted modes, mode default otherwise."""
    default = MODE_DEFAULT_PLAN.get(active_mode, "local_free")
    if active_mode == "local":
        return default
    try:
        from . import tenant

        key = tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID
        row = tenant.get_tenant(key)
        name = str((row or {}).get("plan_name") or "").strip()
        if name in PLAN_DEFINITIONS:
            return name
    except Exception:
        pass
    return default


def _safe_count(sql: str, params: tuple[Any, ...] = ()) -> int | None:
    try:
        from . import db

        row = db.query_one(sql, params)
        if row is None:
            return 0
        # sqlite3.Row or tuple
        try:
            return int(row[0])
        except Exception:
            if isinstance(row, (int, float, str)):
                return int(row)
            return None
    except Exception:
        return None


def _storage_usage() -> tuple[int | None, float | None]:
    """Best-effort (uploads, storage_mb) from the configured storage backend.

    Counts artifact files (media/exports/invoices/support reports), not the
    SQLite database itself. Returns (None, None) when the backend cannot be
    scanned cheaply (e.g. R2 without credentials); callers stay permissive.
    """
    try:
        from pathlib import Path

        from . import mode as _mode
        from . import storage, tenant

        backend = storage.get_storage()
        prefix = ""
        if _mode.get_mode() in ("demo", "cloud"):
            tid = tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID
            prefix = f"tenants/{tid}/"
        artifact_prefixes = ("media", "exports", "invoices", "support_reports")
        keys: list[str] = []
        for artifact in artifact_prefixes:
            try:
                keys.extend(backend.list(f"{prefix}{artifact}"))
            except Exception:
                continue
        uploads = len(keys)
        base = getattr(backend, "base_dir", None)
        if base is None:
            # Remote backend: count is enough; byte accounting needs per-object HEADs.
            return uploads, None
        base_path = Path(base)
        total = 0
        for key in keys:
            try:
                p = base_path / key
                if p.is_file():
                    total += p.stat().st_size
            except Exception:
                continue
        return uploads, round(total / (1024 * 1024), 2)
    except Exception:
        return None, None


def usage_snapshot(tenant_id: str | None = None) -> dict[str, Any]:
    """Return current usage counts from DB (best-effort)."""
    counts: dict[str, int | float | None] = {}
    # Each resource maps to a best-effort query. Missing tables return None.
    queries = {
        "rooms": "SELECT COUNT(*) FROM rooms",
        "guests": "SELECT COUNT(*) FROM guests",
        "users": "SELECT COUNT(*) FROM users",
        "pos_items": "SELECT COUNT(*) FROM inventory WHERE active = 1",
        "inventory_items": "SELECT COUNT(*) FROM inventory",
        "reservations": "SELECT COUNT(*) FROM reservations",
    }
    for resource, sql in queries.items():
        counts[resource] = _safe_count(sql)

    # Assistant request usage from usage counters (best-effort, additive).
    try:
        counts["assistant_requests"] = _safe_count(
            "SELECT COALESCE(SUM(count_value),0) FROM saas_usage_counters WHERE resource='assistant_requests'"
        )
    except Exception:
        counts["assistant_requests"] = None
    # Uploads + storage bytes from the storage backend (best-effort).
    uploads, storage_mb = _storage_usage()
    counts["uploads"] = uploads
    counts["storage_mb"] = storage_mb

    # If users table is missing/unavailable, provide guests as proxy context.
    if counts.get("users") is None and counts.get("guests") is not None:
        counts["users_proxy_guests"] = counts["guests"]

    return {
        "tenant_id": tenant_id,
        "counts": counts,
        "mode": mode.get_mode(),
    }


def check_limit(
    resource: str,
    requested: int = 1,
    current: int | None = None,
    mode: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Check whether a resource request is within plan limits.

    In local mode, allows by default (no behavior change).
    """
    active_mode = _normalize_mode(mode)
    plan = get_plan(active_mode)
    limits = plan.get("limits", {})
    limit = limits.get(resource)

    # Resolve current usage if not provided.
    if current is None:
        snapshot = usage_snapshot(tenant_id=tenant_id)
        counts = snapshot.get("counts", {})
        current_val = counts.get(resource)
        if current_val is None:
            # Unknown resource/count - be permissive in local, permissive scaffold otherwise.
            current = 0
        else:
            current = int(current_val)
    else:
        try:
            current = int(current)
        except Exception:
            current = 0

    try:
        req = int(requested)
    except Exception:
        req = 1
    if req < 0:
        req = 0

    # Local mode: always allow by default (additive scaffold, no behavior change).
    if active_mode == "local":
        remaining = None if limit is None else max(int(limit) - current, 0)
        return {
            "allowed": True,
            "resource": resource,
            "current": current,
            "limit": limit,
            "remaining": remaining,
            "plan": plan["name"],
            "mode": active_mode,
            "reason": "local_mode_allow",
        }

    if limit is None:
        return {
            "allowed": True,
            "resource": resource,
            "current": current,
            "limit": None,
            "remaining": None,
            "plan": plan["name"],
            "mode": active_mode,
            "reason": "unlimited",
        }

    allowed = (current + req) <= int(limit)
    remaining = max(int(limit) - current, 0)
    return {
        "allowed": bool(allowed),
        "resource": resource,
        "current": current,
        "limit": int(limit),
        "remaining": remaining,
        "plan": plan["name"],
        "mode": active_mode,
        "reason": "within_limit" if allowed else "limit_exceeded",
    }


def require_limit(resource: str, requested: int = 1, label: str | None = None) -> dict[str, Any]:
    """Enforce a plan limit at a service boundary; local mode always allows.

    Raises ``ValueError`` with a clear message when the request would exceed the
    plan limit. Returns the check result otherwise.
    """
    info = check_limit(resource, requested=requested)
    if not info.get("allowed", True):
        raise ValueError(
            f"{label or resource} limit reached "
            f"(plan={info.get('plan')}, current={info.get('current')}, limit={info.get('limit')}). "
            "Upgrade the plan or remove unused records."
        )
    return info


# Features a plan may not use even when the deployment enables them.
# None = no restriction (local/enterprise); empty set = all enabled features allowed.
PLAN_FEATURE_DENY: dict[str, set[str] | None] = {
    "local_free": None,
    "demo": {"exports", "backups", "api", "mcp"},
    "starter": {"api", "mcp"},
    "pro": set(),
    "enterprise": None,
}


def check_feature(feature: str, mode: str | None = None) -> dict[str, Any]:
    """Check whether the active plan may use a named feature flag."""
    active_mode = _normalize_mode(mode)
    plan = get_plan(active_mode)
    deny = PLAN_FEATURE_DENY.get(plan["name"])
    if active_mode == "local" or plan.get("unlimited") or deny is None:
        allowed = True
        reason = "unrestricted"
    else:
        allowed = str(feature) not in deny
        reason = "plan_allows" if allowed else "plan_denied"
    return {
        "allowed": bool(allowed),
        "feature": str(feature),
        "plan": plan["name"],
        "mode": active_mode,
        "reason": reason,
    }


def entitlement_diagnostics() -> dict[str, Any]:
    """Return diagnostics snapshot for entitlements/usage scaffold."""
    active_mode = mode.get_mode()
    plan = get_plan(active_mode)
    snapshot = usage_snapshot()
    return {
        "mode": active_mode,
        "plan": plan,
        "usage": snapshot.get("counts", {}),
        "tenant_id": snapshot.get("tenant_id"),
        "enforcement": "disabled_in_local" if active_mode == "local" else "scaffold",
        "supported_modes": list(mode.SUPPORTED_MODES),
    }
