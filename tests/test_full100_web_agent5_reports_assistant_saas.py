from __future__ import annotations

import io
import json
import secrets
import sqlite3
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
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
    yield {"tmp_path": tmp_path}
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


def _make_request(path="/", method="POST", headers=None):
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path.split("?")[0],
        "query_string": path.split("?", 1)[1].encode() if "?" in path else b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


# ---------------- reports_analytics.py (41,46-55) ----------------

def test_reports_page_r2_tenant_prefix_listing(client, monkeypatch):
    import app_core.storage as storage
    import app_core.tenant as tenant

    class FakeStorage:
        def list(self, prefix):
            # Return keys for both exports and invoices tenant prefixes
            if prefix.endswith("exports/"):
                return [f"{prefix}report-a.csv", f"{prefix}report-a.csv", f"{prefix}report-b.csv"]
            if prefix.endswith("invoices/"):
                return [f"{prefix}inv-1.txt", f"{prefix}inv-1.txt"]
            return []

    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")
    monkeypatch.setattr(storage, "get_storage", lambda: FakeStorage())
    monkeypatch.setattr(storage, "_normalize_key", lambda v: str(v or "default").strip().lower())
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "AcmeCo")
    monkeypatch.setattr(tenant, "DEFAULT_TENANT_ID", "default")

    token = _set_session(client, unlocked=True)
    r = client.get("/reports?tab=downloads")
    assert r.status_code == 200
    # names from fake storage should appear
    assert "report-a.csv" in r.text
    assert "inv-1.txt" in r.text


# ---------------- assistant.py (259,744,792-794,1038-1039,1048,1104) ----------------

def test_set_pending_action_persists_parseable_expires_at(monkeypatch):
    # Covers line 259 (parseable expires_at -> expires_at_ts set after durable save)
    from ui.web.routes import assistant as ar

    def fake_save(action, **kwargs):
        out = dict(action)
        out.pop("expires_at_ts", None)
        out["expires_at"] = "2030-01-01T00:00:00+00:00"
        out["action_id"] = "aid-259"
        return out

    monkeypatch.setattr(ar, "save_pending_action", fake_save)
    req = _make_request("/assistant")
    req.state.session = {"csrf": "t", "flashes": []}
    res = ar.set_pending_action(req, {"type": "x", "id": "x1"})
    assert res is not None
    assert isinstance(res.get("expires_at_ts"), int)
    assert res["expires_at_ts"] > 0


def test_assistant_ask_json_error_payload(client, monkeypatch):
    # Covers line 744
    from ui.web.routes import assistant as ar

    def fake_ask(_message, history_for_chat=None, chat_ctx=None):
        return {
            "ok": False,
            "answer": "boom",
            "intent": "danger",
            "confidence": 0.1,
            "tools_used": ["x"],
            "source": "error",
            "slots": {"k": "v"},
            "ui_actions": [{"type": "noop"}],
        }

    monkeypatch.setattr(ar, "_call_assistant_chat", fake_ask)
    token = _set_session(client, unlocked=True)
    r = client.post("/assistant/ask", data={"csrf": token, "message": "hello"}, headers={"accept": "application/json"})
    assert r.status_code == 200
    body = r.json()
    # Safe payload returned (line 744 path)
    assert body["ok"] is False
    assert body["source"] == "error"
    assert body["intent"] == "error"
    assert body["tools_used"] == []


