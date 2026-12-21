"""Schema equivalence: fresh install vs. stepwise-upgraded legacy DB.

Approach (mirrors ``tests/test_migration_steps.py``)
----------------------------------------------------
(a) Fresh: ``db.migrate()`` on an empty file. The ``user_version == 0`` path
    runs the full ``db._SCHEMA`` script and then the additive steps
    24..SCHEMA_VERSION.
(b) Upgraded: build the minimal legacy v4 fixture, then apply
    ``_migrate_to_N`` for N = 5..SCHEMA_VERSION, advancing ``PRAGMA
    user_version`` after each step (exactly what ``db.migrate()`` does), and
    finally ``db.ensure_runtime_indexes`` like ``db.migrate()`` does.

Both schemas are normalized from ``sqlite_master``: tables -> their
``PRAGMA table_info`` columns (type/notnull/default/pk by column name),
indexes -> whitespace-normalized SQL, triggers -> whitespace-normalized SQL.
``sqlite_%`` internals (including ``sqlite_autoindex_*`` and
``sqlite_sequence``) are ignored. Column *order* is not compared: ALTER TABLE
appends columns, and SQLite column order has no semantic meaning.

The two schemas must match exactly, except for the differences documented in
``_DOCUMENTED_DIFFERENCES`` below. Each entry carries its reason; anything
not listed fails the test, and a listed difference that disappears also
fails so the list cannot silently rot.
"""

import sqlite3

import pytest

from app_core import db, paths

