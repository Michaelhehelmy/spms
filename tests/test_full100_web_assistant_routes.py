from __future__ import annotations

import os
import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer(os.environ["PM_WEB_SECRET_KEY"], salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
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


def test_assistant_page_loads(client):
    _set_session(client, unlocked=True)
    r = client.get("/assistant")
    assert r.status_code == 200
    assert "Assistant" in r.text


def test_assistant_chat_mocked(client, monkeypatch):
    token = _set_session(client, unlocked=True)

    def fake_chat(message, history, ui_context=None):
        return {
            "ok": True,
            "reply": "hello",
            "intent": "greeting",
            "needs_confirmation": False,
            "confidence": 0.9,
            "data": {"rows": []},
        }

    monkeypatch.setattr("ui.web.routes.assistant._call_assistant_chat", fake_chat)
    r = client.post("/assistant/ask", data={"csrf": token, "message": "hello"})
    assert r.status_code in (200, 303)


def test_assistant_chat_json_response(client, monkeypatch):
    token = _set_session(client, unlocked=True)

    def fake_chat(message, history, ui_context=None):
        return {"ok": True, "reply": "ok-json", "intent": "x", "needs_confirmation": False, "confidence": 1.0}

    monkeypatch.setattr("ui.web.routes.assistant._call_assistant_chat", fake_chat)
    r = client.post("/assistant/ask?format=json", data={"csrf": token, "message": "hello"})
    assert r.status_code in (200, 303)
    if r.status_code == 200:
        body = r.json()
        assert body["ok"] is True
        assert "reply" in body


def test_assistant_confirm_cancel_no_pending(client):
    token = _set_session(client, unlocked=True)
    r = client.post("/assistant/action/confirm", data={"csrf": token, "action_id": "missing"})
    assert r.status_code in (200, 303)
    r2 = client.post("/assistant/action/cancel", data={"csrf": token, "action_id": "missing"})
    assert r2.status_code in (200, 303)


def test_assistant_clear_history(client):
    token = _set_session(client, unlocked=True)
    r = client.post("/assistant/clear", data={"csrf": token})
    assert r.status_code in (200, 303)
