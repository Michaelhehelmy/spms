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
        if not str(services.get_setting("business_name", "") or "").strip():
            services.set_setting("business_name", "Test Property")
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
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data))
    return token


def test_unlock_setup_password_paths(client, monkeypatch):
    # no password set -> setup flow
    monkeypatch.setattr(services, "has_super_password", lambda: False)
    token = _set_session(client, unlocked=False)

    # mismatch
    r = client.post("/unlock", data={"csrf": token, "next": "/", "password": "a", "confirm_password": "b"})
    assert r.status_code == 303
    assert "unlock" in r.headers["location"]

    # set_super_password raises
    monkeypatch.setattr(services, "set_super_password", lambda pw: (_ for _ in ()).throw(ValueError("bad pw")))
    token = _set_session(client, unlocked=False)
    r = client.post("/unlock", data={"csrf": token, "next": "/", "password": "abc12345", "confirm_password": "abc12345"})
    assert r.status_code == 303

    # password created but unlock fails
    monkeypatch.setattr(services, "set_super_password", lambda pw: None)
    monkeypatch.setattr(deps, "unlock", lambda request, pw: False)
    token = _set_session(client, unlocked=False)
    r = client.post("/unlock", data={"csrf": token, "next": "/", "password": "abc12345", "confirm_password": "abc12345"})
    assert r.status_code == 303

    # success
    monkeypatch.setattr(deps, "unlock", lambda request, pw: True)
    token = _set_session(client, unlocked=False)
    r = client.post("/unlock", data={"csrf": token, "next": "/settings", "password": "abc12345", "confirm_password": "abc12345"})
    assert r.status_code == 303
    assert "settings" in r.headers["location"]


def test_unlock_rate_limit_and_turnstile_error(client, monkeypatch):
    from fastapi import HTTPException

    def boom(*a, **k):
        raise HTTPException(status_code=429, detail="slow down")

    monkeypatch.setattr(deps, "enforce_auth_rate_limit", boom)
    token = _set_session(client, unlocked=False)
    r = client.post("/unlock", data={"csrf": token, "next": "/", "password": "x"})
    assert r.status_code == 303

    # turnstile error path
    monkeypatch.setattr(deps, "enforce_auth_rate_limit", lambda *a, **k: None)
    monkeypatch.setattr(deps, "enforce_turnstile", boom)
    token = _set_session(client, unlocked=False)
    r = client.post("/unlock", data={"csrf": token, "next": "/", "password": "x"})
    assert r.status_code == 303


def test_settings_page_renders_with_assistant_status_exceptions(client, monkeypatch):
    # make assistant status gathering hit exception branches
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "app_core.assistant.training_data_share":
            raise RuntimeError("no share")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    token = _set_session(client, unlocked=True)
    r = client.get("/settings?tab=general")
    assert r.status_code == 200


def test_assistant_bundle_select_and_share_consent_upload(client, monkeypatch):
    token = _set_session(client, unlocked=True)

    # unknown bundle
    r = client.post("/settings/assistant-bundle/select", data={"csrf": token, "bundle_id": "nope"})
    assert r.status_code == 303

    # training share consent - missing consent box
    r = client.post("/settings/training-share/consent", data={"csrf": token, "enabled": "1"})
    assert r.status_code == 303

    # training share consent enable success
    import types, sys

    fake_mod = types.ModuleType("app_core.assistant.training_data_share")

    def set_share_consent(enabled, actor="", consent_text=""):
        return {"enabled": enabled, "actor": actor, "consent_text": consent_text}

    def upload_training_package():
        return {"ok": True, "size_bytes": 123}

    def get_share_status():
        return {"enabled": False}

    fake_mod.set_share_consent = set_share_consent
    fake_mod.upload_training_package = upload_training_package
    fake_mod.get_share_status = get_share_status
    monkeypatch.setitem(sys.modules, "app_core.assistant.training_data_share", fake_mod)

    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/consent", data={"csrf": token, "enabled": "1", "consent": "1", "consent_text": "ok"})
    assert r.status_code == 303

    # disable
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/consent", data={"csrf": token, "enabled": "0"})
    assert r.status_code == 303

    # upload-now success
    token = _set_session(client, unlocked=True)
    # entitlements allow
    fake_ent = types.ModuleType("app_core.entitlements")
    fake_ent.check_limit = lambda *a, **k: {"allowed": True}
    monkeypatch.setitem(sys.modules, "app_core.entitlements", fake_ent)
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303

    # upload-now limit reached
    fake_ent.check_limit = lambda *a, **k: {"allowed": False, "current": 2, "limit": 2}
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303

    # upload-now failure response
    fake_ent.check_limit = lambda *a, **k: {"allowed": True}
    fake_mod.upload_training_package = lambda: {"ok": False, "error": "nope"}
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303


def test_updates_demo_mode_blocked(client, monkeypatch):
    from app_core import demo

    monkeypatch.setattr(demo, "demo_guard", lambda action: (False, "demo"))
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/updates/apply", data={"csrf": token, "confirm": "UPDATE APP"})
    assert r.status_code == 303

    # updates/apply-now blocked in demo mode
    token = _set_session(client, unlocked=True)
    r = client.post("/updates/apply-now", data={"csrf": token})
    assert r.status_code == 303
