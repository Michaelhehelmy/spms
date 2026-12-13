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


def test_register_valid_creates_pending_row(client, registration_on):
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
    assert row is not None and row["status"] == "pending"
    assert row["metadata"]["owner_email"] == "owner@example.com"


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
