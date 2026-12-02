"""Billing scaffold tests: mock adapter, webhook idempotency/normalization, Stripe adapter (mocked SDK)."""
from __future__ import annotations

import json
import sys
import types

import pytest

from app_core import billing, db


@pytest.fixture(autouse=True)
def _reset_billing(monkeypatch):
    billing.reset_billing_adapter_for_tests()
    monkeypatch.delenv(billing.BILLING_ADAPTER_ENV, raising=False)
    monkeypatch.delenv(billing.STRIPE_API_KEY_ENV, raising=False)
    monkeypatch.delenv(billing.STRIPE_WEBHOOK_SECRET_ENV, raising=False)
    monkeypatch.delenv(billing.STRIPE_PLAN_MAP_ENV, raising=False)
    yield
    billing.reset_billing_adapter_for_tests()


def _install_fake_stripe(monkeypatch, *, prices=None, subscription=None, checkout_session=None):
    """Install a fake stripe module into sys.modules for adapter tests."""
    mod = types.ModuleType("stripe")
    mod.api_key = None

    class _Obj(dict):
        def __getattr__(self, k):
            try:
                return self[k]
            except KeyError as e:
                raise AttributeError(k) from e

        def to_dict(self):
            return dict(self)

    calls = {"Price.list": [], "Subscription.create": [], "Subscription.retrieve": [], "Subscription.modify": [], "Subscription.cancel": [], "Subscription.delete": [], "checkout.Session.create": [], "Webhook.construct_event": []}

    class Price:
        @staticmethod
        def list(**kwargs):
            calls["Price.list"].append(kwargs)
            return _Obj({"data": prices or []})

    class Subscription:
        @staticmethod
        def create(**kwargs):
            calls["Subscription.create"].append(kwargs)
            base = {"id": "sub_stripe_123", "object": "subscription", "status": "active", "customer": kwargs.get("customer"), "metadata": kwargs.get("metadata", {})}
            base.update(subscription or {})
            return _Obj(base)

        @staticmethod
        def retrieve(sid, **kwargs):
            calls["Subscription.retrieve"].append({"id": sid, **kwargs})
            if sid == "sub_missing":
                raise Exception("No such subscription: 'sub_missing'")
            base = {"id": sid, "object": "subscription", "status": "active", "metadata": {}}
            base.update(subscription or {})
            base["id"] = sid
            return _Obj(base)

        @staticmethod
        def modify(sid, **kwargs):
            calls["Subscription.modify"].append({"id": sid, **kwargs})
            base = {"id": sid, "object": "subscription", "status": "active", "cancel_at_period_end": kwargs.get("cancel_at_period_end", False)}
            base.update(subscription or {})
            base["id"] = sid
            return _Obj(base)

        @staticmethod
        def cancel(sid, **kwargs):
            calls["Subscription.cancel"].append({"id": sid, **kwargs})
            return _Obj({"id": sid, "object": "subscription", "status": "canceled"})

        @staticmethod
        def delete(sid, **kwargs):
            calls["Subscription.delete"].append({"id": sid, **kwargs})
            return _Obj({"id": sid, "object": "subscription", "status": "canceled"})

    class CheckoutSession:
        @staticmethod
        def create(**kwargs):
            calls["checkout.Session.create"].append(kwargs)
            base = {"id": "cs_test_123", "object": "checkout.session", "status": "open", "url": "https://checkout.stripe/c/pay/cs_test_123"}
            base.update(checkout_session or {})
            return _Obj(base)

    class Webhook:
        @staticmethod
        def construct_event(payload, sig_header, secret):
            calls["Webhook.construct_event"].append({"payload": payload, "sig": sig_header, "secret": secret})
            if sig_header != "good_sig":
                raise ValueError("bad signature")
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8")
            return json.loads(payload)

    mod.Price = Price
    mod.Subscription = Subscription
    mod.checkout = types.SimpleNamespace(Session=CheckoutSession)
    mod.Webhook = Webhook
    mod._calls = calls
    monkeypatch.setitem(sys.modules, "stripe", mod)
    return mod


