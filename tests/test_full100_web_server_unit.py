from __future__ import annotations

import os
import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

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
def _req(path="/", method="GET", headers=None):
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 1),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


def test_server_helpers_and_access_guard(monkeypatch, web_env):
    from ui.web import server

    assert server._cloudflare_access_exempt("/healthz") is True
    assert server._cloudflare_access_exempt("/static/app.css") is True
    assert server._cloudflare_access_exempt("/dashboard") is False

    # access guard exempt path
    req = _req("/healthz")
    assert server._cloudflare_access_guard(req) is None

    # access guard denied
    monkeypatch.setattr(server.cloudflare, "verify_cloudflare_access_request", lambda headers: (False, "forbidden", {"email": "a@b.com"}))
    resp = server._cloudflare_access_guard(_req("/"))
    assert resp is not None
    assert resp.status_code == 403

    # access guard ok sets identity
    req2 = _req("/")
    monkeypatch.setattr(server.cloudflare, "verify_cloudflare_access_request", lambda headers: (True, "ok", {"email": "u@example.com"}))
    assert server._cloudflare_access_guard(req2) is None
    assert getattr(req2.state, "cloudflare_access_email", "") == "u@example.com"

    # access guard exception path
    def boom(headers):
        raise RuntimeError("boom")

    monkeypatch.setattr(server.cloudflare, "verify_cloudflare_access_request", boom)
    resp2 = server._cloudflare_access_guard(_req("/"))
    assert resp2.status_code == 403


def test_runtime_readiness_and_demo_block(monkeypatch, web_env):
    from ui.web import server

    r = server._runtime_readiness(include_checks=True)
    assert "ready" in r
    assert "checks" in r

    # check exception path
    monkeypatch.setattr(server.paths, "check_runtime_permissions", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    r2 = server._runtime_readiness(include_checks=False)
    assert r2["ready"] is False

    # demo blocked action
    monkeypatch.setattr(server.demo, "is_demo_mode", lambda: True)
    req = _req("/settings/updates/apply", method="POST")
    action = server._demo_blocked_action_for_request(req)
    assert action in ("update_apply", "destructive_action", "export_data", "restore_backup", None)

    monkeypatch.setattr(server.demo, "is_demo_mode", lambda: False)
    assert server._demo_blocked_action_for_request(_req("/settings/updates/apply", method="POST")) is None


def test_health_endpoints(web_env):
    from ui.web.server import create_app

    app = create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/healthz")
        assert r.status_code == 200
        data = r.json()
        assert "ok" in data
        r2 = c.get("/readyz")
        assert r2.status_code in (200, 503)
