"""Tests for the Paymob webhook route."""

from __future__ import annotations

import json

import pytest

from app_core import paymob, services
from tests.web.conftest import set_session


@pytest.fixture
def unlocked_client(client):
    set_session(client, unlocked=True)
    return client


def test_paymob_webhook_valid_hmac_returns_200(client, monkeypatch):
    monkeypatch.setattr(paymob, "verify_webhook_hmac", lambda payload, received, **kw: True)
    # Avoid real DB side effects.
    monkeypatch.setattr(services, "set_order_payment", lambda *a, **k: {"ok": True})
    payload = {
        "type": "TRANSACTION",
        "obj": {
            "id": 12345,
            "success": True,
            "amount_cents": 10000,
            "currency": "EGP",
            "order": {"id": 999},
        },
        "metadata": {"tenant_id": "local-default", "order_id": 7},
    }
    resp = client.post("/spms/api/paymob/webhook?hmac=fake", json=payload)
    assert resp.status_code == 200
    assert resp.json().get("ok") is True


def test_paymob_webhook_invalid_hmac_rejected(client, monkeypatch):
    monkeypatch.setattr(paymob, "verify_webhook_hmac", lambda payload, received, **kw: False)
    payload = {"type": "TRANSACTION", "obj": {"id": 1}}
    resp = client.post("/spms/api/paymob/webhook?hmac=fake", json=payload)
    assert resp.status_code == 400


def test_paymob_webhook_resolves_tenant_and_records_payment(client, monkeypatch):
    monkeypatch.setattr(paymob, "verify_webhook_hmac", lambda payload, received, **kw: True)
    calls = {"order": [], "payment": []}

    def fake_set_order_payment(order_id, method, **kw):
        calls["order"].append((order_id, method, kw))
        return {"ok": True}

    def fake_record_payment(*a, **kw):
        calls["payment"].append((a, kw))
        return 1

    monkeypatch.setattr(services, "set_order_payment", fake_set_order_payment)
    monkeypatch.setattr(services, "record_payment", fake_record_payment)

    payload = {
        "type": "TRANSACTION",
        "obj": {"id": 55, "success": True, "amount_cents": 25000, "currency": "EGP"},
        "metadata": {"tenant_id": "local-default", "order_id": 42},
    }
    resp = client.post("/spms/api/paymob/webhook", json=payload, headers={"X-Paymob-HMAC": "fake"})
    assert resp.status_code == 200
    assert calls["order"], "expected set_order_payment to be called"
    assert calls["order"][0][0] == 42
    assert calls["order"][0][1] == "Paymob"


def test_paymob_webhook_reservation_payment(client, monkeypatch):
    monkeypatch.setattr(paymob, "verify_webhook_hmac", lambda payload, received, **kw: True)
    calls = []

    def fake_record_payment(*a, **kw):
        calls.append((a, kw))
        return 1

    monkeypatch.setattr(services, "record_payment", fake_record_payment)
    payload = {
        "type": "TRANSACTION",
        "obj": {"id": 77, "success": True, "amount_cents": 5000, "currency": "EGP"},
        "metadata": {"tenant_id": "local-default", "reservation_id": 9},
    }
    resp = client.post("/spms/api/paymob/webhook?hmac=fake", json=payload)
    assert resp.status_code == 200
    assert calls, "expected record_payment to be called"
    assert calls[0][0][0] == 9


def test_paymob_checkout_requires_auth(client):
    # Unauthenticated (no unlocked session) request is redirected to unlock.
    token = set_session(client, unlocked=False)
    resp = client.post("/spms/paymob/checkout", data={"csrf": token})
    assert resp.status_code in (302, 303, 401, 403)
