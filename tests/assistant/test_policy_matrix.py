"""Policy matrix for every canonical write action.

The one core path (``app_core.commands.execute_action``) must deny every
canonical write without trusted confirmation/proofs, enforce each proof listed
in ``app_core.action_registry.CANONICAL_WRITES`` individually, and keep
requiring an unlock even when every declared proof is supplied. Denied paths
must never reach the service handler or create data.
"""

from __future__ import annotations

import pytest

from app_core import action_registry, db
from app_core import commands
from app_core.assistant import tools as tools_mod
from app_core.assistant import policy
from app_core.commands import (
    PROOF_SESSION_OR_AUTH_CONTEXT,
    PROOF_UNLOCK,
    ActionContext,
    ActionError,
    execute_action,
)

WRITES = sorted(action_registry.CANONICAL_WRITES)

# service function each canonical write handler ultimately calls
_WRITE_SERVICE = {
    "add_pos_item": "add_pos_item",
    "book_activity": "book_activity",
    "complete_walkin_sale": "complete_walkin_sale",
    "create_order": "create_web_order",
    "create_reservation": "create_reservation",
    "record_order_payment": "set_order_payment",
    "record_payment": "record_payment",
    "update_order_status": "update_order_status",
}

_DATA_TABLES = ("guests", "reservations", "payments", "pos_tabs", "rooms", "reservation_services")


def _forbid_service_write(monkeypatch, name: str) -> list:
    calls: list = []
    attr = _WRITE_SERVICE[name]

    def _boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError(f"{name}: write service must not run on a denied path")

    monkeypatch.setattr(commands.services, attr, _boom)
    return calls


def _row_counts() -> dict[str, int]:
    conn = db.connect()
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _DATA_TABLES}


@pytest.mark.parametrize("name", WRITES)
def test_write_denied_without_confirmation(clean_db, monkeypatch, name):
    calls = _forbid_service_write(monkeypatch, name)
    before = _row_counts()
    for ctx in (
        ActionContext(),
        ActionContext(source="test", actor="tester", session_id="sess-1"),
        ActionContext(source="test", actor="tester", session_id="sess-1", enforce_confirmation=True),
    ):
        out = execute_action(name, {}, ctx)
        assert out.ok is False, (name, ctx, out)
        assert out.status == "proof_required", (name, ctx, out)
        assert out.error is not None and out.error.code == "proof_required"
        assert out.data is None
    assert calls == []
    assert _row_counts() == before, f"{name}: denied paths must not create data"


@pytest.mark.parametrize("name", WRITES)
def test_each_canonical_proof_is_enforced(clean_db, monkeypatch, name):
    spec = action_registry.CANONICAL_WRITES[name]
    assert spec.proofs, name
    calls = _forbid_service_write(monkeypatch, name)
    for omitted in spec.proofs:
        proofs = {}
        session_id, actor = "sess-1", "tester"
        if omitted == PROOF_SESSION_OR_AUTH_CONTEXT:
            # no session/actor/auth evidence at all
            session_id, actor = "", ""
        for proof in spec.proofs:
            if proof == omitted or proof == PROOF_SESSION_OR_AUTH_CONTEXT:
                continue
            proofs[proof] = True
        ctx = ActionContext(source="test", actor=actor, session_id=session_id, proofs=proofs)
        out = execute_action(name, {}, ctx)
        assert out.ok is False, (name, omitted, out)
        assert out.status == "proof_required", (name, omitted, out)
        assert (out.error.details or {}).get("proof") == omitted, (name, omitted, out.error)
    assert calls == []


@pytest.mark.parametrize("name", WRITES)
def test_unlock_still_required_with_all_declared_proofs(clean_db, monkeypatch, name):
    spec = action_registry.CANONICAL_WRITES[name]
    calls = _forbid_service_write(monkeypatch, name)
    proofs = {proof: True for proof in spec.proofs}
    ctx = ActionContext(source="test", actor="tester", session_id="sess-1", proofs=proofs)
    out = execute_action(name, {}, ctx)
    assert out.ok is False, (name, out)
    assert out.status == "proof_required", (name, out)
    assert (out.error.details or {}).get("proof") == PROOF_UNLOCK, (name, out.error)
    assert calls == []


def test_denied_write_unwrap_raises_action_error(clean_db):
    result = execute_action("add_pos_item", {}, ActionContext(source="test"))
    assert result.ok is False
    with pytest.raises(ActionError) as excinfo:
        result.unwrap()
    assert excinfo.value.code == "proof_required"


def test_canonical_writes_are_not_part_of_the_read_surface():
    for name, spec in action_registry.CANONICAL_WRITES.items():
        assert spec.read_only is False, name
        assert spec.tier in {"safe_write", "critical_write"}, name
        assert spec.requires_confirmation is True, name
        assert spec.requires_unlock is True, name
        assert name not in tools_mod.TOOLS, name


def test_policy_engine_marks_every_write_sensitive(clean_db):
    for name, spec in action_registry.CANONICAL_WRITES.items():
        decision = policy.evaluate(action_type=name, tier=spec.tier)
        assert decision["sensitive"] is True, name
        assert decision["requires_confirmation"] is True, name
        assert decision["effect"] in {"ask", "deny"}, (name, decision)
