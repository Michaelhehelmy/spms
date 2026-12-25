from __future__ import annotations

import pytest

from app_core import tenant


@pytest.fixture
def host_routing(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant._invalidate_alias_cache()


def test_unknown_host_404(client, host_routing):
    r = client.get("/", headers={"Host": "ghost.spmsos.com"})
    assert r.status_code == 404
    assert r.json().get("detail") == "Unknown tenant"
