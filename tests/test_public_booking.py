"""Public page data layer: listed rooms/menu, availability+pricing, booking requests."""

from __future__ import annotations

import pytest

from app_core import services


def _make_public_room(number="PUB1", room_type="Deluxe", price=100.0, capacity=2, **kw):
    rid = services.add_room(number, room_type, price)
    services.update_room_public_fields(
        rid,
        "testpass",
        description=kw.get("description", "Sea view"),
        capacity_guests=capacity,
        amenities=kw.get("amenities", "AC, Wi-Fi"),
        is_public=True,
        included_guests=kw.get("included_guests"),
        extra_guest_price=kw.get("extra_guest_price"),
    )
    return rid


def test_public_room_types_grouping(clean_db):
    _make_public_room("P1", "Deluxe", 150.0, capacity=3)
    _make_public_room("P2", "Deluxe", 120.0, capacity=2)
    _make_public_room("P3", "Standard", 80.0, capacity=2)
    services.add_room("PRIV1", "Deluxe", 60.0)  # not public
    types = {t["room_type"]: t for t in services.public_room_types()}
    assert set(types) == {"Deluxe", "Standard"}
    assert types["Deluxe"]["units"] == 2
    assert types["Deluxe"]["from_price"] == 120.0
    assert types["Deluxe"]["capacity_per_room"] == 3
    assert types["Deluxe"]["description"] == "Sea view"


def test_public_availability_allocates_by_guests_and_price(clean_db):
    cheap_small = _make_public_room("A1", "Standard", 80.0, capacity=2)
    big = _make_public_room("A2", "Family", 200.0, capacity=6)
    # 5 guests in 1 room -> must pick the family room despite higher price.
    res = services.public_availability("2027-01-10", "2027-01-12", guests=5, rooms_needed=1)
    assert res["available"] is True
    assert [r["room_id"] for r in res["rooms"]] == [big]
    assert res["nights"] == 2
    est = res["estimate"]
    assert est["nightly_subtotal"] == 400.0
    assert est["service_amount"] == 40.0
    assert est["vat_amount"] == round((400.0 + 40.0) * 0.14, 2)
    assert est["total_amount"] == round(400.0 + est["service_amount"] + est["vat_amount"] + est["city_tax_amount"], 2)
    # 2 rooms for 8 guests -> impossible (total capacity 8 but needs both rooms: 2+6) actually possible.
    res2 = services.public_availability("2027-01-10", "2027-01-12", guests=8, rooms_needed=2)
    assert res2["available"] is True
    assert {r["room_id"] for r in res2["rooms"]} == {cheap_small, big}
    # 9 guests -> impossible.
    res3 = services.public_availability("2027-01-10", "2027-01-12", guests=9, rooms_needed=1)
    assert res3["available"] is False


def test_booking_request_lifecycle(clean_db):
    rid = _make_public_room("B1", "Deluxe", 100.0, capacity=4)
    booking = services.create_booking_request(
        "Public Guest", "+20 100 200 3000", "guest@example.com", "2027-02-01", "2027-02-03", 2, 1
    )
    assert booking["status"] == "pending"
    assert booking["reference"].startswith("BK-")
    assert booking["room_ids"] == [rid]
    assert booking["total_amount"] > 0

    # Phone-gated lookup: wrong phone hides the booking.
    assert services.get_booking_request(booking["reference"]) is not None
    assert services.get_booking_request(booking["reference"], phone="+20 100 200 3000") is not None
    assert services.get_booking_request(booking["reference"], phone="999") is None

    confirmed = services.decide_booking_request(booking["reference"], True, "testpass")
    assert confirmed["status"] == "confirmed"
    assert confirmed["reservation_ids"]
    # Second decide is rejected.
    with pytest.raises(ValueError):
        services.decide_booking_request(booking["reference"], True, "testpass")
    # Room now occupied for those dates.
    assert services.public_availability("2027-02-01", "2027-02-03", 2, 1)["available"] is False


def test_booking_request_reject(clean_db):
    _make_public_room("B2", "Deluxe", 100.0, capacity=4)
    booking = services.create_booking_request(
        "Declined Guest", "123", "", "2027-03-01", "2027-03-02", 1, 1
    )
    rejected = services.decide_booking_request(booking["reference"], False, "testpass")
    assert rejected["status"] == "rejected"
    assert not rejected["reservation_ids"]


