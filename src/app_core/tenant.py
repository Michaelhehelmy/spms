"""Tenant context scaffold (additive, local-default).

Provides a request-scoped tenant identifier via contextvars so future
multi-tenant work can thread tenant context without changing local behavior.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

DEFAULT_TENANT_ID = "local-default"

_current_tenant_id: ContextVar[str] = ContextVar("spms_current_tenant_id", default=DEFAULT_TENANT_ID)


def get_current_tenant_id() -> str:
    """Return the current tenant id for this context (defaults to local-default)."""
    value = str(_current_tenant_id.get() or "").strip()
    return value or DEFAULT_TENANT_ID


def set_current_tenant_id(tenant_id: str | None) -> Token[str]:
    """Set the current tenant id for this context; returns a reset token."""
    value = str(tenant_id or "").strip() or DEFAULT_TENANT_ID
    return _current_tenant_id.set(value)


def reset_current_tenant_id(token: Token[str]) -> None:
    """Reset tenant context using a token from set_current_tenant_id."""
    try:
        _current_tenant_id.reset(token)
    except Exception:
        # Best-effort: never break request handling on context reset.
        _current_tenant_id.set(DEFAULT_TENANT_ID)


def tenant_diagnostics() -> dict[str, Any]:
    """Small, safe diagnostics snapshot for tenant context."""
    return {
        "tenant_id": get_current_tenant_id(),
        "default_tenant_id": DEFAULT_TENANT_ID,
        "source": "contextvar",
    }
