"""Same-account auto-provisioning for custom domains (mocked CF API).

When a tenant's domain is a zone in the platform's Cloudflare account,
registration creates DNS records automatically (provision_mode='auto');
otherwise the manual flow stores CF hostname ids and polling stamps
verified_at once Cloudflare reports the hostnames active.
"""

from __future__ import annotations

import pytest

from app_core import services, tenant
from app_core.services import custom_domains as cd
from tests.web.conftest import get_csrf

SLUG = "beachcamp"
DOMAIN = "beachcamp.com"
SLUG_HOST = f"{SLUG}.spmsos.com"
PLATFORM_ZONE = "platformzone"
TENANT_ZONE = "tenantzone"
ACCOUNT = "platformacct"


class FakeCF:
    """Minimal Cloudflare API fake recording calls."""

    def __init__(self, *, zone_account=ACCOUNT, zone_present=True, cname_fails=False, active=False):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.zone_account = zone_account
        self.zone_present = zone_present
        self.cname_fails = cname_fails
        self.active = active

    def __call__(self, method, path, body=None, timeout=30):
        self.calls.append((method, path, body))
        m = method.upper()
        if m == "GET" and path.startswith("/zones?"):
            if not self.zone_present:
                return 200, {"success": True, "result": []}
            return 200, {
                "success": True,
                "result": [
                    {
                        "id": TENANT_ZONE,
                        "name": DOMAIN,
                        "status": "active",
                        "account": {"id": self.zone_account},
                    }
                ],
            }
        if m == "POST" and path == cd._zone_path():
            hostname = str((body or {}).get("hostname") or "")
            return 200, {
                "success": True,
                "result": {
                    "id": f"cfid-{hostname}",
                    "hostname": hostname,
                    "status": "active" if self.active else "pending",
                    "ssl": {"status": "active" if self.active else "pending"},
                },
            }
        if m == "POST" and path.endswith("/dns_records"):
            if self.cname_fails and (body or {}).get("type") == "CNAME":
                return 400, {"success": False, "errors": [{"code": 81053, "message": "CNAME at apex is not allowed"}]}
            return 200, {"success": True, "result": {"id": "dns-1", **(body or {})}}
        if m == "GET" and "/custom_hostnames/" in path:
            cf_id = path.rsplit("/", 1)[-1]
            hostname = cf_id.removeprefix("cfid-")
            return 200, {
                "success": True,
                "result": {
                    "id": cf_id,
                    "hostname": hostname,
                    "status": "active" if self.active else "pending_validation",
                    "ssl": {"status": "active" if self.active else "pending"},
                },
            }
        if m == "GET" and "/custom_hostnames?" in path:
            from urllib.parse import parse_qs, urlparse

            hostname = parse_qs(urlparse(path).query).get("hostname", [""])[0]
            return 200, {
                "success": True,
                "result": [
                    {
                        "id": f"cfid-{hostname}",
                        "hostname": hostname,
                        "status": "active" if self.active else "pending",
                        "ssl": {"status": "active" if self.active else "pending"},
                    }
                ],
            }
        if m == "PATCH" and "/custom_hostnames/" in path:
            cf_id = path.rsplit("/", 1)[-1]
            return 200, {
                "success": True,
                "result": {
                    "id": cf_id,
                    "hostname": cf_id.removeprefix("cfid-"),
                    "status": "active" if self.active else "pending",
                    "ssl": {"status": "active" if self.active else "pending"},
                },
            }
        return 404, {"success": False, "errors": [{"message": f"unmocked {m} {path}"}]}

    def dns_posts(self):
        return [b for (m, p, b) in self.calls if m == "POST" and p.endswith("/dns_records")]


