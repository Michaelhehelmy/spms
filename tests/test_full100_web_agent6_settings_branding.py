from __future__ import annotations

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


def test_settings_page_latest_eval_exception_and_training_datasets_exception(client, monkeypatch):
    # covers 196-197 (latest_eval raises -> ev=None) and 227-228 (training datasets listing raises)
    import app_core.assistant.bundles as bundles
    import app_core.assistant.model_ops as model_ops
    import app_core.assistant.policy as policy
    import app_core.assistant.training as training
    import app_core.assistant.training_data_share as tds

    monkeypatch.setattr(tds, "get_share_status", lambda: {"enabled": False})
    monkeypatch.setattr(bundles, "list_bundles", lambda: [])
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "spms_default")
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "installed": True, "selectable": True, "status": "ready"}])
    monkeypatch.setattr(model_ops, "latest_eval", lambda mid: (_ for _ in ()).throw(RuntimeError("eval-boom")))
    monkeypatch.setattr(model_ops, "list_jobs", lambda limit=10: [])
    monkeypatch.setattr(policy, "list_policy_audit", lambda limit=20: [])
    monkeypatch.setattr(training, "list_sanitized_datasets", lambda limit=10: (_ for _ in ()).throw(RuntimeError("ds-boom")))

    services.set_setting("assistant_eval_gate_enabled", "true")
    services.set_setting("assistant_eval_pass_threshold", "1.0")

    _set_session(client, unlocked=True)
    r = client.get("/settings?tab=general")
    assert r.status_code == 200
    assert "Settings" in r.text or "Branding" in r.text


def test_settings_users_logout_audit_exception(client, monkeypatch):
    # covers 708-709 (audit exception swallowed)
    token = _set_session(client, unlocked=True, extra={"user": {"id": 1, "username": "admin", "role": "admin"}})

    # make audit raise
    class _M:
        @staticmethod
        def _audit(*args, **kwargs):
            raise RuntimeError("audit-boom")

    monkeypatch.setattr(services, "_m", _M())

    r = client.post("/settings/users/logout", data={"csrf": token})
    # should redirect back to settings/users even if audit fails
    assert r.status_code in (302, 303)
    assert "/settings/users" in (r.headers.get("location") or "")
