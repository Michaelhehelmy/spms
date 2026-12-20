"""Accounting flows."""
from __future__ import annotations

import re

from playwright.sync_api import expect

from tests.e2e.conftest import TEST_PASSWORD
from .common import assert_url_contains, click_link, ensure_demo_ready, maybe_caption, nav_click


def open_tab(page, base: str, tab: str, label: str):
    nav_click(page, "/accounting", "Accounting")
    subtab = page.locator(f'.subtabs a[href*="tab={tab}"]').first
    expect(subtab).to_be_visible()
    subtab.click()
    page.wait_for_load_state("domcontentloaded")
    ensure_demo_ready(page)
    assert_url_contains(page, f"tab={tab}")
    maybe_caption(page, f"Sub-tab: Accounting {label}", duration=1.0)


def record_expense(page, *, param: str = "Story supplies", amount: str = "35.00", vat: str = "0"):
    maybe_caption(page, "Action: record expense", duration=1.2)
    form = page.locator('form[action="/accounting/expense"]').first
    # pick first category
    form.locator('input[name="param"]').fill(param)
    form.locator('input[name="amount"]').fill(amount)
    form.locator('input[name="vat"]').fill(vat)
    form.get_by_role("button", name="Record expense").click()
    page.wait_for_load_state("domcontentloaded")
    ensure_demo_ready(page)
    expect(page.get_by_text("Expense recorded").first).to_be_visible()


def record_walkin_payment(page, *, amount: str = "20.00", method: str = "Cash"):
    # Payments are recorded at sale time (POS/reservation), not in Accounting.
    maybe_caption(page, "Action: record walk-in payment (via POS sale)", duration=1.2)
    base = page.url.split("/accounting")[0]
    page.goto(base + "/pos?tab=sell")
    page.wait_for_load_state("domcontentloaded")
    ensure_demo_ready(page)
    cart_form = page.locator('.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]')
    cart_form.locator('input[name="desc"]').fill("Story Walkin Item")
    cart_form.locator('input[name="qty"]').fill("1")
    cart_form.locator('input[name="price"]').fill(amount)
    cart_form.get_by_role("button", name="Add to cart").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    walkin = page.locator('form[action="/pos/walkin"]')
    walkin.locator('select[name="method"]').select_option(method)
    responses = []
    page.on("response", lambda r: responses.append(r) if "/files/invoice/" in r.url else None)
    walkin.get_by_role("button", name="Complete walk-in sale & get receipt").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert responses and responses[0].status == 200, responses


def open_shift(page, *, name: str = "Story Shift", opening_float: str = "100"):
    # Shifts open via the post-unlock modal (when owner-enabled) or the same
    # endpoint directly; the accounting tab no longer carries an open form.
    maybe_caption(page, "Action: open cash shift", duration=1.2)
    base = page.url.split("/accounting")[0]
    csrf = page.locator('input[name="csrf"]').first.input_value()
    r = page.request.post(
        base + "/accounting/shifts/open",
        form={"csrf": csrf, "name": name, "opening_float": opening_float, "notes": ""},
    )
    assert r.status in (200, 302, 303), r.status
    page.goto(base + "/accounting?tab=shifts")
    page.wait_for_load_state("domcontentloaded")
    ensure_demo_ready(page)
    expect(page.get_by_text("Open shift #").first).to_be_visible()


def run_night_audit(page):
    maybe_caption(page, "Action: run advisory night audit snapshot", duration=1.2)
    form = page.locator('form[action="/accounting/night-audit/run"]').first
    form.get_by_role("button", name="Run & record snapshot").click()
    page.wait_for_load_state("domcontentloaded")
    ensure_demo_ready(page)
    expect(page.get_by_text(re.compile(r"Night audit snapshot recorded", re.I)).first).to_be_visible()
