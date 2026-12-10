from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app_core import db, services
from app_core.assistant import action_validation as av, common, executor, playbooks, policy, tool_registry, tools


def test_action_validation_small_helpers_and_rows(clean_db, monkeypatch):
    # _row_to_dict dict path via BadKeys to hit line 85
    class BadKeys(dict):
        def keys(self):
            raise RuntimeError("boom")

    d = av._row_to_dict(BadKeys({"a": 1}))
    assert d == {"a": 1}

    # _int_or_none float integer / non-int float / bad type (105,110)
    assert av._int_or_none(3.0) == 3
    assert av._int_or_none(3.5) is None
    assert av._int_or_none([1]) is None

    # _keys extra append (140-141)
    ks = av._keys("execute_add_pos_item", "reservation_id", "extra_custom", "reservation_id")
    assert "extra_custom" in ks
    assert ks.count("reservation_id") >= 1

    # _match_inventory_candidate empty key (273) and exception path (282-283)
    assert av._match_inventory_candidate({"id": 1, "name": "X"}, "   ") is False

    class BadItem:
        def get(self, k, default=None):
            if k == "id":
                raise RuntimeError("bad id")
            return None

    assert av._match_inventory_candidate(BadItem(), "999") is False


def test_resolve_inventory_item_error_and_fallback_paths(clean_db, monkeypatch):
    # name lookup: search_inventory fails, get_inventory_items fails => candidates [] (320-321)
    def fake_read(name, *args, **kwargs):
        if name == "search_inventory":
            raise RuntimeError("no search")
        if name == "get_inventory_items":
            raise RuntimeError("no list")
        return None

    monkeypatch.setattr(av, "_read", fake_read)
    out = av.resolve_inventory_item({"item_name": "Unknown Thing"})
    assert out["ok"] is False
    assert any("not found" in e.lower() for e in out["errors"])

    # single candidate not exact match -> uses it (328)
    def fake_read2(name, *args, **kwargs):
        if name == "search_inventory":
            return [{"id": 5, "item_name": "Coke Zero", "sku": "CZ"}]
        return None

    monkeypatch.setattr(av, "_read", fake_read2)
    out2 = av.resolve_inventory_item({"item_name": "coke"})
    assert out2["ok"] is True
    assert out2["resolved"]["item"]["id"] == 5


def test_check_availability_and_preview_add_pos_item_branches(clean_db, monkeypatch):
    # check_availability: get_rooms_available_between throws (552?) and exception path
    # Force room found but availability read fails
    def fake_read(name, *args, **kwargs):
        if name == "get_room":
            return {"id": 1, "room_number": "101", "base_price": 50}
        if name == "get_room_bookings_in_range":
            return []
        if name == "get_rooms_available_between":
            raise RuntimeError("avail boom")
        return None

    monkeypatch.setattr(av, "_read", fake_read)
    out = av.check_availability({"room_id": 1, "check_in": "2026-02-01", "check_out": "2026-02-02"})
    # should still have a result; the inner except passes
    assert "available_room_ids" not in out.get("resolved", {}) or isinstance(out.get("resolved", {}).get("available_room_ids"), list)

    # preview_add_pos_item branches: negative price (638-639), subtotal exception (646-647), stock sufficient else (630)
    def fake_read2(name, *args, **kwargs):
        if name == "get_reservation":
            return {"id": 10, "status": "Checked-in"}
        if name == "get_inventory_item":
            return {"id": 2, "item_name": "Water", "selling_price": 5.0, "stock_qty": 10}
        if name == "get_setting":
            return "false"
        if name == "calculate_tax":
            raise RuntimeError("tax boom")
        return None

    monkeypatch.setattr(av, "_read", fake_read2)
    # negative price
    bad = av.preview_add_pos_item({"reservation_id": 10, "item_id": 2, "qty": 1, "price": -1})
    assert bad["ok"] is False
    assert any("negative" in e.lower() for e in bad["errors"])

    # subtotal exception via bad qty type that passes earlier? easier force via monkeypatch _money_round to throw once
    def fake_read3(name, *args, **kwargs):
        if name == "get_reservation":
            return {"id": 10, "status": "Checked-in"}
        if name == "get_inventory_item":
            return {"id": 2, "item_name": "Water", "selling_price": 5.0, "stock_qty": 10}
        if name == "get_setting":
            return "false"
        if name == "calculate_tax":
            return {"net": 5, "service": 0, "vat": 0, "city_tax": 0, "gross": 5}
        return None

    monkeypatch.setattr(av, "_read", fake_read3)
    real_money_round = av._money_round
    calls = {"n": 0}
    def flaky_money(v):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("money boom")
        return real_money_round(v)
    monkeypatch.setattr(av, "_money_round", flaky_money)
    out2 = av.preview_add_pos_item({"reservation_id": 10, "item_id": 2, "qty": 1, "price": 5})
    # should not crash; subtotal became None due to exception
    assert out2["preview"].get("estimated_subtotal") is None


