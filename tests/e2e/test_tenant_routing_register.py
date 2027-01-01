"""Tenant host routing + public /register E2E (single-process, file-per-tenant).

Server: ``tenant_server`` fixture (tests/e2e/conftest.py) — uvicorn subprocess
with SPMS_TENANT_HOST_ROUTING=1, SPMS_TENANT_BASE_DOMAIN=spmsos.com,
SPMS_TENANT_REGISTRATION_ENABLED=1, an env alias ``acacia.spmsos.com`` →
local-default, and a provisioned ``sunny`` tenant (Sunny Camp) alongside the
default tenant (Acacia Default Camp).

Browser-vs-HTTP split (no fake passes): a Chromium navigation to
``sunny.spmsos.com`` would not reach the loopback test server (the name does
not resolve here, and fetch() forbids setting the Host header), so host-routing
assertions send a real HTTP request to the live uvicorn subprocess via
http.client with an explicit ``Host`` header. That still exercises the full
server stack (tenant middleware, provisioning guard, per-tenant DB routing).
The browser is used for the /register form on the default 127.0.0.1 host,
where registration is available.

Two behaviours asserted here follow the code as written, not assumptions:
- Honeypot submissions are rejected with an "Invalid submission." error flash
  (ui/web/routes/saas.py), not a fake success; the security invariant tested
  is that no pending row is created.
- ``acacia`` is NOT in RESERVED_TENANT_SLUGS (src/app_core/tenant.py) — it is
  only an alias host via env — so reserved-slug rejection is tested with
  genuinely reserved slugs (``app``, ``www``).
"""

from __future__ import annotations

import http.client
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect


