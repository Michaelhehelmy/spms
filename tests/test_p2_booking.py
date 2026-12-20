"""P2 booking/reservation correctness.

Covers the app half of P2-1 (availability inside the write transaction and
ROOM_OVERLAP translation), P2-2 (atomic approval at the quoted rate), P2-7
(post-checkout payments + checkout_requires_payment), P2-14 (OOO blocks
availability), P2-15 (room/rate-plan existence), P2-16 (phone-gated booking
lookup) and P2-17 (financial summary honours its date range).
"""

import pytest

from app_core import db, services


def _add_room(number, price=100.0, status="Clean", capacity=4):
    return services.add_room(number, "Standard Room", price, status, capacity_guests=capacity)


def _make_public_room(number, price=100.0, capacity=4):
    rid = _add_room(number, price, capacity=capacity)
    services.update_room_public_fields(rid, "testpass", capacity_guests=capacity, is_public=True)
    return rid


def _insert_reservation(room_id, ci, co, status="Reserved", guest="Blocker", rate=100.0):
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO reservations
               (guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date, status)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (guest, room_id, rate, ci, co, status),
        )
        return cur.lastrowid


def _booking(guests=2, rooms=1, ci="2027-06-01", co="2027-06-03", phone="+20 100 200 3000"):
    return services.create_booking_request(
        "Booking Guest", phone, "guest@example.com", ci, co, guests, rooms
    )


# ── P2-1: overlap guard ────────────────────────────────────────────────────


def test_create_reservation_rejects_already_booked_room(clean_db):
    rid = _add_room("P2-101")
    _insert_reservation(rid, "2027-06-01", "2027-06-05")
    with pytest.raises(ValueError, match="Room is already booked for these dates."):
        services.create_reservation("Late Guest", "Direct", rid, None, 100, "2027-06-03", "2027-06-07")


def test_create_reservation_translates_db_overlap_trigger(clean_db):
    """A non-terminal status the app check does not count still aborts via the trigger."""
    rid = _add_room("P2-102")
    _insert_reservation(rid, "2027-06-01", "2027-06-05", status="Confirmed")
    with pytest.raises(ValueError, match="Room is already booked for these dates."):
        services.create_reservation("Late Guest", "Direct", rid, None, 100, "2027-06-03", "2027-06-07")


def test_allow_overbooking_no_longer_bypasses_overlap(clean_db):
    rid = _add_room("P2-103")
    services.set_setting("allow_overbooking", "true")
    _insert_reservation(rid, "2027-06-01", "2027-06-05")
    with pytest.raises(ValueError, match="Room is already booked for these dates."):
        services.create_reservation("Late Guest", "Direct", rid, None, 100, "2027-06-03", "2027-06-07")


# ── P2-2: atomic approval at the quoted rate ──────────────────────────────


def test_booking_approval_failure_rolls_back_all_rooms(clean_db):
    _make_public_room("P2-201", 100.0, capacity=2)
    _make_public_room("P2-202", 100.0, capacity=2)
    booking = _booking(guests=2, rooms=2)
    room_ids = booking["room_ids"]
    assert len(room_ids) == 2
    # Block the second room AFTER the request was quoted: the first room would
    # insert fine, the second must fail and roll everything back.
    _insert_reservation(room_ids[1], booking["check_in_date"], booking["check_out_date"])

    with pytest.raises(ValueError, match="already booked"):
        services.decide_booking_request(booking["reference"], True, "testpass")

    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM reservations WHERE guest_name='Booking Guest'").fetchone()[0] == 0
    row = conn.execute("SELECT status, reservation_ids_json FROM booking_requests WHERE reference=?", (booking["reference"],)).fetchone()
    assert row["status"] == "pending"
    assert row["reservation_ids_json"] in ("", "[]", None)


def test_booking_approval_uses_quoted_rate_not_current_base_price(clean_db):
    rid = _make_public_room("P2-203", 100.0, capacity=4)
    booking = _booking(guests=2, rooms=1, ci="2027-07-01", co="2027-07-03")
    assert booking["nightly_subtotal"] == pytest.approx(200.0)
    # Price changes after the quote must not change what the guest is charged.
    services.update_room_price(rid, 150.0, "testpass")

    confirmed = services.decide_booking_request(booking["reference"], True, "testpass")
    assert confirmed["status"] == "confirmed"
    res = db.connect().execute("SELECT * FROM reservations WHERE id=?", (confirmed["reservation_ids"][0],)).fetchone()
    assert res["room_id"] == rid
    assert res["agreed_nightly_rate"] == pytest.approx(100.0)
    charge = (
        db.connect()
        .execute(
            "SELECT net FROM general_ledger WHERE ref_type='RES' AND ref_id=? AND entry_type='CHARGE'",
            (res["id"],),
        )
        .fetchone()
    )
    assert charge["net"] == pytest.approx(200.0)


def test_multi_room_approval_preserves_quoted_total(clean_db):
    _make_public_room("P2-204", 100.0, capacity=2)
    _make_public_room("P2-205", 200.0, capacity=2)
    booking = _booking(guests=2, rooms=2, ci="2027-07-05", co="2027-07-07")
    confirmed = services.decide_booking_request(booking["reference"], True, "testpass")
    assert len(confirmed["reservation_ids"]) == 2
    rows = db.connect().execute(
        "SELECT agreed_nightly_rate FROM reservations WHERE id IN (?, ?)",
        tuple(confirmed["reservation_ids"]),
    ).fetchall()
    quoted_nightly_total = sum(float(r["agreed_nightly_rate"]) for r in rows)
    assert quoted_nightly_total == pytest.approx(booking["nightly_subtotal"] / booking["nights"])