def test_preview_complete_walkin_sale_and_create_reservation_branches(clean_db, monkeypatch):
    # lines 742,744 in walkin sale item validation
    def fake_read(name, *args, **kwargs):
        if name == "get_inventory_item":
            return None
        if name == "resolve_barcode":
            return {}
        if name == "search_inventory":
            return []
        if name == "get_inventory_items":
            return []
        return None
    monkeypatch.setattr(av, "_read", fake_read)
    out = av.preview_complete_walkin_sale({
        "items": [{"desc": "", "qty": 1, "price": None}]
    })
    assert out["ok"] is False
    msgs = " ".join(out["errors"])
    assert "desc is required" in msgs
    assert "price is required" in msgs

    # create_reservation missing check_in/check_out (949) and builder missing (984) via monkeypatch
    # 949
    def fake_read2(name, *args, **kwargs):
        if name == "get_room":
            return {"id": 1, "room_number": "101", "base_price": 50}
        if name == "get_room_bookings_in_range":
            return []
        if name == "get_rooms_available_between":
            return [{"id": 1}]
        return None
    monkeypatch.setattr(av, "_read", fake_read2)
    out2 = av.preview_create_reservation({"room_id": 1, "rate": 50, "check_in": "", "check_out": ""})
    assert any("check_in and check_out are required" in e for e in out2["errors"])

    # 984: force builder missing by patching resolver
    import app_core.action_registry as ar
    monkeypatch.setattr(ar, "resolve_callable", lambda ref: None)
    with pytest.raises(RuntimeError):
        av._build_preview_builders()


def test_build_prechecks_schema_candidates_and_policy_branches(clean_db, monkeypatch):
    # 1053-1065 candidate enrichment: use an action type that has those canonical inputs
    # We'll monkeypatch action_registry.canonical_inputs and validate_action_inputs
    import app_core.action_registry as ar

    class FakeInp:
        def __init__(self, name):
            self.name = name
            self.resolved_fallbacks = ()

    fake_inputs = [FakeInp(n) for n in ["reservation_id","desc","item_id","room_id","guest_name","guest_id","rate","check_in","check_out","source","other"]]
    monkeypatch.setattr(ar, "canonical_inputs", lambda action_type: fake_inputs)
    monkeypatch.setattr(ar, "validate_action_inputs", lambda action_type, schema_args: ["bad schema"])
    monkeypatch.setattr(ar, "pick_input", lambda *a, **k: None)
    monkeypatch.setattr(ar, "resolve_resolved_path", lambda *a, **k: None)

    # builder returns preview/resolved with values to pick
    monkeypatch.setitem(av._PREVIEW_BUILDERS, "preview_fake", lambda args: {
        "ok": True, "errors": [], "warnings": [], "checks": [],
        "preview": {
            "reservation_id": 1, "description": "descx", "item_id": 2, "room_id": 3,
            "guest_name": "G", "guest_id": 4, "rate": 5, "check_in": "2026-01-01", "check_out": "2026-01-02", "source": "web",
        },
        "resolved": {"room_id": 30},
    })
    # policy deny (non-preview) -> 1112, and audit log path 1117 when requested
    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "evaluate", lambda **k: {"effect": "deny", "reason": "blocked", "matched_rule_id": "r"})
    logged = {}
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: logged.setdefault("called", True))
    out = av.build_prechecks("preview_fake", {}, ui_context={"audit_policy_decision": True, "message": "m", "intent": "i"})
    # preview_ action should not add hard policy deny error (is_preview_only True) but should append check
    assert any(c["name"] == "action_policy" for c in out["checks"])
    assert logged.get("called") is True
    assert "bad schema" in out["errors"]

    # non-preview deny hits 1112
    monkeypatch.setitem(av._PREVIEW_BUILDERS, "execute_fake", lambda args: {"ok": True, "errors": [], "warnings": [], "checks": [], "preview": {}, "resolved": {}})
    out2 = av.build_prechecks("execute_fake", {}, ui_context={})
    assert any("Policy denied" in e for e in out2["errors"])

    # policy evaluation throws -> 1129-1130
    monkeypatch.setattr(policy_mod, "evaluate", lambda **k: (_ for _ in ()).throw(RuntimeError("pol boom")))
    out3 = av.build_prechecks("execute_fake", {}, ui_context={})
    assert isinstance(out3, dict)

    # generated schema validation throws -> 1085-1086
    monkeypatch.setattr(ar, "canonical_inputs", lambda action_type: (_ for _ in ()).throw(RuntimeError("schema boom")))
    out4 = av.build_prechecks("execute_fake", {}, ui_context={})
    assert isinstance(out4, dict)


def test_normalize_action_args_branches(clean_db, monkeypatch):
    # 1168,1192: _fill_from_aliases / _apply_canonical_default branches
    import app_core.action_registry as ar

    # Craft fake input spec to force alias path 1168 and default path 1192
    class Inp:
        aliases = ("alias_x",)
        normalize_int = True
        has_default = True
        default = "DEF"
        normalize_applies_to = ("execute_add_pos_item",)
        applies_to = ()

    def fake_spec(at, name):
        if name == "item_id":
            return Inp()
        if name == "payment_type":
            return Inp()
        return None

    monkeypatch.setattr(ar, "input_aliases", lambda at, name: ())
    monkeypatch.setattr(ar, "input_spec", fake_spec)
    monkeypatch.setattr(ar, "normalize_aliases", lambda at, name: ())
    monkeypatch.setattr(ar, "canonical_action_name", lambda at: at)
    monkeypatch.setattr(ar, "workflow_phase", lambda at: "execute")

    out = av.normalize_action_args("execute_add_pos_item", {"alias_x": "7"})
    assert out["item_id"] == 7
    # default applied (1192)
    assert out["payment_type"] == "DEF"
