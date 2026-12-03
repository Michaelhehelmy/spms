"""Coverage for read-only SaaS diagnostics, protected tenant scaffold, billing webhook, demo reset guards."""
from __future__ import annotations

from app_core import billing, mode, tenant
from tests.web.conftest import set_session


def test_saas_status_read_only(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    r = client.get("/api/saas/status")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["mode"]["mode"] == "local"
    assert body["tenant"]["tenant_id"]
    assert body["storage"]["backend"]
    assert "entitlements" in body
    assert "cloudflare" in body
    assert "demo" in body


def test_saas_tenants_requires_demo_or_cloud_and_unlock(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    csrf = set_session(client, unlocked=True)
    r = client.get("/api/saas/tenants", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403


def test_saas_tenants_list_and_provision_in_demo(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    monkeypatch.setattr(tenant, "list_tenants", lambda limit=200, status=None: [{"tenant_key": "acme", "name": "Acme", "plan_name": "starter", "status": "active"}])
    r = client.get("/api/saas/tenants?limit=5", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.json()["count"] == 1
    assert r.json()["tenants"][0]["tenant_key"] == "acme"

    captured = {}
    def fake_provision(**kwargs):
        captured.update(kwargs)
        return {"tenant_key": kwargs["tenant_key"], "name": kwargs.get("name"), "plan_name": kwargs.get("plan_name") or "starter", "status": kwargs.get("status") or "active", "metadata": kwargs.get("metadata") or {}}

    monkeypatch.setattr(tenant, "provision_tenant", fake_provision)
    r = client.post(
        "/api/saas/tenants",
        json={"tenant_key": "acme", "name": "Acme", "plan_name": "pro", "status": "active", "metadata": {"seed": True}},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200
    assert r.json()["tenant"]["tenant_key"] == "acme"
    assert captured["tenant_key"] == "acme"
    assert captured["metadata"] == {"seed": True}


def test_saas_tenant_provision_validation(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "cloud")
    csrf = set_session(client, unlocked=True)
    r = client.post("/api/saas/tenants", json={"name": "No key"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400
    r = client.post("/api/saas/tenants", json={"tenant_key": "x", "metadata": []}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400
    r = client.post("/api/saas/tenants", data="not json", headers={"Content-Type": "application/json", "X-CSRF-Token": csrf})
    assert r.status_code == 400


def test_saas_tenant_provision_form_metadata(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    monkeypatch.setattr(tenant, "provision_tenant", lambda **kwargs: {"tenant_key": kwargs["tenant_key"], "metadata": kwargs.get("metadata") or {}})
    r = client.post(
        "/api/saas/tenants",
        data={"tenant_key": "formco", "metadata": '{"a": 1}', "csrf": csrf},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200
    assert r.json()["tenant"]["tenant_key"] == "formco"


def test_billing_webhook_route_uses_adapter_and_csrf(client, monkeypatch):
    csrf = set_session(client, unlocked=True)

    class FakeAdapter:
        def process_webhook(self, payload, signature=None):
            return {"ok": True, "payload": payload, "signature": signature, "event_id": "evt_1"}

    monkeypatch.setattr(billing, "get_billing_adapter", lambda: FakeAdapter())
    r = client.post("/api/billing/webhook", json={"id": "evt_1", "type": "invoice.paid"}, headers={"X-CSRF-Token": csrf, "Stripe-Signature": "sig"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["result"]["signature"] == "sig"


def test_saas_admin_requires_unlock_and_tenant_errors(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=False)
    r = client.get("/api/saas/tenants", headers={"X-CSRF-Token": csrf})
    assert r.status_code in (303, 403)

    csrf = set_session(client, unlocked=True)
    monkeypatch.setattr(tenant, "list_tenants", lambda limit=200, status=None: (_ for _ in ()).throw(ValueError("bad")))
    r = client.get("/api/saas/tenants", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400

    monkeypatch.setattr(tenant, "provision_tenant", lambda **kwargs: (_ for _ in ()).throw(ValueError("invalid tenant")))
    r = client.post("/api/saas/tenants", json={"tenant_key": "x"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400

    monkeypatch.setattr(tenant, "provision_tenant", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("db")))
    r = client.post("/api/saas/tenants", json={"tenant_key": "x"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400


def test_saas_tenant_form_metadata_invalid(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    for value in ["not-json", "[]", '"x"', "null"]:
        r = client.post(
            "/api/saas/tenants",
            data={"tenant_key": "x", "metadata": value, "csrf": csrf},
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 400


def test_billing_webhook_invalid_json_and_adapter_error(client, monkeypatch):
    csrf = set_session(client, unlocked=True)

    class BadAdapter:
        def process_webhook(self, payload, signature=None):
            raise ValueError("bad webhook")

    monkeypatch.setattr(billing, "get_billing_adapter", lambda: BadAdapter())
    r = client.post("/api/billing/webhook", json={"id": "evt_1"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400
    r = client.post("/api/billing/webhook", data="not-json", headers={"Content-Type": "application/json", "X-CSRF-Token": csrf})
    assert r.status_code == 400
