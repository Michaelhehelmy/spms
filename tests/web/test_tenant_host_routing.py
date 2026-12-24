"""<tenant>.spmsos.com host routing: provisioned tenants served, unknown 404."""

from __future__ import annotations

import pytest

from app_core import tenant


@pytest.fixture
def host_routing(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")


def test_unknown_tenant_host_returns_404(client, host_routing):
    r = client.get("/", headers={"Host": "ghost.spmsos.com"})
    assert r.status_code == 404
    assert r.json().get("detail") == "Unknown tenant"


def test_provisioned_tenant_host_is_served(client, host_routing):
    tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp")
    r = client.get("/", headers={"Host": "sunrise-camp.spmsos.com"}, follow_redirects=False)
    # Served by the tenant app (dashboard or first-run setup redirect), never 404.
    assert r.status_code in (200, 303)


def test_non_tenant_host_unaffected(client, host_routing):
    r = client.get("/", headers={"Host": "testserver"})
    assert r.status_code != 404


def test_host_alias_to_default_tenant_is_served(client, host_routing, monkeypatch):
    from app_core import services

    monkeypatch.setenv(
        tenant.TENANT_HOST_ALIASES_ENV,
        "spmsos.acaciacamp.com=local-default",
    )
    # Custom-domain alias hosts never serve the app UI: root 404s while the
    # public page is disabled, and redirects to /public once it is enabled.
    # (Aliases under the base domain, e.g. acacia.spmsos.com, serve the app.)
    for host in ("spmsos.acaciacamp.com",):
        r = client.get("/", headers={"Host": host}, follow_redirects=False)
        assert r.status_code == 404, host
    services.set_setting("public_page_enabled", "true")
    for host in ("spmsos.acaciacamp.com",):
        r = client.get("/", headers={"Host": host}, follow_redirects=False)
        assert r.status_code == 303, host
        assert r.headers.get("location") == "/public", host


def test_host_alias_to_unprovisioned_tenant_404s(client, host_routing, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ALIASES_ENV, "ghost.spmsos.com=ghost-camp")
    r = client.get("/", headers={"Host": "ghost.spmsos.com"})
    assert r.status_code == 404
