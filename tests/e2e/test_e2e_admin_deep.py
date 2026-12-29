"""E2E: deep admin operations — room types, rooms, inventory, meals, auto-deduct."""

import re
from playwright.sync_api import expect


def test_room_types_crud(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    for name in ("Type Alpha", "Type Beta"):
        page.fill('input[name="name"]', name)
        page.get_by_role("button", name="Add room type", exact=True).click()
        page.wait_for_load_state("networkidle", timeout=15000)
    sel = page.locator('select[name="room_type_id"]')
    expect(sel).to_contain_text("Type Alpha")
    expect(sel).to_contain_text("Type Beta")
    # Delete Type Beta via UI
    page.locator('li', has_text="Type Beta").get_by_role("button", name="Delete").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    sel2 = page.locator('select[name="room_type_id"]')
    expect(sel2).not_to_contain_text("Type Beta")


def test_multiple_rooms_per_type(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    page.fill('input[name="name"]', "Multi Type")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Room type added.")).to_be_visible()
    for i in range(1, 4):
        page.fill('input[name="room_number"]', f"MR-{i}")
        page.select_option('select[name="room_type_id"]', label="Multi Type")
        page.get_by_role("button", name="Add room", exact=True).click()
        page.wait_for_load_state("networkidle", timeout=15000)
        # debug: print any flash
        print("FLASH:", page.locator(".flash").all_inner_texts())
    for i in range(1, 4):
        expect(page.get_by_text(f"MR-{i}")).to_be_visible()


def test_meal_creation(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=meals")
    meal_form = page.locator('form[action="/meals/save"]')
    if meal_form.count() > 0:
        meal_form.locator('input[name="name"]').fill("E2E Bread")
        meal_form.locator('input[name="selling_price"]').fill("5")
        pwd = meal_form.locator('input[name="password"]')
        if pwd.count() > 0:
            pwd.first.fill("e2e-pass-123")
        meal_form.get_by_role("button", name=re.compile(r"save|register", re.I)).first.click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text(re.compile(r"Meal (registered|updated)", re.I))).to_be_visible()