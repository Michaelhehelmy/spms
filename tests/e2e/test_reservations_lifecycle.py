"""tests/e2e/test_reservations_lifecycle.py — reservation lifecycle actions (app issue #42).

Covers the post-create lifecycle not covered by test_reservations.py:
modify, cancel, checked-in cancel rejection, no-show, delete, checkout
override, date/overlap validation, payment void, extra services,
discounts, packages, activity booking, and group member/payment/folio.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from urllib.parse import quote_plus

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import ROOT, SERVER_ENV


def _date(offset: int) -> str:
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


def _fill_create_form(
    page,
    base: str,
    guest_name: str,
    *,
    room_index: int = 0,
    check_in_offset: int = 0,
    check_out_offset: int = 1,
    rate: str = "100",
):
    page.goto(base + "/reservations?tab=create")
    expect(page.get_by_role("button", name="Create reservation")).to_be_visible()
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=room_index)
    page.fill("input[name=check_in]", _date(check_in_offset))
    page.fill("input[name=check_out]", _date(check_out_offset))
    page.fill('input[name="rate"]', rate)


def _create_and_open_reservation(
    page,
    base: str,
    guest_name: str,
    *,
    room_index: int = 0,
    check_in_offset: int = 0,
    check_out_offset: int = 1,
    rate: str = "100",
) -> int:
    """Create a reservation via the UI and land on its detail page."""
    _fill_create_form(
        page,
        base,
        guest_name,
        room_index=room_index,
        check_in_offset=check_in_offset,
        check_out_offset=check_out_offset,
        rate=rate,
    )
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    page.goto(f"{base}/reservations?tab=list&q={quote_plus(guest_name)}")
    page.wait_for_load_state("networkidle", timeout=15000)
    row = page.locator("tr", has_text=guest_name).first
    expect(row).to_be_visible()
    link = row.locator('a[href^="/reservations/"]').first
    href = link.get_attribute("href")
    assert href, "reservation row link missing href"
    rid = int(href.rsplit("/", 1)[-1])
    link.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name=re.compile(rf"Reservation #{rid}\b"))).to_be_visible()
    return rid


def _status_heading(page, status: str):
    expect(page.get_by_role("heading", name=f"Status: {status}")).to_be_visible()


def _balance_due(page) -> float:
    text = (
        page.locator("xpath=//th[normalize-space()='Balance due']/following-sibling::td//strong")
        .first.inner_text()
        .replace(",", "")
        .strip()
    )
    return float(text)


def _seed_package(e2e_server) -> int:
    code = (
        "from app_core import services\n"
        "pid = services.create_package('E2E Welcome Pack Lifecycle', 'E2E package')\n"
        "services.add_package_item(pid, service_id=None, description='Welcome drink E2E', "
        "quantity=1, unit_price=5.0, taxable=1)\n"
        "print(pid)\n"
    )
    env = {**os.environ, **SERVER_ENV, "PM_DATA_DIR": str(e2e_server.data_dir)}
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return int(out.stdout.strip().splitlines()[-1])


def _seed_activity(e2e_server) -> int:
    code = (
        "from app_core import services\n"
        "aid = services.create_activity('Desert Hike E2E Lifecycle', description='Guided hike', "
        "category='Trip', unit_price=25.0, active=1)\n"
        "print(aid)\n"
    )
    env = {**os.environ, **SERVER_ENV, "PM_DATA_DIR": str(e2e_server.data_dir)}
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return int(out.stdout.strip().splitlines()[-1])


def test_modify_reservation_changes_room_dates_and_total(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Modify Guest Lifecycle")
    balance_before = _balance_due(page)

    page.locator("summary", has_text="Modify").first.click()
    modify_form = page.locator('form[action$="/modify"]').first
    expect(modify_form).to_be_visible()
    modify_form.locator('select[name="room_id"]').select_option(index=1)
    new_room_id = modify_form.locator('select[name="room_id"]').input_value()
    modify_form.locator('input[name="check_in"]').fill(_date(2))
    modify_form.locator('input[name="check_out"]').fill(_date(4))
    modify_form.locator('input[name="rate"]').fill("150")
    modify_form.locator('input[name="password"]').fill(password)
    modify_form.get_by_role("button", name="Modify", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Reservation modified").first).to_be_visible()
    _status_heading(page, "Reserved")
    expect(page.get_by_text(re.compile(rf"Room {new_room_id}\b")).first).to_be_visible()
    expect(page.get_by_text(f"{_date(2)} → {_date(4)}").first).to_be_visible()
    expect(page.get_by_text(re.compile(r"Rate 150(\.0)?\b")).first).to_be_visible()
    assert _balance_due(page) > balance_before


def test_cancel_reservation_shows_cancelled_status(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Cancel Guest Lifecycle")

    page.locator("summary", has_text="Cancel / No-show / Delete").first.click()
    cancel_form = page.locator('form[action$="/cancel"]').first
    expect(cancel_form).to_be_visible()
    cancel_form.locator('input[name="password"]').fill(password)
    cancel_form.get_by_role("button", name="Cancel", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Cancelled").first).to_be_visible()
    _status_heading(page, "Cancelled")


def test_cancel_checked_in_reservation_is_rejected(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Checked In Cancel Guest")
    page.get_by_role("button", name="Check in").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked in").first).to_be_visible()
    _status_heading(page, "Checked In")

    page.locator("summary", has_text="Cancel / No-show / Delete").first.click()
    cancel_form = page.locator('form[action$="/cancel"]').first
    expect(cancel_form).to_be_visible()
    cancel_form.locator('input[name="password"]').fill(password)
    cancel_form.get_by_role("button", name="Cancel", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    # STATUS_TRANSITIONS only allows Checked In -> Checked Out, so cancel is refused.
    expect(page.get_by_text("Cannot cancel a 'Checked In' reservation.").first).to_be_visible()
    _status_heading(page, "Checked In")


def test_no_show_marks_reservation_no_show(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "No Show Guest Lifecycle")

    page.locator("summary", has_text="Cancel / No-show / Delete").first.click()
    noshow_form = page.locator('form[action$="/noshow"]').first
    expect(noshow_form).to_be_visible()
    noshow_form.locator('input[name="password"]').fill(password)
    noshow_form.get_by_role("button", name="No-show", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Marked no-show").first).to_be_visible()
    _status_heading(page, "No-Show")


def test_delete_reservation_removes_it_from_list(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    guest = "Delete Guest Lifecycle"
    _create_and_open_reservation(page, base, guest)

    page.locator("summary", has_text="Cancel / No-show / Delete").first.click()
    delete_form = page.locator('form[action$="/delete"]').first
    expect(delete_form).to_be_visible()
    delete_form.locator('input[name="password"]').fill(password)
    delete_form.get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Deleted").first).to_be_visible()
    page.goto(f"{base}/reservations?tab=list&q={quote_plus(guest)}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("No reservations")).to_be_visible()
    expect(page.get_by_text(guest)).to_have_count(0)


def test_checkout_override_completes_overdue_checked_in_stay(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(
        page, base, "Overdue Override Guest", check_in_offset=-2, check_out_offset=-1,
    )
    expect(page.get_by_text(f"{_date(-2)} → {_date(-1)}").first).to_be_visible()
    page.get_by_role("button", name="Check in").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked in").first).to_be_visible()

    page.locator("summary", has_text="Checkout override").first.click()
    override_form = page.locator('form[action$="/checkout-override"]').first
    expect(override_form).to_be_visible()
    override_form.locator('input[name="password"]').fill(password)
    override_form.get_by_role("button", name="Override checkout").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Checked out (override)").first).to_be_visible()
    _status_heading(page, "Checked Out")


def test_invalid_dates_rejected_on_create_and_modify(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    # Create with check-out before check-in.
    _fill_create_form(page, base, "Invalid Dates Guest", check_in_offset=1, check_out_offset=0)
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Check-out must be after check-in.").first).to_be_visible()
    page.goto(f"{base}/reservations?tab=list&q={quote_plus('Invalid Dates Guest')}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("No reservations")).to_be_visible()

    # Modify with check-out equal to check-in.
    _create_and_open_reservation(
        page, base, "Invalid Modify Guest", check_in_offset=0, check_out_offset=2,
    )
    page.locator("summary", has_text="Modify").first.click()
    modify_form = page.locator('form[action$="/modify"]').first
    expect(modify_form).to_be_visible()
    modify_form.locator('input[name="check_in"]').fill(_date(2))
    modify_form.locator('input[name="check_out"]').fill(_date(2))
    modify_form.locator('input[name="password"]').fill(password)
    modify_form.get_by_role("button", name="Modify", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Check-out must be after check-in.").first).to_be_visible()
    _status_heading(page, "Reserved")
    expect(page.get_by_text(f"{_date(0)} → {_date(2)}").first).to_be_visible()


def test_overlapping_same_room_booking_is_prevented(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    _fill_create_form(page, base, "Overlap First Guest", check_in_offset=0, check_out_offset=2)
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("created", exact=False).first).to_be_visible()

    _fill_create_form(page, base, "Overlap Second Guest", check_in_offset=1, check_out_offset=3)
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Room is already booked for these dates.").first).to_be_visible()

    page.goto(f"{base}/reservations?tab=list&q={quote_plus('Overlap Second Guest')}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("No reservations")).to_be_visible()

    page.goto(f"{base}/reservations?tab=list&q={quote_plus('Overlap First Guest')}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.locator("tr", has_text="Overlap First Guest").first).to_be_visible()


def test_void_payment_restores_balance_after_partial_payment(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Void Payment Guest")
    balance_before = _balance_due(page)

    page.fill("#pay_amount", "42.00")
    page.get_by_role("button", name="Record payment").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Payment recorded").first).to_be_visible()
    assert _balance_due(page) == pytest.approx(balance_before - 42.00, abs=0.01)

    void_form = page.locator('form[action*="/payments/"][action$="/void"]').first
    expect(void_form).to_be_visible()
    void_form.locator('input[name="password"]').fill(password)
    void_form.get_by_role("button", name="Void", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Payment/refund voided").first).to_be_visible()
    assert _balance_due(page) == pytest.approx(balance_before, abs=0.01)
    payment_row = page.locator("tr", has_text="42.00").first
    expect(payment_row).to_contain_text("voided")


def test_add_service_then_void_service_line_restores_balance(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Service Void Guest")
    balance_before = _balance_due(page)

    page.locator("#services summary", has_text="Add extra service").first.click()
    add_form = page.locator('#services form[action$="/services/add"]').first
    expect(add_form).to_be_visible()
    add_form.locator('input[name="description"]').fill("E2E Massage Session")
    add_form.locator('input[name="quantity"]').fill("1")
    add_form.locator('input[name="unit_price"]').fill("25")
    add_form.get_by_role("button", name="Add service").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Extra service added to folio").first).to_be_visible()
    service_row = page.locator("#services tr", has_text="E2E Massage Session").first
    expect(service_row).to_be_visible()
    assert _balance_due(page) > balance_before

    void_form = page.locator('#services form[action*="/services/"][action$="/void"]').first
    expect(void_form).to_be_visible()
    void_form.locator('input[name="password"]').fill(password)
    void_form.get_by_role("button", name="Void", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Extra service voided").first).to_be_visible()
    expect(service_row).to_contain_text("voided")
    assert _balance_due(page) == pytest.approx(balance_before, abs=0.01)


def test_apply_discount_then_void_discount_restores_balance(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Discount Void Guest")
    balance_before = _balance_due(page)

    page.locator("#discounts summary", has_text="Apply discount").first.click()
    apply_form = page.locator('#discounts form[action$="/discounts/apply"]').first
    expect(apply_form).to_be_visible()
    apply_form.locator('select[name="discount_type"]').select_option("amount")
    apply_form.locator('input[name="value"]').fill("10")
    apply_form.locator('input[name="description"]').fill("E2E Loyalty Discount")
    apply_form.get_by_role("button", name="Apply discount").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Discount applied").first).to_be_visible()
    discount_row = page.locator("#discounts tr", has_text="E2E Loyalty Discount").first
    expect(discount_row).to_be_visible()
    expect(discount_row).to_contain_text("10.00")
    assert _balance_due(page) == pytest.approx(balance_before - 10.00, abs=0.01)

    void_form = page.locator('#discounts form[action*="/discounts/"][action$="/void"]').first
    expect(void_form).to_be_visible()
    void_form.locator('input[name="password"]').fill(password)
    void_form.get_by_role("button", name="Void", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Discount voided").first).to_be_visible()
    expect(discount_row).to_contain_text("voided")
    assert _balance_due(page) == pytest.approx(balance_before, abs=0.01)


def test_apply_package_then_void_package_line_restores_balance(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    package_id = _seed_package(e2e_server)
    _create_and_open_reservation(page, base, "Package Void Guest")
    balance_before = _balance_due(page)

    page.locator("#packages summary", has_text="Apply package").first.click()
    apply_form = page.locator('#packages form[action$="/packages/apply"]').first
    expect(apply_form).to_be_visible()
    apply_form.locator('select[name="package_id"]').select_option(value=str(package_id))
    apply_form.get_by_role("button", name="Apply package", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Package applied to reservation").first).to_be_visible()
    package_row = page.locator("#packages tr", has_text="E2E Welcome Pack Lifecycle").first
    expect(package_row).to_be_visible()
    assert _balance_due(page) > balance_before

    void_form = page.locator('#packages form[action*="/packages/"][action$="/void"]').first
    expect(void_form).to_be_visible()
    void_form.locator('input[name="password"]').fill(password)
    void_form.get_by_role("button", name="Void", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Applied package voided").first).to_be_visible()
    expect(package_row).to_contain_text("voided")
    assert _balance_due(page) == pytest.approx(balance_before, abs=0.01)


def test_book_activity_from_detail_appears_on_folio(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    activity_id = _seed_activity(e2e_server)
    _create_and_open_reservation(page, base, "Activity Booking Guest")
    balance_before = _balance_due(page)

    page.locator("summary", has_text="Book activity").first.click()
    book_form = page.locator('form[action$="/book-activity"]').first
    expect(book_form).to_be_visible()
    book_form.locator('select[name="activity_id"]').select_option(value=str(activity_id))
    book_form.locator('input[name="qty"]').fill("1")
    book_form.get_by_role("button", name="Book / order activity").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text(re.compile(r"Activity/trip booked")).first).to_be_visible()
    pos_row = page.locator("tr", has_text="Desert Hike E2E Lifecycle").first
    expect(pos_row).to_be_visible()
    expect(pos_row).to_contain_text("Activity/Trip")
    assert _balance_due(page) > balance_before


def test_group_remove_member_group_payment_and_group_folio_totals(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    guest_a = "Group Member Alpha"
    guest_b = "Group Member Beta"
    rid_a = _create_and_open_reservation(page, base, guest_a, room_index=0)
    rid_b = _create_and_open_reservation(page, base, guest_b, room_index=1)

    page.goto(base + "/reservations/groups")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name="Reservation Groups")).to_be_visible()
    page.fill('input[name="name"]', "E2E Lifecycle Group")
    page.get_by_role("button", name="Create group").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Group #\d+ created"))).to_be_visible()

    add_form = page.locator("#add-group-form").first
    group_id = add_form.locator('select[name="group_id"]').input_value()
    for rid in (rid_a, rid_b):
        add_form.locator('select[name="group_id"]').select_option(value=group_id)
        add_form.locator('select[name="reservation_id"]').select_option(value=str(rid))
        add_form.get_by_role("button", name="Add to group").click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text("Reservation added to group").first).to_be_visible()

    # Coordinated group payment against member A.
    page.locator("summary", has_text="Record payment for a member").first.click()
    pay_form = page.locator('form[action$="/payment"]').first
    expect(pay_form).to_be_visible()
    pay_form.locator('select[name="reservation_id"]').select_option(value=str(rid_a))
    pay_form.locator('input[name="amount"]').fill("30")
    pay_form.locator('input[name="password"]').fill(password)
    pay_form.get_by_role("button", name="Record payment").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(rf"Payment recorded for reservation #{rid_a}")).first).to_be_visible()
    expect(page.get_by_text("Paid 30.00").first).to_be_visible()

    # Group folio report (opens in a new tab) shows both members and the payment.
    with page.expect_popup() as popup_info:
        page.get_by_role("link", name="View group folio/report").first.click()
    folio_page = popup_info.value
    folio_page.wait_for_load_state("domcontentloaded", timeout=15000)
    expect(folio_page.get_by_text(re.compile(r"Group Folio #")).first).to_be_visible()
    expect(folio_page.get_by_text("GROUP FOLIO SUMMARY").first).to_be_visible()
    expect(folio_page.locator("pre").first).to_contain_text("Paid: 30.00")
    expect(folio_page.locator("pre").first).to_contain_text(guest_a)
    expect(folio_page.locator("pre").first).to_contain_text(guest_b)
    folio_page.close()

    # Removing member B leaves member A linked in the group.
    member_row = page.locator("tr", has_text=guest_b).first
    expect(member_row).to_be_visible()
    member_row.get_by_role("button", name="Remove").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Reservation removed from group").first).to_be_visible()
    expect(page.locator(f'a[href="/reservations/{rid_b}"]')).to_have_count(0)
    expect(page.locator(f'a[href="/reservations/{rid_a}"]').first).to_be_visible()
    expect(page.get_by_text("1 reservation(s)").first).to_be_visible()
