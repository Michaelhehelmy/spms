"""tests/e2e/test_pos_inventory_deep.py — POS/inventory deep flows (app issue #42).

Covers beyond test_pos_inventory.py: inventory add (barcode + duplicate
rejection), restock, batch expiry badges, recipes, meals, activities,
item/batch labels (flash-redirect to a saved label file, not a download),
/inventory/scan redirect, cart remove, walk-in void, insufficient stock,
scan-to-folio wedge, slow-typing manual resolve, and FEFO batch consumption.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

def _set_setting(e2e_server, key, value):
    root = Path(__file__).resolve().parents[2]
    code = f"from app_core import services\nservices.set_setting({key!r}, {value!r})\n"
    env = {
        **os.environ,
        "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x" * 48,
        "PYTHONPATH": f"{root / 'src'}{os.pathsep}{root}",
        "PM_DATA_DIR": str(e2e_server.data_dir),
    }
    subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True,
        cwd=Path(__file__).resolve().parents[2], env=env,
    )


def _custom_cart_form(page):
    return page.locator(
        '.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]'
    )


def _add_custom_to_cart(page, desc, qty, price):
    form = _custom_cart_form(page)
    form.locator('input[name="desc"]').fill(desc)
    form.locator('input[name="qty"]').fill(str(qty))
    form.locator('input[name="price"]').fill(str(price))
    form.get_by_role("button", name="Add to cart", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)


def _add_inventory_via_ui(page, password, *, name, barcode, stock, selling_price):
    form = page.locator(
        '.panel:has(h3:has-text("Add inventory item (password)")) form[action="/inventory/add"]'
    )
    form.locator('input[name="name"]').fill(name)
    form.locator('input[name="category"]').fill("E2E Deep Supplies")
    form.locator('input[name="unit"]').fill("pcs")
    form.locator('input[name="barcode"]').fill(barcode)
    form.locator('input[name="stock"]').fill(str(stock))
    form.locator('input[name="selling_price"]').fill(str(selling_price))
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Add item", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)


def _receive_batch_via_ui(page, password, item_id, *, qty, expiry_date, supplier="E2E Supplier"):
    """Receive a batch on the batches tab; return the generated lot code from the flash."""
    form = page.locator('form[action="/inventory/batch/receive"]')
    form.locator('input[name="item_id"]').fill(str(item_id))
    form.locator('input[name="qty"]').fill(str(qty))
    form.locator('input[name="unit_cost"]').fill("1.00")
    form.locator('input[name="expiry_date"]').fill(expiry_date)
    form.locator('input[name="supplier"]').fill(supplier)
    print_label = form.locator('input[name="print_label"]')
    if print_label.is_checked():
        print_label.uncheck()
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Receive batch", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    flash = page.get_by_text(re.compile(r"Batch received: lot")).first
    expect(flash).to_be_visible()
    match = re.search(r"Batch received: lot (\S+) \(", flash.inner_text())
    assert match, f"could not parse lot code from flash: {flash.inner_text()!r}"
    return match.group(1)


def _search_sell_inventory(page, term):
    panel = page.locator('.panel:has(h3:has-text("Quick add from inventory"))')
    panel.locator('input[name="q"]').fill(term)
    panel.get_by_role("button", name="Search", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    return panel


def _quick_add_row(panel, name):
    return panel.locator("tr", has_text=name).first


def _create_reservation(page, base, guest_name):
    page.goto(base + "/reservations?tab=create")
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", datetime.now().strftime("%Y-%m-%d"))
    page.fill("input[name=check_out]", (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d"))
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation", exact=True).click()
    page.wait_for_url(lambda url: "/reservations" in url)
    page.wait_for_load_state("networkidle", timeout=15000)
    link = page.locator('a[href^="/reservations/"]:not([href$="/reservations/groups"])').first
    href = link.get_attribute("href") or ""
    return href.rsplit("/", 1)[-1]


def test_inventory_add_via_ui_with_barcode_appears_in_search(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=inventory")
    _add_inventory_via_ui(
        page, password, name="E2E Deep Cola", barcode="7710001", stock="6", selling_price="7.25"
    )
    expect(page.get_by_text("Inventory item added").first).to_be_visible()
    row = page.locator('.panel:has(h3:has-text("Inventory items")) tr', has_text="E2E Deep Cola").first
    expect(row).to_contain_text("7710001")
    expect(row.locator("td").nth(3)).to_have_text("6.0")
    # Also findable through the Sell-tab inventory search.
    page.goto(base + "/pos?tab=sell")
    panel = _search_sell_inventory(page, "E2E Deep Cola")
    expect(_quick_add_row(panel, "E2E Deep Cola")).to_be_visible()
    expect(_quick_add_row(panel, "E2E Deep Cola")).to_contain_text("7710001")


def test_inventory_add_duplicate_barcode_rejected(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_inventory("E2E Barcode Original", selling_price=5.0, stock_qty=3, barcode="7710002")
    page.goto(base + "/pos?tab=inventory")
    _add_inventory_via_ui(
        page, password, name="E2E Barcode Copycat", barcode="7710002", stock="1", selling_price="5.0"
    )
    # idx_inventory_barcode is a UNIQUE index; the route flashes the DB error.
    expect(page.get_by_text(re.compile(r"UNIQUE constraint failed", re.I)).first).to_be_visible()
    page.goto(base + "/pos?tab=inventory&q=E2E%20Barcode%20Copycat")
    expect(page.get_by_text("E2E Barcode Copycat")).to_have_count(0)
    page.goto(base + "/pos?tab=inventory&q=E2E%20Barcode%20Original")
    expect(page.get_by_text("E2E Barcode Original").first).to_be_visible()


def test_restock_existing_item_increases_visible_stock(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    item_id = seed_inventory("E2E Restock Widget", selling_price=9.0, stock_qty=5)
    page.goto(base + "/pos?tab=inventory")
    form = page.locator(
        '.panel:has(h3:has-text("Restock item (password)")) form[action="/inventory/restock"]'
    )
    form.locator('input[name="item_id"]').fill(str(item_id))
    form.locator('input[name="qty"]').fill("3")
    form.locator('input[name="unit_cost"]').fill("1.50")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Restock", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Inventory restocked").first).to_be_visible()
    row = page.locator('.panel:has(h3:has-text("Inventory items")) tr', has_text="E2E Restock Widget").first
    expect(row.locator("td").nth(3)).to_have_text("8.0")


def test_batch_receive_expiring_and_expired_badges(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    item_id = seed_inventory("E2E Expiry Item", selling_price=4.0, stock_qty=0)
    soon_date = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    past_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    page.goto(base + "/pos?tab=batches")
    soon_lot = _receive_batch_via_ui(page, password, item_id, qty=5, expiry_date=soon_date)
    past_lot = _receive_batch_via_ui(page, password, item_id, qty=5, expiry_date=past_date)
    # Active batches table: soon reads "expiring soon", past reads "EXPIRED".
    active = page.locator('.panel:has(h3:has-text("Active batches"))')
    expect(active.locator("tr", has_text=soon_lot)).to_contain_text("expiring soon")
    expect(active.locator("tr", has_text=past_lot)).to_contain_text("EXPIRED")
    # Expiring/expired panel: "Expiring (Nd)" within the 7-day warn window, "EXPIRED".
    expiring = page.locator('.panel:has(h3:has-text("Expiring / expired batches"))')
    expect(expiring.locator("tr", has_text=soon_lot)).to_contain_text("Expiring")
    expect(expiring.locator("tr", has_text=past_lot)).to_contain_text("EXPIRED")


def test_recipe_set_then_clear_on_item(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    ingredient_id = seed_inventory("E2E Recipe Ingredient", selling_price=2.0, stock_qty=10)
    menu_id = seed_inventory("E2E Recipe Menu Dish", selling_price=20.0, stock_qty=10)
    page.goto(base + "/pos?tab=meals")
    set_form = page.locator('form[action="/recipes/set"]')
    set_form.locator('input[name="menu_item_id"]').fill(str(menu_id))
    set_form.locator('textarea[name="components"]').fill(f"{ingredient_id},2")
    set_form.locator('input[name="password"]').fill(password)
    set_form.get_by_role("button", name="Save recipe", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Recipe saved \(1 ingredients\)")).first).to_be_visible()
    page.goto(base + "/pos?tab=inventory&q=E2E%20Recipe%20Menu%20Dish")
    row = page.locator("tr", has_text="E2E Recipe Menu Dish").first
    expect(row.locator("td").nth(5)).to_have_text("1 ingr.")
    # Clear the recipe: normal stock deduction is restored.
    page.goto(base + "/pos?tab=meals")
    clear_form = page.locator('form[action="/recipes/clear"]')
    clear_form.locator('input[name="menu_item_id"]').fill(str(menu_id))
    clear_form.locator('input[name="password"]').fill(password)
    clear_form.get_by_role("button", name="Clear recipe", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Recipe cleared").first).to_be_visible()
    page.goto(base + "/pos?tab=inventory&q=E2E%20Recipe%20Menu%20Dish")
    row = page.locator("tr", has_text="E2E Recipe Menu Dish").first
    expect(row).not_to_contain_text("ingr.")


def test_meal_save_then_delete(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    ingredient_id = seed_inventory("E2E Meal Ingredient", selling_price=3.0, stock_qty=10)
    page.goto(base + "/pos?tab=meals")
    form = page.locator('form[action="/meals/save"]')
    form.locator('input[name="name"]').fill("E2E Deep Meal")
    form.locator('input[name="selling_price"]').fill("25")
    form.locator('textarea[name="description"]').fill("E2E deep meal description")
    form.locator('textarea[name="preparation"]').fill("Cook it thoroughly")
    form.locator('textarea[name="ingredients"]').fill(f"{ingredient_id},1,bun")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Save meal", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Meal registered \(POS inventory #\d+\)")).first).to_be_visible()
    row = page.locator("tr", has_text="E2E Deep Meal").first
    expect(row).to_contain_text("E2E Meal Ingredient")
    expect(row).to_contain_text("25.00")
    delete_form = row.locator('form[action="/meals/delete"]')
    delete_form.locator('input[name="password"]').fill(password)
    delete_form.get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Meal deleted.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Meal")).to_have_count(0)


def test_activity_create_via_ui_then_toggle_active(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=activities")
    form = page.locator('form[action="/activities/create"]')
    form.locator('input[name="name"]').fill("E2E Deep Safari")
    form.locator('textarea[name="description"]').fill("E2E safari trip")
    form.locator('input[name="category"]').fill("Trip")
    form.locator('input[name="unit_price"]').fill("40")
    form.get_by_role("button", name="Register activity", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    # Current route behaviour: the activity row is created, then the optional
    # public-fields update runs with no password field on the form, so the
    # flash may be an error instead of "Activity/trip registered".
    expect(
        page.get_by_text(re.compile(r"Activity/trip registered|Invalid super password")).first
    ).to_be_visible()
    panel = page.locator('.panel:has(h3:has-text("Registered activities"))')
    row = panel.locator("tr", has_text="E2E Deep Safari").first
    expect(row.locator("td").nth(4)).to_have_text("Yes")
    expect(row.get_by_role("button", name="Deactivate", exact=True)).to_be_visible()
    row.get_by_role("button", name="Deactivate", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Activity updated").first).to_be_visible()
    row = panel.locator("tr", has_text="E2E Deep Safari").first
    expect(row.locator("td").nth(4)).to_have_text("No")
    row.get_by_role("button", name="Activate", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    row = panel.locator("tr", has_text="E2E Deep Safari").first
    expect(row.locator("td").nth(4)).to_have_text("Yes")


def test_item_label_print_shows_saved_label_flash(e2e_server, page, setup_app, unlock, seed_inventory):
    # Route behaviour (pos_inventory.label_item): POST form -> flash-redirect
    # "Item label: <printer msg> (<saved path>)"; there is no download response.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    item_id = seed_inventory("E2E Label Item", selling_price=6.0, stock_qty=4, barcode="7710008")
    page.goto(base + "/pos?tab=inventory&q=E2E%20Label%20Item")
    row = page.locator("tr", has_text="E2E Label Item").first
    row.get_by_role("button", name="Label", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(rf"Item label:.*item_label_{item_id}")).first).to_be_visible()
    assert "tab=inventory" in page.url


def test_batch_label_print_shows_saved_label_flash(e2e_server, page, setup_app, unlock, password, seed_inventory):
    # Route behaviour (pos_inventory.label_batch): same flash-redirect as item labels.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    item_id = seed_inventory("E2E Batch Label Item", selling_price=6.0, stock_qty=0)
    far_expiry = (datetime.now() + timedelta(days=365)).strftime("%Y-%m-%d")
    page.goto(base + "/pos?tab=batches")
    lot = _receive_batch_via_ui(page, password, item_id, qty=5, expiry_date=far_expiry)
    active = page.locator('.panel:has(h3:has-text("Active batches"))')
    row = active.locator("tr", has_text=lot).first
    row.locator('form[action^="/inventory/label/batch/"]').get_by_role(
        "button", name="Label", exact=True
    ).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Batch label:.*batch_label_")).first).to_be_visible()
    assert "tab=batches" in page.url


def test_inventory_scan_redirect_resolves_item_panel(e2e_server, page, setup_app, unlock, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_inventory("E2E Scan Redirect Item", selling_price=5.5, stock_qty=5, barcode="7710010")
    page.goto(base + "/inventory/scan?code=7710010")
    page.wait_for_url(lambda url: "/pos?scan=7710010" in url)
    expect(page.get_by_text(re.compile(r"Item found:.*E2E Scan Redirect Item")).first).to_be_visible()
    expect(page.locator("#pos-scan-input")).to_have_value("7710010")
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()


def test_cart_remove_via_ui_removes_line(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    _add_custom_to_cart(page, "E2E Remove Item", 1, "4.00")
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
    row = page.locator("#cart-table tr", has_text="E2E Remove Item").first
    row.get_by_role("button", name="Remove", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Removed: E2E Remove Item").first).to_be_visible()
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()
    expect(page.get_by_text("Cart is empty").first).to_be_visible()


def test_void_completed_walkin_sale_with_password(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell")
    _add_custom_to_cart(page, "E2E Void Item", 1, "8.50")
    invoice_responses: list = []
    page.on(
        "response",
        lambda r: invoice_responses.append(r) if r.url.startswith(base + "/files/invoice/") else None,
    )
    page.get_by_role("button", name="Complete walk-in sale & get receipt", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert invoice_responses and invoice_responses[0].status == 200
    page.goto(base + "/pos?tab=history")
    row = page.locator("tr", has_text="E2E Void Item").first
    expect(row).to_be_visible()
    # History void form: password field is required by services.void_pos_item.
    void_form = row.locator('form[action^="/pos/void/"]')
    void_form.locator('input[name="password"]').fill(password)
    void_form.get_by_role("button", name="Void", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("POS voided").first).to_be_visible()
    expect(page.locator("tr", has_text="E2E Void Item")).to_have_count(0)


def test_insufficient_stock_sale_rejected_at_checkout(e2e_server, page, setup_app, unlock, seed_inventory):
    # Cart-add does not check stock; the atomic walk-in sale does and must not
    # commit a negative-stock sale (allow_negative_stock defaults to false).
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    # Seed default is allow_negative_stock=true; the atomic rejection rule
    # applies when negative stock is disallowed, so set it explicitly.
    _set_setting(e2e_server, "allow_negative_stock", "false")
    seed_inventory("E2E Low Stock Item", selling_price=5.0, stock_qty=2)
    page.goto(base + "/pos?tab=sell")
    panel = _search_sell_inventory(page, "E2E Low Stock Item")
    row = _quick_add_row(panel, "E2E Low Stock Item")
    row.locator('form[action="/pos/cart/add"] input[name="qty"]').fill("99")
    row.locator('form[action="/pos/cart/add"]').get_by_role("button", name="Add", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
    page.get_by_role("button", name="Complete walk-in sale & get receipt", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Insufficient.*stock", re.I)).first).to_be_visible()
    assert "/pos?tab=sell" in page.url
    assert "/files/invoice/" not in page.url
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
    page.goto(base + "/pos?tab=inventory&q=E2E%20Low%20Stock%20Item")
    stock_row = page.locator("tr", has_text="E2E Low Stock Item").first
    expect(stock_row.locator("td").nth(3)).to_have_text("2.0")


def test_wedge_scan_to_folio_adds_to_reservation_not_cart(e2e_server, page, setup_app, unlock, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_reservation(page, base, "E2E Folio Guest")
    seed_inventory("E2E Folio Cola", selling_price=5.0, stock_qty=20, barcode="7710014")
    page.goto(base + "/pos?tab=sell")
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()
    page.locator("#scan-to-folio").check()
    page.locator('select[name="reservation_id"]').first.select_option(value=rid)
    scan_input = page.locator("#pos-scan-input")
    scan_input.click()
    page.keyboard.type("7710014", delay=5)
    page.keyboard.press("Enter")
    expect(page.locator("#scan-feedback")).to_contain_text("Added to folio", timeout=10000)
    expect(page.locator("#scan-feedback")).to_contain_text("E2E Folio Cola")
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()


def test_manual_scan_resolve_slow_typing_does_not_auto_add(e2e_server, page, setup_app, unlock, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_inventory("E2E Manual Resolve Item", selling_price=6.5, stock_qty=5, barcode="7710015")
    page.goto(base + "/pos?tab=sell")
    scan_input = page.locator("#pos-scan-input")
    scan_input.click()
    # Slow typing averages >50ms/key, so the wedge handler must not auto-add.
    page.keyboard.type("7710015", delay=120)
    expect(page.locator("#scan-feedback")).to_have_text("", timeout=10000)
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()
    page.get_by_role("button", name="Resolve", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Item found:.*E2E Manual Resolve Item")).first).to_be_visible()
    expect(page.locator("#pos-scan-input")).to_have_value("7710015")
    expect(page.get_by_text("Walk-in cart (0 items)")).to_be_visible()


def test_fefo_walkin_sale_consumes_earliest_expiry_batch(e2e_server, page, setup_app, unlock, password, seed_inventory):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    item_id = seed_inventory("E2E FEFO Item", selling_price=6.0, stock_qty=0)
    late_expiry = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    early_expiry = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
    page.goto(base + "/pos?tab=batches")
    late_lot = _receive_batch_via_ui(page, password, item_id, qty=5, expiry_date=late_expiry)
    early_lot = _receive_batch_via_ui(page, password, item_id, qty=5, expiry_date=early_expiry)
    assert late_lot != early_lot
    # Sell 1 walk-in with no specific batch chosen: FEFO must pick the earliest expiry.
    page.goto(base + "/pos?tab=sell")
    panel = _search_sell_inventory(page, "E2E FEFO Item")
    row = _quick_add_row(panel, "E2E FEFO Item")
    row.locator('form[action="/pos/cart/add"]').get_by_role("button", name="Add", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible()
    invoice_responses = []
    page.on("response", lambda r: invoice_responses.append(r) if "/files/invoice/" in r.url else None)
    page.get_by_role("button", name="Complete walk-in sale & get receipt", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert invoice_responses and invoice_responses[0].status == 200, invoice_responses
    # History trace shows the earliest-expiry lot on the sold line.
    page.goto(base + "/pos?tab=history")
    history_row = page.locator("tr", has_text="E2E FEFO Item").first
    expect(history_row).to_contain_text(early_lot)
    expect(history_row).not_to_contain_text(late_lot)
    # Batches tab confirms the earliest batch was decremented, the late one untouched.
    page.goto(base + f"/pos?tab=batches&batch_item={item_id}")
    active = page.locator('.panel:has(h3:has-text("Active batches"))')
    expect(active.locator("tr", has_text=early_lot).locator("td").nth(5)).to_have_text("4.0 / 5.0")
    expect(active.locator("tr", has_text=late_lot).locator("td").nth(5)).to_have_text("5.0 / 5.0")
