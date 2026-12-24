"""Tests for the payout service module."""

from __future__ import annotations

import json

import pytest

from app_core import paymob
from app_core.services import payouts


def test_get_settings_none_initially(clean_db):
    assert payouts.get_tenant_payout_settings("local-default") is None


def test_set_and_get_settings(clean_db):
    details = {"account": "123", "bank": "CIB"}
    out = payouts.set_tenant_payout_settings("local-default", "bank", details, currency="EGP")
    assert out is not None
    assert out["destination_type"] == "bank"
    assert out["details"] == details
    got = payouts.get_tenant_payout_settings("local-default")
    assert got["destination_type"] == "bank"
    assert got["details"] == details
    assert got["currency"] == "EGP"


def test_settings_upsert(clean_db):
    payouts.set_tenant_payout_settings("local-default", "bank", {"a": 1})
    payouts.set_tenant_payout_settings("local-default", "wallet", {"b": 2})
    got = payouts.get_tenant_payout_settings("local-default")
    assert got["destination_type"] == "wallet"
    assert got["details"] == {"b": 2}


def test_create_ledger_entry(clean_db):
    eid = payouts.create_payout_ledger_entry("local-default", 5000, "commission")
    assert isinstance(eid, int) and eid > 0
    conn = __import__("app_core.db", fromlist=["db"]).connect()
    row = conn.execute("SELECT * FROM payouts WHERE id=?", (eid,)).fetchone()
    assert row is not None
    assert row["amount_cents"] == 5000
    assert row["status"] == "pending"
    assert row["tenant_id"] == "local-default"


def test_disburse_tenant_calls_paymob(clean_db, monkeypatch):
    payouts.set_tenant_payout_settings("local-default", "bank", {"acct": "9"})
    monkeypatch.setattr(paymob, "create_payout", lambda payload: {"id": "pm-123", "status": "accepted"})

    resp = payouts.disburse_tenant("local-default", 2500)
    assert resp == {"id": "pm-123", "status": "accepted"}

    # a payout row was recorded
    conn = __import__("app_core.db", fromlist=["db"]).connect()
    rows = conn.execute("SELECT * FROM payouts WHERE payout_type='disbursement'").fetchall()
    assert len(rows) == 1
    assert rows[0]["provider_payout_id"] == "pm-123"
    assert rows[0]["amount_cents"] == 2500


def test_process_pending_payouts(clean_db, monkeypatch):
    eid = payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    monkeypatch.setattr(paymob, "create_payout", lambda payload: {"payout_id": "pm-999"})

    results = payouts.process_pending_payouts()
    assert len(results) == 1
    assert results[0]["status"] == "processing"
    assert results[0]["provider_payout_id"] == "pm-999"

    conn = __import__("app_core.db", fromlist=["db"]).connect()
    row = conn.execute("SELECT * FROM payouts WHERE id=?", (eid,)).fetchone()
    assert row["status"] == "processing"
    assert row["provider_payout_id"] == "pm-999"


def test_process_pending_handles_stub_error(clean_db, monkeypatch):
    payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    def _raise(payload):
        raise NotImplementedError("stub")
    monkeypatch.setattr(paymob, "create_payout", _raise)
    results = payouts.process_pending_payouts()
    assert len(results) == 1
    assert results[0]["status"] == "failed"


def test_handle_payout_callback_updates_status(clean_db):
    eid = payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    # simulate a processed payout with provider id
    conn = __import__("app_core.db", fromlist=["db"]).connect()
    conn.execute("UPDATE payouts SET status='processing', provider_payout_id='pm-777' WHERE id=?", (eid,))
    conn.commit()

    res = payouts.handle_payout_callback({"provider_payout_id": "pm-777", "success": True})
    assert res["status"] == "paid"
    row = conn.execute("SELECT status FROM payouts WHERE id=?", (eid,)).fetchone()
    assert row["status"] == "paid"


def test_handle_payout_callback_failed(clean_db):
    eid = payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    conn = __import__("app_core.db", fromlist=["db"]).connect()
    conn.execute("UPDATE payouts SET status='processing', provider_payout_id='pm-888' WHERE id=?", (eid,))
    conn.commit()

    res = payouts.handle_payout_callback({"obj": {"id": "pm-888"}, "success": False})
    assert res["status"] == "failed"
    row = conn.execute("SELECT status FROM payouts WHERE id=?", (eid,)).fetchone()
    assert row["status"] == "failed"


def test_handle_payout_callback_internal_id(clean_db):
    eid = payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    conn = __import__("app_core.db", fromlist=["db"]).connect()
    res = payouts.handle_payout_callback({"id": eid, "status": "completed"})
    assert res["status"] == "completed"
    row = conn.execute("SELECT status FROM payouts WHERE id=?", (eid,)).fetchone()
    assert row["status"] == "completed"


def test_disburse_tenant_mock_paymob_payload(clean_db, monkeypatch):
    payouts.set_tenant_payout_settings("local-default", "wallet", {"phone": "0100"}, currency="EGP")

    captured = {}

    def fake(payload):
        captured["payload"] = payload
        return {"transaction_id": "txn-1"}

    monkeypatch.setattr(paymob, "create_payout", fake)
    payouts.disburse_tenant("local-default", 7777)
    assert captured["payload"]["amount_cents"] == 7777
    assert captured["payload"]["destination_type"] == "wallet"
    assert captured["payload"]["details"] == {"phone": "0100"}
