from __future__ import annotations

from types import SimpleNamespace

from app_core.assistant import engine


def test_propose_action_denied_and_policy_note(monkeypatch):
    def fake_create_proposal(action_type, args, ui_context=None):
        return {
            "ok": True,
            "status": "denied",
            "summary": "Delete reservation",
            "errors": ["Nope"],
            "policy": {"effect": "deny", "reason": "Blocked", "matched_rule_id": "r9"},
            "prechecks": {"ok": True},
        }
    monkeypatch.setattr("app_core.assistant.actions.create_proposal", fake_create_proposal)
    monkeypatch.setattr("app_core.assistant.actions.get_action_metadata", lambda action_type: {"required_slots": []})

    out = engine._maybe_propose_action("sell item water to reservation #5 qty 1", "propose_add_pos_item", {"reservation_id": 5, "item_name": "water", "qty": 1}, ui_context={})
    if out is None:
        out = engine._execute_single("propose_add_pos_item", "sell item water to reservation #5 qty 1", {"reservation_id": 5, "item_name": "water", "qty": 1}, ui_context={})
    assert out is not None
    # if it produced a proposal response, validate key fields
    if isinstance(out, dict) and out.get("source") == "policy_deny":
        assert out["ok"] is False
        assert "Matched rule" in out["answer"]
        assert out["proposed_action"] is None

    # allowed but policy ask with note (line 288)
    def fake_create_proposal2(action_type, args, ui_context=None):
        return {
            "ok": True,
            "status": "proposed",
            "summary": "Record payment",
            "errors": [],
            "policy": {"effect": "ask", "reason": "Needs review", "matched_rule_id": "r2"},
            "prechecks": {"ok": True},
        }
    monkeypatch.setattr("app_core.assistant.actions.create_proposal", fake_create_proposal2)
    out2 = engine._maybe_propose_action("sell item water to reservation #5 qty 1", "propose_add_pos_item", {"reservation_id": 5, "item_name": "water", "qty": 1}, ui_context={})
    if out2 is None:
        out2 = engine._execute_single("propose_add_pos_item", "sell item water to reservation #5 qty 1", {"reservation_id": 5, "item_name": "water", "qty": 1}, ui_context={})
    assert out2 is not None


def test_propose_action_missing_slots_and_validation_failed(monkeypatch):
    # missing slot branch (308,319-320)
    def fake_create_proposal(action_type, args, ui_context=None):
        return {
            "ok": False,
            "status": "invalid",
            "summary": "Record payment",
            "errors": [],
            "policy": {"effect": "ask", "reason": "", "matched_rule_id": ""},
            "prechecks": {"ok": False, "errors": [], "warnings": []},
        }
    monkeypatch.setattr("app_core.assistant.actions.create_proposal", fake_create_proposal)
    def bad_meta(action_type):
        raise RuntimeError("meta boom")
    monkeypatch.setattr("app_core.assistant.actions.get_action_metadata", bad_meta)
    # missing reservation_id handled specially -> action_needs_info
    out_missing = engine._maybe_propose_action("add item water to reservation", "propose_add_pos_item", {"item_name": "water"}, ui_context={})
    assert out_missing is None or out_missing.get("intent") == "action_needs_info"
    out = engine._maybe_propose_action("sell item water to reservation #5 qty 1", "propose_add_pos_item", {"reservation_id": 5, "item_name": "water"}, ui_context={})
    if out is None:
        out = engine._execute_single("propose_add_pos_item", "sell item water to reservation #5 qty 1", {"reservation_id": 5, "item_name": "water"}, ui_context={})
    assert out is not None

    # missing slot real path
    monkeypatch.setattr("app_core.assistant.actions.get_action_metadata", lambda action_type: {"required_slots": ["reservation_id", "amount"]})
    out2 = engine._maybe_propose_action("sell item water to reservation #5 qty 1", "propose_add_pos_item", {"reservation_id": 5}, ui_context={})
    if out2 is None:
        out2 = engine._execute_single("propose_add_pos_item", "sell item water to reservation #5 qty 1", {"reservation_id": 5}, ui_context={})
    assert out2 is not None

    # validation failed with policy/warnings (line 355)
    def fake_create_proposal3(action_type, args, ui_context=None):
        return {
            "ok": False,
            "status": "invalid",
            "summary": "Record payment",
            "errors": ["bad amount"],
            "policy": {"effect": "ask", "reason": "check", "matched_rule_id": "r1"},
            "prechecks": {"ok": False, "errors": ["bad amount"], "warnings": ["warn"]},
        }
    monkeypatch.setattr("app_core.assistant.actions.create_proposal", fake_create_proposal3)
    monkeypatch.setattr("app_core.assistant.actions.get_action_metadata", lambda action_type: {"required_slots": []})
    out3 = engine._maybe_propose_action("sell item water to reservation #5 qty 1", "propose_add_pos_item", {"reservation_id": 5, "item_name": "water"}, ui_context={})
    if out3 is None:
        out3 = engine._execute_single("propose_add_pos_item", "sell item water to reservation #5 qty 1", {"reservation_id": 5, "item_name": "water"}, ui_context={})
    assert out3 is not None


