"""Web UI test fixtures (isolated DB + TestClient helpers)."""

from __future__ import annotations

import os
import re
import secrets
import sqlite3
import sys
from pathlib import Path

# Must be set before importing ui.web.deps so the serializer secret is deterministic.
os.environ.setdefault("PM_WEB_SECRET_KEY", "test-secret")
# Plain-http TestClient must round-trip the session cookie; never inherit an
# ambient PM_WEB_COOKIE_SECURE=1 (see tests/conftest.py). Secure-flag behavior
# is covered by tests that monkeypatch this env explicitly.
os.environ["PM_WEB_COOKIE_SECURE"] = "0"

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _reset_test_state():
    """Reset critical module-level state between tests to prevent isolation failures."""
    # Clear rate-limit buckets
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:
        pass
    # Reset session state
    try:
        services._session.clear()
    except (AttributeError, TypeError):
        pass
    # Reset language to default
    try:
        services.set_language("en")
    except Exception:
        pass
    # Clear any setting changes that might leak between tests
    try:
        current_branding = services.get_setting("business_name", "")
        if current_branding and current_branding != "Test Property":
            services.set_setting("business_name", "Test Property")
    except (sqlite3.Error, AttributeError):
        pass
    # Reset any tenant state that might leak
    try:
        from app_core import tenant
        if hasattr(tenant, "_tenant_cache"):
            tenant._tenant_cache = {}
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _test_isolation(request):
    """Reset module-level state before each test to prevent isolation failures."""
    _reset_test_state()
    yield
    _reset_test_state()


def _serializer():
    return URLSafeSerializer(os.environ["PM_WEB_SECRET_KEY"], salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    """Isolated DB/paths for web tests (no module-level app DB state)."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    test_db = tmp_path / "test.db"
    export_dir = tmp_path / "exports"
    invoice_dir = tmp_path / "invoices"
    data_dir = tmp_path

    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", data_dir, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", data_dir, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", data_dir, raising=False)
    # The facade re-exports copies; internal helpers read the monolith globals,
    # so patch the module that actually resolves invoice/export paths.
    try:
        from app_core.services import _monolith as _mono

        monkeypatch.setattr(_mono, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(_mono, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(_mono, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
        monkeypatch.setattr(_mono, "DATA_DIR", data_dir, raising=False)
    except Exception:
        pass

    export_dir.mkdir(parents=True, exist_ok=True)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "analytics").mkdir(parents=True, exist_ok=True)

    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    # Reset in-process web auth rate-limit buckets for deterministic tests.
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    services.init_db()
    try:
        from app_core import metrics as _metrics

        _metrics.reset_for_tests()
    except Exception:
        pass
    try:
        from app_core import storage as _storage_mod

        _storage_mod.reset_storage_for_tests()
    except Exception:
        pass
    services.set_super_password("testpass")
    # Keep dashboard accessible in most web tests; setup-wizard behavior is covered separately.
    try:
        services.set_setting("branding_configured", "true")
        if not str(services.get_setting("business_name", "") or "").strip():
            services.set_setting("business_name", "Test Property")
    except sqlite3.Error:
        pass
    yield {
        "tmp_path": tmp_path,
        "db_path": test_db,
        "export_dir": export_dir,
        "invoice_dir": invoice_dir,
    }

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
def web_app(web_env):
    from ui.web.server import create_app

    return create_app(init_db=False, run_startup=False)


@pytest.fixture
def client(web_app):
    with TestClient(web_app, raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


@pytest.fixture
def route_inventory(web_app):
    """Every (method, path) served by the app, excluding HEAD/OPTIONS.

    Drives the authorization and CSRF matrices: a new route fails the matrix
    until it is classified in the explicit policy tables.
    """
    inventory: list[tuple[str, str]] = []
    for route in web_app.routes:
        path = str(getattr(route, "path", "") or "")
        if not path.startswith("/"):
            continue
        for method in sorted(getattr(route, "methods", None) or []):
            if method in ("HEAD", "OPTIONS"):
                continue
            inventory.append((method, path))
    return sorted(set(inventory))


def get_csrf(html: str) -> str | None:
    m = re.search(r'name=["\']csrf["\']\s+value=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m = re.search(r'value=["\']([^"\']+)["\']\s+name=["\']csrf["\']', html)
    return m.group(1) if m else None


def make_session_cookie(unlocked: bool = False, csrf: str | None = None, extra: dict | None = None) -> str:
    data = {"csrf": csrf or secrets.token_urlsafe(24), "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    return _serializer().dumps(data)


def set_session(client: TestClient, unlocked: bool = False, csrf: str | None = None, extra: dict | None = None) -> str:
    token = csrf or secrets.token_urlsafe(24)
    # Avoid duplicate pm_session cookies (path/domain variants) causing httpx CookieConflict.
    client.cookies.clear()
    client.cookies.set(deps.SESSION_COOKIE, make_session_cookie(unlocked=unlocked, csrf=token, extra=extra))
    return token
