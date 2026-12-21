"""Per-step DB migration upgrade tests (issue #150, Phase 6.1; SCHEMA_VERSION=31).

Approach / feasibility notes (inspected ``src/app_core/db.py``):
- ``db.migrate()`` takes no target-version argument and always upgrades to
  ``SCHEMA_VERSION`` (or creates a fresh DB at ``SCHEMA_VERSION``). There is
  no public stepwise API.
- The individual steps ``_migrate_to_5`` .. ``_migrate_to_31`` each accept a
  raw ``sqlite3.Connection`` (``(conn)`` signature) and are guarded/idempotent
  (``CREATE TABLE IF NOT EXISTS``, column-existence checks, provenance
  markers). They can therefore be driven stepwise on a fresh SQLite file
  without refactoring ``db.py``: start from a minimal legacy v4 fixture,
  apply ``_migrate_to_N(conn)`` in order, set ``PRAGMA user_version=N``
  after each step (exactly what ``migrate()`` does between steps), and
  assert ``user_version`` + ``integrity_check`` after every step.
- Limitation: there are NO dedicated ``_migrate_to_2/3/4`` step functions.
  ``migrate()`` treats any ``user_version < 5`` identically and jumps
  straight into ``_migrate_to_5``..``_migrate_to_31``. Versions 1-4 are
  therefore covered via the public ``migrate()`` upgrade path instead of
  stepwise application. ``_migrate_to_25`` is a documented no-op (commit
  retained the version number after webhook scaffolding was removed).
  The fresh-DB path (``user_version == 0``) does not run steps 5-23 at all:
  it executes the full ``_SCHEMA`` script then steps 24-31; that path gets
  its own test below.
- Step functions read rows via ``row["col"]`` (e.g. ``_migrate_to_10``
  backfill), so test connections must set ``row_factory = sqlite3.Row``,
  matching ``db._open_new``.
"""

import sqlite3

import pytest

from app_core import db

