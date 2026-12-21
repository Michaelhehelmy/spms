from __future__ import annotations

import os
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
    yield {"export_dir": export_dir, "invoice_dir": invoice_dir}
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


def test_safe_download_path_rejects_bad_name(web_env):
    # covers deps.py line 659 (regex/name validation reject)
    with pytest.raises(HTTPException) as ei:
        deps.safe_download_path("export", "bad name!.txt")
    assert ei.value.status_code == 400
    assert ei.value.detail == "Invalid file"

    with pytest.raises(HTTPException) as ei2:
        deps.safe_download_path("export", "-startsbad.txt")
    assert ei2.value.status_code == 400


def test_rendering_mode_exception_fallback(web_env, monkeypatch):
    # covers rendering.py lines 87-89
    from app_core import mode
    from ui.web import rendering
    from ui.web.server import create_app
    from starlette.requests import Request

    monkeypatch.setattr(mode, "get_mode", lambda: (_ for _ in ()).throw(RuntimeError("mode broken")))
    monkeypatch.setattr(mode, "is_demo", lambda: (_ for _ in ()).throw(RuntimeError("demo broken")))

    app = create_app(init_db=False, run_startup=False)
    scope = {
        "type": "http", "method": "GET", "path": "/", "query_string": b"",
        "headers": [], "client": ("127.0.0.1", 1), "scheme": "http", "server": ("testserver", 80),
        "app": app,
    }
    req = Request(scope)
    req.state.session = {"csrf": "t", "flashes": [], "unlocked": False}
    resp = rendering.render(req, "errors/500.html", {"title": "Error", "error_hint": "x", "error_ref": "r1"})
    assert resp.status_code == 200
    assert len(resp.body) > 0


def test_saas_tenant_provision_http_exception_reraise(client, monkeypatch):
    # covers saas.py line 88 (HTTPException re-raise)
    from app_core import mode

    monkeypatch.setattr(mode, "is_cloud", lambda: True)
    monkeypatch.setattr(mode, "is_demo", lambda: False)
    csrf = _set_session(client, unlocked=True)

    # Force deps.verify_csrf to raise HTTPException inside the route -> should be re-raised (line 88)
    def bad_verify(request, token):
        raise HTTPException(status_code=418, detail="teapot")

    monkeypatch.setattr(deps, "verify_csrf", bad_verify)
    r = client.post("/api/saas/tenants/provision", data={"csrf": csrf, "tenant_key": "t1"})
    assert r.status_code == 418


def test_saas_demo_reset_http_exception_reraise(client, monkeypatch):
    # covers saas.py line 148 (HTTPException re-raise)
    from app_core import mode

    monkeypatch.setattr(mode, "is_demo", lambda: True)
    csrf = _set_session(client, unlocked=True)

    def bad_verify(request, token):
        raise HTTPException(status_code=418, detail="teapot")

    monkeypatch.setattr(deps, "verify_csrf", bad_verify)
    r = client.post("/api/demo/reset", data={"csrf": csrf})
    assert r.status_code == 418