@pytest.fixture()
def cf_env(monkeypatch):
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
    monkeypatch.setenv("CF_PLATFORM_ZONE_ID", PLATFORM_ZONE)
    monkeypatch.setenv("CF_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("CF_SAAS_FALLBACK_ORIGIN", "origin.spmsos.com")


@pytest.fixture()
def beach_tenant(client, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    tenant.provision_tenant_data(SLUG, name="Beach Camp", plan_name="starter")
    with tenant.tenant_context(SLUG):
        services.set_super_password("testpass")
        services.set_setting("public_page_enabled", "true")
        rid = services.add_room("B1", "Beach Hut", 80.0)
        services.update_room_public_fields(
            rid, "testpass", description="Beach room", capacity_guests=2, is_public=True
        )
    return client


def _install(fake, monkeypatch):
    monkeypatch.setattr(cd, "_http_request", fake)
    return fake


# ── Service-level flows ─────────────────────────────────────────────────────


def test_same_account_auto_provisions_dns(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(), monkeypatch)
    with tenant.tenant_context(SLUG):
        out = cd.register_custom_domain(SLUG, DOMAIN)
    assert out["provision_mode"] == "auto"
    assert out["same_account"] is True
    assert out["dns"] and out["dns"]["mode"] == "cname"
    posts = fake.dns_posts()
    assert [p["name"] for p in posts] == ["@", "spms"]
    assert all(p["type"] == "CNAME" and p["content"] == "origin.spmsos.com" for p in posts)

    rows = {r["hostname"]: r for r in cd.list_custom_domains(SLUG)}
    assert rows[DOMAIN]["cf_hostname_id"] == f"cfid-{DOMAIN}"
    assert rows[f"spms.{DOMAIN}"]["cf_hostname_id"] == f"cfid-spms.{DOMAIN}"
    assert rows[DOMAIN]["provision_mode"] == "auto"
    assert rows[DOMAIN]["verified_at"] is None


def test_different_account_manual_flow(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(zone_account="someone-else"), monkeypatch)
    out = cd.register_custom_domain(SLUG, DOMAIN)
    assert out["provision_mode"] == "manual"
    assert out["same_account"] is False
    assert fake.dns_posts() == []
    rows = {r["hostname"]: r for r in cd.list_custom_domains(SLUG)}
    assert rows[DOMAIN]["cf_hostname_id"] == f"cfid-{DOMAIN}"
    assert rows[DOMAIN]["provision_mode"] == "manual"


def test_no_zone_manual_flow(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(zone_present=False), monkeypatch)
    out = cd.register_custom_domain(SLUG, DOMAIN)
    assert out["provision_mode"] == "manual"
    assert fake.dns_posts() == []


def test_same_account_cname_failure_falls_back_to_a_records(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(cname_fails=True), monkeypatch)
    monkeypatch.setattr(cd, "_resolve_fallback_ipv4s", lambda host: ["203.0.113.10"])
    out = cd.register_custom_domain(SLUG, DOMAIN)
    assert out["provision_mode"] == "auto"
    assert out["dns"]["mode"] == "a"
    a_posts = [p for p in fake.dns_posts() if p["type"] == "A"]
    assert {p["name"] for p in a_posts} == {"@", "spms"}
    assert all(p["content"] == "203.0.113.10" for p in a_posts)


def test_same_account_dns_failure_falls_back_to_manual(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(cname_fails=True), monkeypatch)
    monkeypatch.setattr(cd, "_resolve_fallback_ipv4s", lambda host: [])
    out = cd.register_custom_domain(SLUG, DOMAIN)
    assert out["provision_mode"] == "manual"
    assert out["dns_error"]


def test_polling_stamps_verified_at(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(), monkeypatch)
    cd.register_custom_domain(SLUG, DOMAIN)
    assert tenant.resolve_verified_custom_domain(SLUG) is None

    fake.active = True
    out = cd.refresh_custom_domain_status(DOMAIN)
    assert out[DOMAIN]["verified_at"]
    assert out[f"spms.{DOMAIN}"]["verified_at"]
    assert tenant.resolve_verified_custom_domain(SLUG) == DOMAIN


def test_verify_button_path_polls_by_id(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(), monkeypatch)
    cd.register_custom_domain(SLUG, DOMAIN)
    fake.active = True
    out = cd.verify_custom_domain(DOMAIN)
    assert out["verified_at"] and out["app_verified_at"]
    assert tenant.resolve_verified_custom_domain(SLUG) == DOMAIN


def test_dns_payload_helpers():
    cname = cd.build_dns_record_payloads(DOMAIN, "origin.spmsos.com")
    assert [(p["type"], p["name"], p["content"]) for p in cname] == [
        ("CNAME", "@", "origin.spmsos.com"),
        ("CNAME", "spms", "origin.spmsos.com"),
    ]
    a = cd.build_dns_record_payloads(DOMAIN, "origin.spmsos.com", ips=["192.0.2.1", "192.0.2.2"])
    assert len(a) == 4 and all(p["type"] == "A" for p in a)


def test_same_account_detection(monkeypatch):
    monkeypatch.setenv("CF_ACCOUNT_ID", ACCOUNT)
    zone = {"id": "z1", "status": "active", "account": {"id": ACCOUNT}}
    assert cd.is_same_account_zone(zone) is True
    assert cd.is_same_account_zone({**zone, "account": {"id": "other"}}) is False
    assert cd.is_same_account_zone({**zone, "status": "pending"}) is False
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    assert cd.is_same_account_zone(zone) is True


# ── Web flow: fresh tenant adds domain -> live ──────────────────────────────


def _unlock(client, host):
    page = client.get("/unlock", headers={"Host": host}, follow_redirects=False)
    csrf = get_csrf(page.text)
    r = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "testpass", "next": "/"},
        headers={"Host": host},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text[:300]


def test_fresh_tenant_custom_domain_goes_live(beach_tenant, cf_env, monkeypatch):
    fake = _install(FakeCF(), monkeypatch)
    c = beach_tenant
    _unlock(c, SLUG_HOST)

    page = c.get("/settings/custom-domains", headers={"Host": SLUG_HOST}, follow_redirects=False)
    assert page.status_code == 200, page.text[:300]
    r = c.post(
        "/settings/custom-domains/add",
        data={"csrf": get_csrf(page.text), "domain": DOMAIN},
        headers={"Host": SLUG_HOST},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text[:300]
    rows = {row["hostname"]: row for row in cd.list_custom_domains(SLUG)}
    assert rows[DOMAIN]["provision_mode"] == "auto"
    assert fake.dns_posts(), "expected automatic DNS creation"

    # Certificates issue; the settings page poll stamps verified_at.
    fake.active = True
    page = c.get("/settings/custom-domains", headers={"Host": SLUG_HOST}, follow_redirects=False)
    assert page.status_code == 200
    assert DOMAIN in page.text
    assert tenant.resolve_verified_custom_domain(SLUG) == DOMAIN

    # Custom apex serves the storefront; slug host 301s to it.
    r = c.get("/", headers={"Host": DOMAIN}, follow_redirects=False)
    assert r.status_code == 200 and "Beach Hut" in r.text
    r = c.get("/", headers={"Host": SLUG_HOST}, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == f"https://{DOMAIN}/"