# ── Mock adapter ─────────────────────────────────────────────────────

def test_mock_adapter_core_interface():
    adapter = billing.MockBillingAdapter()
    plans = adapter.list_plans()
    assert {p["name"] for p in plans} >= {"starter", "pro", "enterprise"}

    sub = adapter.create_subscription(tenant_key="t1", plan_name="starter", customer_id="cus_1")
    assert sub["status"] == "active"
    assert adapter.get_subscription(sub["id"])["id"] == sub["id"]

    canceled = adapter.cancel_subscription(sub["id"], at_period_end=False)
    assert canceled["status"] == "canceled"

    session = adapter.create_checkout_session(tenant_key="t1", plan_name="pro", success_url="https://ok", cancel_url="https://no")
    assert session["object"] == "checkout.session"
    assert session["url"].startswith("https://")


# ── Webhook idempotency + normalization ──────────────────────────────

def test_process_webhook_idempotent_and_normalized(clean_db):
    adapter = billing.MockBillingAdapter()
    event = {
        "id": "evt_norm_1",
        "type": "invoice.paid",
        "data": {"object": {"id": "in_1", "customer": "cus_1", "subscription": "sub_1", "amount_paid": 2900, "currency": "usd", "status": "paid", "metadata": {"tenant_key": "t1", "plan_name": "starter"}}},
    }
    first = adapter.process_webhook(event)
    assert first["ok"] is True
    assert first["duplicate"] is False
    assert first["event_id"] == "evt_norm_1"
    norm = first["normalized_event"]
    assert norm["event_type"] == "invoice.paid"
    assert norm["invoice_id"] == "in_1"
    assert norm["subscription_id"] == "sub_1"
    assert norm["customer_id"] == "cus_1"
    assert norm["tenant_key"] == "t1"
    assert norm["entitlement_status"] == "active"
    assert norm["handled"] is True

    second = adapter.process_webhook(event)
    assert second["duplicate"] is True
    assert second["idempotent"] is True
    assert second["normalized_event"]["event_type"] == "invoice.paid"

    count = db.query_one("SELECT COUNT(*) AS c FROM saas_billing_events WHERE event_id=?", ("evt_norm_1",))["c"]
    assert int(count) == 1


@pytest.mark.parametrize("etype,object_payload,expected", [
    ("checkout.session.completed", {"id": "cs_1", "object": "checkout.session", "customer": "cus_1", "subscription": "sub_1", "status": "complete", "metadata": {"tenant_key": "t1", "plan_name": "pro"}}, {"checkout_session_id": "cs_1", "subscription_id": "sub_1", "entitlement_status": "pending_subscription"}),
    ("customer.subscription.created", {"id": "sub_2", "object": "subscription", "customer": "cus_2", "status": "active", "metadata": {"tenant_key": "t2", "plan_name": "starter"}}, {"subscription_id": "sub_2", "entitlement_status": "active"}),
    ("customer.subscription.updated", {"id": "sub_3", "object": "subscription", "customer": "cus_3", "status": "past_due", "metadata": {"tenant_key": "t3"}}, {"subscription_id": "sub_3", "entitlement_status": "past_due"}),
    ("customer.subscription.deleted", {"id": "sub_4", "object": "subscription", "customer": "cus_4", "status": "canceled", "metadata": {"tenant_key": "t4"}}, {"subscription_id": "sub_4", "entitlement_status": "canceled"}),
    ("invoice.payment_failed", {"id": "in_2", "object": "invoice", "customer": "cus_5", "subscription": "sub_5", "status": "open", "metadata": {"tenant_key": "t5"}}, {"invoice_id": "in_2", "entitlement_status": "past_due"}),
])
def test_normalize_common_stripe_events(clean_db, etype, object_payload, expected):
    event = {"id": f"evt_{etype.replace('.', '_')}", "type": etype, "data": {"object": object_payload}}
    res = billing.process_webhook(event, adapter=billing.MockBillingAdapter())
    norm = res["normalized_event"]
    assert norm["event_type"] == etype
    for k, v in expected.items():
        assert norm[k] == v
    assert norm["handled"] is True


