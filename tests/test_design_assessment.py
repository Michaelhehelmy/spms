"""Design-assessment regression tests (service layer)."""

from __future__ import annotations

import pytest

from app_core import emailer, services


def _public_room(number="DA-101", room_type="Deluxe"):
    rid = services.add_room(number, room_type, 100.0)
    services.update_room_public_fields(
        rid,
        "testpass",
        description="Design assessment room",
        capacity_guests=2,
        is_public=True,
    )
    return rid


def test_public_booking_auto_confirm_creates_reservation_and_emails(clean_db, monkeypatch):
    sent = []
    monkeypatch.setattr(emailer, "notify_booking", lambda booking: sent.append(booking) or {"sent": True})
    _public_room()
    booking = services.create_booking_request(
        "Auto Guest",
        "+20 100 000 0001",
        "auto@example.com",
        "2027-09-01",
        "2027-09-03",
        2,
        1,
        room_type="Deluxe",
    )
    assert booking["status"] == "pending"

    confirmed = services.auto_confirm_booking_request(booking["reference"])
    assert confirmed["status"] == "confirmed"
    assert len(confirmed["reservation_ids"]) == 1
    reservation = services.get_reservation(confirmed["reservation_ids"][0])
    assert reservation["status"] == "Reserved"
    assert reservation["guest_name"] == "Auto Guest"
    assert sent and sent[0]["reference"] == booking["reference"]


def test_checkin_marks_room_occupied_and_checkout_marks_dirty(clean_db):
    room_id = _public_room("DA-102")
    rid = services.create_reservation(
        "In House", "Direct", room_id, None, 100.0, "2027-09-10", "2027-09-12"
    )
    services.update_reservation_status(rid, "Checked In")
    assert services.get_room(room_id)["housekeeping_status"] == "Occupied"

    services.checkout_reservation(rid)
    assert services.get_room(room_id)["housekeeping_status"] == "Dirty"
    assert services.get_reservation(rid)["status"] == "Checked Out"


def test_checked_out_reservation_cannot_be_modified(clean_db):
    room_id = _public_room("DA-103")
    rid = services.create_reservation(
        "Done Guest", "Direct", room_id, None, 100.0, "2027-09-20", "2027-09-22"
    )
    services.update_reservation_status(rid, "Checked In")
    services.checkout_reservation(rid)
    with pytest.raises(ValueError, match="Cannot modify"):
        services.modify_reservation(rid, 120.0, "2027-09-20", "2027-09-23", room_id, "testpass")


def test_add_room_rejects_missing_and_inactive_type(clean_db):
    with pytest.raises(ValueError, match="Room type is required"):
        services.add_room("DA-104", "", 100.0)

    type_id = services.add_room_type("DA Inactive")
    services.deactivate_room_type(type_id)
    with pytest.raises(ValueError, match="inactive"):
        services.add_room("DA-105", type_id=type_id, base_price=100.0)


def test_delete_all_operational_data_requires_confirmation_and_clears(clean_db):
    room_id = _public_room("DA-106")
    services.create_reservation("Clear Me", "Direct", room_id, None, 100.0, "2027-10-01", "2027-10-02")
    with pytest.raises(ValueError, match="DELETE ALL DATA"):
        services.delete_all_operational_data("testpass", "nope")
    result = services.delete_all_operational_data("testpass", "DELETE ALL DATA")
    assert result["backup"]
    assert services.get_all_rooms() == []
    assert services.search_reservations(limit=10)["reservations"] == []
