"""Host-aware public_url() (issue: domain model pass, Phase 3)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core import db, services, tenant
from ui.web.rendering import public_url


def _request(host: str):
    return SimpleNamespace(
        headers={"host": host},
        url=SimpleNamespace(netloc=host, scheme="https", path="/public"),
    )


@pytest.fixture()
def acacia_ctx(client, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant.provision_tenant_data("acacia", name="Acacia Camp", plan_name="starter")
    with tenant.tenant_context("acacia"):
        yield


def _control_conn():
    import sqlite3

    from app_core import paths as _paths

    conn = sqlite3.connect(str(db.DB_PATH))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tenant_aliases ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, hostname TEXT NOT NULL UNIQUE,"
        " tenant_id TEXT NOT NULL, surface TEXT NOT NULL DEFAULT 'public',"
        " type TEXT NOT NULL DEFAULT 'alias', verified_at TEXT,"
        " created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),"
        " updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))"
    )
    return conn


def _verify_custom():
    stamp = "2026-12-31T00:00:00+00:00"
    conn = _control_conn()
    try:
        for host, surface in (("acaciacamp.com", "public"), ("spms.acaciacamp.com", "app")):
            conn.execute(
                "INSERT OR REPLACE INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at) VALUES (?, 'acacia', ?, 'custom', ?)",
                (host, surface, stamp),
            )
        conn.commit()
    finally:
        conn.close()
    tenant._invalidate_alias_cache()


def _delete_aliases():
    conn = _control_conn()
    try:
        conn.execute("DELETE FROM tenant_aliases WHERE tenant_id='acacia'")
        conn.commit()
    finally:
        conn.close()
    tenant._invalidate_alias_cache()

def test_public_url_slug_host_root_served(acacia_ctx):
    with tenant.tenant_context("acacia"):
        assert public_url("/public/catalog", _request("acacia.spmsos.com")) == "https://acacia.spmsos.com/catalog"
        assert public_url("/public", _request("acacia.spmsos.com")) == "https://acacia.spmsos.com/"


def test_public_url_verified_custom_is_canonical(acacia_ctx):
    _verify_custom()
    try:
        with tenant.tenant_context("acacia"):
            assert public_url("/public/catalog", _request("acacia.spmsos.com")) == "https://acaciacamp.com/catalog"
            assert public_url("/public/catalog", _request("acaciacamp.com")) == "https://acaciacamp.com/catalog"
    finally:
        _delete_aliases()
        tenant._invalidate_alias_cache()


def test_public_url_app_host_points_to_apex(acacia_ctx):
    with tenant.tenant_context("acacia"):
        assert public_url("/public/catalog", _request("spms.acaciacamp.com")) == "https://acaciacamp.com/catalog"
