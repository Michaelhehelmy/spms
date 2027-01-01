"""SEO canonical alignment (issue: domain model pass, Phase 4)."""

from __future__ import annotations

import pytest

from app_core import db, services, tenant

SLUG = "acacia"
CUSTOM = "acaciacamp.com"


@pytest.fixture()
def acacia_tenant(client, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant.provision_tenant_data(SLUG, name="Acacia Camp", plan_name="starter")
    with tenant.tenant_context(SLUG):
        services.set_super_password("testpass")
        services.set_setting("public_page_enabled", "true")
        rid = services.add_room("A1", "Deluxe", 100.0)
        services.update_room_public_fields(
            rid, "testpass", description="Acacia room", capacity_guests=2, is_public=True
        )
    return client


def _verify_custom():
    stamp = "2026-12-31T00:00:00+00:00"
    for host, surface in ((CUSTOM, "public"), (f"spms.{CUSTOM}", "app")):
        db.execute(
            "INSERT OR REPLACE INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at) VALUES (?, ?, ?, 'custom', ?)",
            (host, SLUG, surface, stamp),
        )
    tenant._invalidate_alias_cache()


def _canonical_href(html: str) -> str:
    import re

    m = re.search(r'<link rel="canonical" href="([^"]+)"', html)
    assert m, html[:500]
    return m.group(1)


def test_canonical_on_custom_domain_is_self_referential(acacia_tenant):
    _verify_custom()
    try:
        r = acacia_tenant.get("/", headers={"Host": CUSTOM})
        assert r.status_code == 200
        assert _canonical_href(r.text).endswith(f"{CUSTOM}/")

        sitemap = acacia_tenant.get("/sitemap.xml", headers={"Host": CUSTOM})
        assert sitemap.status_code == 200
        assert f"://{CUSTOM}/" in sitemap.text
        assert f"{SLUG}.spmsos.com" not in sitemap.text
        assert f"://{CUSTOM}/public" not in sitemap.text

        robots = acacia_tenant.get("/robots.txt", headers={"Host": CUSTOM})
        assert robots.status_code == 200
        assert f"Sitemap:" in robots.text and f"://{CUSTOM}/sitemap.xml" in robots.text
    finally:
        db.execute("DELETE FROM tenant_aliases WHERE tenant_id=?", (SLUG,))
        tenant._invalidate_alias_cache()


def test_canonical_on_slug_host_without_custom_domain(acacia_tenant):
    r = acacia_tenant.get("/", headers={"Host": f"{SLUG}.spmsos.com"})
    assert r.status_code == 200
    assert _canonical_href(r.text).endswith(f"{SLUG}.spmsos.com/")
