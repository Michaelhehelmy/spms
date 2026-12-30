"""Tenant-facing payout settings page."""

from __future__ import annotations

import json

from app_core import mode, services, tenant
from tests.web.conftest import get_csrf, set_session

HOST_HEADERS = {"Host": "sunrise-camp.spmsos.com"}


def _hosted_env(monkeypatch, *, demo: bool = True) -> None:
    if demo:
        monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")


def _provision(plan: str = "starter") -> dict:
    result = tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp", plan_name=plan)
    with tenant.tenant_context("sunrise-camp"):
        services.set_super_password("testpass")
    return result


def test_payouts_page_requires_unlock(client, monkeypatch):
    _hosted_env(monkeypatch)
    _provision()
    set_session(client, unlocked=False)
    r = client.get("/settings/payouts", headers=HOST_HEADERS, follow_redirects=False)
    assert r.status_code == 303
    assert "/unlock" in (r.headers.get("location") or "")


def test_payouts_page_renders(client, monkeypatch):
    _hosted_env(monkeypatch)
    _provision()
    set_session(client, unlocked=True)
    r = client.get("/settings/payouts", headers=HOST_HEADERS)
    assert r.status_code == 200
    assert "Payout settings" in r.text
    assert "Save payout settings" in r.text


def test_payouts_page_local(client):
    set_session(client, unlocked=True)
    r = client.get("/settings/payouts")
    assert r.status_code == 200
    assert "Payout settings" in r.text


def test_payouts_update(client, monkeypatch):
    _hosted_env(monkeypatch)
    _provision()
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/settings/payouts",
        data={
            "csrf": csrf,
            "destination_type": "bank",
            "details": json.dumps({"account": "123", "bank": "CIB"}),
            "currency": "EGP",
            "password": "testpass",
        },
        headers=HOST_HEADERS,
        follow_redirects=False,
    )
    assert r.status_code == 303

    with tenant.tenant_context("sunrise-camp"):
        from app_core.services import payouts

        s = payouts.get_tenant_payout_settings()
    assert s is not None
    assert s["destination_type"] == "bank"
    assert s["details"] == {"account": "123", "bank": "CIB"}
    assert s["currency"] == "EGP"

    page = client.get("/settings/payouts", headers=HOST_HEADERS)
    assert "Payout settings updated." in page.text


def test_payouts_update_extra_fields(client, monkeypatch):
    _hosted_env(monkeypatch)
    _provision()
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/settings/payouts",
        data={"csrf": csrf, "destination_type": "wallet", "account": "0100", "phone": "0100", "password": "testpass"},
        headers=HOST_HEADERS,
        follow_redirects=False,
    )
    assert r.status_code == 303

    with tenant.tenant_context("sunrise-camp"):
        from app_core.services import payouts

        s = payouts.get_tenant_payout_settings()
    assert s["destination_type"] == "wallet"
    assert s["details"].get("account") == "0100"


def test_subscription_links_to_payouts(client, monkeypatch):
    _hosted_env(monkeypatch)
    _provision()
    set_session(client, unlocked=True)
    r = client.get("/settings/subscription", headers=HOST_HEADERS)
    assert r.status_code == 200
    assert "/settings/payouts" in r.text
