"""Canonical slug -> custom-domain 301 redirect (issue: domain model pass)."""

from __future__ import annotations

import pytest

from app_core import db, paths, services, tenant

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


def _set_aliases(*, apex_verified: bool, app_verified: bool, present: bool = True):
    db.execute("DELETE FROM tenant_aliases WHERE tenant_id=?", (SLUG,))
    if present:
        stamp = "2026-12-31T00:00:00+00:00"
        db.execute(
            "INSERT INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at) VALUES (?, ?, 'public', 'custom', ?)",
            (CUSTOM, SLUG, stamp if apex_verified else None),
        )
        db.execute(
            "INSERT INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at) VALUES (?, ?, 'app', 'custom', ?)",
            (f"spms.{CUSTOM}", SLUG, stamp if app_verified else None),
        )
    tenant._invalidate_alias_cache()


def _get(client, host, path):
    return client.get(path, headers={"Host": host}, follow_redirects=False)


def test_slug_redirects_to_verified_custom_domain(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    c = acacia_tenant

    r = _get(c, f"{SLUG}.spmsos.com", "/")
    assert r.status_code == 301 and r.headers["location"] == f"https://{CUSTOM}/"

    r = _get(c, f"{SLUG}.spmsos.com", "/public/catalog")
    assert r.status_code == 301 and r.headers["location"] == f"https://{CUSTOM}/catalog"

    r = _get(c, f"{SLUG}.spmsos.com", "/spms")
    assert r.status_code == 301 and r.headers["location"] == f"https://spms.{CUSTOM}/"

    r = _get(c, f"{SLUG}.spmsos.com", "/spms/reservations/123?status=active")
    assert r.status_code == 301
    assert r.headers["location"] == f"https://spms.{CUSTOM}/reservations/123?status=active"


def test_static_assets_never_redirect(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    r = _get(acacia_tenant, f"{SLUG}.spmsos.com", "/static/app.css")
    assert r.status_code == 200


def test_pending_custom_domain_does_not_redirect(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=False)
    r = _get(acacia_tenant, f"{SLUG}.spmsos.com", "/")
    assert r.status_code == 200  # slug host keeps serving


def test_no_custom_domain_slug_serves_normally(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True, present=False)
    r = _get(acacia_tenant, f"{SLUG}.spmsos.com", "/")
    assert r.status_code == 200
    r = _get(acacia_tenant, f"{SLUG}.spmsos.com", "/spms/reservations")
    assert r.status_code == 200


def test_removed_custom_domain_slug_serves_again(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    _set_aliases(apex_verified=True, app_verified=True, present=False)
    r = _get(acacia_tenant, f"{SLUG}.spmsos.com", "/")
    assert r.status_code == 200


def test_custom_domain_root_serves_public(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    r = _get(acacia_tenant, CUSTOM, "/")
    assert r.status_code == 200
    r = _get(acacia_tenant, CUSTOM, "/catalog")
    assert r.status_code == 200


def test_register_reachable_on_apex_host(acacia_tenant, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_ENABLED_ENV, "1")
    r = _get(acacia_tenant, "spmsos.com", "/register")
    assert r.status_code == 200


def test_register_reachable_on_apex_host_in_strict_mode(acacia_tenant, monkeypatch):
    # Hosted strict deployments must not 503 the apex registration host:
    # spmsos.com is a platform host on the default tenant, not a tenant slug.
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_ENABLED_ENV, "1")
    monkeypatch.setenv("SPMS_STRICT_TENANT", "1")
    r = _get(acacia_tenant, "spmsos.com", "/register")
    assert r.status_code == 200
    # Unresolvable hosts still fail closed.
    r = _get(acacia_tenant, "unknown.example.org", "/register")
    assert r.status_code == 503