# Minimal legacy (v4-era) schema: only the tables/columns that steps 5-31
# ALTER or backfill. Tables created purely by _SCHEMA (e.g. general_ledger)
# are intentionally absent here — upgrade steps must tolerate absent tables.
_V4_DDL = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_number TEXT NOT NULL UNIQUE,
    room_type TEXT NOT NULL,
    base_price REAL NOT NULL,
    housekeeping_status TEXT NOT NULL DEFAULT 'Clean'
);
CREATE TABLE rate_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    price_modifier REAL NOT NULL DEFAULT 0
);
CREATE TABLE guests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_id INTEGER,
    guest_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'Direct',
    room_id INTEGER NOT NULL,
    rate_plan_id INTEGER,
    agreed_nightly_rate REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    check_in_date TEXT NOT NULL,
    check_out_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Reserved',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    stock_qty REAL NOT NULL DEFAULT 0,
    unit TEXT NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    selling_price REAL NOT NULL DEFAULT 0,
    low_stock_threshold REAL,
    overstock_threshold REAL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE inventory_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    change_type TEXT NOT NULL,
    quantity REAL NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE pos_tabs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER,
    inventory_item_id INTEGER,
    item_description TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    cost_at_sale REAL NOT NULL DEFAULT 0,
    voided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER,
    amount REAL NOT NULL,
    method TEXT NOT NULL,
    payment_type TEXT NOT NULL DEFAULT 'Payment',
    notes TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    actor TEXT NOT NULL DEFAULT 'manager',
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT ''
);
"""

# Spot checks applied right after the step that introduces them:
# tables and (table, column) pairs expected to exist from that version on.
_SPOT_CHECKS: dict[int, dict] = {
    5: {"tables": ["recipe_components"], "columns": []},
    6: {"tables": ["meals", "meal_ingredients"], "columns": []},
    7: {"tables": ["assistant_feedback"], "columns": []},
    8: {
        "tables": ["activities"],
        "columns": [("pos_tabs", "activity_id")],
    },
    9: {
        "tables": [],
        "columns": [
            ("inventory", "sku"),
            ("inventory", "barcode"),
            ("inventory", "barcode_type"),
            ("inventory", "track_batches"),
            ("inventory", "shelf_life_days"),
            ("inventory", "default_supplier"),
        ],
    },
    10: {
        "tables": ["inventory_batches"],
        "columns": [
            ("reservations", "source_detail"),
            ("reservations", "market_segment"),
            ("reservations", "booking_notes"),
            ("inventory_logs", "batch_id"),
            ("inventory_logs", "unit_cost"),
            ("inventory_logs", "balance_after"),
            ("pos_tabs", "batch_id"),
            ("pos_tabs", "lot_code"),
        ],
    },
    11: {"tables": ["service_catalog", "reservation_services"], "columns": []},
    12: {
        "tables": ["rate_rules"],
        "columns": [("reservations", "pricing_snapshot_json")],
    },
    13: {
        "tables": ["discount_vouchers", "reservation_discounts"],
        "columns": [
            ("payments", "idempotency_key"),
            ("payments", "allocation_json"),
            ("payments", "reference"),
        ],
    },
    14: {"tables": ["room_blocks"], "columns": []},
    15: {"tables": ["housekeeping_tasks"], "columns": []},
    16: {
        "tables": ["cash_shifts", "cash_movements", "night_audit_runs"],
        "columns": [],
    },
    17: {
        "tables": ["users", "roles"],
        "columns": [
            ("audit_log", "actor_user_id"),
            ("audit_log", "actor_role"),
        ],
    },
    18: {
        "tables": ["reservation_groups", "reservation_group_members"],
        "columns": [],
    },
    19: {
        "tables": [
            "packages",
            "package_items",
            "reservation_packages",
            "reservation_package_lines",
        ],
        "columns": [],
    },
    20: {"tables": [], "columns": [("payments", "shift_id")]},
    21: {"tables": ["approvals"], "columns": []},
    22: {
        "tables": [
            "assistant_policy_audit",
            "assistant_session_memory",
            "assistant_model_jobs",
            "assistant_model_evals",
        ],
        "columns": [],
    },
    23: {
        "tables": [
            "assistant_pending_actions",
            "assistant_action_executions",
        ],
        "columns": [],
    },
    24: {
        "tables": ["saas_plans", "saas_tenants", "saas_usage_counters"],
        "columns": [],
    },
    # 25 is a documented no-op in db.py; only version/integrity advance.
    25: {"tables": [], "columns": []},
    26: {
        "tables": [],
        "columns": [
            ("rooms", "tenant_id"),
            ("guests", "tenant_id"),
            ("reservations", "tenant_id"),
            ("inventory", "tenant_id"),
            ("payments", "tenant_id"),
            ("users", "tenant_id"),
            ("settings", "tenant_id"),
        ],
    },
    27: {"tables": [], "columns": [("audit_log", "tenant_id")]},
    28: {"tables": ["saas_jobs"], "columns": []},
    29: {
        "tables": ["booking_requests"],
        "columns": [
            ("rooms", "description"),
            ("rooms", "capacity_guests"),
            ("rooms", "amenities"),
            ("rooms", "size_sqm"),
            ("rooms", "image_path"),
            ("rooms", "sort_order"),
            ("rooms", "is_public"),
            ("inventory", "description"),
            ("inventory", "image_path"),
            ("inventory", "is_public"),
            ("meals", "image_path"),
            ("meals", "is_public"),
            ("activities", "image_path"),
            ("activities", "is_public"),
        ],
    },
    30: {
        "tables": [],
        "columns": [
            ("service_catalog", "image_path"),
            ("service_catalog", "is_public"),
            ("packages", "image_path"),
            ("packages", "is_public"),
            ("rooms", "gallery_json"),
            ("booking_requests", "utm_json"),
            ("booking_requests", "gclid"),
        ],
    },
    31: {
        "tables": [],
        "columns": [
            ("rooms", "included_guests"),
            ("rooms", "extra_guest_price"),
        ],
    },
}


def _steps() -> dict[int, object]:
    """All upgrade step functions that exist in db.py (5..SCHEMA_VERSION)."""
    return {
        v: getattr(db, f"_migrate_to_{v}")
        for v in range(5, db.SCHEMA_VERSION + 1)
    }


def _user_version(conn) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _assert_integrity(conn, version: int) -> None:
    rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    assert rows == ["ok"], f"version {version}: integrity_check -> {rows}"
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert fk == [], f"version {version}: foreign_key_check -> {fk}"


def _assert_spot(conn, version: int) -> None:
    checks = _SPOT_CHECKS.get(version, {"tables": [], "columns": []})
    for table in checks["tables"]:
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        assert found is not None, f"version {version}: missing table {table}"
    for table, column in checks["columns"]:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        assert column in cols, f"version {version}: missing {table}.{column} (have {cols})"


def _assert_step_state(conn, version: int) -> None:
    assert _user_version(conn) == version
    _assert_integrity(conn, version)
    _assert_spot(conn, version)


def _make_v4_conn(path):
    """Fresh file with the minimal legacy v4 schema + seed rows (open conn)."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_V4_DDL)
    conn.execute("INSERT INTO settings(key, value) VALUES('legacy_key', 'legacy_value')")
    conn.execute(
        "INSERT INTO rooms(room_number, room_type, base_price) VALUES('101', 'Double', 100.0)"
    )
    conn.execute("INSERT INTO guests(canonical_name) VALUES('Legacy Guest')")
    conn.execute(
        "INSERT INTO reservations(guest_id, guest_name, room_id, agreed_nightly_rate,"
        " check_in_date, check_out_date, notes)"
        " VALUES(1, 'Legacy Guest', 1, 100.0, '2026-01-01', '2026-01-03', 'legacy booking note')"
    )
    conn.execute(
        "INSERT INTO inventory(item_name, category, stock_qty, unit, unit_cost, selling_price)"
        " VALUES('Legacy Widget', 'General', 5.0, 'pcs', 2.0, 9.0)"
    )
    conn.execute("INSERT INTO payments(reservation_id, amount, method) VALUES(1, 100.0, 'Cash')")
    conn.execute("INSERT INTO audit_log(action) VALUES('legacy_action')")
    conn.execute("PRAGMA user_version = 4")
    return conn


