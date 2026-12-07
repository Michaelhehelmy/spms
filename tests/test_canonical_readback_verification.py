"""Canonical read-back verification must inspect committed state, not echo inputs."""

from __future__ import annotations

from typing import Any, Mapping

from app_core import services
from app_core.assistant.actions import _best_effort_verification


def _room_id() -> int:
    rooms = services.get_all_rooms() or []
    assert rooms
    return int(rooms[0]["id"])


def _make_reservation(**overrides: Any) -> int:
    kwargs: dict[str, Any] = {
        "guest_name": "Readback Guest",
        "source": "Direct",
        "room_id": _room_id(),
        "rate_plan_id": None,
        "agreed_nightly_rate": 100.0,
        "ci": "2035-01-01",
        "co": "2035-01-02",
    }
    kwargs.update(overrides)
    rid = services.create_reservation(**kwargs)
    assert rid is not None
    return int(rid)


def _check_map(verification: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(c["name"]): dict(c) for c in verification.get("checks") or []}


def _unverified_map(verification: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(c["name"]): dict(c) for c in verification.get("unverified") or []}


def test_add_pos_item_readback_checks_committed_pos_quantity_price_and_ledger(clean_db):
    rid = _make_reservation()
    result = services.add_pos_item(rid, "Readback Soda", 2, 3.5)
    assert isinstance(result, dict)
    pos_ids = result.get("pos_ids") or ([result.get("pos_id")] if result.get("pos_id") else [])
    affected = {"reservation_id": rid, **result}
    verification = _best_effort_verification(
        "execute_add_pos_item",
        {"reservation_id": rid, "desc": "Readback Soda", "qty": 2, "price": 3.5},
        {"result": result, "affected_ids": affected},
    )
    checks = _check_map(verification)

    assert verification["ok"] is True, verification
    assert verification["checked"] is True
    assert checks["pos_charge_present"]["ok"] is True
    assert checks["pos_ledger_charge"]["ok"] is True
    assert checks["pos_quantity"]["ok"] is True
    assert checks["pos_unit_price"]["ok"] is True
    assert pos_ids
    for name in ("pos_charge_present", "pos_ledger_charge", "pos_quantity", "pos_unit_price"):
        assert checks[name]["name"] == name
    # No trivial "readable/returned" checks remain.
    assert "reservation_charges_readable" not in checks
    assert "pos_ids_returned" not in checks


def test_add_pos_item_readback_fails_when_returned_pos_was_not_committed(clean_db):
    rid = _make_reservation()
    verification = _best_effort_verification(
        "execute_add_pos_item",
        {"reservation_id": rid, "qty": 1, "price": 1},
        {"result": {}, "affected_ids": {"reservation_id": rid, "pos_id": 999999, "pos_ids": [999999]}},
    )
    checks = _check_map(verification)
    assert verification["ok"] is False
    assert checks["pos_charge_present"]["ok"] is False
    assert checks["pos_ledger_charge"]["ok"] is False


def test_book_activity_readback_verifies_activity_pos_link_quantity_ledger_and_rendered_details(clean_db):
    rid = _make_reservation()
    activity_id = services.create_activity("Readback Activity", unit_price=12.0)
    result = services.book_activity(rid, activity_id, quantity=2, scheduled_at="morning", notes="bring shoes")
    assert isinstance(result, dict)
    affected = {"reservation_id": rid, "activity_id": activity_id, **result}
    verification = _best_effort_verification(
        "execute_book_activity",
        {
            "reservation_id": rid,
            "activity_id": activity_id,
            "quantity": 2,
            "scheduled_at": "morning",
            "notes": "bring shoes",
        },
        {"result": result, "affected_ids": affected},
    )
    checks = _check_map(verification)

    assert verification["ok"] is True, verification
    for name in (
        "activity_charge_present",
        "activity_pos_ledger",
        "activity_link",
        "activity_booking_listed",
        "activity_unit_price",
        "activity_quantity",
        "activity_scheduled_at",
        "activity_notes",
    ):
        assert checks[name]["ok"] is True, name
    assert checks["activity_quantity"]["detail"] == "expected=2 actual=2"
    assert _unverified_map(verification)["activity_scheduled_at_structured"]
    assert "reservation_charges_readable" not in checks


