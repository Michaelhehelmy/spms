"""Per-tenant schema migration: stale tenant DBs self-heal (issue #176).

Tenant DBs are initialized at provisioning time only, so a tenant created
before a schema upgrade (e.g. pre-v42, no ``room_types``) stayed stale
forever. ``db.ensure_current_schema`` lazily migrates the effective
tenant DB on access, ``tenant.migrate_all_tenants`` backfills every
tenant, and the doctor/support diagnostics now inspect the effective
(request tenant) DB instead of the static control path.
"""

from __future__ import annotations

import sqlite3

import pytest

from app_core import db, doctor, paths, services, tenant


def _tenant_tables(slug: str) -> set[str]:
    conn = sqlite3.connect(str(paths.tenant_db_path(slug)))
    try:
        return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _make_stale(slug: str, *, version: int = 41) -> str:
    """Downgrade a tenant DB to a realistic pre-v42 shape: rooms without
    the room_type_id FK column, no room_types table, pinned user_version.
    (Just dropping room_types from a v44 DB would leave a dangling FK that
    pre-migration snapshot verification rightly rejects.)"""
    path = str(paths.tenant_db_path(slug))
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        indexes = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='rooms' AND sql IS NOT NULL"
            )
        ]
        for idx in indexes:
            conn.execute(f"DROP INDEX IF EXISTS {idx}")
        cols = [c for c in conn.execute("PRAGMA table_info(rooms)").fetchall() if c[1] != "room_type_id"]
        defs = ", ".join(
            f'"{c[1]}" {c[2] or "TEXT"}' + (" PRIMARY KEY" if c[5] else "") for c in cols
        )
        collist = ", ".join(f'"{c[1]}"' for c in cols)
        conn.execute(f"CREATE TABLE rooms_v41 ({defs})")
        conn.execute(f"INSERT INTO rooms_v41 ({collist}) SELECT {collist} FROM rooms")
        conn.execute("DROP TABLE rooms")
        conn.execute("ALTER TABLE rooms_v41 RENAME TO rooms")
        conn.execute("DROP TABLE IF EXISTS room_types")
        conn.execute(f"PRAGMA user_version={int(version)}")
        conn.commit()
    finally:
        conn.close()
    try:
        db.close()
    except Exception:
        pass
    return path


def test_fresh_tenant_has_current_schema(clean_db):
    tenant.provision_tenant_data("freshcamp", name="Fresh Camp", plan_name="starter")
    path = str(paths.tenant_db_path("freshcamp"))
    assert db.schema_version_of(path) == db.SCHEMA_VERSION
    assert "room_types" in _tenant_tables("freshcamp")
    with tenant.tenant_context("freshcamp"):
        assert services.get_room_types() is not None


def test_ensure_current_schema_migrates_stale_tenant(clean_db):
    tenant.provision_tenant_data("stalecamp", name="Stale Camp", plan_name="starter")
    path = _make_stale("stalecamp")
    assert db.schema_version_of(path) == 41
    assert "room_types" not in _tenant_tables("stalecamp")

    with tenant.tenant_context("stalecamp"):
        assert db.ensure_current_schema() is True
        assert services.get_room_types() is not None
    assert db.schema_version_of(path) == db.SCHEMA_VERSION
    assert "room_types" in _tenant_tables("stalecamp")


def test_migrate_all_tenants_backfills_and_isolates(clean_db):
    tenant.provision_tenant_data("stalecamp", name="Stale Camp", plan_name="starter")
    tenant.provision_tenant_data("goodcamp", name="Good Camp", plan_name="starter")
    stale_path = _make_stale("stalecamp")
    good_path = str(paths.tenant_db_path("goodcamp"))
    good_version_before = db.schema_version_of(good_path)

    results = {r["tenant_key"]: r for r in tenant.migrate_all_tenants()}
    assert results["stalecamp"]["status"] == "migrated"
    assert results["stalecamp"]["from_version"] == 41
    assert results["stalecamp"]["to_version"] == db.SCHEMA_VERSION
    assert "room_types" in _tenant_tables("stalecamp")

    # Isolation: the healthy tenant was not modified.
    assert results["goodcamp"]["status"] == "current"
    assert db.schema_version_of(good_path) == good_version_before
    assert db.schema_version_of(stale_path) == db.SCHEMA_VERSION