def _apply_through(conn, target: int) -> None:
    """Apply steps 5..target on ``conn``, asserting state after each step."""
    steps = _steps()
    for version in range(5, target + 1):
        steps[version](conn)
        conn.execute(f"PRAGMA user_version = {version}")
        _assert_step_state(conn, version)


@pytest.mark.parametrize("version", range(5, db.SCHEMA_VERSION + 1))
def test_stepwise_upgrade_to_version(tmp_path, version):
    """Build a v4 DB, walk the chain stepwise, land exactly at ``version``."""
    conn = _make_v4_conn(tmp_path / f"stepwise_v{version}.db")
    try:
        _apply_through(conn, version)
        assert _user_version(conn) == version
    finally:
        conn.close()


def test_stepwise_chain_v4_to_current_preserves_data(tmp_path):
    """One DB walked 4 -> SCHEMA_VERSION; legacy rows survive every step."""
    conn = _make_v4_conn(tmp_path / "chain.db")
    try:
        _apply_through(conn, db.SCHEMA_VERSION)
        assert _user_version(conn) == db.SCHEMA_VERSION
        setting = conn.execute(
            "SELECT value FROM settings WHERE key='legacy_key'"
        ).fetchone()
        assert setting is not None and setting[0] == "legacy_value"
        # v10 backfilled booking_notes from legacy notes.
        booking_notes = conn.execute(
            "SELECT booking_notes FROM reservations WHERE id=1"
        ).fetchone()[0]
        assert booking_notes == "legacy booking note"
        # v10 legacy opening-batch backfill for pre-existing stock.
        batch = conn.execute(
            "SELECT quantity_remaining FROM inventory_batches WHERE lot_code='LEGACY-1'"
        ).fetchone()
        assert batch is not None and batch[0] == 5.0
        stock = conn.execute("SELECT stock_qty FROM inventory WHERE id=1").fetchone()[0]
        assert stock == 5.0
    finally:
        conn.close()


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_legacy_version_upgrades_to_current_via_migrate(tmp_path, monkeypatch, version):
    """Versions 1-4 have no step functions; migrate() jumps them to current.

    Mirrors tests/test_db_migrations.py's minimal old-DB construction.
    """
    path = tmp_path / f"legacy_v{version}.db"
    raw = sqlite3.connect(str(path))
    raw.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    raw.execute(f"PRAGMA user_version = {version}")
    raw.commit()
    raw.close()

    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_conn", None)
    try:
        assert db.migrate() == "upgraded"
        conn = db.connect()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        conn.execute("SELECT 1 FROM recipe_components LIMIT 1")
        conn.execute("SELECT 1 FROM meals LIMIT 1")
        conn.execute("SELECT 1 FROM activities LIMIT 1")
        conn.execute("SELECT 1 FROM booking_requests LIMIT 1")
        ok, details = db.integrity_check()
        assert ok, details
    finally:
        db.close()


@pytest.mark.parametrize("version", range(4, db.SCHEMA_VERSION))
def test_public_migrate_from_intermediate_version(tmp_path, monkeypatch, version):
    """DB built stepwise at ``version``; public migrate() reaches current."""
    path = tmp_path / f"public_from_v{version}.db"
    conn = _make_v4_conn(path)
    try:
        if version > 4:
            _apply_through(conn, version)
        assert _user_version(conn) == version
    finally:
        conn.close()

    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_conn", None)
    try:
        assert db.migrate() == "upgraded"
        live = db.connect()
        assert live.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        _assert_spot(live, db.SCHEMA_VERSION)
        live.execute("SELECT 1 FROM booking_requests LIMIT 1")
        live.execute("SELECT 1 FROM saas_jobs LIMIT 1")
        ok, details = db.integrity_check()
        assert ok, details
    finally:
        db.close()


def test_fresh_database_created_at_current_version(tmp_path, monkeypatch):
    """user_version=0 path: _SCHEMA + steps 24-31 land at SCHEMA_VERSION."""
    path = tmp_path / "fresh.db"
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_conn", None)
    try:
        assert db.migrate() == "created"
        conn = db.connect()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        _assert_spot(conn, db.SCHEMA_VERSION)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(rooms)").fetchall()]
        assert "gallery_json" in cols and "included_guests" in cols
        ok, details = db.integrity_check()
        assert ok, details
    finally:
        db.close()
