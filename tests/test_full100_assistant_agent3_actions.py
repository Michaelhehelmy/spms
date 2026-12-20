from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core import db, services
from app_core.assistant import actions


def _insert_reservation(*, guest_name="Guest A", room_id=1, check_in="2026-01-01", check_out="2026-01-02", status="Reserved", rate=100.0):
    gid = services.add_guest(first_name=guest_name.split()[0], last_name=(guest_name.split()[-1] if " " in guest_name else "Test"))
    rid = services.create_reservation(
        guest_id=gid,
        room_id=room_id,
        check_in=check_in,
        check_out=check_out,
        status=status,
        booking_source="Direct",
        nightly_rate=rate,
    )
    return gid, rid


def test_best_effort_verification_create_reservation_missing_id_and_skip_and_exception(monkeypatch, clean_db):
    # Missing reservation id branch (1599)
    out = actions._best_effort_verification("execute_create_reservation", {}, {"affected_ids": {}, "result": None})
    assert out["checked"] is False
    assert out["message"] == "No reservation_id returned for verification"
    names = [u["name"] for u in out["unverified"]]
    assert "reservation_exists" in names
    assert "reservation_ledger_charge" in names

    # Unknown action type -> verification skipped message (1611)
    out2 = actions._best_effort_verification("execute_unknown_action", {}, {"affected_ids": {}, "result": None})
    assert out2["checked"] is False
    assert out2["message"] == "Verification skipped (no suitable read-only check)"

    # Exception path (1612-1615)
    class BadAffected:
        def get(self, *a, **k):
            raise RuntimeError("boom-get")

    out3 = actions._best_effort_verification("execute_create_reservation", {}, {"affected_ids": BadAffected(), "result": None})
    assert out3["ok"] is False
    assert out3["checked"] is False
    assert out3["message"].startswith("Verification error:")
    assert any(u["name"] == "verification" for u in out3["unverified"])


def test_execute_pending_action_proof_kwargs_and_already_executed_replay(clean_db):
    # proof as mapping (1631) + password kwarg merge (1635-1637)
    # Use a non-executable action_type to hit early return after proof parsing? proof parsing happens before status/expiry? 
    # Actually proof parsing is lines 1631-1637, before status check return? Let's confirm by behavior: pass executed status with prior result.
    prior = {"ok": True, "status": "executed", "result": {"x": 1}, "affected_ids": {"a": 1}, "message": "done"}
    pending = {
        "status": "executed",
        "action_id": "act-1",
        "action_type": "propose_add_pos_item",
        "execute_action_type": "execute_add_pos_item",
        "result": prior,
        "prechecks": {"ok": True},
    }
    # form_proofs None, proof is mapping -> line 1631
    r = actions.execute_pending_action(pending, form_proofs=None, proof={"confirmed": True}, password="pw123")
    assert r["ok"] is True
    assert r["replayed"] is True
    assert r["idempotent_replay"] is True
    assert r["action_id"] == "act-1"

    # proof not mapping but not None -> line 1633
    r2 = actions.execute_pending_action(pending, form_proofs=None, proof="token-proof")
    assert r2["replayed"] is True

    # non-mapping pending_action (line ~164? actually early) not our target but harmless
    bad = actions.execute_pending_action(None)
    assert bad["status"] == "invalid"


def test_execute_pending_action_idempotency_early_replay_and_conflict(clean_db, monkeypatch):
    # Build a minimal valid executable pending action context
    # We'll target early idempotency lookup branches (1716-1717, 1737-1739)
    pending = {
        "status": "pending",
        "action_id": "act-2",
        "action_type": "propose_add_pos_item",
        "execute_action_type": "execute_add_pos_item",
        "args": {},
        "prechecks": {"ok": True},
    }
    ui = {"session_id": "s1", "idempotency_key": "idem-1", "source": "assistant_chat"}

    # existing_exec lookup raises -> lines 1716-1717, then proceeds (will likely fail later due to validation but that's fine)
    monkeypatch.setattr(actions, "get_execution_by_idempotency", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db read fail")))
    # Also make validation fail fast so we don't execute real side effects
    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": False, "errors": ["stop"], "warnings": []})
    r = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r["status"] == "validation_failed"

    # existing_exec in-progress -> lines 1737-1739
    monkeypatch.setattr(actions, "get_execution_by_idempotency", lambda *a, **k: {"status": "reserved", "result_json": {}})
    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "resolved": {}})
    r2 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r2["status"] == "conflict"
    assert r2["idempotency_key"] == "idem-1"

    # existing_exec executed replay (1721-1736)
    monkeypatch.setattr(actions, "get_execution_by_idempotency", lambda *a, **k: {"status": "executed", "result_json": {"result": {"ok": 1}, "affected_ids": {"reservation_id": 9}, "message": "old"}})
    r3 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r3["status"] == "executed"
    assert r3["replayed"] is True
    assert r3["idempotent_replay"] is True
    assert r3["affected_ids"]["reservation_id"] == 9


