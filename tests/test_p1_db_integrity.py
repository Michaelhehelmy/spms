"""P1 data-integrity regressions for src/app_core/db.py.

Covers:
- P1-1: a failing migration step rolls back and never advances user_version.
- P1-2: upgrades take a pre-migration snapshot and abort when it fails.
- P1-6: a tenant needs an actual DB file (a bare directory is unprovisioned).
- P1-7: idle per-thread connections are evicted (transaction-safe).
- P1-8: the payments idempotency index is UNIQUE and dedupes legacy rows.
- P1-9: fresh installs seed the same default roles as upgraded DBs.
"""

import sqlite3
import threading

import pytest

from app_core import db, paths, tenant
from app_core import doctor


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Point db/paths at a private tmp database (mirrors conftest's clean_db)."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db_file = tmp_path / "property_manager.db"
    monkeypatch.setattr(db, "DB_PATH", db_file)
    monkeypatch.setattr(paths, "DB_PATH", db_file)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "_conn", None)
    yield db_file
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _make_legacy_db(path, version=4):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(f"PRAGMA user_version = {int(version)}")
    conn.commit()
    conn.close()


def _user_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


# ---------------------------------------------------------------------------
# P1-1: atomic migration steps
# ---------------------------------------------------------------------------


def test_failing_step_does_not_advance_user_version(isolated, monkeypatch):
    _make_legacy_db(isolated, version=5)
    real_step = db._migrate_to_6

    def failing_step(conn):
        conn.execute("CREATE TABLE p1_partial_step (id INTEGER)")
        raise RuntimeError("boom in step 6")

    monkeypatch.setattr(db, "_migrate_to_6", failing_step)
    with pytest.raises(RuntimeError, match="boom in step 6"):
        db.migrate()

    conn = db.connect()
    assert _user_version(conn) == 5, "user_version advanced despite a failed step"
    assert (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='p1_partial_step'").fetchone()
        is None
    ), "partial step DDL was not rolled back"

    # The upgrade is retry-safe once the step works again.
    monkeypatch.setattr(db, "_migrate_to_6", real_step)
    assert db.migrate() == "upgraded"
    assert _user_version(db.connect()) == db.SCHEMA_VERSION


def test_fresh_install_failure_commits_nothing(isolated, monkeypatch):
    def failing_step(conn):
        conn.execute("CREATE TABLE p1_fresh_partial (id INTEGER)")
        raise RuntimeError("fresh boom")

    monkeypatch.setattr(db, "_migrate_to_24", failing_step)
    with pytest.raises(RuntimeError, match="fresh boom"):
        db.migrate()

    conn = db.connect()
    assert _user_version(conn) == 0
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='p1_fresh_partial'").fetchone() is None
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone() is None


# ---------------------------------------------------------------------------
# P1-2: pre-migration snapshot
# ---------------------------------------------------------------------------


def test_upgrade_takes_pre_migration_snapshot(isolated):
    _make_legacy_db(isolated, version=4)
    assert db.migrate() == "upgraded"
    snapshots = list((isolated.parent / "pre-migration").glob("*.db"))
    assert snapshots, "no pre-migration snapshot was created before the upgrade"


def test_upgrade_aborts_when_snapshot_fails(isolated, monkeypatch):
    _make_legacy_db(isolated, version=4)
    monkeypatch.setattr(
        doctor,
        "pre_migration_snapshot",
        lambda: {"ok": False, "path": None, "error": "disk full"},
    )
    with pytest.raises(RuntimeError, match="Pre-migration snapshot failed"):
        db.migrate()
    assert _user_version(db.connect()) == 4, "migration ran despite the failed snapshot"


def test_fresh_db_does_not_take_snapshot(isolated, monkeypatch):
    def unexpected():
        raise AssertionError("fresh databases must not be snapshotted")

    monkeypatch.setattr(doctor, "pre_migration_snapshot", unexpected)
    assert db.migrate() == "created"


# ---------------------------------------------------------------------------
# P1-6: tenant provisioning requires the actual DB file
# ---------------------------------------------------------------------------


def test_tenant_dir_without_db_file_is_unprovisioned(isolated, monkeypatch):
    slug = "alpha-camp"
    tenant_dir = isolated.parent / "tenants" / slug
    tenant_dir.mkdir(parents=True)
    monkeypatch.setenv("SPMS_TENANT_STRICT", "0")
    with tenant.tenant_context(slug):
        # Bare directory must not count as provisioned: fall back to the default DB.
        assert db.effective_db_path() == db.DB_PATH
        (tenant_dir / "property_manager.db").touch()
        assert db.effective_db_path() == tenant_dir / "property_manager.db"
        (tenant_dir / "property_manager.db").unlink()
        monkeypatch.setenv("SPMS_TENANT_STRICT", "1")
        with pytest.raises(RuntimeError, match="not provisioned"):
            db.effective_db_path()


# ---------------------------------------------------------------------------
# P1-7: idle connection eviction
# ---------------------------------------------------------------------------


