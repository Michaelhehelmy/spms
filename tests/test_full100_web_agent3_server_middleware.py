from __future__ import annotations

import json
import sqlite3
import sys
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps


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
def test_demo_blocked_action_selection_and_exceptions(monkeypatch):
    from ui.web import server
    import app_core.demo as demo_mod

    # 86-87 is_demo_mode raises
    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert server._demo_blocked_action_for_request(_make_request("/settings/x", "POST")) is None

    # make demo mode on
    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)
    # 108 update apply explicit
    assert server._demo_blocked_action_for_request(_make_request("/settings/updates/apply", "POST")) == "update_apply"
    # 117 restore backup
    assert server._demo_blocked_action_for_request(_make_request("/settings/backup/restore-now", "POST")) == "restore_backup"
    # 119 destructive backup delete/clear
    assert server._demo_blocked_action_for_request(_make_request("/settings/backup/delete", "POST")) == "destructive_action"
    # 126 settings delete/clear/reset generic
    assert server._demo_blocked_action_for_request(_make_request("/settings/users/delete", "POST")) == "destructive_action"
    # 132 GET export/download
    assert server._demo_blocked_action_for_request(_make_request("/files/export/report.csv", "GET")) == "export_data"

    # 138-139 demo_guard raises -> allowed False (so action returned)
    def bad_guard(action):
        raise RuntimeError("guard boom")
    monkeypatch.setattr(demo_mod, "demo_guard", bad_guard)
    assert server._demo_blocked_action_for_request(_make_request("/settings/updates/apply", "POST")) == "update_apply"


def test_demo_guard_response_json_and_referer_fallbacks(monkeypatch):
    from ui.web import server
    from fastapi.responses import JSONResponse

    # JSON response when no html accept and no referer
    req = _make_request("/settings/updates/apply", "POST", headers_extra=[("accept", "application/json")])
    # attach session
    req.state.session = {"flashes": [], "csrf": "t"}
    monkeypatch.setattr(deps, "get_session", lambda r: r.state.session)
    monkeypatch.setattr(deps, "add_flash", lambda *a, **k: None)
    monkeypatch.setattr(deps, "save_session", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("save boom")))
    resp = server._demo_guard_response(req, "update_apply")
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 403
    # 201-202 covered by save_session throwing

    # HTML redirect with bad referer (urlsplit throws) -> fallback to action default
    req2 = _make_request("/settings/updates/apply", "POST", headers_extra=[("accept", "text/html"), ("referer", "http://bad[host")])
    req2.state.session = {"flashes": [], "csrf": "t"}
    monkeypatch.setattr(deps, "get_session", lambda r: r.state.session)
    monkeypatch.setattr(deps, "add_flash", lambda *a, **k: None)
    saved = {}
    monkeypatch.setattr(deps, "save_session", lambda resp, sess: saved.setdefault("ok", True))
    resp2 = server._demo_guard_response(req2, "update_apply")
    assert resp2.status_code == 303
    # bad referer parse fails -> falls back to action default target
    assert resp2.headers.get("location") == "/settings?tab=updates"
    assert saved.get("ok") is True

    # Referer path accepted (lines 151-160 happy path inside try) - use same-origin referer
    req3 = _make_request("/settings/updates/apply", "POST", headers_extra=[("accept", "text/html"), ("referer", "http://testserver:80/settings?tab=1")])
    req3.state.session = {"flashes": [], "csrf": "t"}
    resp3 = server._demo_guard_response(req3, "update_apply")
    assert resp3.status_code == 303
    assert resp3.headers.get("location") in ("/settings?tab=1", "/settings?tab=updates")


