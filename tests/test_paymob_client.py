"""Tests for the Paymob client scaffold (HMAC + config + mocked network)."""

from __future__ import annotations

import hashlib
import io
import hmac
import io
import json
import os
import urllib.error

import pytest

from app_core import paymob


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_config_loading_defaults(monkeypatch):
    for name in (
        paymob.PAYMOB_API_KEY_ENV,
        paymob.PAYMOB_SECRET_KEY_ENV,
        paymob.PAYMOB_PUBLIC_KEY_ENV,
        paymob.PAYMOB_HMAC_SECRET_ENV,
        paymob.PAYMOB_MOTO_INTEGRATION_ID_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(paymob.PAYMOB_BASE_URL_ENV, raising=False)
    monkeypatch.delenv(paymob.PAYMOB_REGION_ENV, raising=False)
    monkeypatch.delenv(paymob.PAYMOB_PAYOUT_ENABLED_ENV, raising=False)

    cfg = paymob.get_config()
    assert cfg.api_key == ""
    assert cfg.base_url == "https://accept.paymob.com"
    assert cfg.region == "egypt"
    assert cfg.payout_enabled is False
    assert cfg.to_dict()["base_url"] == "https://accept.paymob.com"


def test_config_loading_from_env(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "api-key")
    monkeypatch.setenv(paymob.PAYMOB_SECRET_KEY_ENV, "secret-key")
    monkeypatch.setenv(paymob.PAYMOB_PUBLIC_KEY_ENV, "public-key")
    monkeypatch.setenv(paymob.PAYMOB_HMAC_SECRET_ENV, "hmac-secret")
    monkeypatch.setenv(paymob.PAYMOB_BASE_URL_ENV, "https://example.paymob.com/")
    monkeypatch.setenv(paymob.PAYMOB_REGION_ENV, "egypt")
    monkeypatch.setenv(paymob.PAYMOB_PAYOUT_ENABLED_ENV, "1")
    monkeypatch.setenv(paymob.PAYMOB_MOTO_INTEGRATION_ID_ENV, "42")

    cfg = paymob.load_config()
    assert cfg.api_key == "api-key"
    assert cfg.secret_key == "secret-key"
    assert cfg.public_key == "public-key"
    assert cfg.hmac_secret == "hmac-secret"
    assert cfg.base_url == "https://example.paymob.com"
    assert cfg.region == "egypt"
    assert cfg.payout_enabled is True
    assert cfg.moto_integration_id == "42"


def test_get_auth_token_success(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "api-key")

    def fake_urlopen(req, timeout=30):
        assert req.get_full_url().endswith("/api/auth/tokens")
        body = json.loads(req.data.decode("utf-8"))
        assert body == {"api_key": "api-key"}
        return _FakeResp(json.dumps({"token": "auth-token-123"}).encode("utf-8"))

    monkeypatch.setattr(paymob.urllib.request, "urlopen", fake_urlopen)
    assert paymob.get_auth_token() == "auth-token-123"


def test_get_auth_token_missing_key(monkeypatch):
    monkeypatch.delenv(paymob.PAYMOB_API_KEY_ENV, raising=False)
    with pytest.raises(paymob.PaymobError):
        paymob.get_auth_token()


def test_get_auth_token_http_error(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "api-key")

    def fake_urlopen(req, timeout=30):
        raise urllib.error.HTTPError(req.get_full_url(), 401, "Unauthorized", {}, io.BytesIO(b"nope"))

    monkeypatch.setattr(paymob.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(paymob.PaymobError):
        paymob.get_auth_token()


def test_verify_webhook_hmac_transaction_example(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_HMAC_SECRET_ENV, "topsecret")
    payload = {
        "type": "TRANSACTION",
        "obj": {
            "id": 192036465,
            "pending": False,
            "amount_cents": 100000,
            "success": True,
            "is_auth": False,
            "is_capture": False,
            "is_standalone_payment": True,
            "is_voided": False,
            "is_refunded": False,
            "is_3d_secure": True,
            "integration_id": 4097558,
            "has_parent_transaction": False,
            "order": {"id": 217503754},
            "created_at": "2024-06-13T11:33:44.592345",
            "currency": "EGP",
            "source_data": {"pan": "2346", "type": "card", "sub_type": "MasterCard"},
            "error_occured": False,
            "owner": 302852,
        },
    }
    signed = (
        "100000"
        "2024-06-13T11:33:44.592345"
        "EGP"
        "false"
        "false"
        "192036465"
        "4097558"
        "true"
        "false"
        "false"
        "false"
        "true"
        "false"
        "217503754"
        "302852"
        "false"
        "2346"
        "MasterCard"
        "card"
        "true"
    )
    expected = hmac.new(b"topsecret", signed.encode("utf-8"), hashlib.sha512).hexdigest()
    assert paymob.verify_webhook_hmac(payload, expected) is True
    assert paymob.verify_webhook_hmac(payload, expected.upper()) is True
    assert paymob.verify_webhook_hmac(payload, "0" * 128) is False
    payload["obj"]["amount_cents"] = 200000
    assert paymob.verify_webhook_hmac(payload, expected) is False


def test_verify_webhook_hmac_token(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_HMAC_SECRET_ENV, "secret")
    payload = {
        "type": "TOKEN",
        "obj": {
            "id": 17233884,
            "token": "tok",
            "masked_pan": "xxxx-xxxx-xxxx-2346",
            "merchant_id": 164295,
            "card_subtype": "MasterCard",
            "created_at": "2026-11-16T10:44:52.523591",
            "email": "example.test@example.com",
            "order_id": "655608785",
        },
    }
    signed = (
        payload["obj"]["card_subtype"]
        + payload["obj"]["created_at"]
        + payload["obj"]["email"]
        + str(payload["obj"]["id"])
        + payload["obj"]["masked_pan"]
        + str(payload["obj"]["merchant_id"])
        + str(payload["obj"]["order_id"])
        + payload["obj"]["token"]
    )
    expected = hmac.new(b"secret", signed.encode("utf-8"), hashlib.sha512).hexdigest()
    assert paymob.verify_webhook_hmac(payload, expected) is True


def test_verify_webhook_hmac_subscription(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_HMAC_SECRET_ENV, "secret")
    payload = {"trigger_type": "suspended", "subscription_data": {"id": 1264}}
    signed = "suspendedfor1264"
    expected = hmac.new(b"secret", signed.encode("utf-8"), hashlib.sha512).hexdigest()
    assert paymob.verify_webhook_hmac(payload, expected) is True


def test_verify_webhook_hmac_missing_secret(monkeypatch):
    monkeypatch.delenv(paymob.PAYMOB_HMAC_SECRET_ENV, raising=False)
    assert paymob.verify_webhook_hmac({"type": "TRANSACTION", "obj": {}}, "abc") is False


def test_stubs_raise_not_implemented():
    with pytest.raises(NotImplementedError):
        paymob.get_budget()


def test_create_payment_intention_returns_url(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "api-key")

    def fake_urlopen(req, timeout=30):
        url = req.get_full_url()
        if url.endswith("/api/auth/tokens"):
            return _FakeResp(json.dumps({"token": "auth-token"}).encode("utf-8"))
        if url.endswith("/api/ecommerce/orders"):
            body = json.loads(req.data.decode("utf-8"))
            assert body["amount_cents"] == 1000
            return _FakeResp(json.dumps({"id": 123}).encode("utf-8"))
        if url.endswith("/api/acceptance/payment_keys"):
            return _FakeResp(json.dumps({"token": "payment-key"}).encode("utf-8"))
        raise AssertionError(url)

    monkeypatch.setattr(paymob.urllib.request, "urlopen", fake_urlopen)
    url = paymob.create_payment_intention(1000, "EGP", {"tenant_id": "t"}, 42)
    assert url == "https://accept.paymob.com/api/acceptance/iframes/42?payment_token=payment-key"


def test_create_subscription_plan_monkeypatch(monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "api-key")

    def fake_urlopen(req, timeout=30):
        url = req.get_full_url()
        if url.endswith("/api/auth/tokens"):
            return _FakeResp(json.dumps({"token": "auth-token"}).encode("utf-8"))
        if url.endswith("/api/acceptance/subscription-plans"):
            assert req.get_header("Authorization") == "Bearer auth-token"
            return _FakeResp(json.dumps({"id": 99}).encode("utf-8"))
        raise AssertionError(url)

    monkeypatch.setattr(paymob.urllib.request, "urlopen", fake_urlopen)
    resp = paymob.create_subscription_plan({"frequency": 30, "name": "Test", "amount_cents": 1000})
    assert resp == {"id": 99}


def test_create_payout_monkeypatch(monkeypatch):
    def fake_urlopen(req, timeout=30):
        assert req.get_full_url().endswith("/api/secure/disburse/")
        return _FakeResp(json.dumps({"transaction_id": "txn-1"}).encode("utf-8"))

    monkeypatch.setattr(paymob.urllib.request, "urlopen", fake_urlopen)
    resp = paymob.create_payout({"amount_cents": 1000}, None)
    # direct-ish call: first arg dict, amount None -> payload mode
    assert resp == {"transaction_id": "txn-1"}