def test_idle_connections_are_evicted(isolated):
    db.migrate()
    conn = db.connect()
    conn.execute("SELECT 1")
    assert db.close_idle_connections(max_idle_seconds=0) >= 1
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    # Reconnecting after eviction still works.
    assert db.connect().execute("SELECT 1").fetchone()[0] == 1


def test_idle_eviction_skips_open_transaction(isolated):
    db.migrate()
    conn = db.connect()
    conn.execute("BEGIN IMMEDIATE")
    try:
        assert db.close_idle_connections(max_idle_seconds=0) == 0
        assert conn.in_transaction
    finally:
        conn.execute("ROLLBACK")
    assert db.close_idle_connections(max_idle_seconds=0) >= 1


def test_finished_thread_connection_evicted_on_connect(isolated):
    db.migrate()
    holder = {}

    def worker():
        holder["conn"] = db.connect()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    worker_conn = holder["conn"]
    # The owning thread no longer exists, so the next connect() sweeps its
    # connection immediately (no TTL wait needed).
    db.connect()
    with pytest.raises(sqlite3.ProgrammingError):
        worker_conn.execute("SELECT 1")


def test_transaction_still_works_after_eviction(isolated):
    db.migrate()
    db.close_idle_connections(max_idle_seconds=0)
    with db.transaction() as conn:
        conn.execute("INSERT INTO settings(key, value) VALUES ('k', 'v')")
    assert db.query_one("SELECT value FROM settings WHERE key='k'")[0] == "v"


# ---------------------------------------------------------------------------
# P1-8: unique payments idempotency index
# ---------------------------------------------------------------------------


def _index_info(conn, name):
    for row in conn.execute("PRAGMA index_list(payments)").fetchall():
        if row[1] == name:
            return row
    return None


def test_payments_idempotency_index_rejects_duplicates(isolated):
    db.migrate()
    conn = db.connect()
    info = _index_info(conn, "idx_payments_idempotency")
    assert info is not None and info[2] == 1, "payments idempotency index is not UNIQUE"

    conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (10, 'Cash', 'k1')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (10, 'Cash', 'k1')")
    # Empty keys are excluded by the partial index and may repeat.
    conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (10, 'Cash', '')")
    conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (10, 'Cash', '')")


def test_payments_idempotency_dedupes_existing_duplicates(isolated):
    db.migrate()
    conn = db.connect()
    # Simulate a legacy DB: non-unique index + duplicate keys.
    conn.execute("DROP INDEX idx_payments_idempotency")
    conn.execute("CREATE INDEX idx_payments_idempotency ON payments(idempotency_key)")
    conn.executemany(
        "INSERT INTO payments(amount, method, idempotency_key) VALUES (?, 'Cash', ?)",
        [(1, "dup"), (2, "dup"), (3, "dup"), (4, "")],
    )

    db.ensure_runtime_indexes()
    db.ensure_runtime_indexes()  # idempotent

    rows = conn.execute("SELECT id, idempotency_key FROM payments ORDER BY id").fetchall()
    assert rows[0][1] == "dup", "earliest row must keep the idempotency key"
    assert [r[1] for r in rows[1:3]] == ["", ""], "later duplicates must be cleared"
    assert rows[3][1] == ""
    assert _index_info(conn, "idx_payments_idempotency")[2] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (5, 'Cash', 'dup')")


def test_current_db_migrate_repairs_non_unique_payments_index(isolated):
    db.migrate()
    conn = db.connect()
    # Simulate an old v37 DB: non-unique index + duplicate keys.
    conn.execute("DROP INDEX idx_payments_idempotency")
    conn.execute("CREATE INDEX idx_payments_idempotency ON payments(idempotency_key)")
    conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (1, 'Cash', 'dup')")
    conn.execute("INSERT INTO payments(amount, method, idempotency_key) VALUES (2, 'Cash', 'dup')")

    assert db.migrate() == "current"
    keys = [r[0] for r in conn.execute("SELECT idempotency_key FROM payments ORDER BY id").fetchall()]
    assert keys == ["dup", ""]
    assert _index_info(conn, "idx_payments_idempotency")[2] == 1


# ---------------------------------------------------------------------------
# P1-9: default roles on fresh DBs
# ---------------------------------------------------------------------------

_EXPECTED_ROLES = {"admin", "manager", "front_desk", "housekeeping", "accounting"}


def test_fresh_db_has_default_roles(isolated):
    assert db.migrate() == "created"
    conn = db.connect()
    names = {r[0] for r in conn.execute("SELECT name FROM roles").fetchall()}
    assert _EXPECTED_ROLES <= names
    # Seeding is idempotent (no duplicates on re-run).
    before = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
    db._seed_default_roles(conn)
    assert conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == before


def test_upgraded_db_has_default_roles(isolated):
    _make_legacy_db(isolated, version=16)
    assert db.migrate() == "upgraded"
    names = {r[0] for r in db.connect().execute("SELECT name FROM roles").fetchall()}
    assert _EXPECTED_ROLES <= names
