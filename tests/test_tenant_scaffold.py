from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core import db, tenant


def test_tenant_context_defaults_and_reset():
    assert tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID
    tok = tenant.set_current_tenant_id("tenant-a")
    try:
        assert tenant.get_current_tenant_id() == "tenant-a"
    finally:
        tenant.reset_current_tenant_id(tok)
    assert tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID


def test_tenant_header_resolution_flag_default_off(monkeypatch):
    monkeypatch.delenv(tenant.TENANT_HEADER_ENABLED_ENV, raising=False)
    assert tenant.tenant_header_enabled() is False
    # Even if header is present, default off means local-default
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME: "acme"}) == tenant.DEFAULT_TENANT_ID
    req = SimpleNamespace(headers={tenant.TENANT_HEADER_NAME: "acme"})
    assert tenant.resolve_tenant_from_request(req) == tenant.DEFAULT_TENANT_ID


def test_tenant_header_resolution_flag_enabled(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HEADER_ENABLED_ENV, "1")
    assert tenant.tenant_header_enabled() is True
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME: "acme"}) == "acme"
    assert tenant.resolve_tenant_from_headers({"x-spms-tenant": "acme-2"}) == "acme-2"
    # Missing/empty falls back to default
    assert tenant.resolve_tenant_from_headers({}) == tenant.DEFAULT_TENANT_ID
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME: "  "}) == tenant.DEFAULT_TENANT_ID
    req = SimpleNamespace(headers={tenant.TENANT_HEADER_NAME: "tenant-x"})
    assert tenant.resolve_tenant_from_request(req) == "tenant-x"


def test_tenant_header_resolution_invalid_values_fallback(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HEADER_ENABLED_ENV, "true")
    assert tenant.tenant_header_enabled() is True
    # unsafe chars normalized; empty after normalize -> default
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME: "///"}) == tenant.DEFAULT_TENANT_ID
    # normalization keeps safe chars
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME: "Acme_Corp-1"}) == "Acme_Corp-1"


def test_tenant_diagnostics_includes_header_flag(monkeypatch):
    monkeypatch.delenv(tenant.TENANT_HEADER_ENABLED_ENV, raising=False)
    diag = tenant.tenant_diagnostics()
    assert diag["tenant_id"] == tenant.DEFAULT_TENANT_ID
    assert diag["default_tenant_id"] == tenant.DEFAULT_TENANT_ID
    assert diag["header_resolution_enabled"] is False
    assert diag["header_name"] == tenant.TENANT_HEADER_NAME


def test_tenant_provisioning_helpers(clean_db):
    # ensure default tenant can be created
    d = tenant.ensure_default_tenant()
    assert d["tenant_key"] == tenant.DEFAULT_TENANT_ID
    assert d["status"]

    # create/get
    created = tenant.provision_tenant(
        "acme-hotel",
        name="Acme Hotel",
        plan_name="pro",
        status="active",
        metadata={"source": "test"},
    )
    assert created["tenant_key"] == "acme-hotel"
    assert created["name"] == "Acme Hotel"
    assert created["plan_name"] == "pro"
    assert created["status"] == "active"
    assert created["metadata"].get("source") == "test"

    got = tenant.get_tenant("acme-hotel")
    assert got is not None
    assert got["tenant_key"] == "acme-hotel"

    # list contains both
    rows = tenant.list_tenants()
    keys = {r["tenant_key"] for r in rows}
    assert tenant.DEFAULT_TENANT_ID in keys
    assert "acme-hotel" in keys

    # update existing
    updated = tenant.provision_tenant("acme-hotel", name="Acme Hotel Updated", plan_name="enterprise")
    assert updated["name"] == "Acme Hotel Updated"
    assert updated["plan_name"] == "enterprise"
    assert updated["status"] == "active"

    # ensure_default_tenant idempotent
    d2 = tenant.ensure_default_tenant()
    assert d2["tenant_key"] == tenant.DEFAULT_TENANT_ID


def test_tenant_provisioning_requires_key(clean_db):
    with pytest.raises(ValueError):
        tenant.provision_tenant("")


def test_tenant_provisioning_persists_in_saas_tenants_table(clean_db):
    tenant.provision_tenant("persist-test", name="Persist Test")
    row = db.query_one("SELECT tenant_key, name FROM saas_tenants WHERE tenant_key=?", ("persist-test",))
    assert row is not None
    assert row["tenant_key"] == "persist-test"
    assert row["name"] == "Persist Test"