# ── P2-7: checkout balance collectable / requires payment ─────────────────


def test_checked_out_reservation_can_still_receive_payment(clean_db):
    rid = services.create_reservation("Checked Out Guest", "Direct", _add_room("P2-301"), None, 100, "2027-08-01", "2027-08-03")
    services.update_reservation_status(rid, "Checked In")
    services.checkout_reservation(rid)  # default setting is false: balance may remain
    assert db.connect().execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()["status"] == "Checked Out"

    pid = services.record_payment(rid, 50.0, "Cash", notes="Collected after checkout")
    assert pid > 0
    paid = db.connect().execute("SELECT SUM(amount) FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchone()[0]
    assert paid == pytest.approx(50.0)


def test_checkout_requires_payment_enforced_with_password_override(clean_db):
    services.set_setting("checkout_requires_payment", "true")
    rid = services.create_reservation("Unpaid Guest", "Direct", _add_room("P2-302"), None, 100, "2027-08-05", "2027-08-07")
    services.update_reservation_status(rid, "Checked In")

    with pytest.raises(ValueError, match="requires override"):
        services.checkout_reservation(rid)
    with pytest.raises(PermissionError):
        services.checkout_reservation(rid, override=True, password="wrong")

    out = services.checkout_reservation(rid, override=True, password="testpass")
    assert out["override"] is True
    assert db.connect().execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()["status"] == "Checked Out"
    audit = db.connect().execute(
        "SELECT details FROM audit_log WHERE action='checkout_override' AND target_id=? ORDER BY id DESC", (str(rid),)
    ).fetchone()
    assert audit is not None and "balance" in audit["details"]


# ── P2-14: Out of Order blocks availability ──────────────────────────────


@pytest.mark.parametrize(
    ("status", "number"),
    [("Out of Order", "P2-401"), ("out of order", "P2-402"), ("Out of Service", "P2-403")],
)
def test_out_of_order_room_is_unavailable(clean_db, status, number):
    rid = _add_room(number, 100.0, status=status)
    assert services.check_room_availability(rid, "2027-09-01", "2027-09-03") is False
    available_ids = {int(r["id"]) for r in services.get_rooms_available_between("2027-09-01", "2027-09-03")}
    assert rid not in available_ids
    with pytest.raises(ValueError, match="already booked"):
        services.create_reservation("OOO Guest", "Direct", rid, None, 100, "2027-09-01", "2027-09-03")


def test_clean_room_stays_available(clean_db):
    rid = _add_room("P2-410", 100.0, status="Clean")
    assert services.check_room_availability(rid, "2027-09-01", "2027-09-03") is True
    assert rid in {int(r["id"]) for r in services.get_rooms_available_between("2027-09-01", "2027-09-03")}


# ── P2-15: room/rate-plan existence ───────────────────────────────────────


def test_create_reservation_rejects_nonexistent_room(clean_db):
    with pytest.raises(ValueError, match="Room not found."):
        services.create_reservation("X", "Direct", 999999, None, 100, "2027-10-01", "2027-10-03")


def test_create_reservation_rejects_nonexistent_rate_plan(clean_db):
    rid = _add_room("P2-501")
    with pytest.raises(ValueError, match="Rate plan not found."):
        services.create_reservation("X", "Direct", rid, 999999, 100, "2027-10-01", "2027-10-03")


# ── P2-16: booking status privacy ─────────────────────────────────────────


def test_booking_lookup_without_phone_hides_guest_details(clean_db):
    _make_public_room("P2-601")
    booking = _booking(guests=1, rooms=1, ci="2027-11-01", co="2027-11-03")
    ref = booking["reference"]

    minimal = services.get_booking_request(ref)
    assert minimal["reference"] == ref
    assert minimal["status"] == "pending"
    assert minimal["check_in_date"] == "2027-11-01"
    for secret in ("guest_name", "guest_email", "guest_phone", "notes", "room_ids", "total_amount"):
        assert secret not in minimal

    assert services.get_booking_request(ref, phone="999") is None
    full = services.get_booking_request(ref, phone="0100 200 3000")
    assert full["guest_name"] == "Booking Guest"
    assert full["guest_email"] == "guest@example.com"
    assert full["notes"] == ""


# ── P2-17: financial summary date range ───────────────────────────────────


def _post_ledger(at, entry_type, net, gross, category="Accommodation", ref_type="RES", ref_id=999):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO general_ledger
               (at, ref_type, ref_id, entry_type, category, net, service, vat, city_tax, gross, description)
               VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, ?, 'P2-17 test row')""",
            (at, ref_type, ref_id, entry_type, category, net, gross),
        )


def test_financial_summary_respects_date_range(clean_db):
    _post_ledger("2026-01-15 10:00:00", "CHARGE", 100.0, 100.0)
    _post_ledger("2026-02-15 10:00:00", "CHARGE", 200.0, 200.0)

    jan = services.dataset_financial_summary("2026-01-01", "2026-01-31")
    assert jan["period"] == {"start": "2026-01-01", "end": "2026-01-31"}
    assert jan["summary"]["billed_revenue"] == pytest.approx(100.0)
    assert jan["pl"]["revenue_net_plus_service"] == pytest.approx(100.0)

    feb = services.dataset_financial_summary("2026-02-01", "2026-02-28")
    assert feb["summary"]["billed_revenue"] == pytest.approx(200.0)

    both = services.dataset_financial_summary("2026-01-01", "2026-02-28")
    assert both["summary"]["billed_revenue"] == pytest.approx(300.0)
