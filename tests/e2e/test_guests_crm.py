"""tests/e2e/test_guests_crm.py — guest CRM/profile flows (app issue #42).

Covers guest profile editing persistence, guest history after a stay,
directory search by name/phone, the no-results empty state, the
reservation-created guest cross-link back to the guests pages, and the
seeded-guest detail page. Complements test_guests.py.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from playwright.sync_api import expect


def _date(offset: int) -> str:
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


def _create_and_open_reservation(page, base: str, guest_name: str) -> int:
    """Create a reservation via the UI (which find-or-creates the guest) and open its detail."""
    page.goto(base + "/reservations?tab=create")
    expect(page.get_by_role("button", name="Create reservation")).to_be_visible()
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", _date(0))
    page.fill("input[name=check_out]", _date(1))
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    page.goto(f"{base}/reservations?tab=list&q={quote_plus(guest_name)}")
    page.wait_for_load_state("networkidle", timeout=15000)
    row = page.locator("tr", has_text=guest_name).first
    expect(row).to_be_visible()
    href = row.locator('a[href^="/reservations/"]').first.get_attribute("href")
    assert href, "reservation row link missing href"
    rid = int(href.rsplit("/", 1)[-1])
    row.locator('a[href^="/reservations/"]').first.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name=re.compile(rf"Reservation #{rid}\b"))).to_be_visible()
    return rid


def _profile_cell(page, label: str):
    return page.locator(
        f"xpath=//th[normalize-space()='{label}']/following-sibling::td"
    ).first


def test_guest_profile_edit_phone_email_persists_on_detail(
    e2e_server, page, setup_app, unlock, seed_guest, password,
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    gid = seed_guest("Carmen Edit Guest", phone="+1000111222", email="carmen.old@example.com")

    page.goto(base + f"/guests/{gid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Carmen Edit Guest").first).to_be_visible()
    page.fill('input[name="phone"]', "+1999111222")
    page.fill('input[name="email"]', "carmen.new@example.com")
    page.fill('input[name="password"]', password)
    page.get_by_role("button", name="Update profile").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text("Guest updated").first).to_be_visible()
    expect(page.locator('input[name="phone"]')).to_have_value("+1999111222")
    expect(page.locator('input[name="email"]')).to_have_value("carmen.new@example.com")

    # Reload: the persisted values render in the profile & contact table.
    page.goto(base + f"/guests/{gid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(_profile_cell(page, "Phone")).to_have_text("+1999111222")
    expect(_profile_cell(page, "Email")).to_have_text("carmen.new@example.com")
    expect(page.locator('input[name="phone"]')).to_have_value("+1999111222")
    expect(page.locator('input[name="email"]')).to_have_value("carmen.new@example.com")


def test_guest_detail_shows_history_after_stay(e2e_server, page, setup_app, unlock, seed_guest):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    gid = seed_guest("History Guest Lifecycle", phone="+15550001111", email="history@example.com")
    rid = _create_and_open_reservation(page, base, "History Guest Lifecycle")

    page.get_by_role("button", name="Check in").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked in").first).to_be_visible()

    page.fill("#pay_amount", "25.00")
    page.get_by_role("button", name="Record payment").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Payment recorded").first).to_be_visible()

    page.get_by_role("button", name="Check out").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked out").first).to_be_visible()

    invoice_responses: list = []
    page.on(
        "response",
        lambda r: invoice_responses.append(r) if r.url.startswith(base + "/files/invoice/") else None,
    )
    page.get_by_role("button", name="Generate invoice").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert invoice_responses and invoice_responses[0].status == 200

    page.goto(base + f"/guests/{gid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Trips / Reservations \(1\)")).first).to_be_visible()
    expect(page.locator(f'a[href="/reservations/{rid}"]').first).to_be_visible()
    expect(page.get_by_text("Checked Out").first).to_be_visible()
    expect(page.get_by_text("25.00").first).to_be_visible()
    expect(page.get_by_text("Balance due").first).to_be_visible()
    expect(page.locator('a[href^="/files/invoice/"]').first).to_be_visible()
    expect(page.get_by_text("All payments").first).to_be_visible()


def test_guests_list_search_filters_by_name_and_phone(e2e_server, page, setup_app, unlock, seed_guest):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_guest("Alice Search Guest", phone="+15551110001", email="alice.search@example.com")
    seed_guest("Bob Other Guest", phone="+15552220002", email="bob.other@example.com")

    page.goto(base + "/guests?tab=directory")
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="q"]', "Alice Search")
    page.get_by_role("button", name="Search").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.locator("tr", has_text="Alice Search Guest").first).to_be_visible()
    expect(page.get_by_text("Bob Other Guest")).to_have_count(0)

    page.fill('input[name="q"]', "2220002")
    page.get_by_role("button", name="Search").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.locator("tr", has_text="Bob Other Guest").first).to_be_visible()
    expect(page.get_by_text("Alice Search Guest")).to_have_count(0)


def test_guests_list_no_results_empty_state(e2e_server, page, setup_app, unlock, seed_guest):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_guest("Somebody Seeded Guest", phone="+15553334444", email="somebody@example.com")

    page.goto(base + "/guests?tab=directory")
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="q"]', "NoSuchGuestXYZ123")
    page.get_by_role("button", name="Search").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("No guests found")).to_be_visible()
    expect(page.get_by_text("Somebody Seeded Guest")).to_have_count(0)


def test_guest_created_via_reservation_editable_from_guests_page(
    e2e_server, page, setup_app, unlock, password,
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_and_open_reservation(page, base, "Crosslink Guest")

    page.goto(base + "/guests?tab=directory")
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="q"]', "Crosslink Guest")
    page.get_by_role("button", name="Search").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.locator("tr", has_text="Crosslink Guest").first).to_be_visible()
    page.get_by_role("link", name="Open portfolio").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert re.search(r"/guests/\d+$", page.url), f"expected guest portfolio URL, got {page.url}"
    expect(page.get_by_text("Crosslink Guest").first).to_be_visible()

    page.fill('input[name="phone"]', "+1777888999")
    page.fill('input[name="email"]', "crosslink.new@example.com")
    page.fill('input[name="password"]', password)
    page.get_by_role("button", name="Update profile").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Guest updated").first).to_be_visible()
    expect(page.locator('input[name="phone"]')).to_have_value("+1777888999")
    expect(page.locator('input[name="email"]')).to_have_value("crosslink.new@example.com")

    page.goto(page.url)
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(_profile_cell(page, "Phone")).to_have_text("+1777888999")
    expect(_profile_cell(page, "Email")).to_have_text("crosslink.new@example.com")


def test_seeded_guest_detail_loads_with_contact_info(e2e_server, page, setup_app, unlock, seed_guest):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    gid = seed_guest("Seeded Contact Guest", phone="+14445556666", email="seeded.contact@example.com")

    page.goto(base + f"/guests/{gid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    assert page.url == f"{base}/guests/{gid}"
    expect(page.get_by_text("Seeded Contact Guest").first).to_be_visible()
    expect(page.get_by_text("360° view").first).to_be_visible()
    expect(page.get_by_text("Profile & contact").first).to_be_visible()
    expect(_profile_cell(page, "Phone")).to_have_text("+14445556666")
    expect(_profile_cell(page, "Email")).to_have_text("seeded.contact@example.com")
    expect(page.locator('input[name="phone"]')).to_have_value("+14445556666")
    expect(page.locator('input[name="email"]')).to_have_value("seeded.contact@example.com")
    expect(page.get_by_text("Stays / Trips").first).to_be_visible()
    expect(page.get_by_text("No trips/reservations for this guest yet.")).to_be_visible()