def test_pending_requests_do_not_block_but_confirm_does(clean_db):
    _make_public_room("B3", "Deluxe", 100.0, capacity=2)
    first = services.create_booking_request("First", "1", "", "2027-04-01", "2027-04-03", 1, 1)
    # Pending requests are inquiries: a second overlapping request is accepted.
    second = services.create_booking_request("Second", "2", "", "2027-04-02", "2027-04-04", 1, 1)
    assert second["status"] == "pending"
    # Confirming the first blocks the room; confirming the second now fails.
    services.decide_booking_request(first["reference"], True, "testpass")
    with pytest.raises(ValueError):
        services.decide_booking_request(second["reference"], True, "testpass")
    assert services.get_booking_request(second["reference"])["status"] == "pending"


def test_public_menu_and_activities_only_listed(clean_db):
    services.create_meal("Public Meal", "Tasty", "Grill it", 50.0, [], "testpass")
    menu = services.list_public_menu()
    assert any(m["name"] == "Public Meal" for m in menu["meals"])
    aid = services.create_activity("Desert Trip", "Dunes at sunset", "Trip", 300.0, 1)
    assert services.list_public_activities() == []
    services.update_activity_public_fields(aid, "testpass", is_public=True)
    assert [a["name"] for a in services.list_public_activities()] == ["Desert Trip"]


