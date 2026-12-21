from __future__ import annotations

import os
import secrets
import sqlite3
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps, rendering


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
    yield {"tmp_path": tmp_path, "export_dir": export_dir, "invoice_dir": invoice_dir}
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _make_request(cookie=None, path="/x?y=1", headers_extra=None):
    headers = []
    if cookie is not None:
        headers.append((b"cookie", f"{deps.SESSION_COOKIE}={cookie}".encode()))
    for k, v in (headers_extra or []):
        headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": "GET",
        "path": path.split("?")[0],
        "query_string": path.split("?", 1)[1].encode() if "?" in path else b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


def _set_session_cookie(client: TestClient, unlocked: bool = False, extra: dict | None = None) -> str:
    token = secrets.token_urlsafe(24)
    client.cookies.clear()
    data = {"csrf": token, "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data))
    return token


# ---- deps.py ----

def test_rate_limit_config_demo_and_invalid_env(monkeypatch):
    monkeypatch.setenv("PM_WEB_UNLOCK_RATE_LIMIT", "bad")
    # invalid int falls back to default
    lim, win = deps.rate_limit_config("unlock")
    assert lim >= 1 and win >= 10

    # demo mode clamps limits
    class Demo:
        @staticmethod
        def is_demo():
            return True

    monkeypatch.setattr(deps, "_app_mode", Demo)
    monkeypatch.setenv("PM_WEB_UNLOCK_RATE_LIMIT", "100")
    monkeypatch.setenv("PM_WEB_SENSITIVE_RATE_LIMIT", "100")
    monkeypatch.setenv("PM_WEB_RECOVERY_RATE_LIMIT", "100")
    assert deps.rate_limit_config("unlock")[0] == 5
    assert deps.rate_limit_config("sensitive")[0] == 10
    assert deps.rate_limit_config("recovery")[0] == 3


def test_rate_limit_config_demo_exception(monkeypatch):
    class Bad:
        @staticmethod
        def is_demo():
            raise RuntimeError("boom")

    monkeypatch.setattr(deps, "_app_mode", Bad)
    lim, _ = deps.rate_limit_config("unlock")
    assert lim >= 1


def test_session_timeout_demo_exception_and_client_ip(monkeypatch):
    # _session_timeout_minutes exception path when demo check raises
    class Bad:
        @staticmethod
        def is_demo():
            raise RuntimeError("boom")

    monkeypatch.setattr(deps, "_app_mode", Bad)
    monkeypatch.setattr(services, "get_setting", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert deps._session_timeout_minutes() == 5

    # _client_ip falls back when request.client access / cloudflare resolve fails
    req = _make_request()
    monkeypatch.setattr(deps, "_cloudflare", type("C", (), {"resolve_client_ip": staticmethod(lambda peer, headers: (_ for _ in ()).throw(RuntimeError("x")))})())
    assert deps._client_ip(req) == "127.0.0.1"

    class BadReq:
        @property
        def client(self):
            raise RuntimeError("no client")
        headers = {}

    assert deps._client_ip(BadReq()) == "unknown"


def test_turnstile_helpers_and_enforce(monkeypatch):
    # disabled/no cloudflare
    monkeypatch.setattr(deps, "_cloudflare", None)
    assert deps.turnstile_enabled() is False
    assert deps.turnstile_site_key() == ""
    deps.enforce_turnstile(_make_request(), form=None, action="login")  # no-op

    # enabled but token missing -> failure
    class CF:
        @staticmethod
        def turnstile_enabled():
            return True

        @staticmethod
        def turnstile_site_key():
            return "site-key"

        @staticmethod
        def resolve_client_ip(peer, headers):
            return peer

        @staticmethod
        def verify_turnstile_token(token, remote_ip=None):
            return (False, "missing", {"ok": False})

    monkeypatch.setattr(deps, "_cloudflare", CF)
    assert deps.turnstile_enabled() is True
    assert deps.turnstile_site_key() == "site-key"

    req = _make_request(headers_extra=[("CF-Turnstile-Response", "header-token")])
    with pytest.raises(HTTPException) as ei:
        deps.enforce_turnstile(req, form={"cf-turnstile-response": None}, action="login")
    assert ei.value.status_code == 400

    # form token success path
    class CFOK(CF):
        @staticmethod
        def verify_turnstile_token(token, remote_ip=None):
            return (True, "ok", {"ok": True})

    monkeypatch.setattr(deps, "_cloudflare", CFOK)
    deps.enforce_turnstile(_make_request(), form={"cf-turnstile-response": "tok"}, action="login")

    # exceptions in enabled/site_key
    class BadCF:
        @staticmethod
        def turnstile_enabled():
            raise RuntimeError("boom")

        @staticmethod
        def turnstile_site_key():
            raise RuntimeError("boom")

    monkeypatch.setattr(deps, "_cloudflare", BadCF)
    assert deps.turnstile_enabled() is False
    assert deps.turnstile_site_key() == ""


def test_safe_download_path_errors_and_redirect_normalization(web_env, monkeypatch):
    # invalid names
    with pytest.raises(HTTPException):
        deps.safe_download_path("export", "../x")
    with pytest.raises(HTTPException):
        deps.safe_download_path("export", "bad/name")
    with pytest.raises(HTTPException):
        deps.safe_download_path("nope", "x.txt")

    # missing file
    with pytest.raises(HTTPException) as ei:
        deps.safe_download_path("export", "missing.txt")
    assert ei.value.status_code == 404

    # iterdir exception -> 404
    monkeypatch.setattr(Path, "iterdir", lambda self: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(HTTPException) as ei2:
        deps.safe_download_path("export", "missing.txt")
    assert ei2.value.status_code == 404

    # redirect normalization
    r = deps.redirect("https://evil.example.com")
    assert r.headers["location"] == "/"
    r2 = deps.redirect("/ok/path?q=1#x")
    assert r2.headers["location"].startswith("/ok/path")
    r3 = deps.redirect("//evil")
    assert r3.headers["location"] == "/"


# ---- rendering.py ----

def test_rendering_context_fallbacks(monkeypatch, web_env):
    # force cloudflare/mode helpers to raise so fallback branches execute
    import ui.web.rendering as r

    monkeypatch.setattr(r, "_cloudflare", type("C", (), {
        "mode": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("x"))),
        "turnstile_enabled": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("x"))),
        "turnstile_site_key": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("x"))),
    })())

    from ui.web.server import create_app
    app = create_app(init_db=False, run_startup=False)
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.get("/")
        assert resp.status_code == 200


# ---- server.py ----
