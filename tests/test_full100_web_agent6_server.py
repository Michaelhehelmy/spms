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


def _make_request(path="/", method="GET", headers=None):
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    req = Request(scope)
    req.state.session = {"csrf": "tok", "flashes": [], "unlocked": False}
    return req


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
def _set_session(client: TestClient, unlocked: bool = False, extra: dict | None = None) -> str:
    token = secrets.token_urlsafe(24)
    client.cookies.clear()
    data = {"csrf": token, "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data), path="/")
    return token


def test_demo_classifier_post_export_branch(monkeypatch):
    # covers server.py line 132
    from ui.web import server
    from app_core import demo

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo, "demo_guard", lambda action: (False, "blocked"))

    req = _make_request("/reports/export.csv", method="POST")
    assert server._demo_blocked_action_for_request(req) == "export_data"


def test_middleware_http_exception_logs_and_reraises(web_env):
    # covers server.py lines 395,402 (HTTPException caught, logged, re-raised)
    from ui.web.server import create_app

    app = create_app(init_db=False, run_startup=False)

    @app.get("/__boom_http_exc")
    def _boom():
        raise HTTPException(status_code=418, detail="teapot")

    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        r = c.get("/__boom_http_exc")
    # HTTPException should propagate to FastAPI's handler
    assert r.status_code == 418
    assert r.json()["detail"] == "teapot"


class _BreakRequestId:
    def __init__(self, orig):
        self.orig = orig

    def __call__(self, self_hdr, key, value):
        if str(key).lower() == "x-request-id":
            raise RuntimeError("boom-x-request-id")
        return self.orig(self_hdr, key, value)


def test_middleware_csrf_reject_header_set_exception(web_env, monkeypatch):
    # covers 349-350 (exception when setting x-request-id on CSRF reject response)
    from starlette.datastructures import MutableHeaders
    from ui.web.server import create_app

    orig = MutableHeaders.__setitem__
    monkeypatch.setattr(MutableHeaders, "__setitem__", _BreakRequestId(orig))

    app = create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        token = _set_session(c, unlocked=True)
        # POST JSON without x-csrf-token -> CSRF reject path; header set will throw then be swallowed
        r = c.post(
            "/guests/new",
            json={"name": "X"},
            headers={"content-type": "application/json"},
        )
    assert r.status_code in (400, 403)


def test_middleware_demo_guard_header_set_exception(web_env, monkeypatch):
    # covers 378-379 (exception when setting x-request-id on demo guard blocked response)
    from starlette.datastructures import MutableHeaders
    from app_core import demo
    from ui.web.server import create_app

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo, "demo_guard", lambda action: (False, "blocked"))

    orig = MutableHeaders.__setitem__
    monkeypatch.setattr(MutableHeaders, "__setitem__", _BreakRequestId(orig))

    app = create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        token = _set_session(c, unlocked=True)
        # POST to a destructive endpoint in demo mode; demo guard blocks it
        r = c.post(
            "/danger/delete-all",
            data={"csrf": token},
            headers={"accept": "application/json"},
        )
    assert r.status_code == 403
    body = r.json()
    assert body.get("demo_mode") is True


def test_middleware_unhandled_exception_header_set_exception(web_env, monkeypatch):
    # covers 449-450 (exception when setting x-request-id on 500 JSON response)
    from starlette.datastructures import MutableHeaders
    from ui.web.server import create_app

    orig = MutableHeaders.__setitem__
    monkeypatch.setattr(MutableHeaders, "__setitem__", _BreakRequestId(orig))

    app = create_app(init_db=False, run_startup=False)

    @app.get("/__boom_500")
    def _boom():
        raise RuntimeError("kaboom")

    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        r = c.get("/__boom_500")
    assert r.status_code == 500
    body = r.json()
    assert body.get("detail") == "Internal Server Error"


def test_middleware_normal_response_header_set_exception(web_env, monkeypatch):
    # covers 477-478 (exception when setting x-request-id on normal response)
    from starlette.datastructures import MutableHeaders
    from ui.web.server import create_app

    orig = MutableHeaders.__setitem__
    monkeypatch.setattr(MutableHeaders, "__setitem__", _BreakRequestId(orig))

    app = create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        r = c.get("/login")
    # response should still be returned despite header-set failure (status may be 200/404 depending on route)
    assert r.status_code in (200, 302, 303, 404)
