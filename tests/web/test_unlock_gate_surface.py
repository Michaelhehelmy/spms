"""Unlock gate is surface-aware (canonical-domain follow-up).

The single-password gate (SPMS_REQUIRE_UNLOCK_FOR_APP=1) used a path-based
exemption list that predated the public surface move (/public -> /), so a
locked GET / on a public-enabled slug host (or verified custom apex)
303-redirected to /unlock instead of serving the storefront. The gate now
exempts surface == "public" (determined once in middleware via
determine_surface) while preserving the path exemptions and gating for the
app surface.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core import db, services, tenant
from tests.web.conftest import get_csrf
from ui.web.server import determine_surface

SLUG = "acacia"
CUSTOM = "acaciacamp.com"
SLUG_HOST = f"{SLUG}.spmsos.com"


@pytest.fixture()
def acacia_tenant(client, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    monkeypatch.setenv("SPMS_REQUIRE_UNLOCK_FOR_APP", "1")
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


def _set_aliases(*, apex_verified: bool, app_verified: bool):
    db.execute("DELETE FROM tenant_aliases WHERE tenant_id=?", (SLUG,))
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


def _clear_aliases():
    db.execute("DELETE FROM tenant_aliases WHERE tenant_id=?", (SLUG,))
    tenant._invalidate_alias_cache()


def _unlock(client, host=SLUG_HOST):
    page = _get(client, host, "/unlock")
    assert page.status_code == 200
    r = client.post(
        "/unlock",
        data={"csrf": get_csrf(page.text), "password": "testpass", "next": "/"},
        headers={"Host": host},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text[:300]
    return r


def _assert_storefront(r):
    assert r.status_code == 200, r.text[:300]
    assert "/unlock" not in (r.headers.get("location") or "")
    assert "Deluxe" in r.text


def _assert_gated(r, nxt: str):
    assert r.status_code == 303, r.text[:300]
    assert r.headers.get("location") == f"/unlock?next={nxt}", r.headers.get("location")


# ── Integration: locked/unlocked matrix ─────────────────────────────────────


def test_slug_root_public_locked_serves_storefront(acacia_tenant):
    _assert_storefront(_get(acacia_tenant, SLUG_HOST, "/"))


def test_slug_root_public_unlocked_serves_storefront(acacia_tenant):
    _unlock(acacia_tenant)
    _assert_storefront(_get(acacia_tenant, SLUG_HOST, "/"))


def test_slug_public_catalog_locked_unchanged(acacia_tenant):
    r = _get(acacia_tenant, SLUG_HOST, "/public/catalog")
    assert r.status_code == 200


def test_slug_root_catalog_locked_serves_storefront(acacia_tenant):
    r = _get(acacia_tenant, SLUG_HOST, "/catalog")
    assert r.status_code == 200, r.text[:300]
    assert "/unlock" not in (r.headers.get("location") or "")


def test_slug_spms_locked_still_gated(acacia_tenant):
    _assert_gated(_get(acacia_tenant, SLUG_HOST, "/spms"), "/spms")


def test_slug_spms_reservations_locked_still_gated(acacia_tenant):
    _assert_gated(_get(acacia_tenant, SLUG_HOST, "/spms/reservations"), "/spms/reservations")


def test_slug_root_public_disabled_locked_gated(acacia_tenant):
    with tenant.tenant_context(SLUG):
        services.set_setting("public_page_enabled", "false")
    _assert_gated(_get(acacia_tenant, SLUG_HOST, "/"), "/")


def test_verified_custom_apex_root_locked_serves_storefront(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
        # Canonical redirect order preserved: slug host still 301s first.
        r = _get(acacia_tenant, SLUG_HOST, "/")
        assert r.status_code == 301 and r.headers["location"] == f"https://{CUSTOM}/"
    finally:
        _clear_aliases()


def test_verified_custom_app_host_root_locked_gated(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        _assert_gated(_get(acacia_tenant, f"spms.{CUSTOM}", "/"), "/")
    finally:
        _clear_aliases()


def test_pending_custom_apex_root_locked_serves_storefront(acacia_tenant):
    # Half-verified custom domain: the apex serves the public surface at /
    # when the public page is enabled (verification gates only the slug
    # 301, per the custom-domain gate pass) — never unlock-gated.
    _set_aliases(apex_verified=True, app_verified=False)
    try:
        _assert_storefront(_get(acacia_tenant, CUSTOM, "/"))
    finally:
        _clear_aliases()


def test_apex_register_locked_still_200(acacia_tenant, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_ENABLED_ENV, "1")
    r = _get(acacia_tenant, "spmsos.com", "/register")
    assert r.status_code == 200


def test_unlock_and_health_never_gated(acacia_tenant):
    assert _get(acacia_tenant, SLUG_HOST, "/unlock").status_code == 200
    assert _get(acacia_tenant, SLUG_HOST, "/healthz").status_code == 200


def test_gate_disabled_slug_root_200(acacia_tenant, monkeypatch):
    monkeypatch.setenv("SPMS_REQUIRE_UNLOCK_FOR_APP", "0")
    _assert_storefront(_get(acacia_tenant, SLUG_HOST, "/"))


# ── Unit: determine_surface branches ────────────────────────────────────────


def _fake_request(host: str, path: str, *, spms_entry: bool = False):
    return SimpleNamespace(
        headers={"host": host},
        url=SimpleNamespace(path=path),
        scope={"path": path},
        state=SimpleNamespace(spms_entry=spms_entry),
    )


def test_determine_surface_admin_host(acacia_tenant):
    with tenant.tenant_context(SLUG):
        assert determine_surface(_fake_request("admin.spmsos.com", "/")) == "admin"


def test_determine_surface_verified_custom_hosts(acacia_tenant):
    _set_aliases(apex_verified=True, app_verified=True)
    try:
        with tenant.tenant_context(SLUG):
            assert determine_surface(_fake_request(f"spms.{CUSTOM}", "/")) == "app"
            assert determine_surface(_fake_request(CUSTOM, "/")) == "public"
            assert determine_surface(_fake_request(CUSTOM, "/catalog")) == "public"
    finally:
        _clear_aliases()


def test_determine_surface_slug_host(acacia_tenant):
    with tenant.tenant_context(SLUG):
        # Public enabled: root and /public/* are public; /spms entries are app.
        assert determine_surface(_fake_request(SLUG_HOST, "/")) == "public"
        assert determine_surface(_fake_request(SLUG_HOST, "/public/catalog")) == "public"
        assert determine_surface(_fake_request(SLUG_HOST, "/spms/reservations", spms_entry=True)) == "app"
        # Post-rewrite shape: scope path already stripped of /spms.
        assert determine_surface(_fake_request(SLUG_HOST, "/reservations", spms_entry=True)) == "app"
        assert determine_surface(_fake_request(SLUG_HOST, "/reservations")) == "app"
        # Public disabled: root falls back to the app surface.
        services.set_setting("public_page_enabled", "false")
        assert determine_surface(_fake_request(SLUG_HOST, "/")) == "app"


def test_determine_surface_apex(acacia_tenant):
    with tenant.tenant_context(SLUG):
        assert determine_surface(_fake_request("spmsos.com", "/register")) == "apex"
