from __future__ import annotations

import types

import pytest

from app_core import action_registry, commands, services
from app_core.commands import ActionContext, ActionError, execute_action


def test_resolve_barcode_returns_none_when_service_raises(monkeypatch):
    def boom(_value):
        raise RuntimeError("barcode lookup failed")

    monkeypatch.setattr(services, "resolve_barcode", boom)

    # Real defensive path: resolver errors must not crash command normalization.
    assert commands._resolve_barcode("ABC-123") is None


def test_build_actions_resolves_canonical_write_handler_ref(monkeypatch):
    # Force the fallback branch that resolves handler_ref for canonical writes
    # not present in the local _WRITE_HANDLERS map.
    spec = types.SimpleNamespace(
        name="agent5_cov_write",
        handler_ref="app_core.commands:_read_service",
        read_only=False,
        permission="",
        requires_confirmation=False,
        requires_unlock=False,
        proofs=(),
        tier="safe_write",
        sensitive=False,
    )
    patched = dict(action_registry.CANONICAL_WRITES)
    patched["agent5_cov_write"] = spec
    monkeypatch.setattr(action_registry, "CANONICAL_WRITES", patched)
    monkeypatch.delitem(commands._WRITE_HANDLERS, "agent5_cov_write", raising=False)

    actions = commands._build_actions()

    assert "agent5_cov_write" in actions
    built = actions["agent5_cov_write"]
    assert built.handler is commands._read_service
    assert built.read_only is False
    assert built.tier == "safe_write"


def test_permission_granted_allows_confirmed_context_without_explicit_perms():
    # No explicit permission set + non-admin role: confirmation is accepted as
    # the legacy unlock/admin-equivalent signal.
    ctx = ActionContext(
        actor_role="viewer",
        confirmed=True,
        unlocked=False,
        permissions=None,
    )

    assert commands._permission_granted(ctx, "inventory.edit") is True


def test_session_or_auth_satisfied_accepts_trusted_auth_proof_key():
    ctx = ActionContext(
        actor="",
        actor_user_id=None,
        session_id="",
        unlocked=False,
    )

    assert (
        commands._session_or_auth_satisfied(ctx, {"authenticated": True}) is True
    )


def test_execute_action_denies_demo_write_when_specs_disagree(monkeypatch):
    # Policy uses canonical spec; execute_action has a second demo guard using the
    # local action spec. Make canonical look read-only so policy passes, while the
    # local command remains a write action.
    canonical = types.SimpleNamespace(
        read_only=True,
        proofs=(),
        requires_confirmation=False,
        requires_unlock=False,
        permission="",
    )
    monkeypatch.setattr(commands, "_canonical_spec", lambda _name: canonical)

    result = execute_action("add_pos_item", {}, ActionContext(demo_mode=True))

    assert result.ok is False
    assert result.status == "denied"
    assert isinstance(result.error, ActionError)
    assert result.error.code == "denied"
    assert "demo mode" in str(result.error)
