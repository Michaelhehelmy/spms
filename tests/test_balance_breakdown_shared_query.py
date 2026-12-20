"""Shared balance/folio query result and output-shape contracts."""

from __future__ import annotations

import app_core.services._monolith as monolith
from app_core import db, services
from tests.helpers import make_reservation


NORMAL_BREAKDOWN_KEYS = {
    "total_charges",
    "total_paid",
    "deposits",
    "refunds",
    "net_paid",
    "balance_due",
    "accommodation_net",
    "accommodation_tax",
    "accommodation_gross",
    "pos_net",
    "pos_tax",
    "pos_gross",
    "services_net",
    "services_tax",
    "services_gross",
    "discounts_net",
    "discounts_tax",
    "discounts_gross",
    "allocation_summary",
}

CANCELLED_BREAKDOWN_KEYS = {
    "total_charges",
    "total_paid",
    "balance_due",
    "nights",
    "accommodation_net",
    "accommodation_tax",
    "accommodation_gross",
    "pos_net",
    "pos_tax",
    "pos_gross",
    "services_net",
    "services_tax",
    "services_gross",
    "discounts_net",
    "discounts_tax",
    "discounts_gross",
}

COMPONENT_KEYS = [
    "accommodation_net",
    "accommodation_tax",
    "accommodation_gross",
    "pos_net",
    "pos_tax",
    "pos_gross",
    "services_net",
    "services_tax",
    "services_gross",
    "discounts_net",
    "discounts_tax",
    "discounts_gross",
]


def test_calculate_guest_balance_and_get_balance_breakdown_share_one_query_result(clean_db, monkeypatch):
    rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-02")
    components = {key: 0 for key in COMPONENT_KEYS}
    components.update(
        {
            "accommodation_net": 100.0,
            "accommodation_tax": 12.5,
            "accommodation_gross": 112.5,
            "pos_net": 10.0,
            "pos_tax": 2.0,
            "pos_gross": 12.0,
            "services_net": 5.0,
            "services_tax": 1.0,
            "services_gross": 6.0,
            "discounts_net": -3.0,
            "discounts_tax": 0.0,
            "discounts_gross": -3.0,
        }
    )
    snapshot = {
        "components": components,
        "total_charges": 127.5,
        "total_paid": 25.0,
        "deposits": 50.0,
        "refunds": -25.0,
    }
    allocation_summary = {
        "by_category": {"accommodation": 50.0},
        "allocated_total": 50.0,
        "unallocated_total": 0.0,
        "payments_with_allocation": 1,
    }
    calls = []

    def fake_reservation_balance_query(conn, query_rid):
        calls.append((conn, query_rid))
        return snapshot

    monkeypatch.setattr(monolith, "_reservation_balance_query", fake_reservation_balance_query)
    monkeypatch.setattr(monolith, "_summarize_payment_allocations", lambda _rid: allocation_summary)

    balance = services.calculate_guest_balance(rid)
    breakdown = services.get_balance_breakdown(rid)

    assert len(calls) == 2
    assert [call_rid for _conn, call_rid in calls] == [rid, rid]
    assert balance == 102.5
    assert breakdown is not None
    assert set(breakdown) == NORMAL_BREAKDOWN_KEYS
    assert breakdown["balance_due"] == balance
    assert breakdown["total_charges"] == snapshot["total_charges"]
    assert breakdown["total_paid"] == snapshot["total_paid"]
    assert breakdown["deposits"] == snapshot["deposits"]
    assert breakdown["refunds"] == snapshot["refunds"]
    assert breakdown["net_paid"] == snapshot["total_paid"]
    assert breakdown["allocation_summary"] == allocation_summary
    for key in COMPONENT_KEYS:
        assert breakdown[key] == components[key]


def test_real_payment_components_voids_refunds_allocations_and_component_totals(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-02")
    deposit_id = services.record_payment(
        rid,
        100.0,
        "Cash",
        payment_type="Deposit",
        allocation_json={"accommodation": 100.0},
    )
    voided_id = services.record_payment(rid, 40.0, "Cash")
    services.record_refund(rid, 25.0, "Cash", "partial", "testpass")
    services.void_payment(voided_id, "testpass")
    assert deposit_id

    balance = services.calculate_guest_balance(rid)
    breakdown = services.get_balance_breakdown(rid)
    assert breakdown is not None

    assert breakdown["balance_due"] == balance
    assert breakdown["total_paid"] == 75.0
    assert breakdown["deposits"] == 100.0
    assert breakdown["refunds"] == -25.0
    assert breakdown["net_paid"] == 75.0
    assert breakdown["total_charges"] == round(
        breakdown["accommodation_gross"]
        + breakdown["pos_gross"]
        + breakdown["services_gross"]
        + breakdown["discounts_gross"],
        2,
    )
    for component in ("accommodation", "pos", "services", "discounts"):
        assert breakdown[f"{component}_gross"] == round(
            breakdown[f"{component}_net"] + breakdown[f"{component}_tax"], 2
        )
    allocation = breakdown["allocation_summary"]
    assert allocation["payments_with_allocation"] >= 1
    assert allocation["by_category"]["accommodation"] == 100.0
    assert allocation["allocated_total"] >= 100.0


def test_cancelled_no_show_deleted_and_missing_balance_shapes(clean_db):
    zero_breakdown = {key: 0 for key in CANCELLED_BREAKDOWN_KEYS}

    assert services.calculate_guest_balance(9999) == 0.0
    assert services.get_balance_breakdown(9999) is None

    for status in ("Cancelled", "No-Show", "Deleted"):
        rid = make_reservation()
        conn = db.connect()
        conn.execute("UPDATE reservations SET status=? WHERE id=?", (status, rid))
        conn.commit()

        assert services.calculate_guest_balance(rid) == 0.0
        breakdown = services.get_balance_breakdown(rid)
        assert breakdown == zero_breakdown
        assert set(breakdown or {}) == CANCELLED_BREAKDOWN_KEYS
