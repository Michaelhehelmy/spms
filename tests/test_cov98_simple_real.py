"""Real tests for simple currently uncovered branches."""
from __future__ import annotations

import math
import sqlite3
from collections import namedtuple
from typing import Any

import pytest

from app_core import action_registry
from app_core.assistant import actions
from app_core.commands import ActionContext, ActionError, ActionResult, _bool, _float, _int, _inventory_for, _keys, _minimum, _text


# ── commands ──────────────────────────────────────────────────────────────
def test_action_result_result_and_keys(monkeypatch):
    assert ActionResult(ok=True, status="ok", action="x", data={"a": 1}).result == {"a": 1}
    monkeypatch.setattr(action_registry, "source_keys", lambda action, name: ["a"])
    assert _keys("x", "x", "a", "b") == ("a", "b")
    assert _keys("x", "x", "a") == ("a",)


def test_minimum_text_int_float_bool_inventory(monkeypatch):
    monkeypatch.setattr("app_core.commands._validation", lambda action, name: {"minimum": "nope"})
    assert _minimum("x", "x", 2.5) == 2.5
    monkeypatch.setattr("app_core.commands._validation", lambda action, name: {"minimum": None})
    assert _minimum("x", "x", 3.0) == 3.0
    assert _text(123, field_name="x") == "123"
    assert _text(None, field_name="x", default="d") == "d"
    with pytest.raises(ActionError): _text(" ", field_name="x", required=True)

    with pytest.raises(ActionError): _int(True, field_name="x")
    assert _int(3.0, field_name="x") == 3
    with pytest.raises(ActionError): _int(3.5, field_name="x")
    with pytest.raises(ActionError): _int(math.nan, field_name="x")
    with pytest.raises(ActionError): _int(" ", field_name="x", required=True)
    assert _int(" ", field_name="x", required=False, default=None) is None
    assert _int("+12", field_name="x") == 12
    with pytest.raises(ActionError): _int("1x", field_name="x")
    with pytest.raises(ActionError): _int([], field_name="x")  # type: ignore
    with pytest.raises(ActionError): _int("x", field_name="x", required=True)

    assert _float("1.5", field_name="x") == 1.5
    for bad in ("nope", "nan", "inf", "-inf", float("nan"), float("inf"), [], True):
        with pytest.raises(ActionError): _float(bad, field_name="x")
    for token in ("nope", "maybe", object()):
        with pytest.raises(ActionError): _bool(token)

    assert _inventory_for(None) == {}
    monkeypatch.setattr("app_core.commands.services.get_inventory_item", lambda iid: (_ for _ in ()).throw(RuntimeError("x")))
    assert _inventory_for(1) == {}


# ── assistant actions ─────────────────────────────────────────────────────
def test_action_metadata_unknown_and_scalar_json_row():
    meta = actions.get_action_metadata("propose_nope")
    assert meta["tier"] == "safe_write" and meta["requires_confirmation"] and meta["idempotency_required"]  # type: ignore
    assert meta["audit_action"] == "assistant.propose_nope" and meta["requires_unlock"] is False  # type: ignore
    assert actions.get_action_metadata("get_x")["tier"] == "read"  # type: ignore
    assert actions._float("bad", 3.0) == 3.0 and actions._float(None, 3.0) == 3.0 and actions._float("", 3.0) == 3.0
    assert actions._float("1.2") == 1.2 and actions._float(True, 1.0) == 1.0  # type: ignore
    assert actions._float(object(), 1.0) == 1.0  # type: ignore
    circular: dict[str, Any] = {}; circular["self"] = circular
    assert actions._json_dumps(circular) == "{}"
    assert actions._json_loads("not json", {"x": 1}) == {"x": 1}
    assert actions._json_loads("", [1]) == [1]; assert actions._json_loads(None, []) == []
    assert actions._json_loads({"a": 1}, {}) == {"a": 1}; assert actions._json_loads("[1]", {}) == [1]
    assert actions._pending_row_to_dict({"payload_json": {}, "result_json": {}, "precheck_json": {}}) is not None
    d=actions._pending_row_to_dict({}); assert d is not None
    Point=namedtuple("Point",["a"]); assert actions._row_to_dict(Point(1)) == {"a": 1}
    assert actions._row_to_dict(None) == {}; assert actions._row_to_dict(object()) == {}
    class Keys:
        def keys(self): return ["a"]
    class AsDict:
        def _asdict(self): return {"x": 1}
    assert actions._row_to_dict(AsDict()) == {"x": 1}
    assert actions._num_or_none("bad") is None and actions._num_or_none("1.2") == 1.2 and actions._num_or_none(None) is None