def test_create_reservation_readback_verifies_committed_fields_status_ledger_and_deposit(clean_db):
    room_id = _room_id()
    result = services.create_reservation(
        guest_name="Deposit Guest",
        source="Direct",
        room_id=room_id,
        rate_plan_id=None,
        agreed_nightly_rate=100.0,
        ci="2035-02-01",
        co="2035-02-02",
        deposit_amount=10.0,
    )
    rid = int(result)
    verification = _best_effort_verification(
        "execute_create_reservation",
        {
            "guest_name": "Deposit Guest",
            "room_id": room_id,
            "check_in": "2035-02-01",
            "check_out": "2035-02-02",
            "rate": 100.0,
            "deposit": 10.0,
            "source": "Direct",
        },
        {"result": rid, "affected_ids": {"reservation_id": rid, "room_id": room_id}},
    )
    checks = _check_map(verification)

    assert verification["ok"] is True, verification
    for name in (
        "reservation_exists",
        "reservation_id",
        "reservation_status_present",
        "reservation_status_reserved",
        "reservation_room",
        "reservation_check_in",
        "reservation_check_out",
        "reservation_rate",
        "reservation_source",
        "reservation_ledger_charge",
        "deposit_payment_present",
        "deposit_payment_ledger",
    ):
        assert checks[name]["ok"] is True, name
    assert checks["reservation_status_present"]["detail"] == "Reserved"
    assert checks["reservation_status_reserved"]["detail"] == "Reserved"


def test_complete_walkin_sale_readback_verifies_payment_pos_ledger_totals_and_reports_unverified(clean_db):
    items = [
        {"desc": "Walkin Soda", "qty": 2, "price": 3.0},
        {"desc": "Walkin Snack", "qty": 1, "price": 1.0},
    ]
    result = services.complete_walkin_sale(items, "Cash", payment_type="Payment")
    verification = _best_effort_verification(
        "execute_complete_walkin_sale",
        {"items": items, "method": "Cash", "payment_type": "Payment"},
        {
            "result": result,
            "affected_ids": {"payment_id": result["payment_id"], "pos_ids": result["pos_ids"]},
        },
    )
    checks = _check_map(verification)

    assert verification["ok"] is True, verification
    for name in (
        "payment_present",
        "payment_not_voided",
        "payment_walkin",
        "payment_amount",
        "payment_method",
        "payment_type",
        "payment_ledger",
        "payment_ledger_gross",
        "walkin_pos_present",
        "walkin_pos_ledger",
        "walkin_pos_quantity",
    ):
        assert checks[name]["ok"] is True, name
    assert checks["walkin_pos_quantity"]["detail"] == "expected=3 actual=3"
    assert "pos_ids_returned" not in checks
    assert _unverified_map(verification)["receipt_file"]
    # Payment amount is checked against total_gross returned by the service and the committed payment row.
    payment = services.get_payment(int(result["payment_id"]))
    assert payment is not None
    assert payment["amount"] == result["total_gross"]


