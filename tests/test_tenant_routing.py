"""File-per-tenant routing: isolation, provisioning, host resolution, jobs/MCP context."""

from __future__ import annotations

import pytest
import sqlite3

from app_core import db, jobs, paths, services, tenant


@pytest.fixture
def tenant_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports", raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", tmp_path / "invoices", raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    from app_core.services import _monolith as _mono

    monkeypatch.setattr(_mono, "EXPORT_DIR", tmp_path / "exports", raising=False)
    monkeypatch.setattr(_mono, "INVOICE_DIR", tmp_path / "invoices", raising=False)
    monkeypatch.setattr(_mono, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    monkeypatch.delenv("SPMS_TENANT_ID", raising=False)
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _count(table: str) -> int:
    return db.query_one(f"SELECT COUNT(*) AS c FROM {table}")[0]


def test_default_tenant_uses_db_path(tenant_env):
    assert db.effective_db_path() == tenant_env / "property_manager.db"
    services.init_db()
    services.set_setting("business_name", "Default Camp")
    assert services.get_setting("business_name", "") == "Default Camp"


def test_provision_tenant_data_creates_isolated_file(tenant_env):
    row = tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp", plan_name="pro")
    assert row["tenant_key"] == "sunrise-camp"
    assert row["status"] == "active"
    assert (tenant_env / "tenants" / "sunrise-camp" / "property_manager.db").exists()
    assert (tenant_env / "tenants" / "sunrise-camp" / "exports").is_dir()
    assert (tenant_env / "tenants" / "sunrise-camp" / "invoices").is_dir()
    # Registered once in the control (default) DB, and detectable without routing.
    assert tenant.get_tenant("sunrise-camp")["name"] == "Sunrise Camp"
    assert tenant.is_tenant_provisioned("sunrise-camp") is True
    assert tenant.is_tenant_provisioned("ghost-camp") is False


def test_tenant_data_isolation_settings_and_reservations(tenant_env):
    tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp")
    services.init_db()  # control/default initialized by provisioning

    with tenant.tenant_context("sunrise-camp"):
        services.set_setting("business_name", "Sunrise Only")
        rid = services.create_reservation("Tenant Guest", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03", 0.0)
        assert rid
        assert _count("reservations") == 1

    # Default tenant sees none of it.
    assert services.get_setting("business_name", "") == ""
    assert _count("reservations") == 0

    with tenant.tenant_context("sunrise-camp"):
        assert services.get_setting("business_name", "") == "Sunrise Only"
        assert _count("reservations") == 1


@pytest.mark.parametrize("bad", ["../evil", "UPPER", "www", "a b", "-x", "a_b", "x" * 40])
def test_provision_rejects_invalid_slugs(tenant_env, bad):
    with pytest.raises(ValueError):
        tenant.provision_tenant_data(bad)


def test_traversal_slug_cannot_escape_tenants_dir(tenant_env):
    with tenant.tenant_context("../evil"):
        path = db.effective_db_path()
    # Sanitized slug can never traverse out of the data dir: it either routes
    # under tenants/<slug>/ (provisioned) or falls back to the default DB file.
    assert path.is_relative_to(tenant_env)
    assert ".." not in path.parts
    assert path.name == "property_manager.db"


def test_hostname_resolution(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    assert tenant.resolve_tenant_from_host("sunrise.spmsos.com") == "sunrise"
    assert tenant.resolve_tenant_from_host("sunrise.spmsos.com:443") == "sunrise"
    assert tenant.resolve_tenant_from_host("www.spmsos.com") is None
    assert tenant.resolve_tenant_from_host("api.spmsos.com") is None
    assert tenant.resolve_tenant_from_host("a.b.spmsos.com") is None
    assert tenant.resolve_tenant_from_host("spmsos.com") is None
    assert tenant.resolve_tenant_from_host("sunrise.acaciacamp.com") is None
    assert tenant.resolve_tenant_from_host("Sunrise.spmsos.com") == "sunrise"


def test_hostname_aliases_resolve_to_mapped_tenant(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(
        tenant.TENANT_HOST_ALIASES_ENV,
        "acacia.spmsos.com=local-default, spmsos.acaciacamp.com=local-default, campx.spmsos.com=campx",
    )
    assert tenant.resolve_tenant_alias("acacia.spmsos.com") == "local-default"
    assert tenant.resolve_tenant_alias("spmsos.acaciacamp.com:443") == "local-default"
    assert tenant.resolve_tenant_alias("unknown.example.com") is None

    def _req(host):
        return type("R", (), {"headers": {"host": host}})()

    # Alias wins over slug rules; slug still works for tenant subdomains.
    assert tenant.resolve_tenant_from_request(_req("acacia.spmsos.com")) == "local-default"
    assert tenant.resolve_tenant_from_request(_req("campx.spmsos.com")) == "campx"
    assert tenant.resolve_tenant_from_request(_req("other.spmsos.com")) == "other"
    # Aliases are inert while host routing is disabled.
    monkeypatch.delenv(tenant.TENANT_HOST_ROUTING_ENV)
    assert tenant.resolve_tenant_from_request(_req("acacia.spmsos.com")) == "local-default"


def test_env_tenant_fallback_and_explicit_override(tenant_env, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_ID", "edge-camp")
    assert tenant.get_current_tenant_id() == "edge-camp"
    with tenant.tenant_context("sunrise-camp"):
        assert tenant.get_current_tenant_id() == "sunrise-camp"
    assert tenant.get_current_tenant_id() == "edge-camp"


def test_jobs_capture_and_apply_tenant_context(tenant_env):
    tenant.provision_tenant_data("sunrise-camp")
    q = jobs.InMemoryJobQueue()
    with tenant.tenant_context("sunrise-camp"):
        job = q.enqueue("collect_metrics", {"x": 1})
    assert job.tenant_id == "sunrise-camp"
    explicit = q.enqueue("collect_metrics", {}, tenant_id="other-camp")
    assert explicit.tenant_id == "other-camp"

    dequeued = q.dequeue(tenant_id="sunrise-camp")
    assert dequeued is not None
    with jobs.job_tenant_context(dequeued):
        assert tenant.get_current_tenant_id() == "sunrise-camp"
    assert tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID


def test_mcp_call_honors_ctx_tenant_and_resets(tenant_env):
    from app_core import mcp_server

    tenant.provision_tenant_data("sunrise-camp")
    with tenant.tenant_context("sunrise-camp"):
        services.create_reservation("Mcp Guest", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03", 0.0)

    srv = mcp_server.MCPServer()
    hit = srv.call_tool("search_guests", {"query": "Mcp Guest"}, ctx={"tenant_id": "sunrise-camp"})
    assert hit.get("error") is None
    guests = hit.get("guests") or []
    assert any("Mcp Guest" in str(g.get("canonical_name") or g.get("name") or "") for g in guests)
    # Context restored after the call; default tenant finds nothing.
    assert tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID
    miss = srv.call_tool("search_guests", {"query": "Mcp Guest"})
    assert miss.get("error") is None
    assert not (miss.get("guests") or [])


def test_exports_dirs_are_tenant_scoped(tenant_env):
    tenant.provision_tenant_data("sunrise-camp")
    assert services._exports_dir() == tenant_env / "exports"
    assert services._analytics_dir() == tenant_env / "exports" / "analytics"
    with tenant.tenant_context("sunrise-camp"):
        assert services._exports_dir() == tenant_env / "tenants" / "sunrise-camp" / "exports"
        assert services._invoices_dir() == tenant_env / "tenants" / "sunrise-camp" / "invoices"
        assert services._analytics_dir() == tenant_env / "tenants" / "sunrise-camp" / "exports" / "analytics"


def test_unprovisioned_tenant_falls_back_to_default_db(tenant_env):
    # Legacy header-scaffold behavior: a tenant that was never provisioned
    # (no tenants/<slug>/ dir) reads the default DB instead of an empty file.
    services.init_db()
    with tenant.tenant_context("acmeco"):
        assert db.effective_db_path() == tenant_env / "property_manager.db"
        services.set_setting("business_name", "Fallback Camp")
    assert services.get_setting("business_name", "") == "Fallback Camp"


def test_registry_custom_hostname_alias(tenant_env, monkeypatch):
    # Deterministic regardless of test order: no env aliases, a fixed base
    # domain and no warm cache from a previous test (the registry alias map is
    # cached for 60s).
    monkeypatch.delenv(tenant.TENANT_HOST_ALIASES_ENV, raising=False)
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()
    tenant.provision_tenant_data("sunrise-camp", hostnames=["Booking.Example.COM"])
    assert tenant.resolve_tenant_alias("booking.example.com") == "sunrise-camp"
    assert tenant.resolve_tenant_alias("booking.example.com:443") == "sunrise-camp"
    # Slug routing still works alongside registry aliases.
    assert tenant.resolve_tenant_from_host("sunrise-camp.spmsos.com") == "sunrise-camp"
    # Env aliases override registry entries.
    monkeypatch.setenv(tenant.TENANT_HOST_ALIASES_ENV, "booking.example.com=local-default")
    assert tenant.resolve_tenant_alias("booking.example.com") == "local-default"


def test_host_is_operator_or_alias(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ALIASES_ENV, "acaciacamp.com=local-default")
    assert tenant.host_is_operator_or_alias("acaciacamp.com") is True
    assert tenant.host_is_operator_or_alias("acaciacamp.com:443") is True
    assert tenant.host_is_operator_or_alias("app.spmsos.com") is True
    assert tenant.host_is_operator_or_alias("www.spmsos.com") is True
    assert tenant.host_is_operator_or_alias("sunrise-camp.spmsos.com") is False
    assert tenant.host_is_operator_or_alias("spms.acaciacamp.com") is False
    assert tenant.host_is_operator_or_alias("testserver") is False
