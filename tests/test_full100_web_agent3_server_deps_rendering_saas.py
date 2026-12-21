from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps, rendering


def _make_request(path="/x?y=1", method="GET", headers_extra=None, cookies=None):
    headers = []
    for k, v in (headers_extra or []):
        headers.append((k.lower().encode(), str(v).encode()))
    if cookies:
        cookie = "; ".join(f"{k}={v}" for k, v in cookies.items())
        headers.append((b"cookie", cookie.encode()))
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
# ---------------- deps.py ----------------

def test_deps_import_fallbacks_for_mode_and_cloudflare(monkeypatch):
    # Hit the import-time except branches (lines 22-23, 26-27) by reload.
    import builtins
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app_core.mode" or (name == "app_core" and fromlist and "mode" in fromlist):
            if level == 0:
                raise ImportError("boom-mode")
        if name == "app_core.cloudflare" or (name == "app_core" and fromlist and "cloudflare" in fromlist):
            if level == 0:
                raise ImportError("boom-cf")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    # also block cached module attribute resolution
    monkeypatch.setitem(sys.modules, "app_core.mode", None)
    monkeypatch.setitem(sys.modules, "app_core.cloudflare", None)
    reloaded = importlib.reload(deps)
    try:
        assert reloaded._app_mode is None
        assert reloaded._cloudflare is None
    finally:
        # restore
        sys.modules.pop("app_core.mode", None)
        sys.modules.pop("app_core.cloudflare", None)
        monkeypatch.setattr(builtins, "__import__", real_import)
        importlib.reload(deps)


def test_enforce_turnstile_form_get_raises_and_token_from_header(monkeypatch):
    # Covers deps.py 550-551 (form.get raises -> token stays "")
    class BadForm:
        def get(self, *_a, **_k):
            raise RuntimeError("bad form")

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
            # token should fall back to header
            assert token == "hdr-token"
            return (True, "ok", {"ok": True})

    monkeypatch.setattr(deps, "_cloudflare", CF)
    req = _make_request(headers_extra=[("CF-Turnstile-Response", "hdr-token")])
    deps.enforce_turnstile(req, form=BadForm(), action="login")


def test_safe_download_path_invalid_kind_raises(web_env, tmp_path, monkeypatch):
    # Covers deps.py 659
    # create a valid file in export dir so we get past name checks? no - kind check comes after name
    with pytest.raises(HTTPException) as ei:
        deps.safe_download_path("nope", "file.txt")
    assert ei.value.status_code == 400


def test_redirect_normalizes_path_without_leading_slash(monkeypatch):
    # Covers deps.py 701 by making urlsplit return a path without leading slash
    import urllib.parse as up

    real = up.urlsplit

    def fake(url, *a, **k):
        r = real(url, *a, **k)
        # Force path to look like it has no leading slash while keeping rest
        if str(url).startswith("/needs-fix"):
            return r._replace(path="needs-fix")
        return r

    monkeypatch.setattr(up, "urlsplit", fake)
    # also need to make sure the function's local import sees our patched version (it imports from urllib.parse)
    resp = deps.redirect("/needs-fix?q=1")
    # the guard requires ref startswith("/") so we pass initial checks; patched path triggers line 701
    assert resp.status_code == 303
    loc = resp.headers.get("location")
    # normalized to /needs-fix...
    assert loc.startswith("/needs-fix")


# ---------------- rendering.py ----------------

def test_rendering_import_fallback_for_cloudflare(monkeypatch):
    # Covers rendering.py 14-15
    import builtins
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app_core.cloudflare" or (name == "app_core" and fromlist and "cloudflare" in fromlist):
            if level == 0:
                raise ImportError("boom-cf")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setitem(sys.modules, "app_core.cloudflare", None)
    reloaded = importlib.reload(rendering)
    try:
        assert reloaded._cloudflare is None
    finally:
        sys.modules.pop("app_core.cloudflare", None)
        monkeypatch.setattr(builtins, "__import__", real_import)
        importlib.reload(rendering)
