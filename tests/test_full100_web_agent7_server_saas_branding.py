from __future__ import annotations

import secrets
import sqlite3

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer("test-secret", salt="pm-session")


def _make_request(path="/x", method="GET", headers_extra=None):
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


def test_demo_blocked_action_get_download_path_hits_export_branch(monkeypatch):
    # Covers server.py line 132
    from ui.web import server
    import app_core.demo as demo_mod

    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo_mod, "demo_guard", lambda action: (False, "blocked"))
    assert server._demo_blocked_action_for_request(_make_request("/reports/download/file.csv", "GET")) == "export_data"


def test_middleware_logs_and_reraises_http_exception(web_env):
    # Covers server.py lines 395 and 402
    from ui.web.server import create_app

    app = create_app(init_db=False, run_startup=False)

    @app.get("/__boom_http")
    async def boom_http():
        raise HTTPException(status_code=418, detail="teapot")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/__boom_http")
    assert r.status_code == 418
    assert r.json().get("detail") == "teapot"


def test_settings_users_logout_swallows_audit_exception(monkeypatch, web_env, client):
    # Covers settings_branding.py lines 708-709
    token = _set_session(
        client,
        unlocked=True,
        extra={"auth_user": {"id": 7, "username": "bob", "display_name": "Bob", "role": "admin"}},
    )

    def boom(*a, **k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(services._m, "_audit", boom)

    resp = client.post("/settings/users/logout", data={"csrf": token}, follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert resp.headers.get("location") == "/settings/users"


def test_demo_reset_reraises_http_exception_from_csrf(monkeypatch, web_env, client):
    # Covers saas.py line 148
    import app_core.mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)
    _set_session(client, unlocked=True)

    # bad csrf should make verify_csrf raise HTTPException, which endpoint re-raises
    resp = client.post("/api/demo/reset", data={"csrf": "bad-token"})
    assert resp.status_code == 400
    body = resp.json()
    assert "csrf" in str(body.get("detail", "")).lower()
