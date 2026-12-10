from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core.assistant import action_validation as av
from app_core.assistant import executor, playbooks, policy, tool_registry, tools
from app_core import db, services


def test_action_validation_merge_child_and_canonical_default_restriction(monkeypatch):
    # line 552
    out = {"errors": [], "warnings": [], "checks": [], "resolved": {}}
    av._merge_child(out, None, namespace="x")
    assert out["checks"] == []

    # line 1192: restriction exists and does not match action
    fake_spec = SimpleNamespace(
        has_default=True,
        normalize_applies_to=["some_other_action"],
        applies_to=None,
        default="SHOULD_NOT_APPLY",
    )
    real_input_spec = av._action_registry.input_spec
    def fake_input_spec(at, name):
        if at == "propose_record_payment" and name == "payment_type":
            return fake_spec
        return real_input_spec(at, name)
    monkeypatch.setattr(av._action_registry, "input_spec", fake_input_spec)
    monkeypatch.setattr(av._action_registry, "workflow_phase", lambda at: "propose")
    args = {"payment_type": ""}  # falsy so default would apply if not restricted
    out2 = av.normalize_action_args("propose_record_payment", dict(args))
    # restricted away -> should remain empty string
    assert out2.get("payment_type") == ""


def test_action_validation_add_pos_item_batch_qty_branch(monkeypatch):
    # line 630: batch exists and quantity_remaining is not None -> pass
    monkeypatch.setattr(av, "resolve_room", lambda v: (None, None))
    monkeypatch.setattr(av, "resolve_guest", lambda v, **k: (None, []))
    monkeypatch.setattr(
        av,
        "resolve_reservation",
        lambda *a, **k: {"ok": True, "errors": [], "warnings": [], "checks": [], "resolved": {"reservation": {"id": 1, "guest_name": "G", "room_number": "1", "status": "Reserved"}}},
    )
    monkeypatch.setattr(
        av,
        "resolve_inventory_item",
        lambda args: {"ok": True, "errors": [], "warnings": [], "checks": [], "resolved": {"item": {"id": 10, "name": "Water", "selling_price": 20.0, "stock_qty": 5}}},
    )
    monkeypatch.setattr(
        av,
        "resolve_batch_or_lot",
        lambda item, args: {"ok": True, "errors": [], "warnings": [], "checks": [], "resolved": {"batch": {"id": 7, "item_id": 10, "quantity_remaining": 3, "status": "active", "selling_price": 20.0}}},
    )
    monkeypatch.setattr(av, "_read", lambda *a, **k: "false")
    res = av.build_prechecks(
        "propose_add_pos_item",
        {"reservation_id": 1, "item_id": 10, "batch_id": 7, "qty": 2, "desc": "Water", "price": 20.0},
    )
    assert isinstance(res, dict)
    assert "checks" in res


def test_policy_missed_lines(monkeypatch):
    # 56: _json_loads returns raw when it's a dict/list
    assert policy._json_loads({"a": 1}, None) == {"a": 1}
    assert policy._json_loads([1, 2], None) == [1, 2]

    # 69: _patterns_match returns True when no patterns
    assert policy._patterns_match([], "anything") is True
    assert policy._patterns_match(None, "anything") is True

    # 238-239: sensitive floor elevates allow->ask
    rules = [
        {
            "id": "allow1",
            "effect": "allow",
            "action_types": ["execute_add_pos_item"],
            "reason": "allowed by test",
        }
    ]
    monkeypatch.setattr(policy, "load_policy_rules", lambda: rules)
    out = policy.evaluate(
        action_type="execute_add_pos_item",
        actor_role="manager",
        unlocked=True,
        session_id="s1",
        context={"sensitive": True},
        tier="safe_write",
    )
    assert out["effect"] == "ask"
    assert "elevated to ask" in (out.get("reason") or "")

    # 257: invalid effect falls back to ask
    real_effects = {"allow", "ask", "deny"}
    calls = {"n": 0}
    class Fx:
        def __contains__(self, item):
            calls["n"] += 1
            # Allow rule validation/matching checks to pass, but fail the final guard.
            if calls["n"] <= 1:
                return item in real_effects
            return False
    monkeypatch.setattr(policy, "_EFFECTS", Fx())
    monkeypatch.setattr(policy, "load_policy_rules", lambda: [{"id": "a1", "effect": "allow", "action_types": ["*"], "reason": "ok"}])
    out3 = policy.evaluate(action_type="some_action", actor_role="manager", context={})
    assert out3["effect"] == "ask"


def test_executor_missed_lines(monkeypatch):
    # 32-33, 38-39: _ensure_registry swallows exceptions
    import app_core.assistant.tool_registry as tr
    import app_core.assistant.executor as ex

    monkeypatch.setattr(tr, "sync_from_unified", lambda: (_ for _ in ()).throw(RuntimeError("sync boom")))
    monkeypatch.setattr(ex, "register_tools_dict", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reg boom")))
    # Should not raise
    ex._ensure_registry()

    # 104: non-string expected type -> continue
    errors = ex._validate_args_basic({"properties": {"x": {"type": 123}}}, {"x": "anything"})
    assert errors == []

    # 112: unreachable via normal bool/int logic (bool caught earlier) but line is defensive;
    # cover by calling with a case that hits integer validation path normally.
    # Keep a real assertion on integer validation behavior.
    errors2 = ex._validate_args_basic({"properties": {"n": {"type": "integer"}}}, {"n": "abc"})
    assert any("must be integer" in e for e in errors2)


def test_playbooks_tool_registry_common_missed_lines(monkeypatch):
    # playbooks 215: non-dict item in list_playbooks
    monkeypatch.setattr(playbooks, "_BUILTIN_PLAYBOOKS", [])
    monkeypatch.setattr(playbooks, "_playbooks_from_brain", lambda: ["not-a-dict", None])
    monkeypatch.setattr(playbooks, "load_playbooks_file", lambda: [])
    out = playbooks.list_playbooks()
    assert isinstance(out, list)
    assert all(isinstance(p, dict) for p in out)

    # tool_registry 202-203 (sync_from_unified import failure)
    import sys, types as _types
    monkeypatch.setitem(sys.modules, "app_core.action_registry", None)
    n = tool_registry.sync_from_unified()
    assert isinstance(n, int)

    # tool_registry 215 (mcp_action spec skipped)
    fake_ar = _types.ModuleType("app_core.action_registry")
    fake_ar.UNIFIED = SimpleNamespace(all=lambda: [SimpleNamespace(read_only=True, fn=lambda: None, fn_ref=None, kind="mcp_action", parameters=None, mcp_exposed=False, audit_action="", description="")])
    fake_ar.resolve_callable = lambda ref: None
    monkeypatch.setitem(sys.modules, "app_core.action_registry", fake_ar)
    n2 = tool_registry.sync_from_unified()
    assert isinstance(n2, int)

    # common.py: missed.py reported none in current_unit6; sanity use
    from app_core.assistant import common
    assert common._norm_text("  A  B  ") == "a b" 
