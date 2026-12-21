from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer("test-secret", salt="pm-session")


def _make_request(path="/assistant", method="POST", headers_extra=None):
    headers = []
    for k, v in (headers_extra or []):
        headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path.split("?")[0],
        "query_string": path.split("?", 1)[1].encode() if "?" in path else b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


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


def test_set_pending_action_preserves_expires_at_ts_when_durable_save_fails(monkeypatch, web_env):
    # Covers assistant.py line 259 (second expires_at_ts preservation block after durable-save failure)
    from ui.web.routes import assistant as ar

    req = _make_request("/assistant")
    sess = {"assistant_session_id": "sess-1"}
    monkeypatch.setattr(ar.deps, "get_session", lambda request: sess)
    monkeypatch.setattr(ar.deps, "current_actor", lambda request: {"actor": "tester"})

    def fake_save(action, *, actor, source, session_id):
        # Simulate durable save mutating then failing: outer except catches,
        # and the post-try guard must restore expires_at_ts.
        action.pop("expires_at_ts", None)
        action["expires_at"] = "2030-01-01T00:00:00+00:00"
        raise RuntimeError("durable save failed")

    monkeypatch.setattr(ar, "save_pending_action", fake_save)

    got = ar.set_pending_action(req, {"type": "demo_action", "summary": "s"}, ui_context={"page": "x"})
    assert got is not None
    expected = int(datetime.fromisoformat("2030-01-01T00:00:00+00:00").timestamp())
    assert got["expires_at_ts"] == expected
    assert sess[ar.PENDING_ACTION_SESSION_KEY]["expires_at_ts"] == expected


def test_assistant_ask_payload_includes_pending_action_when_pa_not_dict(monkeypatch, web_env, client):
    # Covers assistant.py lines 792-794 (pending_action refreshed when proposed_action is not a dict)
    from ui.web.routes import assistant as ar

    token = _set_session(client, unlocked=False)
    calls = {"n": 0}
    pending = {"action_id": "a1", "type": "x", "summary": "s", "expires_at_ts": 9999999999}

    def fake_get_pending_action(request, *, clear_if_expired=True):
        calls["n"] += 1
        # 1st call: "keep existing pending action" path -> None
        # 2nd call: payload refresh path -> dict, while local pending_action is None
        return None if calls["n"] == 1 else dict(pending)

    monkeypatch.setattr(ar, "get_pending_action", fake_get_pending_action)
    monkeypatch.setattr(ar, "_call_assistant_chat", lambda message, history, ui_context: {
        "ok": True,
        "answer": "hello",
        "intent": "greeting",
        "confidence": 0.9,
        "tools_used": [],
        "source": "test",
        "ui_actions": [],
    })
    # avoid side effects / keep deterministic
    import app_core.assistant.training_data_share as tds

    monkeypatch.setattr(tds, "record_sanitized_interaction", lambda **kw: None)

    resp = client.post("/assistant/ask", data={"message": "hi", "csrf": token}, headers={"accept": "application/json"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert isinstance(body.get("pending_action"), dict)
    assert body["pending_action"]["action_id"] == "a1"
    assert calls["n"] >= 2


def test_assistant_action_confirm_success_refreshes_pending_after(monkeypatch, web_env, client):
    # Covers assistant.py line 1104 (pending_after refreshed after clear on ok/terminal path)
    from ui.web.routes import assistant as ar

    token = _set_session(client, unlocked=True)
    pending = {
        "action_id": "act-123",
        "id": "act-123",
        "type": "update_customer",
        "summary": "Update customer",
        "policy": {"effect": "allow", "requires_confirmation": True},
        "args": {},
    }

    calls = {"n": 0}

    def fake_get_pending(request, *, clear_if_expired=True):
        calls["n"] += 1
        # first call: initial pending lookup; subsequent: after clear
        return dict(pending) if calls["n"] == 1 else None

    monkeypatch.setattr(ar, "get_pending_action", fake_get_pending)
    monkeypatch.setattr(ar, "clear_pending_action", lambda request: None)
    monkeypatch.setattr(ar, "_call_execute_pending_action", lambda *a, **k: {
        "ok": True,
        "answer": "Done",
        "ui_actions": [],
        "tools_used": ["x"],
    })

    resp = client.post(
        "/assistant/action/confirm",
        data={"action_id": "act-123", "csrf": token},
        headers={"accept": "application/json"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body.get("pending_action") is None
    assert calls["n"] >= 2