def test_pending_blank_terminal_and_idempotency(clean_db):
    assert actions.get_pending_action("") is None; assert actions.get_pending_action(" ") is None
    assert actions.cancel_pending_action_durable("") == {"ok": False, "status": "invalid", "error": "action_id is required"}
    assert actions.cancel_pending_action_durable("nope")["status"] == "not_found"  # type: ignore
    with pytest.raises(ValueError): actions.save_pending_action(object())  # type: ignore
    saved=actions.save_pending_action({"action_type":"propose_x","args":{},"status":"executed"}); aid=saved["action_id"]
    cancelled=actions.cancel_pending_action_durable(aid); assert cancelled["ok"] is False and cancelled["status"]=="executed"  # type: ignore
    saved2=actions.save_pending_action({"action_type":"propose_x","args":{},"status":"cancelled"}); aid2=saved2["action_id"]; assert actions.cancel_pending_action_durable(aid2)["status"]=="cancelled"  # type: ignore
    assert actions.get_execution_by_idempotency("s","a","") is None
    assert actions.get_execution_by_idempotency("s","a","   ") is None
    r=actions.reserve_idempotency("s","a",""); assert r["ok"] is False and r["reserved"] is False and r["error"]=="idempotency_key is required"  # type: ignore
    r=actions.reserve_idempotency("s","a","   "); assert r["ok"] is False  # type: ignore


# ── web assistant pure + request + pending ────────────────────────────────
def test_json_safe_depth_badkeys_and_parse_fields():
    from ui.web.routes import assistant
    deep: Any = {}
    cur=deep
    for _ in range(12): cur["x"]={}; cur=cur["x"]
    cur["x"]="end"; out=assistant._json_safe_value(deep); assert isinstance(out,str) or out
    class BadKey:
        def __str__(self): raise RuntimeError("x")
    assert assistant._json_safe_value({BadKey(): 1, "ok": 2}) == {"ok": 2}
    class Form:
        def get(self,k): raise RuntimeError("x")
    assert assistant._parse_body_fields(Form(), None, "a") == {}
    assert assistant._parse_body_fields(None, {"a": 1}, "a") == {"a": 1}
    assert assistant._parse_body_fields(None, {}, "a") == {}


async def _json_request(value=None, fail=False):
    class Req:
        headers={"content-type": "application/json"}
        async def json(self):
            if fail: raise RuntimeError("x")
            return value
    return Req()


def test_get_request_data_json_and_fallback(monkeypatch):
    from ui.web.routes import assistant
    import asyncio
    req=asyncio.run(_json_request([1])); form,payload=asyncio.run(assistant._get_request_data(req)); assert payload=={} and form is None
    req=asyncio.run(_json_request(fail=True))
    async def bad_form(r): raise RuntimeError("x")
    monkeypatch.setattr(assistant.deps, "get_form", bad_form)
    form,payload=asyncio.run(assistant._get_request_data(req)); assert form is None and payload=={}


def test_normalize_pending_action_and_session(monkeypatch):
    from ui.web.routes import assistant
    assert assistant._normalize_pending_action(None) is None
    assert assistant._normalize_pending_action("x") is None  # type: ignore
    assert assistant._normalize_pending_action({"status": "denied"}) is None
    assert assistant._normalize_pending_action({"policy": {"effect": "deny"}}) is None
    action=assistant._normalize_pending_action({"id": "i", "type": "x"}); assert action["id"]=="i" and action["args"]=={}  # type: ignore
    # denied create_proposal proposal shape returns None inside normalization fallback if returned denied
    monkeypatch.setattr(assistant, "create_proposal", lambda action_type: {"policy": {"effect": "deny"}}); assert assistant._normalize_pending_action({}) is None
    # session save path: current_actor failure + durable save failure
    sess={}; monkeypatch.setattr(assistant.deps, "get_session", lambda request: sess); monkeypatch.setattr(assistant.deps, "current_actor", lambda request: (_ for _ in ()).throw(RuntimeError("x"))); monkeypatch.setattr(assistant, "save_pending_action", lambda *a,**k: (_ for _ in ()).throw(RuntimeError("x")))
    req=object(); proposed={"id":"x","type":"t","action_id":"x"}; out=assistant.set_pending_action(req,proposed,ui_context={}); assert out is not None and sess[assistant.PENDING_ACTION_SESSION_KEY]["id"]=="x"  # type: ignore