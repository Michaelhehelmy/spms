"""Edge coverage for webhook normalization/signature scaffolding."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from app_core import billing


def test_mock_hmac_signature_shapes():
    adapter = billing.MockBillingAdapter()
    payload = json.dumps({"id": "evt"}, separators=(",", ":"))
    sig = hmac.new(b"sec", payload.encode(), hashlib.sha256).hexdigest()
    assert adapter.verify_webhook_signature(payload, sig, secret="sec") is True
    assert adapter.verify_webhook_signature(payload, "sha256=" + sig, secret="sec") is True
    assert adapter.verify_webhook_signature(payload, "bad", secret="sec") is False
    assert adapter.verify_webhook_signature(payload, None, secret=None) is True
    assert adapter.verify_webhook_signature(payload, None, secret="sec") is False


def test_stripe_plan_map_loading():
    assert billing._load_stripe_plan_map(None) == {}
    assert billing._load_stripe_plan_map("not json") == {}
    assert billing._load_stripe_plan_map("[]") == {}
    assert billing._load_stripe_plan_map('{"starter":"price_1","pro":{"price_id":"price_2","nickname":"Pro"}}') == {
        "starter": {"price_id": "price_1"},
        "pro": {"price_id": "price_2", "nickname": "Pro"},
    }


def test_subscription_status_mapping():
    assert billing._subscription_status_to_entitlement("active") == "active"
    assert billing._subscription_status_to_entitlement("trialing") == "active"
    assert billing._subscription_status_to_entitlement("past_due") == "past_due"
    assert billing._subscription_status_to_entitlement("unpaid") == "past_due"
    assert billing._subscription_status_to_entitlement("canceled") == "canceled"
    assert billing._subscription_status_to_entitlement("incomplete_expired") == "expired"
    assert billing._subscription_status_to_entitlement("paused") == "paused"
    assert billing._subscription_status_to_entitlement("") == "unknown"


def test_normalize_webhook_event_shapes():
    ev = billing.normalize_webhook_event({
        "id": "evt_1", "type": "customer.subscription.updated", "created": 1, "livemode": True,
        "data": {"object": {"id": "sub_1", "customer": "cus_1", "status": "trialing", "metadata": {"tenant_key": "t1", "plan_name": "pro"}, "items": {"data": [{"price": {"id": "price_1", "nickname": "Pro"}}]}}},
    })
    assert ev["event_id"] == "evt_1" and ev["event_type"] == "customer.subscription.updated"
    assert ev["subscription_id"] == "sub_1" and ev["customer_id"] == "cus_1"
    assert ev["tenant_key"] == "t1" and ev["plan_name"] == "pro"
    assert ev["entitlement_status"] == "active" and ev["handled"] is True

    failed = billing.normalize_webhook_event({"id": "evt_2", "type": "invoice.payment_failed", "data": {"object": {"id": "in_1", "subscription": "sub_1", "amount_paid": 100}}})
    assert failed["entitlement_status"] == "past_due" and failed["amount_paid"] == 100
    checkout = billing.normalize_webhook_event({"id": "evt_3", "type": "checkout.session.completed", "data": {"object": {"id": "cs_1", "subscription": "sub_1", "amount_total": 2900, "client_reference_id": "t1"}}})
    assert checkout["checkout_session_id"] == "cs_1" and checkout["subscription_id"] == "sub_1"
    assert checkout["amount_paid"] == 2900 and checkout["tenant_key"] == "t1"
    unknown = billing.normalize_webhook_event({"id": "evt_4", "type": "unknown", "data": {"object": {"id": "x", "object": "subscription", "status": "canceled"}}})
    assert unknown["handled"] is False and unknown["entitlement_status"] == "canceled"


def test_process_webhook_accepts_json_string_and_rejects_bad_input(clean_db):
    adapter = billing.MockBillingAdapter()
    event = {"id": "evt_json", "type": "invoice.paid", "data": {"object": {}}}
    res = billing.process_webhook(json.dumps(event), adapter=adapter)
    assert res["ok"] is True and res["event_id"] == "evt_json"
    with pytest.raises(TypeError):
        billing.process_webhook("not json", adapter=adapter)
    with pytest.raises(TypeError):
        billing.process_webhook(["not", "a", "dict"], adapter=adapter)