def test_assistant_ask_json_includes_pending_action_when_no_proposed(client, monkeypatch):
    # Covers lines 792-794
    from ui.web.routes import assistant as ar

    def fake_ask(_message, history_for_chat=None, chat_ctx=None):
        return {
            "ok": True,
            "answer": "ok",
            "intent": "general",
            "confidence": 0.9,
            "tools_used": [],
            "source": "test",
            "slots": {},
            "ui_actions": [],
        }

    monkeypatch.setattr(ar, "_call_assistant_chat", fake_ask)
    token = _set_session(
        client,
        unlocked=True,
        extra={
            "assistant_pending_action": {
                "id": "p1",
                "action_id": "p1",
                "type": "demo",
                "summary": "Pending",
                "created_at_ts": int(datetime.now(timezone.utc).timestamp()),
                "expires_at_ts": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
            }
        },
    )
    r = client.post("/assistant/ask", data={"csrf": token, "message": "status?"}, headers={"accept": "application/json"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("pending_action", {}).get("id") == "p1"


def test_assistant_confirm_deny_non_json_returns_partial(client, monkeypatch):
    # Covers 1038-1039,1048
    from ui.web.routes import assistant as ar

    pending = {
        "id": "deny1",
        "action_id": "deny1",
        "type": "danger",
        "summary": "Do dangerous thing",
        "created_at_ts": int(datetime.now(timezone.utc).timestamp()),
        "expires_at_ts": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
        "policy": {"effect": "deny", "reason": "nope"},
        "args": {},
    }
    token = _set_session(client, unlocked=True, extra={"assistant_pending_action": pending})
    # Non-JSON (no accept json, no x-requested-with) -> should hit flash/ctx/htmx_partial_or_redirect
    r = client.post("/assistant/action/confirm", data={"csrf": token, "action_id": "deny1", "decision": "confirm"})
    # htmx_partial_or_redirect returns 200 partial or 303 redirect depending; accept not json
    assert r.status_code in (200, 303)


def test_assistant_confirm_success_clears_pending(client, monkeypatch):
    # Covers 1104
    from ui.web.routes import assistant as ar

    pending = {
        "id": "ok1",
        "action_id": "ok1",
        "type": "noop",
        "summary": "Safe action",
        "created_at_ts": int(datetime.now(timezone.utc).timestamp()),
        "expires_at_ts": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
        "policy": {"effect": "allow"},
        "args": {},
    }

    # Patch execute_pending_action used inside assistant module
    monkeypatch.setattr(ar, "execute_pending_action", lambda *a, **k: {"ok": True, "answer": "done", "ui_actions": []})
    token = _set_session(client, unlocked=True, extra={"assistant_pending_action": pending})
    r = client.post(
        "/assistant/action/confirm",
        data={"csrf": token, "action_id": "ok1", "decision": "confirm"},
        headers={"accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is True
    # pending should be cleared
    assert body.get("pending_action") is None


# ---------------- saas.py (87-90, 148) ----------------

def test_tenant_admin_upsert_json_http_exception_and_generic_exception(client, monkeypatch):
    # Covers 87-88 and 89-90 (form-branch exception handlers in /api/saas/tenants)
    from ui.web.routes import saas as saas_route
    from app_core import mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)

    # Generic exception from get_form() -> payload becomes {} -> 400 tenant_key required (covers 89-90)
    async def boom_form(request):
        raise RuntimeError("bad form")

    monkeypatch.setattr(deps, "get_form", boom_form)
    token = _set_session(client, unlocked=True)
    r = client.post("/api/saas/tenants", data={"csrf": token, "foo": "bar"})
    assert r.status_code == 400
    assert "tenant_key" in (r.text or "")

    # HTTPException from get_form() should be re-raised (covers 87-88)
    async def http_boom_form(request):
        raise HTTPException(status_code=418, detail="teapot")

    monkeypatch.setattr(deps, "get_form", http_boom_form)
    token = _set_session(client, unlocked=True)
    r = client.post("/api/saas/tenants", data={"csrf": token})
    assert r.status_code == 418


def test_demo_reset_http_exception_reraise(client, monkeypatch):
    # Covers 148
    from app_core import mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)
    # Cause deps.verify_csrf to raise HTTPException
    monkeypatch.setattr(deps, "verify_csrf", lambda request, token: (_ for _ in ()).throw(HTTPException(status_code=403, detail="csrf bad")))

    token = _set_session(client, unlocked=True)
    r = client.post("/api/demo/reset", data={"csrf": token})
    assert r.status_code == 403
