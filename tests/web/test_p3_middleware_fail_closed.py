"""P3-5: tenant routing middleware fails closed for hosted requests.

In strict/host-routed deployments an unresolvable tenant must be rejected
(503), never served from the default tenant's database. Health probes and
static assets stay reachable so the failure is observable.
"""

from __future__ import annotations

import pytest

from app_core import tenant


@pytest.fixture
def host_routing(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")


def test_strict_mode_rejects_unresolvable_host(client, host_routing, monkeypatch):
    monkeypatch.setenv("SPMS_STRICT_TENANT", "1")
    r = client.get("/dashboard", headers={"Host": "unknown.example.org"})
    assert r.status_code == 503
    assert "Tenant routing failed" in r.text


def test_strict_mode_keeps_health_probe_reachable(client, host_routing, monkeypatch):
    monkeypatch.setenv("SPMS_STRICT_TENANT", "1")
    r = client.get("/healthz", headers={"Host": "unknown.example.org"})
    assert r.status_code == 200


def test_local_mode_keeps_legacy_fallback(client, host_routing):
    r = client.get("/dashboard", headers={"Host": "unknown.example.org"}, follow_redirects=False)
    assert r.status_code != 503
