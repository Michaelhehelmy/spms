"""Entitlement and usage scaffold (additive, local-safe).

Local mode allows everything by default. Demo/cloud modes can use plan limits.
This module is intentionally lightweight and does not change existing behavior.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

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

# Subscription state stored in saas_tenants.metadata["subscription"]["status"].
# Missing metadata means "active" (existing tenants keep working). past_due and
# canceled grant no quota or plan-gated feature in hosted modes; local mode is
# always unrestricted.
SUBSCRIPTION_STATUSES = ("trial", "active", "past_due", "canceled")
INACTIVE_SUBSCRIPTION_STATUSES = frozenset({"past_due", "canceled"})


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
    the mode default; unknown plan names fall back to the mode default. A
    past_due/canceled subscription keeps the plan name visible but zeroes every
    limit and sets ``subscription_inactive`` (check_limit/check_feature deny).
    Local mode is always unrestricted.
    """
    active_mode = _normalize_mode(mode)
    subscription_status = "active"
    if mode is None and active_mode != "local":
        plan_name, subscription_status = _context_plan_state(active_mode)
    else:
        plan_name = MODE_DEFAULT_PLAN.get(active_mode, "local_free")
    plan = PLAN_DEFINITIONS.get(plan_name, PLAN_DEFINITIONS["local_free"])
    # Return a copy to prevent accidental mutation of module constants.
    result = {
        "name": plan["name"],
        "label": plan["label"],
        "limits": dict(plan["limits"]),
        "unlimited": bool(plan["unlimited"]),
        "mode": active_mode,
        "subscription_status": subscription_status,
    }
    if active_mode != "local" and subscription_status in INACTIVE_SUBSCRIPTION_STATUSES:
        result["unlimited"] = False
        result["limits"] = {resource: 0 for resource in result["limits"]}
        result["subscription_inactive"] = True
    return result


def _context_plan_state(active_mode: str) -> tuple[str, str]:
    """(plan_name, subscription_status) for the active tenant in hosted modes."""
    default = MODE_DEFAULT_PLAN.get(active_mode, "local_free")
    try:
        from . import tenant

        key = tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID
        row = _registry_tenant_row(key)
        name = str((row or {}).get("plan_name") or "").strip()
        if name not in PLAN_DEFINITIONS:
            name = default
        return name, _subscription_status_from_row(row)
    except Exception:
        return default, "active"


def _plan_name_for_context(active_mode: str) -> str:
    """Resolve the plan name: tenant plan in hosted modes, mode default otherwise."""
    if active_mode == "local":
        return MODE_DEFAULT_PLAN.get(active_mode, "local_free")
    return _context_plan_state(active_mode)[0]


def _subscription_status_from_row(row: Any) -> str:
    """Subscription status from a registry row (missing metadata = active)."""
    data = dict(row) if isinstance(row, Mapping) else {}
    meta = data.get("metadata")
    if not isinstance(meta, Mapping):
        raw = data.get("metadata_json")
        try:
            parsed = json.loads(str(raw)) if raw else {}
        except Exception:
            parsed = {}
        meta = parsed if isinstance(parsed, Mapping) else {}
    sub = meta.get("subscription")
    status = str(sub.get("status") or "") if isinstance(sub, Mapping) else ""
    if not status:
        status = str(meta.get("subscription_status") or "")
    return status.strip().lower() or "active"