def _fetch(tenant_server, path: str, host: str) -> tuple[int, dict[str, str], str]:
    """GET ``path`` from the live server with an explicit Host header.

    Redirects are NOT followed so redirect assertions can inspect the status
    code and Location header directly.
    """
    port = urlparse(tenant_server.base_url).port
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path, headers={"Host": host, "Accept": "*/*"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def _tenant_row(data_dir: Path, slug: str) -> dict | None:
    """Control-DB (default tenant) registry row for ``slug``, or None."""
    conn = sqlite3.connect(str(Path(data_dir) / "property_manager.db"), timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT tenant_key, name, status FROM saas_tenants WHERE tenant_key = ?",
            (slug,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _submit_register(page, tenant_server, *, slug="", camp_name="", owner_email="", honeypot=""):
    """Drive the /register form on the default host and submit it.

    HTML5 validation is disabled (form.noValidate) because server-side
    validation messages are what these tests assert; native ``required`` /
    ``type=email`` / ``pattern`` checks would mask them.
    """
    page.goto(tenant_server.base_url + "/register", wait_until="domcontentloaded")
    page.evaluate("() => { document.forms[0].noValidate = true; }")
    if slug:
        page.fill('input[name="tenant_slug"]', slug)
    if camp_name:
        page.fill('input[name="camp_name"]', camp_name)
    if owner_email:
        page.fill('input[name="owner_email"]', owner_email)
    if honeypot:
        page.evaluate(
            """(value) => { document.querySelector("input[name='website']").value = value; }""",
            honeypot,
        )
    page.locator('button[type="submit"]').first.click()
    page.wait_for_load_state("domcontentloaded")


# ── /register form (browser, default host) ────────────────────────────────────


def test_register_page_generic_branding(tenant_server, page):
    resp = page.goto(tenant_server.base_url + "/register", wait_until="domcontentloaded")
    assert resp is not None and resp.status == 200
    expect(page.locator('input[name="tenant_slug"]')).to_be_visible()
    expect(page.locator('input[name="camp_name"]')).to_be_visible()
    expect(page.locator('input[name="owner_email"]')).to_be_visible()
    html = page.content()
    assert "SPMS OS Cloud" in html
    # Generic operator-facing page: no tenant business name leaks into it.
    assert tenant_server.default_business_name not in html
    assert tenant_server.sunny_business_name not in html


def test_register_valid_submit_creates_pending_row(tenant_server, page):
    _submit_register(
        page,
        tenant_server,
        slug="e2e-new-camp",
        camp_name="E2E New Camp",
        owner_email="owner@example.com",
    )
    expect(page.get_by_text("Registration received")).to_be_visible()
    expect(page.get_by_text("awaiting approval")).to_be_visible()
    row = _tenant_row(tenant_server.data_dir, "e2e-new-camp")
    assert row is not None
    assert row["status"] == "pending"
    assert row["name"] == "E2E New Camp"


def test_register_honeypot_creates_no_pending_row(tenant_server, page):
    # Current server behaviour (routes/saas.py): a filled honeypot ("website")
    # is rejected with an error flash. The invariant that matters: no row.
    _submit_register(
        page,
        tenant_server,
        slug="honeypot-camp",
        camp_name="Honeypot Camp",
        owner_email="bot@example.com",
        honeypot="https://spam.example.com",
    )
    expect(page.get_by_text("Invalid submission.")).to_be_visible()
    assert _tenant_row(tenant_server.data_dir, "honeypot-camp") is None


def test_register_invalid_email_shows_error(tenant_server, page):
    _submit_register(
        page,
        tenant_server,
        slug="bad-email-camp",
        camp_name="Bad Email Camp",
        owner_email="not-an-email",
    )
    expect(page.get_by_text("A valid owner email is required.")).to_be_visible()
    assert _tenant_row(tenant_server.data_dir, "bad-email-camp") is None


def test_register_missing_fields_show_errors(tenant_server, page):
    _submit_register(page, tenant_server)
    expect(page.get_by_text("Subdomain must be lowercase")).to_be_visible()

    _submit_register(
        page,
        tenant_server,
        slug="missing-name-camp",
        owner_email="owner@example.com",
    )
    expect(page.get_by_text("Camp/property name is required.")).to_be_visible()
    assert _tenant_row(tenant_server.data_dir, "missing-name-camp") is None


def test_reserved_slug_registration_rejected(tenant_server, page):
    # "app" and "www" are in RESERVED_TENANT_SLUGS (src/app_core/tenant.py).
    # ("acacia" is deliberately not tested here: it is an alias host only,
    # not a reserved slug.)
    for slug in ("app", "www"):
        _submit_register(
            page,
            tenant_server,
            slug=slug,
            camp_name="Reserved Camp",
            owner_email="owner@example.com",
        )
        expect(page.get_by_text("That subdomain is reserved.")).to_be_visible()
        assert _tenant_row(tenant_server.data_dir, slug) is None


# ── Host routing (HTTP Host header against the live server) ───────────────────


def test_unknown_tenant_host_returns_404(tenant_server):
    for path in ("/", "/public"):
        status, _headers, body = _fetch(tenant_server, path, "ghost.spmsos.com")
        assert status == 404, f"{path}: {body[:200]}"
        assert "Unknown tenant" in body


def test_sunny_tenant_host_serves_sunny_branding(tenant_server):
    status, _headers, body = _fetch(tenant_server, "/public", tenant_server.sunny_host)
    assert status == 200, body[:500]
    assert tenant_server.sunny_business_name in body
    assert tenant_server.sunny_tagline in body
    assert tenant_server.default_business_name not in body

    status, _headers, body = _fetch(tenant_server, "/api/public/catalog", tenant_server.sunny_host)
    assert status == 200, body[:500]
    catalog = json.loads(body)
    assert catalog["property"]["name"] == tenant_server.sunny_business_name


def test_tenant_isolation_between_default_and_sunny(tenant_server):
    status, _h, default_body = _fetch(tenant_server, "/public", tenant_server.default_host)
    assert status == 200, default_body[:500]
    assert tenant_server.default_business_name in default_body
    assert tenant_server.sunny_business_name not in default_body
    assert tenant_server.sunny_tagline not in default_body

    status, _h, sunny_body = _fetch(tenant_server, "/public", tenant_server.sunny_host)
    assert status == 200, sunny_body[:500]
    assert tenant_server.sunny_business_name in sunny_body
    assert tenant_server.default_business_name not in sunny_body

    status, _h, catalog_body = _fetch(tenant_server, "/api/public/catalog", tenant_server.default_host)
    assert status == 200, catalog_body[:500]
    assert json.loads(catalog_body)["property"]["name"] == tenant_server.default_business_name


def test_alias_host_serves_default_tenant_branding(tenant_server):
    status, _headers, body = _fetch(tenant_server, "/public", tenant_server.alias_host)
    assert status == 200, body[:500]
    assert tenant_server.default_business_name in body
    assert tenant_server.sunny_business_name not in body

    # Alias root: public face of the tenant, served at / (default tenant
    # has public_page_enabled=true in this fixture; public-root rewrite).
    status, _headers, body = _fetch(tenant_server, "/", tenant_server.alias_host)
    assert status == 200, body[:500]
    assert tenant_server.default_business_name in body


def test_operator_host_restrictions(tenant_server):
    # App UI paths are blocked on the operator host...
    status, _headers, body = _fetch(tenant_server, "/settings", tenant_server.operator_host)
    assert status == 404
    assert "Not available on this host" in body

    # ...root serves the public page (public enabled on default tenant;
    # public-root rewrite serves it at / with no redirect hop)...
    status, _headers, body = _fetch(tenant_server, "/", tenant_server.operator_host)
    assert status == 200, body[:500]
    assert tenant_server.default_business_name in body

    # ...and registration stays available.
    status, _headers, body = _fetch(tenant_server, "/register", tenant_server.operator_host)
    assert status == 200, body[:500]
    assert "Register your camp" in body


def test_health_endpoints_on_tenant_host(tenant_server):
    for path in ("/health", "/healthz", "/readyz"):
        status, _headers, body = _fetch(tenant_server, path, tenant_server.sunny_host)
        assert status == 200, f"{path}: {body[:200]}"
    status, _headers, body = _fetch(tenant_server, "/healthz", tenant_server.sunny_host)
    assert json.loads(body)["service"] == "property-manager-web"


def test_settings_shell_served_when_unlock_gate_off(tenant_server):
    # SPMS_REQUIRE_UNLOCK_FOR_APP is unset/"0" for tenant_server: the
    # middleware must NOT redirect a locked session to /unlock for public pages.
    status, _headers, body = _fetch(tenant_server, "/", tenant_server.default_host)
    assert status == 200, body[:500]
    # /settings renders stored settings and is unlock-gated by its own handler.
    status, headers, _body = _fetch(tenant_server, "/settings", tenant_server.default_host)
    assert status == 303
    assert "/unlock" in headers.get("location", "")
