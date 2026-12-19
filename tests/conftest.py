"""Fixtures: fresh DB + password per test (restructured package)."""

import os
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

TEST_PASSWORD = "e2e-pass-123"

# Compatibility aliases for tests that do `import services`/`import db`
sys.modules.setdefault("services", services)
sys.modules.setdefault("db", db)
sys.modules.setdefault("paths", paths)

from datetime import timedelta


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
    except Exception:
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
    except Exception:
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
    except Exception:
        saved = None
    yield
    if saved is not None:
        try:
            from app_core.assistant import tool_registry

            tool_registry.REGISTRY._handlers.clear()
            tool_registry.REGISTRY._handlers.update(saved)
        except Exception:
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


# ─────────────────────────────────────────────────────────────────────────
# Helper constructors
# ─────────────────────────────────────────────────────────────────────────


def make_reservation(
    rate=100.0, ci="2026-12-01", co="2026-12-03", room_id=1, guest="Test Guest", deposit=0.0, source="Direct"
):
    """Create a reservation with sensible defaults. Room 1 = seed room 101."""
    return services.create_reservation(guest, source, room_id, None, rate, ci, co, deposit)


def count_ledger(entry_type=None, ref_type=None):
    q = "SELECT COUNT(*) FROM general_ledger WHERE 1=1"
    p = []
    if entry_type:
        q += " AND entry_type=?"
        p.append(entry_type)
    if ref_type:
        q += " AND ref_type=?"
        p.append(ref_type)
    return db.connect().execute(q, p).fetchone()[0]


def sum_ledger(column, entry_type=None):
    q = f"SELECT COALESCE(SUM({column}), 0) FROM general_ledger"
    p = []
    if entry_type:
        q += " WHERE entry_type=?"
        p.append(entry_type)
    return db.connect().execute(q, p).fetchone()[0]


def get_guest_count():
    return db.connect().execute("SELECT COUNT(*) FROM guests").fetchone()[0]