def _registry_tenant_row(tenant_key: str) -> dict[str, Any] | None:
    """Registry row for ``tenant_key`` from the control-plane database.

    ``saas_tenants`` lives in the control (default-tenant) database. Under a
    tenant request context ``tenant.get_tenant`` would query that tenant's own
    database, which does not carry its registry row, and the lookup would
    silently fall back to the mode default plan (P3-7). Read the control DB
    directly (same approach as ``tenant.tenant_status``) so neither the tenant
    context nor a ``SPMS_TENANT_ID``-pinned worker can redirect the lookup.
    """
    import sqlite3
    from pathlib import Path

    from . import db as _db

    control = Path(str(getattr(_db, "DB_PATH", "") or ""))
    if not control.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(str(control), timeout=5.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT tenant_key, name, plan_name, status, metadata_json FROM saas_tenants WHERE tenant_key=? LIMIT 1",
            (str(tenant_key),),
        ).fetchone()
        return dict(row) if row is not None else None
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def resolve_plan(mode_value: str | None = None) -> dict[str, Any]:
    """Effective plan for this operation (P3-7).

    Production callers should not pass a mode string: with ``mode_value=None``
    the active tenant's registered ``plan_name`` wins in hosted modes and the
    mode default applies in local mode. An explicit mode keeps the historic
    deterministic mode-default plan for scenario tests / CLI diagnostics.
    """
    if mode_value is None:
        return get_plan()
    return get_plan(mode_value)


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
    scanned cheaply (e.g. R2 without credentials); check_limit then denies
    capped resources in hosted modes (P3-7) while local mode stays permissive.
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

    In local mode, allows by default (no behavior change). In hosted modes an
    unknown usage count is a denial (``usage_unavailable``), never ``0 used``.
    """
    active_mode = _normalize_mode(mode)
    plan = resolve_plan(mode)
    limits = plan.get("limits", {})
    limit = limits.get(resource)

    # A past_due/canceled subscription denies every resource (hosted modes
    # only; local mode never carries the flag).
    if plan.get("subscription_inactive"):
        return {
            "allowed": False,
            "resource": resource,
            "current": current,
            "limit": limit,
            "remaining": 0,
            "plan": plan["name"],
            "mode": active_mode,
            "subscription_status": plan.get("subscription_status"),
            "reason": "subscription_inactive",
        }

    # Resolve current usage if not provided.
    usage_unavailable = False
    if current is None:
        try:
            snapshot = usage_snapshot(tenant_id=tenant_id)
            counts = snapshot.get("counts", {})
            current_val = counts.get(resource)
        except Exception:
            current_val = None
        if current_val is None:
            # P3-7: a count error must not read as "0 used, allowed". Local
            # mode stays permissive (self-hosted installs are never limited);
            # hosted modes deny below when the resource has a known limit.
            usage_unavailable = True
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

    # P3-7: fail closed when usage could not be counted and the plan caps the
    # resource. Unlimited resources above are unaffected; local mode returned
    # earlier with its documented always-allow behavior.
    if usage_unavailable:
        return {
            "allowed": False,
            "resource": resource,
            "current": None,
            "limit": int(limit),
            "remaining": 0,
            "plan": plan["name"],
            "mode": active_mode,
            "reason": "usage_unavailable",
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
    plan limit or the tenant subscription is inactive. Returns the check result
    otherwise.
    """
    info = check_limit(resource, requested=requested)
    if not info.get("allowed", True):
        if info.get("reason") == "subscription_inactive":
            raise ValueError(
                f"{label or resource} is unavailable: the tenant subscription is "
                f"{info.get('subscription_status') or 'inactive'}. Reactivate the subscription to continue."
            )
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
    """Check whether the active plan may use a named feature flag.

    Resolves the tenant's registered plan in hosted modes (see resolve_plan),
    so a tenant on a restricted plan cannot use api/mcp/backups/exports even
    when the deployment enables the corresponding SPMS_FEATURE_* flag.
    """
    active_mode = _normalize_mode(mode)
    plan = resolve_plan(mode)
    deny = PLAN_FEATURE_DENY.get(plan["name"])
    if plan.get("subscription_inactive"):
        allowed = False
        reason = "subscription_inactive"
    elif active_mode == "local" or plan.get("unlimited") or deny is None:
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
        "subscription_status": plan.get("subscription_status"),
        "reason": reason,
    }


def require_feature(feature: str, mode: str | None = None) -> dict[str, Any]:
    """Enforce a plan feature restriction at a feature entry point.

    Raises ``ValueError`` with a clear message when the active tenant's plan
    denies ``feature``; returns the check result otherwise. Local mode and
    unlimited plans are unrestricted. Call this from api/mcp/backups/exports
    entry points (feature names: ``api``, ``mcp``, ``backups``, ``exports``).
    """
    info = check_feature(feature, mode=mode)
    if not info.get("allowed", False):
        if info.get("reason") == "subscription_inactive":
            raise ValueError(
                f"Feature {info.get('feature')!r} is unavailable: the tenant subscription is "
                f"{info.get('subscription_status') or 'inactive'}. Reactivate the subscription to use it."
            )
        raise ValueError(
            f"Feature {info.get('feature')!r} is not available on the current plan "
            f"(plan={info.get('plan')}). Upgrade the plan to use it."
        )
    return info


def feature_allowed(feature: str, mode: str | None = None) -> bool:
    """Boolean guard for entry points: may the active plan use ``feature``?

    Thin wrapper around :func:`check_feature` for route/API guards. A checker
    failure is a denial in hosted modes (fail closed, P3-7); local mode stays
    unrestricted by design because self-hosted installs are never limited.
    """
    try:
        return bool(check_feature(feature, mode=mode).get("allowed", False))
    except Exception:
        try:
            return _normalize_mode(mode) == "local"
        except Exception:
            return False


def entitlement_diagnostics() -> dict[str, Any]:
    """Return diagnostics snapshot for entitlements/usage scaffold."""
    active_mode = mode.get_mode()
    plan = resolve_plan()
    snapshot = usage_snapshot()
    return {
        "mode": active_mode,
        "plan": plan,
        "subscription_status": plan.get("subscription_status"),
        "usage": snapshot.get("counts", {}),
        "tenant_id": snapshot.get("tenant_id"),
        # Plan-gated features (api/mcp/backups/exports) for the active tenant.
        "features": {feature: check_feature(feature) for feature in ("api", "mcp", "backups", "exports")},
        "enforcement": "disabled_in_local" if active_mode == "local" else "scaffold",
        "supported_modes": list(mode.SUPPORTED_MODES),
    }
