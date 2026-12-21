from __future__ import annotations

import os
import re
import secrets
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

os.environ.setdefault("PM_WEB_SECRET_KEY", "test-secret")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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
    data_dir = tmp_path

    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", data_dir, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", data_dir, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", data_dir, raising=False)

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
        if not str(services.get_setting("business_name", "") or "").strip():
            services.set_setting("business_name", "Test Property")
    except sqlite3.Error:
        pass
    yield
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
@pytest.fixture
def web_app(web_env):
    from ui.web.server import create_app

    return create_app(init_db=False, run_startup=False)


@pytest.fixture
def client(web_app):
    with TestClient(web_app, raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


def make_session_cookie(unlocked: bool = False, csrf: str | None = None, extra: dict | None = None) -> str:
    data = {"csrf": csrf or secrets.token_urlsafe(24), "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    return _serializer().dumps(data)


def set_session(client: TestClient, unlocked: bool = False, csrf: str | None = None, extra: dict | None = None) -> str:
    token = csrf or secrets.token_urlsafe(24)
    client.cookies.clear()
    client.cookies.set(deps.SESSION_COOKIE, make_session_cookie(unlocked=unlocked, csrf=token, extra=extra))
    return token


def _patch_assistant_base(monkeypatch):
    import ui.web.routes.assistant as ar

    monkeypatch.setattr(
        ar.assistant,
        "get_llm_config",
        lambda: {
            "provider": "auto",
            "response_mode": "talking",
            "local_available": False,
            "enabled": False,
            "external": False,
        },
    )
    monkeypatch.setattr(ar.assistant, "INTENT_LABELS", {"capabilities_help": "Help"}, raising=False)
    monkeypatch.setattr(ar.services, "get_setting", lambda k, d=None: "true" if k == "assistant_require_unlock" else d)
    return ar


def test_assistant_chat_keeps_existing_pending_when_no_new_proposed(client, monkeypatch):
    # Covers ui/web/routes/assistant.py lines 792-794
    ar = _patch_assistant_base(monkeypatch)
    proposed = {
        "id": "pa-keep-1",
        "type": "test_action",
        "summary": "Do thing",
        "args": {"x": 1},
        "resolved": {},
        "preview": {"note": "preview"},
    }

    def first_chat(msg, history=None, ui_context=None):
        return {
            "ok": True,
            "answer": "first",
            "intent": "capabilities_help",
            "confidence": 0.9,
            "tools_used": [],
            "source": "mock",
            "ui_actions": [],
            "proposed_action": dict(proposed),
            "slots": {},
        }

    monkeypatch.setattr(ar.assistant, "chat", first_chat)
    token = set_session(client, unlocked=True)
    r1 = client.post(
        "/assistant/ask",
        data={"csrf": token, "message": "do it", "widget": "1", "ui_context": '{"page":"x"}'},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r1.status_code == 200
    j1 = r1.json()
    assert j1["pending_action"]["id"] == "pa-keep-1"

    # second response has no proposed_action; endpoint should carry forward existing pending_action
    monkeypatch.setattr(
        ar.assistant,
        "chat",
        lambda msg, history=None, ui_context=None: {
            "ok": True,
            "answer": "follow up",
            "intent": "capabilities_help",
            "confidence": 0.5,
            "tools_used": [],
            "source": "mock",
            "ui_actions": [],
            "slots": {},
        },
    )
    r2 = client.post(
        "/assistant/ask",
        data={"csrf": token, "message": "what now", "widget": "1", "ui_context": '{"page":"x"}'},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["answer"] == "follow up"
    # pending_action should still be present from session
    assert isinstance(j2.get("pending_action"), dict)
    assert j2["pending_action"]["id"] == "pa-keep-1"


def test_server_demo_guard_blocks_files_export_get(client, monkeypatch):
    # Covers ui/web/server.py line 132
    import ui.web.server as srv
    from app_core import demo as demo_mod

    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo_mod, "demo_guard", lambda action, **kw: (False, "blocked"))

    r = client.get("/files/export/some-report.csv")
    # should be blocked by demo middleware (403 or redirect/html)
    assert r.status_code in (403, 303, 302)
    # if json body exists, message should mention blocked
    # (for non-html accept may be 403 json)


def test_server_middleware_logs_http_exception(client, monkeypatch):
    # Covers ui/web/server.py lines 395 and 402 (HTTPException path in middleware)
    # GET on a POST-only endpoint triggers a FastAPI/Starlette HTTPException (405).
    r = client.get("/assistant/action/confirm")
    assert r.status_code == 405
    body = r.json()
    assert "detail" in body


def test_saas_demo_reset_bad_csrf_raises_http_exception(client, monkeypatch):
    # Covers ui/web/routes/saas.py line 148
    from app_core import mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)
    # unlocked session but bad csrf
    set_session(client, unlocked=True, csrf="real-token")
    r = client.post(
        "/api/demo/reset",
        data={"csrf": "wrong-token"},
        headers={"Accept": "application/json"},
    )
    # verify_csrf should raise HTTPException; route catches HTTPException and re-raises (line 148)
    assert r.status_code in (400, 403)
