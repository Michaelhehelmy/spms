"""E2E: manual data-entry ordering and validation (rooms, room types)."""

import re
from playwright.sync_api import expect


def test_room_type_create_then_room_create(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    # Create a room type
    page.fill('input[name="name"]', "E2E Suite Type")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    # Now add a room using that type
    page.fill('input[name="room_number"]', "E2E-99")
    page.select_option('select[name="room_type_id"]', label="E2E Suite Type")
    page.get_by_role("button", name="Add room", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Room added \(#\d+\)"))).to_be_visible()


def test_room_duplicate_number_shows_error(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    # Ensure a room type exists
    page.fill('input[name="name"]', "Dup Type")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    # Add room "DUP-1"
    page.fill('input[name="room_number"]', "DUP-1")
    page.select_option('select[name="room_type_id"]', label="Dup Type")
    page.get_by_role("button", name="Add room", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    # Add duplicate "DUP-1"
    page.fill('input[name="room_number"]', "DUP-1")
    page.select_option('select[name="room_type_id"]', label="Dup Type")
    page.get_by_role("button", name="Add room", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"already exists", re.I))).to_be_visible()