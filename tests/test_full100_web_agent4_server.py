from __future__ import annotations

import os
import secrets
import sqlite3
import types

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


def test_demo_blocked_action_classifier_branches(monkeypatch):
    # covers server.py lines 108, 119, 132
    from ui.web import server
    from app_core import demo

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo, "demo_guard", lambda action: (False, "blocked"))

    # line 108: POST with "update" and "apply" but not matching earlier explicit paths
    req = _make_request("/weird/update/apply-nowish", method="POST")
    assert server._demo_blocked_action_for_request(req) == "update_apply"

    # line 119: POST destructive action token
    req2 = _make_request("/danger/delete-all", method="POST")
    assert server._demo_blocked_action_for_request(req2) == "destructive_action"

    # line 132: GET /files/export/something
    req3 = _make_request("/files/export/report.csv", method="GET")
    assert server._demo_blocked_action_for_request(req3) == "export_data"


def test_demo_guard_response_referer_redirect(monkeypatch):
    # covers server.py lines 156-158 (and 145-170 context)
    from ui.web import server
    from app_core import demo

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo, "demo_guard", lambda action: (False, "blocked"))
    monkeypatch.setattr(demo, "build_reset_url", lambda: "", raising=False)

    req = _make_request(
        "/settings/backup/restore",
        method="POST",
        headers={
            "accept": "text/html",
            "referer": "http://testserver/settings?tab=backup",
            "host": "testserver",
        },
    )
    resp = server._demo_guard_response(req, "restore_backup")
    assert resp.status_code == 303
    assert resp.headers.get("location") == "/settings?tab=backup"


def test_cloudflare_access_guard_detail_exception(monkeypatch):
    # covers 201-202 (exception when setting request.state.cloudflare_access_email)
    from ui.web import server

    monkeypatch.setattr(
        server.cloudflare,
        "verify_cloudflare_access_request",
        lambda headers: (True, "ok", {"email": "user@example.com"}),
    )

    class BadState:
        def __setattr__(self, name, value):
            raise RuntimeError("nope")

    req = _make_request("/reports", method="GET")
    # Request.state is a property; use a wrapper object with a broken .state
    class ReqWrapper:
        def __init__(self, inner):
            self._inner = inner
            self.headers = inner.headers
            self.url = inner.url
            self.state = BadState()
    res = server._cloudflare_access_guard(ReqWrapper(req))
    assert res is None


def test_create_app_startup_exceptions_and_optional_router_failures(web_env, monkeypatch):
    # covers 240-241, 247-248, 519-520, 527-528
    from ui.web import server
    from fastapi import FastAPI

    # make startup pulls raise
    import app_core.assistant.model_pull as model_pull
    import app_core.assistant.training_data_share as training_data_share

    monkeypatch.setattr(model_pull, "start_pull_on_startup", lambda: (_ for _ in ()).throw(RuntimeError("pull boom")))
    monkeypatch.setattr(training_data_share, "start_monthly_upload_on_startup", lambda: (_ for _ in ()).throw(RuntimeError("share boom")))

    # make assistant and saas router inclusion fail by wrapping include_router
    real_include = FastAPI.include_router
    seen = {"assistant": 0, "saas": 0}

    def flaky_include(self, router, *a, **k):
        name = getattr(router, "prefix", "") or ""
        # assistant router is included; detect by routes containing /assistant
        paths = [getattr(r, "path", "") for r in getattr(router, "routes", [])]
        if any(p.startswith("/assistant") for p in paths) and seen["assistant"] == 0:
            seen["assistant"] += 1
            raise RuntimeError("assistant include boom")
        if any(p.startswith("/api/saas") or p == "/api/demo/reset" for p in paths) and seen["saas"] == 0:
            seen["saas"] += 1
            raise RuntimeError("saas include boom")
        return real_include(self, router, *a, **k)

    monkeypatch.setattr(FastAPI, "include_router", flaky_include)

    # Avoid real db init side effects beyond test env; services.init_db is okay (idempotent) but keep it light
    monkeypatch.setattr(services, "init_db", lambda: None)
    monkeypatch.setattr(services, "set_language", lambda *a, **k: None)

    app = server.create_app(init_db=True, run_startup=True)
    assert app is not None
    # app should still have health endpoint
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/health")
        assert r.status_code == 200


def test_middleware_tenant_and_demo_guard_exceptions(web_env, monkeypatch):
    # covers 273-274, 277-278, 366-367, 395, 402
    from ui.web import server
    from app_core import tenant

    def bad_resolve(request):
        raise RuntimeError("tenant resolve boom")
    monkeypatch.setattr(tenant, "resolve_tenant_from_request", bad_resolve)
    # set_current_tenant_id will still be called with default; make it raise too to hit 277-278
    real_set = tenant.set_current_tenant_id
    def bad_set(tid):
        raise RuntimeError("set boom")
    monkeypatch.setattr(tenant, "set_current_tenant_id", bad_set)

    # also make demo blocked action check raise to hit 366-367
    monkeypatch.setattr(server, "_demo_blocked_action_for_request", lambda req: (_ for _ in ()).throw(RuntimeError("demo boom")))

    monkeypatch.setattr(services, "init_db", lambda: None)
    monkeypatch.setattr(services, "set_language", lambda *a, **k: None)
    app = server.create_app(init_db=False, run_startup=False)

    @app.get("/__boom_http")
    def boom_http():
        raise HTTPException(status_code=418, detail="teapot")

    @app.get("/__boom_exc")
    def boom_exc():
        raise RuntimeError("kaboom")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/__boom_http")
        assert r.status_code == 418
        r2 = c.get("/__boom_exc")
        assert r2.status_code == 500
        body = r2.json()
        assert body["detail"] == "Internal Server Error"
        assert "error_ref" in body


