"""Custom-domain apex gate is surface-based (verified or not).

Any custom domain apex serves the public storefront at / when the tenant's
public page is enabled; verification only controls the slug-host 301 and
canonical preference. App paths on the apex stay rejected — the app lives
on spms.<custom-domain>.
"""

from __future__ import annotations

import pytest

from app_core import db, services, tenant

SLUG = "acacia"
CUSTOM = "acaciacamp.com"
SLUG_HOST = f"{SLUG}.spmsos.com"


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


def _get(client, host, path):
    return client.get(path, headers={"Host": host}, follow_redirects=False)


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


def _assert_storefront(r):
    assert r.status_code == 200, r.text[:300]
    assert "Not available on this host" not in r.text
    assert "Deluxe" in r.text


def _assert_public_ok(r):
    assert r.status_code == 200, r.text[:300]
    assert "Not available on this host" not in r.text


def _assert_not_available(r):
    assert r.status_code == 404, r.text[:300]
    assert "Not available on this host" in r.text


def test_verified_custom_apex_serves_public(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
        _assert_public_ok(_get(acacia_tenant, CUSTOM, "/catalog"))
        _assert_public_ok(_get(acacia_tenant, CUSTOM, "/public/catalog"))
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/rooms/deluxe"))
        r = _get(acacia_tenant, CUSTOM, "/checkout")
        assert r.status_code in (200, 303) and "Not available" not in r.text
        r = _get(acacia_tenant, CUSTOM, "/cart")
        assert r.status_code in (200, 303) and "Not available" not in r.text
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_unverified_custom_apex_serves_public(acacia_tenant):
    _set_aliases(apex_verified=False, app_verified=False)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
        _assert_public_ok(_get(acacia_tenant, CUSTOM, "/catalog"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_pending_custom_apex_serves_public(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=False)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_custom_apex_rejects_app_paths(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        for path in ("/spms", "/spms/reservations", "/reservations", "/guests"):
            _assert_not_available(_get(acacia_tenant, CUSTOM, path))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_unverified_custom_apex_rejects_app_paths(acacia_tenant):
    _set_aliases(apex_verified=False, app_verified=False)
    try:
        _assert_not_available(_get(acacia_tenant, CUSTOM, "/reservations"))
        _assert_not_available(_get(acacia_tenant, CUSTOM, "/spms"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_slug_host_redirect_preserved_when_verified(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        r = _get(acacia_tenant, SLUG_HOST, "/")
        assert r.status_code == 301 and r.headers["location"] == f"https://{CUSTOM}/"
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_slug_host_serves_when_custom_pending(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=False)
    try:
        _assert_storefront(_get(acacia_tenant, SLUG_HOST, "/"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_verified_app_host_serves_app(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        r = _get(acacia_tenant, f"spms.{CUSTOM}", "/")
        assert r.status_code == 200, r.text[:300]
        assert "Not available on this host" not in r.text
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_custom_apex_locked_with_unlock_gate_serves_public(acacia_tenant, monkeypatch):
    monkeypatch.setenv("SPMS_REQUIRE_UNLOCK_FOR_APP", "1")
    _set_aliases(apex_verified=False, app_verified=False)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)


def test_custom_apex_public_disabled_still_rejected(acacia_tenant):
    with tenant.tenant_context(SLUG):
        services.set_setting("public_page_enabled", "false")
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        _assert_not_available(_get(acacia_tenant, CUSTOM, "/"))
    finally:
        _set_aliases(apex_verified=True, app_verified=True, present=False)