def test_record_payment_readback_verifies_committed_payment_and_ledger(clean_db):
    rid = _make_reservation()
    pid = services.record_payment(
        rid,
        25.0,
        "Cash",
        notes="front desk",
        payment_type="Payment",
        reference="receipt-1",
        allocation_json={},
        shift_id=None,
        idempotency_key="readback-payment-1",
    )
    assert isinstance(pid, int)
    verification = _best_effort_verification(
        "execute_record_payment",
        {
            "reservation_id": rid,
            "amount": 25.0,
            "method": "Cash",
            "notes": "front desk",
            "payment_type": "Payment",
            "reference": "receipt-1",
            "shift_id": None,
            "idempotency_key": "readback-payment-1",
        },
        {"result": pid, "affected_ids": {"reservation_id": rid, "payment_id": pid}},
    )
    checks = _check_map(verification)

    assert verification["ok"] is True, verification
    for name in (
        "payment_present",
        "payment_not_voided",
        "payment_reservation",
        "payment_amount",
        "payment_method",
        "payment_type",
        "payment_reference",
        "payment_notes",
        "payment_idempotency",
        "payment_ledger",
        "payment_ledger_gross",
    ):
        assert checks[name]["ok"] is True, name


def test_payment_and_refund_read_services_return_real_committed_rows(clean_db):
    rid = _make_reservation()
    payment_id = services.record_payment(rid, 100.0, "Cash", payment_type="Payment", reference="p")
    assert isinstance(payment_id, int)
    refund_id = services.record_refund(rid, 25.0, "Cash", "partial", "testpass", reference="r")
    assert isinstance(refund_id, int)

    payment = services.get_payment(payment_id)
    assert payment is not None
    assert payment["id"] == payment_id
    assert payment["reservation_id"] == rid
    assert payment["amount"] == 100.0
    assert payment["payment_type"] == "Payment"
    assert payment["reference"] == "p"
    assert payment["voided_at"] is None

    refund = services.get_payment(refund_id)
    assert refund is not None
    assert refund["id"] == refund_id
    assert refund["reservation_id"] == rid
    assert refund["amount"] == -25.0
    assert refund["payment_type"] == "Refund"
    assert refund["reference"] == "r"
    assert refund["voided_at"] is None

    for_reservation = services.get_payments_for_reservation(rid)
    by_id = {int(row["id"]): row for row in for_reservation}
    assert by_id[payment_id]["amount"] == 100.0
    assert by_id[refund_id]["amount"] == -25.0
    assert by_id[refund_id]["payment_type"] == "Refund"

    recent = services.get_recent_payments(limit=10)
    recent_by_id = {int(row["id"]): row for row in recent}
    assert payment_id in recent_by_id
    assert refund_id in recent_by_id
    assert recent[0]["id"] == max(recent_by_id)


def test_record_refund_readback_checks_committed_refund_and_refund_ledger(clean_db):
    rid = _make_reservation()
    payment_id = services.record_payment(rid, 100.0, "Cash", payment_type="Payment")
    assert isinstance(payment_id, int)
    refund_id = services.record_refund(rid, 25.0, "Cash", "partial", "testpass")
    assert isinstance(refund_id, int)

    refund = services.get_payment(refund_id)
    assert refund is not None
    assert refund["amount"] == -25.0
    assert refund["payment_type"] == "Refund"
    assert refund["voided_at"] is None

    ledger = [_row for _row in (services.get_recent_ledger(limit=100) or [])]
    matching = [
        row
        for row in ledger
        if row["ref_type"] == "PAY" and int(row["ref_id"]) == refund_id and row["entry_type"] == "REFUND"
    ]
    assert len(matching) == 1, matching
    assert matching[0]["gross"] == -25.0
    # The check compares committed payment and ledger stores, not a value to itself.


def test_unverified_checks_are_reported_not_fabricated(clean_db):
    verification = _best_effort_verification("execute_book_activity", {}, {"result": {}, "affected_ids": {}})
    unverified = _unverified_map(verification)
    assert verification["ok"] is True  # nothing failed; checks are explicitly unverified
    assert verification["checked"] is False
    assert verification["checks"] == []
    assert verification["message"]
    assert unverified["activity_charge_present"]
    assert unverified["activity_pos_ledger"]
    assert unverified["activity_link"]
    assert unverified["activity_quantity"]
    # No trivial check was inserted just to make output look verified.
    assert all(check.get("ok") is not True for check in verification["checks"])