# ── Stripe adapter (mocked SDK) ──────────────────────────────────────

def test_stripe_adapter_requires_config_for_api_ops(monkeypatch):
    adapter = billing.StripeBillingAdapter()
    with pytest.raises(RuntimeError) as ei:
        adapter.list_plans()
    assert billing.STRIPE_API_KEY_ENV in str(ei.value)


def test_stripe_adapter_list_plans_from_configured_map_without_sdk(monkeypatch):
    monkeypatch.setenv(billing.STRIPE_PLAN_MAP_ENV, json.dumps({
        "starter": {"price_id": "price_starter", "label": "Starter", "amount_cents": 2900, "currency": "usd", "interval": "month"},
    }))
    adapter = billing.StripeBillingAdapter(api_key=None)  # no api key, mapping fallback
    plans = adapter.list_plans()
    assert len(plans) == 1
    assert plans[0]["name"] == "starter"
    assert plans[0]["price_id"] == "price_starter"
    assert plans[0]["source"] == "configured_map"


def test_stripe_adapter_sdk_operations_with_mocked_stripe(monkeypatch):
    fake = _install_fake_stripe(monkeypatch, prices=[
        {"id": "price_1", "object": "price", "active": True, "currency": "usd", "unit_amount": 2900, "lookup_key": "starter", "nickname": "Starter", "recurring": {"interval": "month"}, "product": {"id": "prod_1", "name": "Starter", "metadata": {"plan_name": "starter"}} , "metadata": {}},
    ])
    adapter = billing.StripeBillingAdapter(api_key="sk_test_123")

    plans = adapter.list_plans()
    assert any(p["price_id"] == "price_1" and p["name"] in ("starter", "Starter") for p in plans)
    assert fake._calls["Price.list"]

    sub = adapter.create_subscription(tenant_key="t1", plan_name="starter", customer_id="cus_123")
    assert sub["id"] == "sub_stripe_123"
    assert sub["adapter"] == "stripe"
    assert fake._calls["Subscription.create"]
    create_call = fake._calls["Subscription.create"][0]
    assert create_call["customer"] == "cus_123"
    assert create_call["metadata"]["tenant_key"] == "t1"

    got = adapter.get_subscription("sub_stripe_123")
    assert got and got["id"] == "sub_stripe_123"

    missing = adapter.get_subscription("sub_missing")
    assert missing is None

    canceled = adapter.cancel_subscription("sub_stripe_123", at_period_end=True)
    assert canceled["cancel_at_period_end"] is True
    assert fake._calls["Subscription.modify"]

    canceled_now = adapter.cancel_subscription("sub_stripe_123", at_period_end=False)
    assert canceled_now["status"] == "canceled"
    assert fake._calls["Subscription.cancel"] or fake._calls["Subscription.delete"]

    session = adapter.create_checkout_session(tenant_key="t1", plan_name="starter", success_url="https://ok", cancel_url="https://cancel")
    assert session["id"] == "cs_test_123"
    assert session["adapter"] == "stripe"
    cs_call = fake._calls["checkout.Session.create"][0]
    assert cs_call["mode"] == "subscription"
    assert cs_call["metadata"]["tenant_key"] == "t1"
    assert cs_call["line_items"][0]["price"] == "price_1"


def test_stripe_adapter_webhook_signature_uses_sdk_when_available(monkeypatch):
    fake = _install_fake_stripe(monkeypatch)
    adapter = billing.StripeBillingAdapter(api_key="sk_test", webhook_secret="whsec")
    payload = '{"id":"evt_1","type":"invoice.paid","data":{"object":{"id":"in_1"}}}'
    assert adapter.verify_webhook_signature(payload, "good_sig") is True
    assert adapter.verify_webhook_signature(payload, "bad_sig") is False
    assert fake._calls["Webhook.construct_event"]