def test_execute_pending_action_policy_deny_and_policy_eval_failure(clean_db, monkeypatch):
    pending = {
        "status": "pending",
        "action_id": "act-3",
        "action_type": "propose_add_pos_item",
        "execute_action_type": "execute_add_pos_item",
        "args": {"reservation_id": 1, "desc": "Water", "qty": 1, "unit_price": 10},
        "summary": "charge",
        "intent": "post_room_charge",
        "prechecks": {"ok": True},
    }
    ui = {"session_id": "s2", "actor_role": "manager", "unlocked": False}
    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "resolved": {}})

    # policy deny + log_decision throws (1807-1822)
    import app_core.assistant.policy as policy_mod

    def fake_evaluate(**kwargs):
        return {"effect": "deny", "reason": "nope", "matched_rule_id": "r1", "sensitive": True, "requires_confirmation": True}

    def boom_log(*a, **k):
        raise RuntimeError("log fail")

    monkeypatch.setattr(policy_mod, "evaluate", fake_evaluate)
    monkeypatch.setattr(policy_mod, "log_decision", boom_log)
    r = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r["status"] == "denied"
    assert r["ok"] is False
    assert "nope" in r["message"]

    # policy evaluation fails entirely -> 1834-1836 then continues; make reservation fail later via missing executor side effect
    def boom_eval(**kwargs):
        raise RuntimeError("eval fail")

    monkeypatch.setattr(policy_mod, "evaluate", boom_eval)
    # make executor raise to end quickly
    monkeypatch.setitem(actions._EXECUTORS, "execute_add_pos_item", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("exec fail")))
    r2 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    # P0-8: a policy evaluation failure now fails closed (denied), never executes.
    assert r2["status"] == "denied"
    assert r2["ok"] is False


def test_execute_pending_action_idempotency_reservation_branches_and_persist_failures(clean_db, monkeypatch):
    pending = {
        "status": "pending",
        "action_id": "act-4",
        "action_type": "propose_add_pos_item",
        "execute_action_type": "execute_add_pos_item",
        "args": {"reservation_id": 1, "desc": "Water", "qty": 1, "unit_price": 10},
        "summary": "charge",
        "intent": "post_room_charge",
        "prechecks": {"ok": True},
    }
    ui = {"session_id": "s3", "actor_role": "manager", "unlocked": True, "idempotency_key": "idem-r", "source": "assistant_chat"}

    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "resolved": {}})
    # policy allow
    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "evaluate", lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False})
    # early idempotency lookup says no existing
    monkeypatch.setattr(actions, "get_execution_by_idempotency", lambda *a, **k: None)

    # reserve returns not reserved with executed existing -> replay (1852-1870)
    monkeypatch.setattr(actions, "reserve_idempotency", lambda *a, **k: {"reserved": False, "existing": {"status": "executed", "result_json": {"result": {"ok": 1}, "affected_ids": {"r": 1}, "message": "old"}}})
    r = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r["replayed"] is True
    assert r["idempotency_key"] == "idem-r"

    # reserve returns not reserved with in-progress existing -> conflict (1871-1884)
    monkeypatch.setattr(actions, "reserve_idempotency", lambda *a, **k: {"reserved": False, "existing": {"status": "pending", "result_json": {}}})
    r2 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r2["status"] == "conflict"

    # reserve returns not reserved with failed existing -> reset attempt (1885-1893), then continue to execute
    calls = {"n": 0}
    def fake_reserve(*a, **k):
        return {"reserved": False, "existing": {"status": "failed", "result_json": {}}}
    monkeypatch.setattr(actions, "reserve_idempotency", fake_reserve)
    # make db.execute throw to hit reset exception (1892-1893)
    real_execute = db.execute
    def flaky_execute(sql, params=()):
        if "UPDATE assistant_action_executions SET status='reserved'" in str(sql):
            raise RuntimeError("reset fail")
        return real_execute(sql, params)
    monkeypatch.setattr(actions.db, "execute", flaky_execute)
    # executor returns success
    monkeypatch.setitem(actions._EXECUTORS, "execute_add_pos_item", lambda *a, **k: {"result": 99, "affected_ids": {"reservation_id": 1}, "message": "ok"})
    # mark_action_executed throws to hit 1952-1953
    monkeypatch.setattr(actions, "mark_action_executed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("persist fail")))
    # policy log_decision throws to hit 1936-1937
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log fail")))
    r3 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r3["status"] == "executed"
    assert r3["ok"] is True

    # reserve_idempotency throws -> 1894-1895 then continues
    monkeypatch.setattr(actions, "reserve_idempotency", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reserve boom")))
    r4 = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r4["status"] == "executed"


def test_execute_pending_action_failure_persist_and_policy_log_failures(clean_db, monkeypatch):
    pending = {
        "status": "pending",
        "action_id": "act-5",
        "action_type": "propose_add_pos_item",
        "execute_action_type": "execute_add_pos_item",
        "args": {"reservation_id": 1, "desc": "Water", "qty": 1, "unit_price": 10},
        "summary": "charge",
        "intent": "post_room_charge",
        "prechecks": {"ok": True},
    }
    ui = {"session_id": "s4", "actor_role": "manager", "unlocked": True, "idempotency_key": "idem-f", "source": "assistant_chat"}
    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "resolved": {}})
    monkeypatch.setattr(actions, "get_execution_by_idempotency", lambda *a, **k: None)
    monkeypatch.setattr(actions, "reserve_idempotency", lambda *a, **k: {"reserved": True})

    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "evaluate", lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False})
    # executor fails
    monkeypatch.setitem(actions._EXECUTORS, "execute_add_pos_item", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom exec")))
    # log_decision fails (1971-1972) and mark_action_executed fails (2000-2001)
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log fail")))
    monkeypatch.setattr(actions, "mark_action_executed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("persist fail")))

    r = actions.execute_pending_action(pending, form_proofs={"confirmed": True}, ui_context=ui)
    assert r["ok"] is False
    assert r["status"] == "failed"
    assert "boom exec" in r["message"]