def test_middleware_cleanup_exception_paths(web_env, monkeypatch):
    # covers 301-319, 355-356,360-361,378-379,383-384,388-389,449-450,456-457,466-467,477-478
    from ui.web import server
    from fastapi.responses import JSONResponse
    from app_core import tenant

    # make cleanup helpers throw (save_session is wrapped in try/except in access/demo paths)
    def bad_save(resp, sess):
        raise RuntimeError("save boom")
    monkeypatch.setattr(deps, "save_session", bad_save)

    def bad_reset_actor(token):
        raise RuntimeError("reset actor boom")
    monkeypatch.setattr(services, "reset_current_actor", bad_reset_actor)

    def bad_reset_tenant(token):
        raise RuntimeError("reset tenant boom")
    monkeypatch.setattr(tenant, "reset_current_tenant_id", bad_reset_tenant)

    # make current_actor return something so _actor_token is set
    monkeypatch.setattr(deps, "current_actor", lambda req: {"actor": "a", "actor_user_id": 1, "actor_role": "manager"})
    monkeypatch.setattr(services, "set_current_actor", lambda *a, **k: object())

    # normal tenant set works
    monkeypatch.setattr(tenant, "set_current_tenant_id", lambda tid: object())
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "local-default")
    monkeypatch.setattr(tenant, "resolve_tenant_from_request", lambda req: "local-default")

    monkeypatch.setattr(services, "init_db", lambda: None)
    monkeypatch.setattr(services, "set_language", lambda *a, **k: None)

    # Access-guard blocked branch (301-319) - save_session/reset are guarded in this path
    def guard_block(req):
        return JSONResponse({"detail": "blocked"}, status_code=403)
    monkeypatch.setattr(server, "_cloudflare_access_guard", guard_block)
    app2 = server.create_app(init_db=False, run_startup=False)
    with TestClient(app2, raise_server_exceptions=False) as c2:
        r2 = c2.get("/login")
        assert r2.status_code == 403

    # Demo blocked action path (378-389) with cleanup exceptions
    from app_core import demo
    monkeypatch.setattr(server, "_cloudflare_access_guard", lambda req: None)
    monkeypatch.setattr(server, "_demo_blocked_action_for_request", lambda req: "export_data")
    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    app3 = server.create_app(init_db=False, run_startup=False)
    with TestClient(app3, raise_server_exceptions=False) as c3:
        r3 = c3.get("/files/export/foo.csv", headers={"accept": "application/json"})
        assert r3.status_code == 403

    # Generic exception path hits finally cleanup (456-457,466-467,477-478) and 449-450 is hard;
    # trigger via a route that raises.
    monkeypatch.setattr(server, "_demo_blocked_action_for_request", lambda req: None)
    app4 = server.create_app(init_db=False, run_startup=False)
    @app4.get("/__boom2")
    def boom2():
        raise RuntimeError("boom2")
    with TestClient(app4, raise_server_exceptions=False) as c4:
        r4 = c4.get("/__boom2")
        assert r4.status_code == 500


def test_middleware_csrf_reject_cleanup_exceptions(web_env, monkeypatch):
    # covers 355-356, 360-361 (cleanup after CSRF reject when resets throw)
    from ui.web import server
    from app_core import tenant

    monkeypatch.setattr(services, "init_db", lambda: None)
    monkeypatch.setattr(services, "set_language", lambda *a, **k: None)

    monkeypatch.setattr(deps, "current_actor", lambda req: {"actor": "a", "actor_user_id": 1, "actor_role": "manager"})
    monkeypatch.setattr(services, "set_current_actor", lambda *a, **k: object())
    monkeypatch.setattr(services, "reset_current_actor", lambda token: (_ for _ in ()).throw(RuntimeError("reset actor boom")))
    monkeypatch.setattr(tenant, "set_current_tenant_id", lambda tid: object())
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "local-default")
    monkeypatch.setattr(tenant, "resolve_tenant_from_request", lambda req: "local-default")
    monkeypatch.setattr(tenant, "reset_current_tenant_id", lambda token: (_ for _ in ()).throw(RuntimeError("reset tenant boom")))

    app = server.create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False) as c:
        # POST without csrf -> middleware CSRF reject path; cleanup resets throw but are swallowed
        r = c.post("/guests", data={"x": "1"})
        assert r.status_code in (400, 403)