def test_create_app_startup_and_router_import_fallbacks(web_env, monkeypatch):
    from ui.web import server
    import app_core.demo as demo_mod

    # Make startup do work and hit model_pull / training_data_share exception branches (240-241, 247-248)
    fake_mp = types.ModuleType("app_core.assistant.model_pull")
    fake_mp.start_pull_on_startup = lambda: (_ for _ in ()).throw(RuntimeError("pull boom"))
    fake_tds = types.ModuleType("app_core.assistant.training_data_share")
    fake_tds.start_monthly_upload_on_startup = lambda: (_ for _ in ()).throw(RuntimeError("share boom"))
    monkeypatch.setitem(sys.modules, "app_core.assistant.model_pull", fake_mp)
    monkeypatch.setitem(sys.modules, "app_core.assistant.training_data_share", fake_tds)

    # Force assistant and saas router imports to fail to hit 519-520, 527-528
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "ui.web.routes.assistant":
            raise RuntimeError("assistant missing")
        if name == "ui.web.routes.saas":
            raise RuntimeError("saas missing")
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", fake_import)
    # also ensure modules not cached (monkeypatch restores them after the test,
    # so later apps/imports keep using the same module objects)
    monkeypatch.delitem(sys.modules, "ui.web.routes.assistant", raising=False)
    monkeypatch.delitem(sys.modules, "ui.web.routes.saas", raising=False)

    app = server.create_app(init_db=False, run_startup=True)
    # app created despite failures
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/health")
        assert r.status_code == 200


def test_middleware_tenant_fallback_and_access_guard_exception_paths(web_env, monkeypatch):
    from ui.web import server
    from app_core import tenant

    # tenant.resolve_tenant_from_request missing but resolve_tenant_from_headers exists and works
    orig_req = getattr(tenant, "resolve_tenant_from_request", None)
    orig_hdr = getattr(tenant, "resolve_tenant_from_headers", None)
    try:
        if hasattr(tenant, "resolve_tenant_from_request"):
            monkeypatch.delattr(tenant, "resolve_tenant_from_request", raising=False)
        monkeypatch.setattr(tenant, "resolve_tenant_from_headers", lambda headers: "hdr-tenant", raising=False)

        # cloudflare access guard raises (298-299) -> no block
        monkeypatch.setattr(server, "_cloudflare_access_guard", lambda req: (_ for _ in ()).throw(RuntimeError("boom")))

        app = server.create_app(init_db=False, run_startup=False)
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.get("/health")
            assert r.status_code == 200
    finally:
        # restore tenant attrs if they existed (monkeypatch handles, but be safe)
        pass


def test_middleware_blocked_action_and_csrf_exception_paths(web_env, monkeypatch):
    from ui.web import server
    import app_core.demo as demo_mod

    # Make demo guard block a POST (triggers demo guard response path in middleware) - covers 366-367? maybe 378-389
    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)
    # but we need a request that passes CSRF? easier to let CSRF pass by providing header token
    app = server.create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False) as c:
        # trigger demo block on POST json without proper csrf? send csrf header
        # get csrf from session cookie first
        r0 = c.get("/login")
        # extract csrf cookie
        # use a direct POST to a blocked path with json content type and bad/missing csrf to hit csrf reject path
        r = c.post("/settings/updates/apply", json={"x": 1}, headers={"accept": "application/json"})
        # CSRF reject or demo block depending; either is fine as long as it exercised middleware
        assert r.status_code in (400, 403)

    # Force _demo_blocked_action_for_request to raise to hit 366-367
    monkeypatch.setattr(server, "_demo_blocked_action_for_request", lambda req: (_ for _ in ()).throw(RuntimeError("boom")))
    # Force verify_csrf to raise HTTPException to hit CSRF reject logging/cleanup (378-389, 349-361)
    def bad_verify(request, token):
        raise HTTPException(status_code=403, detail="bad csrf")
    monkeypatch.setattr(deps, "verify_csrf", bad_verify)
    app2 = server.create_app(init_db=False, run_startup=False)
    with TestClient(app2, raise_server_exceptions=False) as c2:
        r2 = c2.post("/somewhere", data={"a": "b"})
        assert r2.status_code in (400, 403, 404)


def test_middleware_http_exception_reraise_and_unhandled_error(web_env, monkeypatch):
    from ui.web import server

    app = server.create_app(init_db=False, run_startup=False)

    @app.get("/boom-http")
    def boom_http():
        raise HTTPException(status_code=418, detail="teapot")

    @app.get("/boom-exc")
    def boom_exc():
        raise RuntimeError("kaboom")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/boom-http")
        assert r.status_code == 418
        r2 = c.get("/boom-exc")
        assert r2.status_code == 500
        body = r2.json()
        assert "error_ref" in body
