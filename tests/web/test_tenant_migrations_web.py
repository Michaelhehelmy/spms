"""Lazy per-tenant migration on access (issue #176): a stale tenant DB
(pre-v42, no room_types) self-heals when the tenant host is requested, so
/settings?tab=rooms serves instead of 500ing with OperationalError.
"""

from __future__ import annotations

import sqlite3

import pytest

from app_core import db, paths, services, tenant
from tests.web.conftest import set_session

SLUG = "testcamp"
HOST = f"{SLUG}.spmsos.com"


@pytest.fixture()
def testcamp_tenant(client, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant.provision_tenant_data(SLUG, name="Test Camp", plan_name="starter")
    with tenant.tenant_context(SLUG):
        services.set_super_password("testpass")
        services.set_setting("public_page_enabled", "true")
        rid = services.add_room("A1", "Deluxe", 100.0)
        services.update_room_public_fields(
            rid, "testpass", description="Room desc", capacity_guests=2, is_public=True
        )
    return client


def _make_stale(slug: str = SLUG) -> str:
    """Realistic pre-v42 DB: rooms rebuilt without room_type_id FK, no
    room_types table, user_version pinned at 41."""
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
        conn.execute("PRAGMA user_version=41")
        conn.commit()
    finally:
        conn.close()
    try:
        db.close()
    except Exception:
        pass
    db._schema_current_paths.discard(path)
    return path


def test_stale_tenant_settings_rooms_self_heals(testcamp_tenant):
    path = _make_stale()
    assert db.schema_version_of(path) == 41
    set_session(testcamp_tenant, unlocked=True)

    r = testcamp_tenant.get("/settings?tab=rooms", headers={"Host": HOST}, follow_redirects=False)
    assert r.status_code == 200, r.text[:400]
    assert "no such table" not in r.text

    # Lazy migration ran + snapshot chain brought the DB current.
    assert db.schema_version_of(path) == db.SCHEMA_VERSION
    conn = sqlite3.connect(path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "room_types" in tables

    # Idempotent: a second hit stays healthy.
    r = testcamp_tenant.get("/settings?tab=rooms", headers={"Host": HOST}, follow_redirects=False)
    assert r.status_code == 200


def test_fresh_tenant_settings_rooms_ok(testcamp_tenant):
    set_session(testcamp_tenant, unlocked=True)
    r = testcamp_tenant.get("/settings?tab=rooms", headers={"Host": HOST}, follow_redirects=False)
    assert r.status_code == 200, r.text[:400]
