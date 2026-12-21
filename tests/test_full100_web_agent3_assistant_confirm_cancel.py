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


def _pending():
    return {
        "id": "act-1",
        "action_id": "act-1",
        "type": "create_note",
        "action_type": "create_note",
        "summary": "Create note",
        "risk": "low",
        "args": {},
        "expires_at_ts": 9999999999,
        "policy": {"effect": "allow"},
        "prechecks": {"ok": True},
    }


def test_confirm_denied_policy_logs_and_json_response(client, monkeypatch):
    # Covers 1013-1014, 1027-1028 (actor lookup/log exception) and denied json path
    from ui.web.routes import assistant as ar

    pending = _pending()
    pending["policy"] = {"effect": "deny", "reason": "nope"}
    token = _set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: pending})
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: dict(pending))

    # force actor/policy logging to throw to hit exception handlers
    monkeypatch.setattr(deps, "current_actor", lambda req: (_ for _ in ()).throw(RuntimeError("actor boom")))
    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log boom")))

    r = client.post("/assistant/action/confirm", json={"action_id": "act-1", "csrf": token}, headers={"accept": "application/json", "x-csrf-token": token})
    assert r.status_code == 200
    b = r.json()
    assert b["ok"] is False
    assert b.get("error")


def test_confirm_exec_success_and_failure_paths(client, monkeypatch):
    # Covers 1069-1070, 1104, 1141, 1143, 1155
    from ui.web.routes import assistant as ar

    pending = _pending()
    token = _set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: pending, "assistant_history": []})
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: dict(pending))
    monkeypatch.setattr(deps, "current_actor", lambda req: (_ for _ in ()).throw(RuntimeError("actor boom")))

    # success with verification/policy in result
    def fake_exec(pending, **kwargs):
        return {"ok": True, "answer": "done", "ui_actions": [{"type": "toast"}], "verification": {"ok": True}, "policy": {"effect": "allow"}, "tools_used": ["x"]}

    monkeypatch.setattr(ar, "_call_execute_pending_action", fake_exec)
    r = client.post("/assistant/action/confirm", json={"action_id": "act-1", "csrf": token}, headers={"accept": "application/json", "x-csrf-token": token})
    assert r.status_code == 200
    b = r.json()
    assert b["ok"] is True
    assert b["result"]["verification"]["ok"] is True
    assert b["result"]["policy"]["effect"] == "allow"
    assert b["policy"]["effect"] == "allow"

    # failure non-terminal? but code sets terminal_failure True when not ok; so 1104 is on non-terminal branch which is hard.
    # To hit 1104 we need ok False but terminal False.
    pending2 = _pending()
    pending2["id"] = "act-2"
    pending2["action_id"] = "act-2"
    token2 = _set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: pending2, "assistant_history": []})
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: dict(pending2))
    def fake_exec_retry(pending, **kwargs):
        return {"ok": False, "terminal": False, "answer": "retry later", "ui_actions": [], "error": "temp"}
    monkeypatch.setattr(ar, "_call_execute_pending_action", fake_exec_retry)
    r2 = client.post("/assistant/action/confirm", json={"action_id": "act-2", "csrf": token2}, headers={"accept": "application/json", "x-csrf-token": token2})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is False
    # pending action should remain (non-terminal) - response may still include pending
    assert "result" in b2


def test_cancel_and_clear_exception_paths(client, monkeypatch):
    # Covers 1236-1237,1251-1252,1257-1258,1284,1322-1323
    from ui.web.routes import assistant as ar

    pending = _pending()
    token = _set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: pending, "assistant_history": []})
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: dict(pending))
    monkeypatch.setattr(deps, "current_actor", lambda req: (_ for _ in ()).throw(RuntimeError("actor boom")))
    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "log_decision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log boom")))
    monkeypatch.setattr(ar, "cancel_pending_action_durable", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("durable cancel boom")))

    r = client.post("/assistant/action/cancel", json={"action_id": "act-1", "csrf": token}, headers={"accept": "application/json", "x-csrf-token": token})
    assert r.status_code == 200
    b = r.json()
    assert b["ok"] is True
    # cancelled_policy may be None but code handles it

    # clear with memory clear throwing (1322-1323)
    token2 = _set_session(client, unlocked=True, extra={"assistant_history": [{"role": "user", "content": "hi"}], "assistant_session_id": "sess-1"})
    import app_core.assistant.memory as mem_mod
    monkeypatch.setattr(mem_mod, "clear_session", lambda sid: (_ for _ in ()).throw(RuntimeError("mem boom")))
    r2 = client.post("/assistant/clear", json={"csrf": token2, "widget": "1"}, headers={"accept": "application/json", "x-csrf-token": token2})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is True
    assert b2["history"] == []
