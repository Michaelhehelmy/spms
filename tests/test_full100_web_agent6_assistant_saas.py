from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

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
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data), path="/")
    return token


def _make_request():
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/assistant/ask",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    req = Request(scope)
    req.state.session = {"csrf": "tok", "flashes": [], "unlocked": True}
    return req


def test_set_pending_action_parses_expires_at_when_no_ts(monkeypatch):
    # covers assistant.py line 259
    from ui.web.routes import assistant as ar

    def fake_save(action, **kwargs):
        out = dict(action)
        out.pop("expires_at_ts", None)
        out["expires_at"] = "2030-01-01T00:00:00+00:00"
        out["action_id"] = "aid-259"
        out["id"] = "aid-259"
        return out

    monkeypatch.setattr(ar, "save_pending_action", fake_save)
    req = _make_request()
    action = ar.set_pending_action(
        req,
        {"type": "demo", "summary": "demo", "expires_at": "2030-01-01T00:00:00+00:00"},
    )
    assert action is not None
    assert isinstance(action.get("expires_at_ts"), int)
    assert action["expires_at_ts"] > 0


def test_assistant_ask_includes_existing_pending_action_when_no_proposed_action(client, monkeypatch):
    # covers assistant.py lines 792-794
    import ui.web.routes.assistant as ar

    pending = {
        "id": "act-1",
        "action_id": "act-1",
        "type": "demo_action",
        "summary": "Demo pending action",
        "expires_at_ts": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
    }
    token = _set_session(client, unlocked=True, extra={"assistant_pending_action": pending})

    def fake_chat(message, history, ui_context=None):
        return {
            "ok": True,
            "answer": "Hello",
            "intent": "chat",
            "confidence": 0.9,
            "tools_used": [],
            "source": "test",
            "slots": {},
            "ui_actions": [],
            # no proposed_action on purpose
        }

    monkeypatch.setattr(ar, "_call_assistant_chat", fake_chat)

    r = client.post(
        "/assistant/ask",
        data={"message": "hello", "csrf": token, "widget": "1"},
        headers={"accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is True
    # branch 792-794 should copy current pending action into payload
    assert isinstance(body.get("pending_action"), dict)
    assert body["pending_action"].get("action_id") == "act-1"


def test_assistant_action_confirm_success_hits_pending_after(client, monkeypatch):
    # covers assistant.py line 1104
    import ui.web.routes.assistant as ar

    pending = {
        "id": "act-confirm-1",
        "action_id": "act-confirm-1",
        "type": "demo_action",
        "summary": "Confirm me",
        "expires_at_ts": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
        "policy": {"effect": "allow"},
        "args": {},
    }
    token = _set_session(client, unlocked=True, extra={"assistant_pending_action": pending})

    monkeypatch.setattr(
        ar,
        "_call_execute_pending_action",
        lambda *args, **kwargs: {"ok": True, "answer": "done", "ui_actions": [], "tools_used": ["t"]},
    )

    r = client.post(
        "/assistant/action/confirm",
        data={"action_id": "act-confirm-1", "csrf": token, "widget": "1"},
        headers={"accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    # confirm path returns action_result payload shape; success should clear pending
    assert body.get("ok") is True
    assert body.get("pending_action") is None


def test_demo_reset_http_exception_reraises(client, monkeypatch):
    # covers saas.py line 148
    from app_core import demo as demo_mod, mode as mode_mod
    from ui.web import deps as web_deps

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)
    monkeypatch.setattr(demo_mod, "reset_demo_db", lambda seed_db_path=None: {"reset": True})

    # Make verify_csrf raise HTTPException to hit "except HTTPException: raise"
    from fastapi import HTTPException

    def boom(*args, **kwargs):
        raise HTTPException(status_code=403, detail="csrf bad")

    monkeypatch.setattr(web_deps, "verify_csrf", boom)

    token = _set_session(client, unlocked=True)
    r = client.post("/api/demo/reset", data={"csrf": token})
    assert r.status_code == 403
