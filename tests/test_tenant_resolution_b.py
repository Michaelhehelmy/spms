"""§B host resolution: tenant_aliases table + resolve_tenant()."""

from __future__ import annotations

import sqlite3

import pytest

from app_core import db, tenant


@pytest.fixture
def tenv(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:
        pass
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    import app_core.paths as paths

    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.delenv("SPMS_TENANT_ID", raising=False)
    tenant._invalidate_alias_cache()
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:
        pass


def test_tenant_aliases_table_exists(tenv):
    db.migrate() if hasattr(db, "migrate") else None
    services_ok = True
    try:
        import app_core.services as services

        with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
            services.init_db()
    except Exception:
        pass
    conn = sqlite3.connect(str(tenv / "property_manager.db"))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(tenant_aliases)").fetchall()]
    assert "hostname" in cols
    assert "tenant_id" in cols
    assert "surface" in cols
    assert "type" in cols
    assert "verified_at" in cols
    # unique index on hostname
    idx = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='tenant_aliases'"
    ).fetchall()
    assert any("hostname" in (r[0] or "") for r in idx)
    conn.close()


def test_resolve_tenant_slug(tenv, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()
    r = tenant.resolve_tenant("sunrise.spmsos.com")
    assert r is not None
    assert r["tenant_id"] == "sunrise"
    assert r["type"] == "slug"
    assert r["surface"] == "app"


def test_resolve_tenant_unknown_returns_none(tenv, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()
    # A well-formed but unprovisioned slug still resolves to a slug descriptor;
    # a host that matches no rule at all is unknown.
    assert tenant.resolve_tenant("totally-unknown.example.com") is None
    assert tenant.resolve_tenant("") is None


def test_resolve_tenant_db_alias(tenv, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()
    import app_core.services as services

    with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
        services.init_db()
    db.execute(
        "INSERT INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("custom.example.com", "sunrise-camp", "public", "custom", "2026-01-01T00:00:00"),
    )
    tenant._invalidate_alias_cache()
    r = tenant.resolve_tenant("custom.example.com")
    assert r is not None
    assert r["tenant_id"] == "sunrise-camp"
    assert r["surface"] == "public"
    assert r["type"] == "custom"
    assert r["verified_at"] == "2026-01-01T00:00:00"