def test_doctor_reports_tenant_db_not_control(clean_db):
    tenant.provision_tenant_data("stalecamp", name="Stale Camp", plan_name="starter")
    tenant_path = _make_stale("stalecamp")

    with tenant.tenant_context("stalecamp"):
        report = doctor.collect_health(check_updates=False)
        assert report["db"]["path"] == tenant_path
        assert report["db"]["tenant_id"] == "stalecamp"
        assert report["db"]["is_control_db"] is False
        schema = report["schema"]
        assert schema["user_version"] == 41
        assert schema["matches_expected"] is False
        assert schema["tables"]["ok"] is False
        assert "room_types" in (schema["tables"].get("missing_tables") or [])
        assert report["ok"] is False

        assert db.ensure_current_schema() is True
        healed = doctor.collect_health(check_updates=False)
        assert healed["schema"]["user_version"] == db.SCHEMA_VERSION
        assert healed["schema"]["matches_expected"] is True
        assert healed["schema"]["tables"]["ok"] is True


def test_snapshot_failure_aborts_before_ddl_and_retry_succeeds(clean_db, monkeypatch):
    tenant.provision_tenant_data("stalecamp", name="Stale Camp", plan_name="starter")
    with tenant.tenant_context("stalecamp"):
        services.add_room("A1", "Deluxe", 100.0)
        rooms_before = db.query_one("SELECT COUNT(*) FROM rooms")[0]
    path = _make_stale("stalecamp")

    real_snapshot = doctor.pre_migration_snapshot
    monkeypatch.setattr(
        doctor,
        "pre_migration_snapshot",
        lambda dest_dir=None: {"ok": False, "path": None, "error": "boom", "backup": {}},
    )
    with tenant.tenant_context("stalecamp"):
        with pytest.raises(RuntimeError, match="Pre-migration snapshot failed"):
            db.ensure_current_schema()
    # Untouched: still stale, no partial DDL, data intact.
    assert db.schema_version_of(path) == 41
    assert "room_types" not in _tenant_tables("stalecamp")
    with tenant.tenant_context("stalecamp"):
        assert db.query_one("SELECT COUNT(*) FROM rooms")[0] == rooms_before

    # Retry with a working snapshot migrates cleanly.
    monkeypatch.setattr(doctor, "pre_migration_snapshot", real_snapshot)
    with tenant.tenant_context("stalecamp"):
        assert db.ensure_current_schema() is True
        assert db.query_one("SELECT COUNT(*) FROM rooms")[0] == rooms_before
        assert services.get_room_types() is not None
    assert db.schema_version_of(path) == db.SCHEMA_VERSION
    assert "room_types" in _tenant_tables("stalecamp")


def test_concurrent_ensure_current_schema_single_flight(clean_db):
    from concurrent.futures import ThreadPoolExecutor

    tenant.provision_tenant_data("stalecamp", name="Stale Camp", plan_name="starter")
    with tenant.tenant_context("stalecamp"):
        services.add_room("A1", "Deluxe", 100.0)
        rooms_before = db.query_one("SELECT COUNT(*) FROM rooms")[0]
    path = _make_stale("stalecamp")

    def _ensure() -> bool:
        with tenant.tenant_context("stalecamp"):
            return db.ensure_current_schema()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _i: _ensure(), range(16)))
    assert all(results)
    assert db.schema_version_of(path) == db.SCHEMA_VERSION
    assert "room_types" in _tenant_tables("stalecamp")
    with tenant.tenant_context("stalecamp"):
        assert db.query_one("SELECT COUNT(*) FROM rooms")[0] == rooms_before


def test_schema_version_of_missing_file(clean_db):
    assert db.schema_version_of("/nonexistent/definitely-missing.db") is None


@pytest.fixture(autouse=True)
def _reset_schema_checked():
    yield
    db._schema_current_paths.clear()
