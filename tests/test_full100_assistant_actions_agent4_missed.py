from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from app_core import db, services
from app_core.assistant import actions


def _insert_reservation(*, guest_name="Guest A", room_id=1, check_in="2026-01-01", check_out="2026-01-02", status="Reserved", rate=100.0):
    gid = services.add_guest(
        first_name=guest_name.split()[0],
        last_name=(guest_name.split()[-1] if " " in guest_name else "Test"),
    )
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


def test_idempotency_key_and_payload_hash_fallbacks(monkeypatch):
    # line 227: key found in pending_action.args
    k = actions._idempotency_key_from({"args": {"idempotency_key": "  k-args  "}}, None, None)
    assert k == "k-args"

    # lines 239-240: normalize_action_args raises -> fallback to raw args
    def boom(*a, **k):
        raise RuntimeError("normalize boom")

    monkeypatch.setattr(actions.av, "normalize_action_args", boom)
    h = actions._payload_hash("propose_add_pos_item", {"b": 2, "a": 1})
    assert isinstance(h, str) and len(h) == 64


def test_pending_row_to_dict_keys_failure_returns_none():
    # lines 253-254: keys() access fails
    class BadRow:
        def keys(self):
            raise RuntimeError("no keys")

    assert actions._pending_row_to_dict(BadRow()) is None


def test_reserve_idempotency_generic_exception(monkeypatch):
    # lines 544-546
    monkeypatch.setattr(actions.db, "execute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    out = actions.reserve_idempotency("assistant_chat", "propose_x", "k1", action_id="act1")
    assert out["ok"] is False
    assert out["reserved"] is False
    assert "db down" in (out.get("error") or "")


def test_mark_action_executed_scalar_result_normalized(clean_db):
    # line 569: scalar result becomes {"value": ...}
    row = actions.mark_action_executed(
        "act-scalar",
        status="executed",
        result="ok-string",
        source="assistant_chat",
        action_type="propose_add_pos_item",
        idempotency_key="idem-scalar",
        payload_hash="ph",
    )
    # no pending action row exists, but execution row should be written
    ex = actions.get_execution_by_idempotency("assistant_chat", "propose_add_pos_item", "idem-scalar")
    assert ex is not None
    assert ex["result_json"] == {"value": "ok-string"}


def test_propose_action_policy_deny_and_persist_failure(monkeypatch):
    # line 700: policy deny return
    import app_core.assistant.policy as policy_mod

    monkeypatch.setattr(actions.av, "normalize_action_args", lambda at, args: dict(args))
    monkeypatch.setattr(actions.av, "build_prechecks", lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "checks": [], "preview": {}, "resolved": {}})
    monkeypatch.setattr(policy_mod, "evaluate", lambda *a, **k: {"effect": "deny", "reason": "nope", "requires_confirmation": True})
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: None)

    out = actions.create_proposal("propose_add_pos_item", {"reservation_id": 1}, ui_context={"session_id": "s"})
    assert out["ok"] is False
    assert out["status"] == "denied"
    assert "Policy denied" in out["errors"][0]

    # lines 775-776: persist failure falls back to in-memory proposal
    monkeypatch.setattr(policy_mod, "evaluate", lambda *a, **k: {"effect": "allow", "reason": "", "requires_confirmation": True})
    monkeypatch.setattr(actions, "save_pending_action", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("save fail")))
    out2 = actions.create_proposal(
        "propose_add_pos_item",
        {"reservation_id": 1},
        ui_context={"session_id": "s", "persist_pending_action": True},
    )
    assert out2["ok"] is True
    assert out2["status"] in {"pending", "preview"}
    assert out2.get("action_id")


def test_ar_keys_and_resolve_fallback_exception_paths(monkeypatch):
    # 826-827, 829-832
    class BadRegistry:
        @staticmethod
        def executor_argument_map(action_type):
            raise RuntimeError("map boom")

        @staticmethod
        def source_keys(action_type, name):
            raise RuntimeError("keys boom")

        @staticmethod
        def input_spec(action_type, name):
            return None

        @staticmethod
        def resolve_resolved_path(resolved, dotted):
            return None

    monkeypatch.setattr(actions, "_action_registry", BadRegistry)
    keys = actions._ar_keys("propose_add_pos_item", "reservation_id")
    assert keys == ["reservation_id"]

    # 870-871: resolve fallback uses input_spec when executor_argument_map gives no generated
    class Reg2:
        @staticmethod
        def executor_argument_map(action_type):
            return []

        @staticmethod
        def input_spec(action_type, name):
            return SimpleNamespace(resolved_fallbacks=["item.id", "reservation.id"])

        @staticmethod
        def resolve_resolved_path(resolved, dotted):
            return {"item.id": None, "reservation.id": 77}.get(dotted)

    monkeypatch.setattr(actions, "_action_registry", Reg2)
    assert actions._resolve_fallback({"reservation": {"id": 5}}, "execute_add_pos_item", "reservation_id") == 77


def test_row_to_dict_keys_and_asdict_paths():
    # 1049-1051 success via keys()
    class KRow:
        def keys(self):
            return ["a", "b"]

        def __getitem__(self, k):
            return {"a": 1, "b": 2}[k]

    assert actions._row_to_dict(KRow()) == {"a": 1, "b": 2}

    # 1049-1053 keys() path raises -> falls through
    class BadKeys:
        def keys(self):
            raise RuntimeError("boom")

        def _asdict(self):
            return {"x": 9}

    assert actions._row_to_dict(BadKeys()) == {"x": 9}

    # 1059-1060 asdict raises -> falls through to dict(row)
    class BadAsDict:
        def _asdict(self):
            raise RuntimeError("boom")

        def __iter__(self):
            return iter([("k", "v")])

    # dict(row) works via iterable of pairs
    assert actions._row_to_dict(BadAsDict()) == {"k": "v"}


def test_money_eq_and_list_and_ledger_pos_helpers(monkeypatch):
    # 1085
    assert actions._money_eq(None, 1.0) is False
    assert actions._money_eq(1.0, "x") is False

    # 1110
    assert actions._ledger_matches("POS", None, "CHARGE") == []

    # 1135
    assert actions._pos_charge_rows(1, [], walkin=False) == []

    # 1144 walkin False and rid falsy
    assert actions._pos_charge_rows(None, [1], walkin=False) == []


def test_build_executors_skips_and_raises(monkeypatch):
    # 1028 continue when missing execute_type/executor_ref
    spec_skip = SimpleNamespace(execute_type="", executor_ref="")
    spec_ok = SimpleNamespace(execute_type="execute_dummy_ok", executor_ref="mod:fn")

    class FakeReg:
        CANONICAL_WRITES = {"a": spec_skip, "b": spec_ok}

        @staticmethod
        def resolve_callable(ref):
            return lambda args, resolved: {"ok": True}

    monkeypatch.setattr(actions, "_action_registry", FakeReg)
    out = actions._build_executors()
    assert "execute_dummy_ok" in out
    assert callable(out["execute_dummy_ok"])

    # 1031 missing callable
    spec_bad = SimpleNamespace(execute_type="execute_missing", executor_ref="mod:missing")

    class FakeRegBad:
        CANONICAL_WRITES = {"bad": spec_bad}

        @staticmethod
        def resolve_callable(ref):
            return None

    monkeypatch.setattr(actions, "_action_registry", FakeRegBad)
    with pytest.raises(RuntimeError, match="missing"):
        actions._build_executors()
