"""tests/e2e/test_pos_inventory.py — POS sell + inventory (app issue #42).

Covers: POS sell page loads, adding a custom item to the walk-in cart,
clearing the cart, and searching the inventory list on the POS page.
"""
from __future__ import annotations

import pytest

from playwright.sync_api import expect


def test_pos_sell_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    expect(page.get_by_role("heading", name="POS / Inventory")).to_be_visible()
    expect(page.get_by_role("heading", name="Barcode scan / lookup (item or batch/lot)")).to_be_visible()
    expect(page.get_by_role("heading", name="Add custom item to walk-in cart")).to_be_visible()
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()
    expect(page.get_by_role("button", name="Search")).to_be_visible()


def test_pos_add_custom_item_to_cart(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    form = page.locator('.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]')
    expect(form.locator('input[name="desc"]')).to_be_visible()
    form.locator('input[name="desc"]').fill("E2E Pos Item")
    form.locator('input[name="qty"]').fill("2")
    form.locator('input[name="price"]').fill("15.50")
    form.get_by_role("button", name="Add to cart").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("E2E Pos Item").first).to_be_visible()
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()


def test_pos_clear_cart(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    form = page.locator('.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]')
    expect(form.locator('input[name="desc"]')).to_be_visible()
    form.locator('input[name="desc"]').fill("E2E Temp Item")
    form.locator('input[name="qty"]').fill("1")
    form.locator('input[name="price"]').fill("3.25")
    form.get_by_role("button", name="Add to cart").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
    page.get_by_role("button", name="Clear cart").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Cart is empty").first).to_be_visible()


def test_pos_inventory_search(e2e_server, page, setup_app, unlock, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_inventory("E2E Supplies Item", selling_price=9.99, stock_qty=3)
    page.goto(base + "/pos?tab=sell")
    page.fill('input[name="q"]', "E2E Supplies")
    page.get_by_role("button", name="Search").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.locator("td:has-text('E2E Supplies Item')").first).to_be_visible()


def test_walkin_sale_flow(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    form = page.locator('.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]')
    expect(form.locator('input[name="desc"]')).to_be_visible()
    form.locator('input[name="desc"]').fill("E2E Walkin Item")
    form.locator('input[name="qty"]').fill("1")
    form.locator('input[name="price"]').fill("8.50")
    form.get_by_role("button", name="Add to cart").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    invoice_responses: list = []
    page.on("response", lambda r: invoice_responses.append(r) if r.url.startswith(base + "/files/invoice/") else None)
    page.get_by_role("button", name="Complete walk-in sale & get receipt").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert invoice_responses and invoice_responses[0].status == 200


def test_pos_wedge_scan_auto_adds_and_merges(e2e_server, page, setup_app, unlock, seed_inventory):
    """Keyboard-wedge burst + Enter auto-adds to cart without reload; repeat scans merge qty."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_inventory("E2E Wedge Cola", selling_price=5.0, stock_qty=20, barcode="8905555")
    page.goto(base + "/pos?tab=sell")
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()
    scan_input = page.locator("#pos-scan-input")
    expect(scan_input).to_be_visible()

    # Unknown code: inline feedback, cart stays empty.
    scan_input.click()
    page.keyboard.type("ZZZZ9999", delay=5)
    page.keyboard.press("Enter")
    expect(page.locator("#scan-feedback")).to_contain_text("No item matched", timeout=10000)
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()

    # Known barcode wedge: auto-adds, heading updates in place.
    scan_input.click()
    page.keyboard.type("8905555", delay=5)
    page.keyboard.press("Enter")
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible(timeout=10000)
    expect(page.locator("#cart-table td:has-text('E2E Wedge Cola')").first).to_be_visible()
    expect(page.locator("#cart-table tbody tr").nth(1).locator("td").nth(2)).to_have_text("1")

    # Second scan merges into the same cart line (qty 2), still one line.
    page.wait_for_timeout(900)
    scan_input.click()
    page.keyboard.type("8905555", delay=5)
    page.keyboard.press("Enter")
    expect(page.locator("#cart-table tbody tr").nth(1).locator("td").nth(2)).to_have_text("2", timeout=10000)
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