def test_seasonal_pricing_applies_rate_rules(clean_db):
    from app_core import db

    _make_public_room("S1", "Deluxe", 100.0, capacity=4)
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO rate_rules (name, room_type, start_date, end_date, min_nights, adjustment_type, adjustment_value, priority, active)
               VALUES ('high-season', 'Deluxe', '2027-01-01', '2027-01-31', 1, 'percent', 50, 1, 1)"""
        )
    res = services.public_availability("2027-01-10", "2027-01-12", guests=2, rooms_needed=1)
    assert res["available"] is True
    assert res["rooms"][0]["nightly_rate"] == 150.0
    assert res["estimate"]["nightly_subtotal"] == 300.0
    # Outside the rule window the base price applies again.
    res2 = services.public_availability("2027-03-10", "2027-03-12", guests=2, rooms_needed=1)
    assert res2["rooms"][0]["nightly_rate"] == 100.0


def test_availability_calendar_counts(clean_db):
    _make_public_room("C1", "Deluxe", 100.0, capacity=2)
    services.create_booking_request("Cal Guest", "1", "", "2027-01-10", "2027-01-12", 1, 1)
    cal = services.public_availability_calendar("2027-01")
    by_date = {d["date"]: d for d in cal["days"]}
    assert by_date["2027-01-09"]["available"] == 1
    assert by_date["2027-01-10"]["available"] == 1  # pending request does not block
    services.decide_booking_request(
        services.list_booking_requests(status="pending")[0]["reference"], True, "testpass"
    )
    cal2 = services.public_availability_calendar("2027-01")
    by_date2 = {d["date"]: d for d in cal2["days"]}
    assert by_date2["2027-01-10"]["available"] == 0
    assert by_date2["2027-01-11"]["available"] == 0
    assert by_date2["2027-01-12"]["available"] == 1


def test_public_offers_listing(clean_db):
    services.create_service_catalog_item("Airport pickup", "Transport", 250.0, "From the airport", True, True)
    items = services.list_service_catalog()
    pickup = next(i for i in items if i["name"] == "Airport pickup")
    assert services.list_public_offers()["services"] == []
    services.update_service_public_fields(int(pickup["id"]), "testpass", is_public=True)
    offers = services.list_public_offers()
    assert [s["name"] for s in offers["services"]] == ["Airport pickup"]


def test_cancel_booking_request(clean_db):
    _make_public_room("X1", "Deluxe", 100.0, capacity=2)
    booking = services.create_booking_request("Cancel Me", "+20 999", "", "2027-05-01", "2027-05-02", 1, 1)
    with pytest.raises(ValueError):
        services.cancel_booking_request(booking["reference"], "000")
    cancelled = services.cancel_booking_request(booking["reference"], "+20 999")
    assert cancelled["status"] == "cancelled"


def test_extra_guest_charge_beyond_included(clean_db):
    # Included (2) < capacity (4): guests 3-4 add extra_guest_price/night.
    rid = _make_public_room("E1", "Deluxe", 100.0, capacity=4, included_guests=2, extra_guest_price=150.0)
    res = services.public_availability("2027-01-10", "2027-01-12", guests=4, rooms_needed=1)
    assert res["available"] is True
    room = res["rooms"][0]
    assert room["room_id"] == rid
    assert room["guests_assigned"] == 4
    assert room["included_guests"] == 2
    assert room["extra_guests"] == 2
    assert room["extra_guest_nightly"] == 300.0
    assert room["nightly_rate"] == 100.0
    assert room["effective_nightly_rate"] == 400.0
    assert res["estimate"]["extra_guest_amount"] == 600.0  # 2 extra x 150 x 2 nights
    assert res["estimate"]["nightly_subtotal"] == 800.0
    # Booking request inherits the same estimate.
    booking = services.create_booking_request("Extra Guest", "1", "", "2027-01-10", "2027-01-12", 4, 1)
    assert booking["nightly_subtotal"] == 800.0


def test_extra_guest_default_included_is_capacity(clean_db):
    # No explicit included count: up to capacity is included, so no charge.
    _make_public_room("E2", "Triple", 200.0, capacity=3, extra_guest_price=100.0)
    res = services.public_availability("2027-01-10", "2027-01-11", guests=3, rooms_needed=1)
    assert res["available"] is True
    assert res["rooms"][0]["included_guests"] == 3
    assert res["rooms"][0]["extra_guests"] == 0
    assert res["estimate"]["extra_guest_amount"] == 0.0
    assert res["estimate"]["nightly_subtotal"] == 200.0


def test_extra_guest_allocation_prefers_cheaper_distribution(clean_db):
    pricey = _make_public_room("E3", "Double", 100.0, capacity=2, included_guests=1, extra_guest_price=1000.0)
    plain = _make_public_room("E4", "Double", 120.0, capacity=2, extra_guest_price=0.0)
    # 3 guests / 2 rooms: put 1 in the pricey-extra room, 2 in the plain room.
    res = services.public_availability("2027-01-10", "2027-01-11", guests=3, rooms_needed=2)
    assert res["available"] is True
    assigned = {r["room_id"]: r["guests_assigned"] for r in res["rooms"]}
    assert assigned == {pricey: 1, plain: 2}
    assert res["estimate"]["extra_guest_amount"] == 0.0
    # 4 guests / 2 rooms forces the extra guest into the pricey room.
    res2 = services.public_availability("2027-01-10", "2027-01-11", guests=4, rooms_needed=2)
    assert res2["estimate"]["extra_guest_amount"] == 1000.0


def test_add_room_extra_guest_fields_and_reset(clean_db):
    rid = services.add_room(
        "E5", "Single", 80.0, capacity_guests=1, included_guests=1, extra_guest_price=50.0
    )
    room = services.get_room(rid)
    assert room["capacity_guests"] == 1
    assert room["included_guests"] == 1
    assert room["extra_guest_price"] == 50.0
    assert services.effective_included_guests(room) == 1
    # Resetting included to 0 restores the capacity default (NULL).
    services.update_room_public_fields(rid, "testpass", capacity_guests=3, included_guests=0)
    room = services.get_room(rid)
    assert room["included_guests"] is None
    assert services.effective_included_guests(room) == 3


def test_quote_pricing_includes_extra_guests(clean_db):
    rid = _make_public_room("E6", "Double", 100.0, capacity=2, included_guests=1, extra_guest_price=200.0)
    quote = services.quote_reservation_pricing(rid, None, "2027-01-10", "2027-01-12", guests=2)
    assert quote["pricing"]["extra_guests"] == 1
    assert quote["pricing"]["extra_guest_nightly"] == 200.0
    assert quote["pricing"]["quoted_nightly_rate"] == 300.0
    assert quote["totals"]["extra_guest_amount"] == 400.0
    # Without a guest count, pricing is unchanged (flat base price).
    plain = services.quote_reservation_pricing(rid, None, "2027-01-10", "2027-01-12")
    assert plain["pricing"]["quoted_nightly_rate"] == 100.0
    assert plain["pricing"]["extra_guest_nightly"] == 0.0
