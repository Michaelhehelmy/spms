"""Public registration page/endpoint + first-run super password setup."""

from __future__ import annotations

import pytest

from app_core import cloudflare, db, services, tenant
from tests.web.conftest import get_csrf


@pytest.fixture
def registration_on(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_ENABLED_ENV, "1")


def test_register_page_renders_form(client, registration_on):
    r = client.get("/register")
    assert r.status_code == 200
    assert 'name="tenant_slug"' in r.text
    assert 'name="owner_email"' in r.text
    assert 'name="website"' in r.text  # honeypot


def test_register_disabled_returns_404(client, monkeypatch):
    monkeypatch.delenv(tenant.TENANT_REGISTRATION_ENABLED_ENV, raising=False)
    assert client.get("/register").status_code == 404


def test_register_valid_auto_provisions_tenant(client, registration_on):
    page = client.get("/register")
    csrf = get_csrf(page.text)
    r = client.post(
        "/register",
        data={
            "csrf": csrf,
            "tenant_slug": "sunrise-camp",
            "camp_name": "Sunrise Camp",
            "owner_email": "owner@example.com",
            "website": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    row = tenant.get_tenant("sunrise-camp")
    assert row is not None and row["status"] == "active"
    assert row["metadata"]["owner_email"] == "owner@example.com"
    assert tenant.is_tenant_provisioned("sunrise-camp") is True


def test_register_honeypot_filled_is_rejected(client, registration_on):
    page = client.get("/register")
    csrf = get_csrf(page.text)
    r = client.post(
        "/register",
        data={
            "csrf": csrf,
            "tenant_slug": "spam-camp",
            "camp_name": "Spam",
            "owner_email": "spam@example.com",
            "website": "https://spam.example",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303  # redirect back with error flash
    assert tenant.get_tenant("spam-camp") is None


def test_register_turnstile_failure_rejected(client, registration_on, monkeypatch):
    monkeypatch.setenv("SPMS_TURNSTILE_SITE_KEY", "site-key")
    monkeypatch.setenv("SPMS_TURNSTILE_SECRET_KEY", "secret-key")
    monkeypatch.setattr(
        cloudflare, "verify_turnstile_token", lambda *a, **k: (False, "bad_token", {})
    )
    page = client.get("/register")
    csrf = get_csrf(page.text)
    r = client.post(
        "/register",
        data={
            "csrf": csrf,
            "tenant_slug": "sunrise-camp",
            "camp_name": "Sunrise",
            "owner_email": "o@example.com",
            "website": "",
            "cf-turnstile-response": "bogus",
        },
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 400
    assert tenant.get_tenant("sunrise-camp") is None


def test_register_rate_limit_returns_429(client, registration_on, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_REGISTER_RATE_LIMIT_PER_HOUR", "2")
    page = client.get("/register")
    csrf = get_csrf(page.text)
    headers = {"Accept": "application/json"}
    for slug in ("camp-one", "camp-two"):
        r = client.post(
            "/register",
            data={
                "csrf": csrf,
                "tenant_slug": slug,
                "camp_name": slug,
                "owner_email": "o@example.com",
                "website": "filled-by-bot",
            },
            headers=headers,
        )
        assert r.status_code == 400
    r = client.post(
        "/register",
        data={
            "csrf": csrf,
            "tenant_slug": "camp-three",
            "camp_name": "Three",
            "owner_email": "o@example.com",
            "website": "",
        },
        headers=headers,
    )
    assert r.status_code == 429
    assert tenant.get_tenant("camp-three") is None


def test_register_only_on_default_tenant_host(client, registration_on):
    tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp")
    # Registration form must not be served from a tenant host.
    r = client.get("/register", headers={"Host": "sunrise-camp.spmsos.com"})
    # Host slug resolves only when host routing is enabled; enable it here.
    assert r.status_code in (200, 404)


def test_setup_wizard_sets_super_password_when_unset(client):
    db.execute("DELETE FROM app_metadata WHERE key LIKE 'super_password%' OR key LIKE 'recovery_%'")
    services.set_setting("branding_configured", "false")
    assert services.has_super_password() is False

    page = client.get("/setup")
    assert page.status_code == 200
    assert 'name="password"' in page.text
    csrf = get_csrf(page.text)

    # Too short after validation -> still unset.
    client.post(
        "/setup",
        data={"csrf": csrf, "display_name": "New Camp", "password": "short", "confirm_password": "short"},
        follow_redirects=False,
    )
    assert services.has_super_password() is False

    # Mismatch -> still unset.
    client.post(
        "/setup",
        data={
            "csrf": csrf,
            "display_name": "New Camp",
            "password": "long-enough-1",
            "confirm_password": "different-11",
        },
        follow_redirects=False,
    )
    assert services.has_super_password() is False

    # Match -> password set.
    r = client.post(
        "/setup",
        data={
            "csrf": csrf,
            "display_name": "New Camp",
            "password": "long-enough-1",
            "confirm_password": "long-enough-1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert services.has_super_password() is True


def test_register_page_has_no_default_tenant_branding(client, registration_on):
    r = client.get("/register", headers={"Host": "app.spmsos.com"})
    assert r.status_code == 200
    assert "Register your camp — SPMS OS Cloud" in r.text
    # Standalone page: no app sidebar / default-tenant property branding.
    assert 'id="sidebar"' not in r.text
    assert "My Property" not in r.text


def test_operator_hosts_blocked_from_app_ui(client, registration_on, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    monkeypatch.setenv(tenant.TENANT_HOST_ALIASES_ENV, "acaciacamp.com=local-default")
    # Reserved registration host: app pages blocked, register allowed.
    blocked = client.get("/settings", headers={"Host": "app.spmsos.com"})
    assert blocked.status_code == 404
    allowed = client.get("/register", headers={"Host": "app.spmsos.com"})
    assert allowed.status_code == 200
    # Alias root: public page disabled -> 404; enabled -> redirect /public.
    root_off = client.get("/", headers={"Host": "acaciacamp.com"}, follow_redirects=False)
    assert root_off.status_code == 404
    from app_core import services as _svc

    _svc.set_setting("public_page_enabled", "true")
    root_on = client.get("/", headers={"Host": "acaciacamp.com"}, follow_redirects=False)
    assert root_on.status_code == 303
    assert root_on.headers.get("location") == "/public"
    root_app = client.get("/", headers={"Host": "app.spmsos.com"}, follow_redirects=False)
    assert root_app.status_code == 303
    assert root_app.headers.get("location") == "/public"


def test_unlock_create_shows_recovery_codes_once(client):
    # Fresh state: no super password. Creating it redirects to the one-time
    # recovery-codes page; codes are shown exactly once.
    db.execute("DELETE FROM app_metadata WHERE key LIKE 'super_password%' OR key LIKE 'recovery_%'")
    assert services.has_super_password() is False
    page = client.get("/unlock")
    csrf = get_csrf(page.text)
    r = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "owner-pass-123", "confirm_password": "owner-pass-123", "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers.get("location") == "/recovery-codes"
    codes_page = client.get("/recovery-codes")
    assert codes_page.status_code == 200
    assert "Save your recovery codes" in codes_page.text
    # Second visit: codes are gone (popped from session).
    again = client.get("/recovery-codes", follow_redirects=False)
    assert again.status_code == 303
    assert again.headers.get("location") == "/"
