"""Cash-shifts modal gating + settings catalog regrouping (app issue #42).

Covers: shifts disabled by default (no modal, accounting notice, no open
form), owner-enabled shifts forcing the post-unlock open-shift modal,
payments tab without manual recording, and the settings catalog grouping
with its collapsed Advanced section.
"""
from __future__ import annotations

import os
import subprocess
import sys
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
    subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=root, env=env)


def test_shifts_disabled_by_default_no_modal(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/")
    expect(page.locator("#shift-open-modal")).to_have_count(0)
    page.goto(base + "/accounting?tab=shifts")
    expect(page.get_by_text("Cash shifts are disabled")).to_be_visible()
    expect(page.locator('form[action="/accounting/shifts/open"]')).to_have_count(0)


def test_payments_tab_has_no_manual_record_form(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/accounting?tab=payments")
    expect(page.locator('form[action="/accounting/payment"]')).to_have_count(0)
    expect(page.get_by_text("Recent payments")).to_be_visible()
    expect(page.get_by_text("recorded automatically").first).to_be_visible()
    expect(page.locator('form[action="/accounting/refund"]')).to_be_visible()


def test_shifts_enabled_forces_open_modal_after_unlock(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _set_setting(e2e_server, "cash_shifts_enabled", "true")

    page.goto(base + "/")
    modal = page.locator("#shift-open-modal")
    expect(modal).to_be_visible()
    # No dismiss affordance: the modal cannot be closed away.
    expect(modal.get_by_role("button", name="Open shift & continue")).to_be_visible()
    assert modal.locator("button").count() == 1

    modal.locator('input[name="name"]').fill("Morning Shift")
    modal.locator('input[name="opening_float"]').fill("150.00")
    modal.get_by_role("button", name="Open shift & continue").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Cash shift opened")).to_be_visible()

    page.goto(base + "/")
    expect(page.locator("#shift-open-modal")).to_have_count(0)
    page.goto(base + "/accounting?tab=shifts")
    expect(page.get_by_text("Open shift #")).to_be_visible()
    expect(page.get_by_role("button", name="Record movement")).to_be_visible()


def test_settings_catalog_grouped_with_advanced_collapsed(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    # Everyday sections are visible with subheads.
    expect(page.get_by_role("heading", name="Property & public page")).to_be_visible()
    expect(page.locator('select[name="session_timeout_minutes"], input[name="session_timeout_minutes"]')).to_be_visible()
    expect(page.locator('select[name="cash_shifts_enabled"]')).to_be_visible()
    # Advanced values live inside the collapsed Advanced details (present in
    # the form so a save still round-trips them, but not in the main tables).
    adv = page.locator('details:has-text("Advanced settings") input[name="assistant_llm_api_key"]')
    expect(adv).to_have_count(1)
    summary = page.locator('details:has-text("Advanced settings") summary')
    summary.click()
    expect(adv).to_be_visible()