# ---------------------------------------------------------------------------
# Minimal legacy (v4-era) fixture, kept in sync with tests/test_migration_steps.py
# (_V4_DDL). It deliberately contains only the base tables the upgrade steps
# ALTER/backfill, no indexes and no FOREIGN KEY clauses.
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# Documented differences between the fresh and the stepwise-upgraded schema.
# Everything here is a *known* gap; the test asserts the actual diff is exactly
# this set. Do not add entries silently: each one needs a reason.
# ---------------------------------------------------------------------------
_DOCUMENTED_DIFFERENCES = {
    # Base tables that only exist in db._SCHEMA and that no _migrate_to_N step
    # creates. A real v4 database already had them; the minimal fixture above
    # omits them on purpose (same limitation as tests/test_migration_steps.py).
    "tables_only_in_fresh": {
        "app_metadata": "base table from _SCHEMA; minimal v4 fixture omits it and no step creates it",
        "expense_categories": "base table from _SCHEMA; minimal v4 fixture omits it and no step creates it",
        "general_ledger": "base table from _SCHEMA; minimal v4 fixture omits it and no step creates it",
        "operational_expenses": "base table from _SCHEMA; minimal v4 fixture omits it and no step creates it",
    },
    # payments.voided_at was real upgrade drift; _migrate_to_34 now adds it,
    # so the difference is gone and must stay gone (empty on purpose).
    "columns_only_in_fresh": {},
    # _migrate_to_26 adds tenant_id with ALTER TABLE, which cannot add a NOT
    # NULL column without a table rebuild. The step comment documents the
    # nullable scaffold intentionally; fresh _SCHEMA declares NOT NULL.
    "column_attribute_diffs": {
        ("guests", "tenant_id"): {
            "fresh": ("TEXT", 1, "'local-default'", 0),
            "upgraded": ("TEXT", 0, "'local-default'", 0),
            "reason": "v26 ALTER TABLE adds nullable tenant_id (documented scaffold); _SCHEMA is NOT NULL",
        },
        ("reservations", "tenant_id"): {
            "fresh": ("TEXT", 1, "'local-default'", 0),
            "upgraded": ("TEXT", 0, "'local-default'", 0),
            "reason": "v26 ALTER TABLE adds nullable tenant_id (documented scaffold); _SCHEMA is NOT NULL",
        },
        ("rooms", "tenant_id"): {
            "fresh": ("TEXT", 1, "'local-default'", 0),
            "upgraded": ("TEXT", 0, "'local-default'", 0),
            "reason": "v26 ALTER TABLE adds nullable tenant_id (documented scaffold); _SCHEMA is NOT NULL",
        },
    },
    # Indexes declared inline in _SCHEMA on base tables the minimal fixture
    # does not create (or creates without their indexes); no step re-creates
    # them. The runtime indexes from ensure_runtime_indexes ARE created on
    # both paths and therefore do not appear here.
    "indexes_only_in_fresh": {
        "idx_guests_name": "base index from _SCHEMA on the minimal-fixture guests table",
        "idx_guests_phone": "base index from _SCHEMA on the minimal-fixture guests table",
        "idx_invlogs_item": "base index from _SCHEMA on inventory_logs; no step creates it",
        "idx_ledger_at": "index on general_ledger, which the minimal fixture lacks",
        "idx_ledger_cat": "index on general_ledger, which the minimal fixture lacks",
        "idx_ledger_ref": "index on general_ledger, which the minimal fixture lacks",
        "idx_ledger_type": "index on general_ledger, which the minimal fixture lacks",
        "idx_payments_res": "base index from _SCHEMA on payments; no step creates it",
        "idx_pos_res": "base index from _SCHEMA on pos_tabs; no step creates it",
        "idx_res_dates": "base index from _SCHEMA on reservations; no step creates it",
        "idx_res_guest": "base index from _SCHEMA on reservations; no step creates it",
        "idx_res_room": "base index from _SCHEMA on reservations; no step creates it",
        "idx_res_status": "base index from _SCHEMA on reservations; no step creates it",
    },
}


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _make_v4_conn(path):
    """Fresh file with the minimal legacy v4 schema (open conn), as in test_migration_steps."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_V4_DDL)
    conn.execute("PRAGMA user_version = 4")
    return conn


def _user_version(conn) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _assert_integrity(conn, label: str) -> None:
    rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    assert rows == ["ok"], f"{label}: integrity_check -> {rows}"
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert fk == [], f"{label}: foreign_key_check -> {fk}"


def _normalize(conn) -> dict:
    """Normalize sqlite_master into comparable table/column/index/trigger maps."""
    tables = {}
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall():
        cols = {
            row[1]: (str(row[2]).upper(), row[3], row[4], row[5])
            for row in conn.execute(f"PRAGMA table_info({_quote_ident(name)})").fetchall()
        }
        tables[name] = cols
    indexes = {}
    for name, table, sql in conn.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
    ).fetchall():
        indexes[name] = (table, " ".join((sql or "").split()))
    triggers = {
        name: " ".join((sql or "").split())
        for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall()
    }
    return {"tables": tables, "indexes": indexes, "triggers": triggers}


def _schema_diff(fresh: dict, upgraded: dict) -> dict:
    tables_only_in_fresh = set(fresh["tables"]) - set(upgraded["tables"])
    tables_only_in_upgraded = set(upgraded["tables"]) - set(fresh["tables"])
    columns_only_in_fresh = set()
    columns_only_in_upgraded = set()
    column_attribute_diffs = {}
    for table in set(fresh["tables"]) & set(upgraded["tables"]):
        fresh_cols = fresh["tables"][table]
        up_cols = upgraded["tables"][table]
        columns_only_in_fresh |= {(table, c) for c in set(fresh_cols) - set(up_cols)}
        columns_only_in_upgraded |= {(table, c) for c in set(up_cols) - set(fresh_cols)}
        for column in set(fresh_cols) & set(up_cols):
            if fresh_cols[column] != up_cols[column]:
                column_attribute_diffs[(table, column)] = {
                    "fresh": fresh_cols[column],
                    "upgraded": up_cols[column],
                }
    return {
        "tables_only_in_fresh": tables_only_in_fresh,
        "tables_only_in_upgraded": tables_only_in_upgraded,
        "columns_only_in_fresh": columns_only_in_fresh,
        "columns_only_in_upgraded": columns_only_in_upgraded,
        "column_attribute_diffs": column_attribute_diffs,
        "indexes_only_in_fresh": set(fresh["indexes"]) - set(upgraded["indexes"]),
        "indexes_only_in_upgraded": set(upgraded["indexes"]) - set(fresh["indexes"]),
        "index_sql_diffs": {
            name for name in set(fresh["indexes"]) & set(upgraded["indexes"]) if fresh["indexes"][name] != upgraded["indexes"][name]
        },
        "triggers_only_in_fresh": set(fresh["triggers"]) - set(upgraded["triggers"]),
        "triggers_only_in_upgraded": set(upgraded["triggers"]) - set(fresh["triggers"]),
        "trigger_sql_diffs": {
            name
            for name in set(fresh["triggers"]) & set(upgraded["triggers"])
            if fresh["triggers"][name] != upgraded["triggers"][name]
        },
    }


@pytest.fixture
def fresh_conn(tmp_path, monkeypatch):
    """Empty file migrated by the public db.migrate() to SCHEMA_VERSION."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    data_dir = tmp_path / "fresh-data"
    monkeypatch.setattr(paths, "DATA_DIR", data_dir, raising=False)
    monkeypatch.setattr(paths, "EXPORT_DIR", data_dir / "exports", raising=False)
    monkeypatch.setattr(paths, "INVOICE_DIR", data_dir / "invoices", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "fresh.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    try:
        assert db.migrate() == "created"
        yield db.connect()
    finally:
        db.close()


@pytest.fixture
def upgraded_conn(tmp_path):
    """v4 fixture walked through every step migration, as db.migrate() would."""
    conn = _make_v4_conn(tmp_path / "upgraded.db")
    try:
        for version in range(5, db.SCHEMA_VERSION + 1):
            getattr(db, f"_migrate_to_{version}")(conn)
            conn.execute(f"PRAGMA user_version = {version}")
        # migrate() also ensures the runtime indexes after the steps.
        db.ensure_runtime_indexes(conn)
        yield conn
    finally:
        conn.close()


def test_fresh_database_version_and_integrity(fresh_conn):
    assert _user_version(fresh_conn) == db.SCHEMA_VERSION
    _assert_integrity(fresh_conn, "fresh")


def test_upgraded_database_version_and_integrity(upgraded_conn):
    assert _user_version(upgraded_conn) == db.SCHEMA_VERSION
    _assert_integrity(upgraded_conn, "upgraded")


def test_schema_sets_match_except_documented_differences(fresh_conn, upgraded_conn):
    diff = _schema_diff(_normalize(fresh_conn), _normalize(upgraded_conn))

    # The upgrade path must never introduce objects the fresh schema lacks.
    assert diff["tables_only_in_upgraded"] == set()
    assert diff["columns_only_in_upgraded"] == set()
    assert diff["indexes_only_in_upgraded"] == set()
    assert diff["triggers_only_in_upgraded"] == set()
    assert diff["index_sql_diffs"] == set()
    assert diff["trigger_sql_diffs"] == set()

    # And the fresh-only side must be exactly the documented list.
    assert diff["tables_only_in_fresh"] == set(_DOCUMENTED_DIFFERENCES["tables_only_in_fresh"]), (
        "table differences changed; update _DOCUMENTED_DIFFERENCES with a reason"
    )
    assert diff["columns_only_in_fresh"] == set(_DOCUMENTED_DIFFERENCES["columns_only_in_fresh"]), (
        "column differences changed; update _DOCUMENTED_DIFFERENCES with a reason"
    )
    assert diff["indexes_only_in_fresh"] == set(_DOCUMENTED_DIFFERENCES["indexes_only_in_fresh"]), (
        "index differences changed; update _DOCUMENTED_DIFFERENCES with a reason"
    )
    assert diff["triggers_only_in_fresh"] == set()

    documented_attrs = {
        key: {"fresh": value["fresh"], "upgraded": value["upgraded"]}
        for key, value in _DOCUMENTED_DIFFERENCES["column_attribute_diffs"].items()
    }
    assert diff["column_attribute_diffs"] == documented_attrs, (
        "column attribute drift changed; update _DOCUMENTED_DIFFERENCES with a reason"
    )