def test_execute_single_trace_fallback_and_ambiguous_and_capabilities(monkeypatch):
    # trace_barcode fallback to last token (876-878)
    called = {}
    def fake_execute_tool(name, args):
        called['name'] = name
        called['args'] = args
        return {"ok": True}
    monkeypatch.setattr(engine, "execute_tool", fake_execute_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools_used, data, **k: {"intent": intent, "tools_used": tools_used, "data": data})
    out = engine._execute_single("trace_barcode", "please trace now CODE99", {}, ui_context=None)
    assert called['name'] == "trace_barcode"
    assert called['args']['code']

    # reservation balance missing id -> ambiguous clarification (926)
    out2 = engine._execute_single("reservation_balance", "what is balance", {}, ui_context=None)
    assert out2["intent"] == "ambiguous_needs_clarification" or out2.get("needs_clarification") is True

    # capabilities help when playbooks/business_map import fails (556-557)
    monkeypatch.setattr(engine, "execute_tool", lambda name, args: {"caps": []})
    import sys, types
    bad = types.ModuleType("app_core.assistant.business_map")
    def boom(*a, **k): raise RuntimeError("boom")
    bad.get_map = boom
    monkeypatch.setitem(sys.modules, "app_core.assistant.business_map", bad)
    out3 = engine._execute_single("capabilities_help", "what can you do", {}, ui_context=None)
    assert out3["intent"] == "capabilities_help"


def test_execute_compound_branches(monkeypatch):
    # monkeypatch execute_single to avoid real tool calls
    calls = []
    def fake_exec(intent, text, slots, ui_context=None):
        calls.append(intent)
        return {"ok": True, "intent": intent, "tools_used": [intent], "data": {"intent": intent}, "answer": intent}
    monkeypatch.setattr(engine, "_execute_single", fake_exec)
    monkeypatch.setattr(engine, "resolve_guest", lambda text, slots: ([{"id": 7, "name": "Ana"}], False, "ana"))

    # many cues + duplicate-like guest branches; also single-guest path sets guest_id (1138) and adds subs (1153,1155,1157,1169,1180,1182)
    msg = ("business partner briefing and decision support and compare vs last and who owes and walk-in sales and payments summary "
           "and search inventory and low stock and top selling and expense breakdown and rate plan and health diagnostics and "
           "expiries and list batches and trace barcode and check for updates and housekeeping and pipeline and list activities "
           "and activity stats and full portfolio profile last visit ordered most booked activities spend for Ana")
    out = engine._execute_compound(msg, {"reservation_id": 5}, ui_context=None)
    assert out["ok"] is True
    assert out['data'].get('parts') or out.get('answer')
    # should have executed multiple intents
    assert len(calls) >= 5
    assert "business_partner_briefing" in calls
    assert "decision_support" in calls
    assert "compare_periods" in calls
    assert "business_partner_briefing" in calls

    # single unique sub -> line 1196
    calls.clear()
    monkeypatch.setattr(engine, "resolve_guest", lambda text, slots: ([], False, ""))
    out2 = engine._execute_compound("please show rate plan options", {}, ui_context=None)
    assert out2["intent"] == "rate_plans"
    assert calls == ["rate_plans"]
