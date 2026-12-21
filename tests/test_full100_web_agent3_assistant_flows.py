from __future__ import annotations

import json
import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer("test-secret", salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setenv("PM_WEB_SECRET_KEY", "test-secret")
    test_db = tmp_path / "test.db"
    export_dir = tmp_path / "exports"
    invoice_dir = tmp_path / "invoices"
    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", tmp_path, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", tmp_path, raising=False)
    export_dir.mkdir(parents=True, exist_ok=True)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "analytics").mkdir(parents=True, exist_ok=True)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    services.init_db()
    services.set_super_password("testpass")
    try:
        services.set_setting("branding_configured", "true")
        services.set_setting("business_name", "Test Property")
        services.set_setting("assistant_require_unlock", "false")
    except sqlite3.Error:
        pass
    yield
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
@pytest.fixture
def client(web_env):
    from ui.web.server import create_app

    with TestClient(create_app(init_db=False, run_startup=False), raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


def _set_session(client: TestClient, unlocked: bool = False, extra: dict | None = None) -> str:
    token = secrets.token_urlsafe(24)
    client.cookies.clear()
    data = {"csrf": token, "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data))
    return token


def test_assistant_state_skips_bad_history_and_unlock_required(client, monkeypatch):
    from ui.web.routes import assistant as ar

    # unlock required path (JSON 403)
    monkeypatch.setattr(ar, "_assistant_allowed", lambda req: False)
    r = client.get("/assistant/state", headers={"accept": "application/json"})
    assert r.status_code == 403
    body = r.json()
    assert body["ok"] is False

    # allowed path with bad history entries (covers 425,428)
    monkeypatch.setattr(ar, "_assistant_allowed", lambda req: True)
    token = _set_session(client, unlocked=True, extra={
        "assistant_history": [
            "not-a-dict",
            {"role": "system", "content": "skip"},
            {"role": "user", "content": "hello", "meta": "m", "intent": "x", "source": "s", "tools_used": [1], "ui_actions": [{"type":"n"}], "proposed_action": {"a":1}},
        ]
    })
    r2 = client.get("/assistant/state", headers={"accept": "application/json"})
    assert r2.status_code == 200
    b = r2.json()
    assert b["ok"] is True
    assert len(b["history"]) == 1
    assert b["history"][0]["role"] == "user"


def test_assistant_ask_bad_ui_context_and_actor_exception(client, monkeypatch):
    # Covers 494-495, 530-533
    from ui.web.routes import assistant as ar

    token = _set_session(client, unlocked=True)

    def boom_actor(req):
        raise RuntimeError("no actor")

    monkeypatch.setattr(deps, "current_actor", boom_actor)

    captured = {}

    def fake_chat(message, history=None, ui_context=None):
        captured["ctx"] = ui_context
        return {"ok": True, "answer": "ok", "intent": "x", "confidence": 1.0, "tools_used": [], "source": "llm", "ui_actions": []}

    monkeypatch.setattr(ar, "_call_assistant_chat", fake_chat)

    r = client.post("/assistant/ask", data={"message": "hi", "csrf": token, "ui_context": "{bad json"}, headers={"accept": "application/json"})
    assert r.status_code == 200
    # ui_context parse failure should fall back to None -> chat still called
    assert captured["ctx"] == {} or isinstance(captured["ctx"], dict)


def test_assistant_ask_slot_fill_cancel_and_complete_and_missing(client, monkeypatch):
    # Covers 538-625, 675, 678-679
    from ui.web.routes import assistant as ar

    services.set_setting("assistant_writes_enabled", "true")

    token = _set_session(client, unlocked=True, extra={
        ar.PENDING_WRITE_DRAFT_SESSION_KEY: {"action_type": "create_reservation", "args": {"guest_name": "Jane"}}
    })

    # 1) cancel draft
    r = client.post("/assistant/ask", data={"message": "cancel", "csrf": token}, headers={"accept": "application/json"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["intent"] == "action_cancel"

    # 2) missing slots path: proposal prechecks fail, missing slots remain
    token2 = _set_session(client, unlocked=True, extra={
        ar.PENDING_WRITE_DRAFT_SESSION_KEY: {"action_type": "create_reservation", "args": {"guest_name": "Jane"}}
    })

    def fake_extract(message, history, ui_context=None):
        return {"room_number": "101"}  # still missing other slots

    def fake_proposal(action_type, args, ui_context=None):
        return {"ok": False, "status": "needs_input", "prechecks": {"ok": False}, "policy": {"effect": "allow"}, "summary": "Needs more", "action_type": action_type}

    class Meta:
        @staticmethod
        def get(k, d=None):
            return {"required_slots": ["guest_name", "room_number", "check_in_date"]}

    monkeypatch.setattr("app_core.assistant.engine._extract_write_args", fake_extract)
    monkeypatch.setattr(ar, "create_proposal", fake_proposal)
    # monkeypatch get_action_metadata used inside function (imported locally)
    import app_core.assistant.actions as actions_mod
    monkeypatch.setattr(actions_mod, "get_action_metadata", lambda at: {"required_slots": ["guest_name", "room_number", "check_in_date"]})

    r2 = client.post("/assistant/ask", data={"message": "room 101", "csrf": token2}, headers={"accept": "application/json"})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is False
    assert b2.get("source") == "action_slot_fill"
    assert "still need" in (b2.get("answer") or "").lower()

    # 3) complete proposal path (ok_prop True)
    token3 = _set_session(client, unlocked=True, extra={
        ar.PENDING_WRITE_DRAFT_SESSION_KEY: {"action_type": "create_reservation", "args": {"guest_name": "Jane"}}
    })

    def fake_extract2(message, history, ui_context=None):
        return {"room_number": "101", "check_in_date": "2026-12-01", "check_out_date": "2026-12-03"}

    def good_proposal(action_type, args, ui_context=None):
        return {"ok": True, "status": "proposed", "prechecks": {"ok": True}, "policy": {"effect": "allow"}, "summary": "Create reservation for Jane", "action_type": action_type}

    monkeypatch.setattr("app_core.assistant.engine._extract_write_args", fake_extract2)
    monkeypatch.setattr(ar, "create_proposal", good_proposal)

    r3 = client.post("/assistant/ask", data={"message": "check in 2026-12-01 out 2026-12-03", "csrf": token3}, headers={"accept": "application/json"})
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["ok"] is True
    assert b3.get("needs_confirmation") is True
    assert b3.get("proposed_action") is not None

    # 4) draft present but extraction raises? and also missing list calc raises -> falls back to chat (596-597, 624-625)
    token4 = _set_session(client, unlocked=True, extra={
        ar.PENDING_WRITE_DRAFT_SESSION_KEY: {"action_type": "create_reservation", "args": {}}
    })
    def fake_extract3(message, history, ui_context=None):
        return {"room_number": "101"}
    def bad_proposal(action_type, args, ui_context=None):
        return {"ok": False, "status": "needs_input", "prechecks": {"ok": False}, "policy": {"effect": "allow"}, "summary": "Needs more", "action_type": action_type}
    monkeypatch.setattr("app_core.assistant.engine._extract_write_args", fake_extract3)
    monkeypatch.setattr(ar, "create_proposal", bad_proposal)
    monkeypatch.setattr(actions_mod, "get_action_metadata", lambda at: (_ for _ in ()).throw(RuntimeError("meta boom")))

    def fake_chat(message, history=None, ui_context=None):
        return {"ok": True, "answer": "fallback", "intent": "x", "confidence": 0.5, "tools_used": [], "source": "llm", "ui_actions": []}
    monkeypatch.setattr(ar, "_call_assistant_chat", fake_chat)

    r4 = client.post("/assistant/ask", data={"message": "101", "csrf": token4}, headers={"accept": "application/json"})
    assert r4.status_code == 200
    b4 = r4.json()
    # fell through to chat because missing calc errored -> missing=[]
    assert b4.get("answer") == "fallback"


def test_assistant_ask_error_and_draft_persist_and_json_error_payload(client, monkeypatch):
    # Covers 647, 675, 736-737, 744, 782, 792-794
    from ui.web.routes import assistant as ar

    token = _set_session(client, unlocked=True)

    # chat raises -> non-json path would render; json path returns safe json
    def boom_chat(message, history=None, ui_context=None):
        raise RuntimeError("chat boom")
    monkeypatch.setattr(ar, "_call_assistant_chat", boom_chat)

    r = client.post("/assistant/ask", data={"message": "hi", "csrf": token}, headers={"accept": "application/json"})
    assert r.status_code == 200
    b = r.json()
    assert b["ok"] is False
    assert b["source"] == "error"

    # draft persistence path (675) and needs_confirmation in payload (782) and pending_action echo (792-794)
    token2 = _set_session(client, unlocked=True)

    def chat_with_draft(message, history=None, ui_context=None):
        return {
            "ok": True,
            "answer": "need more",
            "intent": "create_reservation",
            "confidence": 0.8,
            "tools_used": [],
            "source": "action_slot_fill",
            "ui_actions": [],
            "needs_confirmation": False,
            "data": {"write_draft": {"action_type": "create_reservation", "args": {"guest_name": "Jane"}}},
        }
    monkeypatch.setattr(ar, "_call_assistant_chat", chat_with_draft)

    r2 = client.post("/assistant/ask", data={"message": "book jane", "csrf": token2}, headers={"accept": "application/json"})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is True
    assert b2.get("needs_confirmation") is False

    # Also force session save error (736-737) by making get_session return an object whose setitem fails? hard.
    # And force draft persist outer exception (678-679) by making set_pending_write_draft throw.
    token3 = _set_session(client, unlocked=True)
    monkeypatch.setattr(ar, "set_pending_write_draft", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("draft boom")))
    r3 = client.post("/assistant/ask", data={"message": "book jane", "csrf": token3}, headers={"accept": "application/json"})
    assert r3.status_code == 200
