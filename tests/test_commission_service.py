"""Tests for the commission billing service."""

from __future__ import annotations

import pytest

from app_core import services, tenant, db


@pytest.fixture
def commission_env(clean_db):
    return clean_db


def test_record_revenue_entry_stores_row(clean_db):
    rid = services.commission.record_revenue_entry(
        "local-default", "payment", 42, 12345, "card"
    )
    assert isinstance(rid, int) and rid > 0
    row = db.connect().execute(
        "SELECT * FROM revenue_entries WHERE id=?", (rid,)
    ).fetchone()
    assert row is not None
    assert row["tenant_id"] == "local-default"
    assert row["source_type"] == "payment"
    assert row["amount_cents"] == 12345
    assert row["source_id"] == 42


def test_compute_monthly_commission_aggregates(clean_db):
    services.commission.record_revenue_entry("local-default", "payment", 1, 10000, "card")
    services.commission.record_revenue_entry("local-default", "payment", 2, 5000, "cash")
    gross, commission = services.commission.compute_monthly_commission(
        "local-default", "2026-12" if False else None or "2025-01"
    )
    # Period may not match current month; use ambient current period instead.
    from datetime import datetime

    period = datetime.now().strftime("%Y-%m")
    gross, commission = services.commission.compute_monthly_commission("local-default", period)
    assert gross == 15000
    assert commission == int(round(15000 * 0.10))
    # dict-style access
    res = services.commission.compute_monthly_commission("local-default", period)
    assert res["gross_revenue"] == 15000
    assert res.gross_revenue == 15000


def test_generate_and_bill_invoice(clean_db, monkeypatch):
    from types import SimpleNamespace

    from app_core import paymob as _paymob

    monkeypatch.setattr(
        _paymob,
        "get_config",
        lambda: SimpleNamespace(
            is_configured=lambda: True,
            moto_integration_id="999",
            api_key="k",
            secret_key="s",
            base_url="https://accept.paymob.com",
            public_key="pk",
        ),
    )
    monkeypatch.setattr(
        _paymob,
        "create_payment_intention",
        lambda *a, **k: "https://accept.paymob.com/i/test-link",
    )
    period = __import__("datetime").datetime.now().strftime("%Y-%m")
    services.commission.record_revenue_entry("local-default", "payment", 1, 10000, "card")
    inv = services.commission.generate_commission_invoice("local-default", period)
    assert int(inv) > 0
    assert inv["status"] == "draft"
    billed = services.commission.bill_commission_invoice(inv)
    assert billed["status"] == "billed"
    assert "payment_link" in billed
    row = services.commission.get_commission_invoice(inv)
    assert row["status"] == "billed"
    assert row["provider_invoice_id"]


def test_handle_non_payment_suspends_tenant(clean_db):
    # provision a non-default tenant
    tenant.provision_tenant_data("alpha-camp", name="Alpha Camp")
    with tenant.tenant_context("alpha-camp"):
        services.commission.record_revenue_entry("alpha-camp", "payment", 1, 5000, "card")
    period = __import__("datetime").datetime.now().strftime("%Y-%m")
    with tenant.tenant_context("alpha-camp"):
        inv = services.commission.generate_commission_invoice("alpha-camp", period)
    # handle non-payment (flexible args)
    services.commission.handle_non_payment(inv)
    status = tenant.tenant_status("alpha-camp")
    assert status == "suspended"


def test_record_payment_hook_creates_revenue(unlocked):
    from tests.helpers import make_reservation

    rid = make_reservation()
    pid = services.record_payment(rid, 10.0, "cash")
    assert pid is not None
    rows = db.connect().execute(
        "SELECT * FROM revenue_entries WHERE payment_id=?", (pid,)
    ).fetchall()
    assert len(rows) >= 1
    assert rows[0]["amount_cents"] == 1000
