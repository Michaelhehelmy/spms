"""Fixtures: fresh DB + password per test (restructured package)."""

import os
import sqlite3
import sys
from pathlib import Path

# Ensure web session signing key is stable across test collection/import order.
# ui.web.deps initializes its serializer at import time; some non-web tests
# import ui.web modules, so set this early to avoid key mismatches.
os.environ.setdefault("PM_WEB_SECRET_KEY", "test-secret")
# TestClient/E2E use plain http; an ambient PM_WEB_COOKIE_SECURE=1 (e.g. from a
# production-like shell env) makes httpx/browsers drop the Secure session cookie
# on http round-trips, breaking CSRF/flash/pending-action flows. Force it off
# for the test process; tests exercising the secure flag set it via monkeypatch.
os.environ["PM_WEB_COOKIE_SECURE"] = "0"

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from app_core import services, db, paths

# Compatibility aliases for tests that do `import services`/`import db`
sys.modules.setdefault("services", services)
sys.modules.setdefault("db", db)
sys.modules.setdefault("paths", paths)

# Shared helpers live in tests/helpers.py so they can be imported in both
# pytest import modes without relying on the ambiguous top-level `conftest`
# module name (P7-1). Re-exported here for backwards compatibility.
from tests.helpers import (  # noqa: E402
    TEST_PASSWORD,
    count_ledger,
    default_stay,
    future_date,
    get_guest_count,
    make_reservation,
    sum_ledger,
)


@pytest.fixture
def clean_db(tmp_path):
    """Fresh database per test — isolated, seeded, password=testpass.

    Uses a private MonkeyPatch instance so a test calling ``monkeypatch.undo()``
    cannot tear down the DB isolation (previously it restored the real DB path
    mid-test and every later query hit an empty database).
    """
    mp = pytest.MonkeyPatch()
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    test_db = tmp_path / "test.db"
    mp.setattr(db, "DB_PATH", test_db)
    mp.setattr(paths, "DB_PATH", test_db)
    mp.setattr(db, "_conn", None)
    mp.setattr(paths, "DATA_DIR", tmp_path)
    mp.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
    mp.setattr(paths, "INVOICE_DIR", tmp_path / "invoices")
    mp.setattr(services, "EXPORT_DIR", tmp_path / "exports")
    mp.setattr(services, "INVOICE_DIR", tmp_path / "invoices")
    mp.setattr(services, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)

    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")

    services.init_db()
    services.set_super_password("testpass")

    yield

    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    mp.undo()


@pytest.fixture
def unlocked(clean_db):
    """Clean DB + Settings session unlocked."""
    services.unlock_session("testpass")
    yield
    services.lock_session()


@pytest.fixture(autouse=True)
def _restore_global_tool_registry():
    """Restore the shared assistant tool registry after each test.

    Several tests clear or re-register entries on the global REGISTRY directly;
    without restoration a later test sees a half-populated registry (missing
    tools, failing MCP/contract checks) depending on test order.
    """
    saved = None
    try:
        from app_core.assistant import tool_registry

        saved = dict(tool_registry.REGISTRY._handlers)
    except (ImportError, AttributeError):
        saved = None
    yield
    if saved is not None:
        try:
            from app_core.assistant import tool_registry

            tool_registry.REGISTRY._handlers.clear()
            tool_registry.REGISTRY._handlers.update(saved)
        except (ImportError, AttributeError):  # registry may be swapped out by a test
            pass


@pytest.fixture
def tenant_switch():
    """Run code inside another tenant's context.

    Usage: ``with tenant_switch("alpha-camp"): ...``
    """
    from contextlib import contextmanager

    from app_core import tenant as _tenant

    @contextmanager
    def _switch(slug):
        with _tenant.tenant_context(slug):
            yield slug

    return _switch


@pytest.fixture
def two_tenants(clean_db):
    """Provision two isolated tenants and yield their slugs.

    Each tenant gets its own DB file/exports under the test DATA_DIR
    (file-per-tenant, ADR-001). The default control DB stays ``local-default``.
    """
    from app_core import tenant as _tenant

    slugs = ("alpha-camp", "beta-camp")
    for slug in slugs:
        _tenant.provision_tenant_data(slug, name=slug.replace("-", " ").title())
    yield slugs

