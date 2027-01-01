"""Admin-console custom domain management (add / verify / provision / remove).

Admin actions reuse the tenant-side service functions (register_custom_domain,
refresh_custom_domain_status, reprovision_custom_domain, remove_custom_domain),
so same-account auto-provisioning behaves identically from the console.
Every action is audit-logged under the platform-admin actor.
"""

from __future__ import annotations

import pytest

from app_core import mode, services, tenant
from app_core.services import custom_domains as cd
from tests.web.conftest import set_session
from tests.web.test_custom_domain_provisioning import ACCOUNT, DOMAIN, FakeCF

ADMIN_HOST = {"Host": "admin.spmsos.com"}
SUNRISE = "sunrise-camp"
PINE = "pine-lodge"
SUNRISE_HOST = f"{SUNRISE}.spmsos.com"


def _cf_env(monkeypatch):
    for name in (
        "CLOUDFLARE_API_TOKEN",
        "SPMS_CF_API_TOKEN",
        "CLOUDFLARE_ZONE_ID",
        "CF_ZONE_ID",
        "SPMS_CF_ZONE_ID",
        "SPMS_CLOUDFLARE_ZONE_ID",
        "CLOUDFLARE_ACCOUNT_ID",
        "SPMS_CF_ACCOUNT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CF_API_TOKEN", "test-token")
    monkeypatch.setenv("CF_PLATFORM_ZONE_ID", "platformzone")
    monkeypatch.setenv("CF_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("CF_SAAS_FALLBACK_ORIGIN", "origin.spmsos.com")


def _provision_public(key: str):
    tenant.provision_tenant_data(key, name=key.replace("-", " ").title(), plan_name="starter")
    with tenant.tenant_context(key):
        services.set_super_password("testpass")
        services.set_setting("public_page_enabled", "true")
        rid = services.add_room("A1", "Deluxe", 100.0)
        services.update_room_public_fields(
            rid, "testpass", description="Room desc", capacity_guests=2, is_public=True
        )


@pytest.fixture()
def admin_env(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    _cf_env(monkeypatch)
    _provision_public(SUNRISE)
    _provision_public(PINE)
    csrf = set_session(client, unlocked=True)
    return client, csrf


def _install(fake, monkeypatch):
    monkeypatch.setattr(cd, "_http_request", fake)
    return fake


def _headers(json=False):
    h = {"Host": "admin.spmsos.com"}
    if json:
        h["Accept"] = "application/json"
    return h


def _audit_rows(action: str):
    with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
        rows = services.get_audit_log(limit=100)
    return [r for r in rows if str(r["action"]) == action]


# ── Add: same-account auto flow ─────────────────────────────────────────────


def test_admin_add_same_account_then_verify_goes_live(admin_env, monkeypatch):
    client, csrf = admin_env
    fake = _install(FakeCF(), monkeypatch)

    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is True and body["provision_mode"] == "auto"
    assert fake.dns_posts(), "expected automatic DNS creation"

    rows = {row["hostname"]: row for row in cd.list_custom_domains(SUNRISE)}
    assert rows[DOMAIN]["provision_mode"] == "auto"
    assert rows[DOMAIN]["cf_hostname_id"] == f"cfid-{DOMAIN}"

    audits = _audit_rows("custom_domain_add")
    assert audits and str(audits[0]["actor"]) == "platform-admin"
    assert str(audits[0]["target_id"]) == SUNRISE

    # Certs issue; admin re-verify polls by stored CF id and stamps verified.
    fake.active = True
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains/{DOMAIN}/verify",
        data={"csrf": csrf},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200 and r.json()["verified"] is True, r.text[:300]
    assert tenant.resolve_verified_custom_domain(SUNRISE) == DOMAIN

    # Apex serves the storefront; slug host 301s to it.
    r = client.get("/", headers={"Host": DOMAIN}, follow_redirects=False)
    assert r.status_code == 200 and "Deluxe" in r.text
    r = client.get("/", headers={"Host": SUNRISE_HOST}, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == f"https://{DOMAIN}/"


# ── Add: different-account manual flow ──────────────────────────────────────


def test_admin_add_different_account_manual(admin_env, monkeypatch):
    client, csrf = admin_env
    fake = _install(FakeCF(zone_account="someone-else"), monkeypatch)

    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200, r.text[:300]
    assert r.json()["provision_mode"] == "manual"
    assert fake.dns_posts() == []

    r = client.get(f"/admin/tenants/{SUNRISE}/domains", headers=_headers(json=True))
    assert r.status_code == 200, r.text[:300]
    groups = r.json()["domains"]
    assert len(groups) == 1 and groups[0]["domain"] == DOMAIN
    assert groups[0]["status"] == "manual_dns_required"
    assert groups[0]["dns_records"], "expected DNS instructions for manual flow"
    assert groups[0]["hostnames"][0]["cf_hostname_id"] == f"cfid-{DOMAIN}"


# ── Add: CF API error ───────────────────────────────────────────────────────


def test_admin_add_cf_error_audits_failure(admin_env, monkeypatch):
    client, csrf = admin_env
    _install(FakeCF(), monkeypatch)

    def _boom(hostname):
        raise cd.CustomDomainError("Cloudflare exploded")

    monkeypatch.setattr(cd, "_create_cf_hostname", _boom)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 400, r.text[:300]
    assert r.json()["ok"] is False
    assert cd.list_custom_domains(SUNRISE) == []
    assert _audit_rows("custom_domain_add_failed")


# ── Re-provision after zone moves into the platform account ─────────────────


def test_admin_reprovision_after_zone_moves(admin_env, monkeypatch):
    client, csrf = admin_env
    fake = _install(FakeCF(zone_account="someone-else"), monkeypatch)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.json()["provision_mode"] == "manual"

    fake.zone_account = ACCOUNT
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains/{DOMAIN}/provision",
        data={"csrf": csrf},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200, r.text[:300]
    assert r.json()["provision_mode"] == "auto"
    assert fake.dns_posts()
    assert _audit_rows("custom_domain_provision")


# ── Remove ──────────────────────────────────────────────────────────────────


def test_admin_remove_domain(admin_env, monkeypatch):
    client, csrf = admin_env
    fake = _install(FakeCF(), monkeypatch)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200

    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains/{DOMAIN}/remove",
        data={"csrf": csrf},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200, r.text[:300]
    assert cd.list_custom_domains(SUNRISE) == []
    assert any(m == "DELETE" for (m, _p, _b) in fake.calls)
    assert _audit_rows("custom_domain_remove")

    # Slug host serves normally again (no canonical redirect).
    r = client.get("/", headers={"Host": SUNRISE_HOST}, follow_redirects=False)
    assert r.status_code == 200 and "Deluxe" in r.text


# ── Permission + isolation ──────────────────────────────────────────────────


def test_admin_domain_routes_require_unlock(admin_env, monkeypatch):
    client, _csrf = admin_env
    fake = _install(FakeCF(), monkeypatch)
    locked_csrf = set_session(client, unlocked=False)

    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": locked_csrf, "domain": DOMAIN},
        headers=_headers(),
        follow_redirects=False,
    )
    assert r.status_code in (303, 401)
    if r.status_code == 303:
        assert "/unlock" in (r.headers.get("location") or "")
    assert cd.list_custom_domains(SUNRISE) == []
    assert fake.calls == []


def test_admin_domain_action_isolated_per_tenant(admin_env, monkeypatch):
    client, csrf = admin_env
    _install(FakeCF(), monkeypatch)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200

    # Removing sunrise's domain via pine's route must fail and leave rows intact.
    r = client.post(
        f"/admin/tenants/{PINE}/domains/{DOMAIN}/remove",
        data={"csrf": csrf},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 404, r.text[:300]
    assert cd.list_custom_domains(SUNRISE)


# ── Views ───────────────────────────────────────────────────────────────────


def test_tenant_detail_shows_custom_domains_section(admin_env, monkeypatch):
    client, csrf = admin_env
    _install(FakeCF(), monkeypatch)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200

    page = client.get(f"/admin/tenants/{SUNRISE}", headers=ADMIN_HOST)
    assert page.status_code == 200, page.text[:300]
    assert "Custom Domains" in page.text
    assert DOMAIN in page.text
    assert "Add custom domain" in page.text
    assert "Verify now" in page.text


def test_admin_all_domains_cross_tenant(admin_env, monkeypatch):
    client, csrf = admin_env
    fake = _install(FakeCF(), monkeypatch)
    r = client.post(
        f"/admin/tenants/{SUNRISE}/domains",
        data={"csrf": csrf, "domain": DOMAIN},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200
    fake.zone_account = "someone-else"
    r = client.post(
        f"/admin/tenants/{PINE}/domains",
        data={"csrf": csrf, "domain": "pine.example.org"},
        headers=_headers(json=True),
        follow_redirects=False,
    )
    assert r.status_code == 200, r.text[:300]

    r = client.get("/admin/domains", headers=_headers(json=True))
    assert r.status_code == 200, r.text[:300]
    by_tenant = {(g["tenant_id"], g["domain"]) for g in r.json()["domains"]}
    assert (SUNRISE, DOMAIN) in by_tenant
    assert (PINE, "pine.example.org") in by_tenant
