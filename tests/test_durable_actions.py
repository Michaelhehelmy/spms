from __future__ import annotations

import json

from app_core import db
from app_core.assistant import action_validation as av
from app_core.assistant import actions


def _ok_prechecks(action_type="propose_record_payment", args=None):
    args = dict(args or {})
    return {
        "ok": True,
        "errors": [],
        "warnings": [],
        "checks": [{"name": "ok", "ok": True}],
        "resolved": {"reservation": {"id": args.get("reservation_id", 1)}},
        "preview": {"type": action_type, "reservation_id": args.get("reservation_id", 1), "amount": args.get("amount", 10)},
    }


def test_schema_has_durable_action_tables(clean_db):
    conn = db.connect()
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('assistant_pending_actions','assistant_action_executions')"
        ).fetchall()
    }
    assert "assistant_pending_actions" in tables
    assert "assistant_action_executions" in tables

    cols = {r[1] for r in conn.execute("PRAGMA table_info(assistant_pending_actions)").fetchall()}
    for expected in {
        "action_id", "action_type", "execute_action_type", "tier", "status", "actor", "source",
        "session_id", "payload_json", "payload_hash", "precheck_json", "result_json", "error",
        "idempotency_key", "requires_confirmation", "requires_unlock", "expires_at", "created_at",
        "updated_at", "executed_at",
    }:
        assert expected in cols

    idx = [r[1] for r in conn.execute("PRAGMA index_list(assistant_action_executions)").fetchall()]
    assert "idx_asst_exec_idemp_uq" in idx


def test_pending_action_persistence_roundtrip(clean_db, monkeypatch):
    monkeypatch.setattr(av, "normalize_action_args", lambda t, a: dict(a or {}))
    monkeypatch.setattr(av, "build_prechecks", lambda t, a, ui_context=None: _ok_prechecks(t, a))

    proposal = actions.create_proposal(
        "propose_record_payment",
        {"reservation_id": 1, "amount": 10, "method": "Cash"},
        ui_context={"session_id": "sess1", "actor": "tester", "source": "test"},
        persist=True,
        idempotency_key="idem-1",
    )
    assert proposal["ok"] is True
    assert proposal["action_id"]
    assert proposal["idempotency_key"] == "idem-1"

    loaded = actions.get_pending_action(proposal["action_id"])
    assert loaded is not None
    assert loaded["action_id"] == proposal["action_id"]
    assert loaded["status"] == "pending"
    assert loaded["source"] == "test"
    assert loaded["session_id"] == "sess1"
    assert loaded["actor"] == "tester"
    assert loaded["idempotency_key"] == "idem-1"
    assert loaded["args"]["reservation_id"] == 1

    cancelled = actions.cancel_pending_action_durable(proposal["action_id"], reason="user_cancelled")
    assert cancelled["ok"] is True
    assert cancelled["status"] == "cancelled"
    assert cancelled.get("cancel_reason") == "user_cancelled"

    loaded2 = actions.get_pending_action(proposal["action_id"])
    assert loaded2 is not None
    assert loaded2["status"] == "cancelled"


def test_idempotency_replay_execute_pending_action(clean_db, monkeypatch):
    monkeypatch.setattr(av, "normalize_action_args", lambda t, a: dict(a or {}))
    monkeypatch.setattr(av, "build_prechecks", lambda t, a, ui_context=None: _ok_prechecks(t, a))

    calls = {"n": 0}

    def fake_exec(args, resolved):
        calls["n"] += 1
        return {
            "result": {"payment_id": 77, "amount": args.get("amount")},
            "affected_ids": {"reservation_id": args.get("reservation_id"), "payment_id": 77},
            "message": "Recorded payment",
        }

    monkeypatch.setitem(actions._EXECUTORS, "execute_record_payment", fake_exec)

    pending = actions.create_proposal(
        "propose_record_payment",
        {"reservation_id": 1, "amount": 10, "method": "Cash"},
        ui_context={"session_id": "sess1", "source": "test", "actor": "tester"},
        persist=True,
        idempotency_key="idem-replay-1",
    )
    assert pending["ok"] is True

    first = actions.execute_pending_action(
        pending,
        form_proofs={"confirmed": True},
        ui_context={"source": "test"},
    )
    assert first["ok"] is True
    assert first["status"] == "executed"
    assert first.get("replayed") is not True
    assert first["affected_ids"]["payment_id"] == 77
    assert calls["n"] == 1

    second = actions.execute_pending_action(
        pending,
        form_proofs={"confirmed": True},
        ui_context={"source": "test"},
    )
    assert second["ok"] is True
    assert second["status"] == "executed"
    assert second.get("replayed") is True or second.get("idempotent_replay") is True
    assert second["affected_ids"]["payment_id"] == 77
    assert calls["n"] == 1

    # Durable execution record exists
    rec = actions.get_execution_by_idempotency("test", "execute_record_payment", "idem-replay-1")
    assert rec is not None
    assert rec["status"] in {"executed", "succeeded", "ok"}
    assert rec["idempotency_key"] == "idem-replay-1"


def test_reserve_idempotency_and_replay(clean_db):
    r1 = actions.reserve_idempotency("test", "execute_record_payment", "k1", action_id="a1", payload_hash="h1")
    assert r1["ok"] is True
    assert r1["reserved"] is True
    assert r1["existing"] is None

    r2 = actions.reserve_idempotency("test", "execute_record_payment", "k1", action_id="a2", payload_hash="h1")
    assert r2["ok"] is True
    assert r2["reserved"] is False
    assert isinstance(r2["existing"], dict)
    assert r2["existing"]["idempotency_key"] == "k1"

    # Mark executed and verify replay lookup
    actions.mark_action_executed(
        "a1",
        status="executed",
        result={"ok": True, "status": "executed", "result": {"payment_id": 5}, "affected_ids": {"payment_id": 5}, "message": "ok"},
        source="test",
        action_type="execute_record_payment",
        idempotency_key="k1",
        payload_hash="h1",
    )
    rec = actions.get_execution_by_idempotency("test", "execute_record_payment", "k1")
    assert rec is not None
    assert rec["status"] == "executed"
    assert rec["result_json"]["affected_ids"]["payment_id"] == 5
