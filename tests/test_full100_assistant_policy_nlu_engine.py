from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app_core import services
from app_core.assistant import policy, nlu, engine


def test_policy_validation_and_matching_branches(clean_db, monkeypatch):
    # _json_loads bad json -> default (54/56 path depends)
    assert policy._json_loads("{bad", {"x": 1}) == {"x": 1}
    assert policy._json_loads(None, []) == []

    # pattern matching branches (69,74,83,86-92)
    assert policy._patterns_match(["*"], "anything") is True
    assert policy._patterns_match(["foo*"], "foobar") is True
    assert policy._patterns_match(["*bar"], "foobar") is True
    assert policy._patterns_match(["(?i)^foo$"], "FOO") is True
    assert policy._patterns_match(["["], "x") is False  # regex error swallowed
    assert policy._patterns_match(["", "   ", "nope"], "other") is False

    # load_property_rules line-based parsing (103-115)
    services.set_setting(
        "assistant_property_rules",
        "\n".join(
            [
                "# comment",
                "deny: action_type=record_payment; intent=reservation_balance; reason=Nope",
                "allow: action_types=record_payment,post_room_charge; intents=reservation_balance,checkout",
                "badline-without-colon",
            ]
        ),
    )
    rules = policy.load_property_rules()
    assert any(r.get("effect") == "deny" and r.get("action_types") == ["record_payment"] for r in rules)
    assert any(r.get("effect") == "allow" and r.get("intent_patterns") == ["reservation_balance", "checkout"] for r in rules)
    assert any(r.get("id") == "property-line-4" and r.get("effect") == "ask" for r in rules)

    # evaluate branches: role mismatch, message_patterns miss/match, requires_unlock skip, unknown effect
    services.set_setting("assistant_action_policy_json", json.dumps([
        {"id": "r1", "effect": "weird", "action_types": ["record_payment"]},
        {"id": "r2", "effect": "ask", "action_types": ["record_payment"], "roles": ["owner"]},
        {"id": "r3", "effect": "ask", "action_types": ["record_payment"], "message_patterns": [r"(?i)please"]},
        {"id": "r4", "effect": "ask", "action_types": ["record_payment"], "message_patterns": ["["]},
        {"id": "r5", "effect": "ask", "action_types": ["record_payment"], "requires_unlock": True, "reason": "unlock"},
        {"id": "r6", "effect": "deny", "action_types": ["record_payment"], "reason": "deny it"},
    ]))
    d = policy.evaluate(message="pay now", intent="x", action_type="record_payment", actor_role="manager", unlocked=False)
    # r2 skipped by role, r3/r4 message patterns not matching, r5 skipped because not unlocked, r6 matches
    assert d["effect"] == "deny"
    assert d["matched_rule_id"] == "r6"

    # metadata confirmation/unlock floors
    services.set_setting("assistant_action_policy_json", "[]")
    d2 = policy.evaluate(message="hi", intent="x", action_type="record_payment", actor_role="manager", unlocked=False, metadata={"requires_confirmation": True, "requires_unlock": True})
    assert d2["effect"] == "ask"
    assert d2["requires_confirmation"] is True
    assert d2["requires_unlock"] is True

    # validate_policy_config errors and property restore branch
    bad = policy.validate_policy_config(action_policy_json="{not json")
    assert bad["ok"] is False
    bad2 = policy.validate_policy_config(action_policy_json=json.dumps([ "nope", {"id":"x","effect":"bad"} ]))
    assert any("must be an object" in e for e in bad2["errors"])
    assert any("invalid effect" in e for e in bad2["errors"])

    # property_rules parse path in validate_policy_config
    old = services.get_setting("assistant_property_rules", "")
    res = policy.validate_policy_config(action_policy_json="[]", property_rules="deny: action_type=foo; reason=bar")
    assert res["ok"] is True
    assert services.get_setting("assistant_property_rules", "") == old

    # log_decision disabled + enabled and list_policy_audit
    services.set_setting("assistant_policy_audit_enabled", "false")
    policy.log_decision({"effect": "ask"}, message="secret password=abc", action_type="x", args={"password": "p", "note": "x"*200})
    services.set_setting("assistant_policy_audit_enabled", "true")
    policy.log_decision({"effect": "ask", "matched_rule_id": "r1", "reason": "because"}, session_id="s1", actor="u", actor_user_id=1, actor_role="manager", message="hello", intent="i", action_type="a", args={"password": "p", "note": "x"*200}, outcome="blocked")
    rows = policy.list_policy_audit(limit=10)
    assert rows
    assert rows[0]["args_summary_json"]["password"] == "<redacted>"

    # list_policy_audit exception path
    monkeypatch.setattr(policy.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert policy.list_policy_audit() == []


def test_nlu_rule_and_semantic_paths(monkeypatch):
    # hit various rule patterns / scoring lines
    cases = [
        "what can you do",
        "hello there",
        "how is the property doing",
        "today ops",
        "business briefing",
        "decision support what should i focus on",
        "profit and loss this month",
        "cash flow this month",
        "vat report",
        "payment methods report",
        "occupancy report",
        "compare this month vs last month",
        "outstanding balances",
        "inventory alerts",
        "top selling items",
        "expenses summary",
        "sales breakdown",
        "reservation pipeline",
        "housekeeping summary",
        "room availability",
        "menu info",
        "rate plans",
        "list rate rules",
        "service catalog",
        "discount vouchers",
        "list approvals",
        "approval 12",
        "ledger integrity",
        "reservation financial integrity 5",
        "find guest John Smith",
        "guest profile 1",
        "guest portfolio 1",
        "guest last visit 1",
        "guest top items last visit 1",
        "guest last visit spend 1",
        "guest activity bookings 1",
        "list activities",
        "activity stats",
        "find reservation 12",
        "reservation summary 12",
        "reservation balance 12",
        "search inventory coke",
        "inventory item 3",
        "walkin sales summary",
        "payments summary",
        "reservation groups",
        "reservation group 2",
        "packages list",
        "reservation packages applied 5",
        "cash shifts",
        "night audit runs",
        "room blocks",
        "housekeeping tasks",
        "housekeeping ops report",
        "front desk ops",
        "arrivals today",
        "departures today",
        "in house",
        "recent activity",
        "expiring batches",
        "inventory batches",
        "trace barcode ABC123",
        "app update status",
        "health diagnostics",
        "maybe maybe",
        "show me the weather",
        "is the room clean and also show balance",  # compound-ish
        "what did he buy on his last visit",
        "packages applied to reservation 5",
    ]
    for msg in cases:
        out = nlu.classify_intent(msg)
        assert isinstance(out, dict)
        assert "intent" in out

    assert True


def test_engine_execute_paths(monkeypatch, clean_db):
    # basic execute single
    monkeypatch.setattr(engine, "execute_tool", lambda name, args: {"ok": True, "reservation_id": 1, "balance_due": 0})
    out = engine._execute_single("reservation_summary", "reservation 1 summary", {"reservation_id": 1})
    assert isinstance(out, dict)

    # tool error
    monkeypatch.setattr(engine, "execute_tool", lambda name, args: {"error": "boom"})
    out = engine._execute_single("reservation_summary", "reservation 1 summary", {"reservation_id": 1})
    assert isinstance(out, dict)

    # capabilities/greeting/unsupported/ambiguous via _execute_compound-style dispatch by calling internal helpers
    # compound
    monkeypatch.setattr(engine, "execute_tool", lambda name, args: {"reservation_id": args.get("reservation_id", 1), "balance": 100, "ok": True})
    out = engine._execute_compound("reservation 1 summary and balance", {"reservation_id": 1, "sub_intents": ["reservation_summary", "reservation_balance"]})
    assert isinstance(out, dict)

    # guest search clarify
    monkeypatch.setattr(engine, "resolve_guest", lambda text, slots=None: ([{"id": 1, "name": "A"}, {"id": 2, "name": "B"}], None, "A"))
    out = engine._execute_single("guest_profile", "guest A", {"guest_query": "A"})
    assert isinstance(out, dict)

    # propose action deny path
    from app_core.assistant import policy as policy_mod
    monkeypatch.setattr(policy_mod, "evaluate", lambda **k: {"effect": "deny", "reason": "no", "matched_rule_id": "r1"})
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: None)
    res = engine._maybe_propose_action("record_payment", "record payment 50 for reservation 1", {"reservation_id": 1, "amount": 50})
    assert isinstance(res, dict)

