"""Tenant isolation (web): a tenant A session presented to tenant B's host
must never yield tenant A data; cross-tenant access is refused (401/404).
"""

from __future__ import annotations

import pytest

from app_core import tenant, services
from tests.web.conftest import set_session


@pytest.fixture
def tenant_hosts(web_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()
    for slug in ("alpha-camp", "beta-camp"):
        tenant.provision_tenant_data(slug, name=slug.replace("-", " ").title())
        with tenant.tenant_context(slug):
            services.set_setting("branding_configured", "true")
            services.set_setting("business_name", slug.replace("-", " ").title())
    return "alpha-camp", "beta-camp"


def test_tenant_a_reservation_absent_on_tenant_b_host(client, tenant_hosts):
    alpha, beta = tenant_hosts
    marker = "Alpha Secret Guest"
    with tenant.tenant_context(alpha):
        rid = services.create_reservation(
            marker, "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03", 0.0
        )

    token = set_session(client, unlocked=True)
    alpha_host = f"{alpha}.spmsos.com"
    beta_host = f"{beta}.spmsos.com"

    own = client.get(f"/spms/reservations/{rid}", headers={"Host": alpha_host}, follow_redirects=False)
    assert marker in own.text

    cross = client.get(f"/spms/reservations/{rid}", headers={"Host": beta_host}, follow_redirects=False)
    assert cross.status_code in (303, 401, 403, 404), (cross.status_code, cross.text[:200])
    assert marker not in cross.text


def test_unprovisioned_tenant_host_is_refused(client, tenant_hosts, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    token = set_session(client, unlocked=True)
    r = client.get("/spms/reservations/1", headers={"Host": "ghost.spmsos.com"}, follow_redirects=False)
    assert r.status_code in (401, 403, 404), (r.status_code, r.text[:200])


def test_tenant_settings_do_not_leak_across_hosts(client, tenant_hosts):
    alpha, beta = tenant_hosts
    secret = "ALPHA_ONLY_PROPERTY_NAME"
    with tenant.tenant_context(alpha):
        services.set_setting("property_name", secret)

    token = set_session(client, unlocked=True)
    beta_host = f"{beta}.spmsos.com"
    r = client.get("/spms/settings", headers={"Host": beta_host}, follow_redirects=False)
    assert secret not in r.text
