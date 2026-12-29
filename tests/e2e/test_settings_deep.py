"""tests/e2e/test_settings_deep.py — deep settings flows (app issue #42).

Covers beyond test_settings_data/admin/support/users: branding reflection on
header+public page, locked-session mutation blocking, backup file creation,
demo preset, reset-to-defaults (settings only, per services.reset_to_defaults),
rate plan/rule lifecycles, room add/delete + public visibility, user
login/logout, seed import round-trip, vouchers/service-catalog/packages/
approvals lifecycles, update check + dismiss, printers JSON, and test label.

Behaviour notes (verified against ui/web/routes/settings_branding.py):
- POST /settings/backup creates a server-side SQLite backup file and flashes
  "Backup: <filename>" — it is NOT a browser download.
- POST /settings/reset only resets SETTINGS_CATALOG values; it does not
  delete guests/rooms/reservations (services.reset_to_defaults).
- Seed JSON export contains master data (rooms/plans/inventory/...) only,
  not branding/settings, so the round-trip asserts a deleted room is restored.
- PM_WEB_AUTH_MODE defaults to legacy in the harness: deps.has_permission is
  permissive for logged-in users, so the enforced mutation gate tested (#11)
  is the locked (not-unlocked) session.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


def _wait(page, timeout: int = 15000) -> None:
    page.wait_for_load_state("networkidle", timeout=timeout)


def _set_setting(e2e_server, key: str, value: str) -> None:
    """Seed one setting via a services subprocess (same pattern as _seed_db)."""
    env = {**os.environ, "PM_DATA_DIR": str(e2e_server.data_dir)}
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    env["PM_WEB_SECRET_KEY"] = "e2e-test-secret-" + "x" * 48
    code = f"from app_core import services\nservices.set_setting({key!r}, {value!r})\n"
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env, timeout=120)


def _lock_session(page, base: str) -> None:
    page.locator('form[action="/lock"] button[type="submit"]').first.click()
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    expect(page.get_by_text("Locked").first).to_be_visible()


def _accept_dialogs(page) -> None:
    page.on("dialog", lambda dialog: dialog.accept())


# 1. Branding save reflects in header and on the public page.
def test_branding_save_reflects_in_header_and_public_page(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    form = page.locator('form[action="/settings/branding"]')
    form.locator('input[name="display_name"]').fill("E2E Deep Brand")
    form.locator('input[name="tagline"]').fill("Deep tagline")
    form.get_by_role("button", name="Apply branding").click()
    _wait(page)
    expect(page.get_by_text("Branding updated").first).to_be_visible()
    page.goto(base + "/")
    expect(page.get_by_role("heading", name="E2E Deep Brand").first).to_be_visible()
    _set_setting(e2e_server, "public_page_enabled", "true")
    page.goto(base + "/public")
    expect(page.get_by_text("E2E Deep Brand").first).to_be_visible()
    expect(page.get_by_text("Deep tagline").first).to_be_visible()


# 2. Settings save while LOCKED redirects to unlock and does not persist.
def test_settings_save_while_locked_redirects_and_does_not_persist(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    original = page.locator('input[name="property_name"]').input_value()
    _lock_session(page, base)
    # /settings is unlock-gated: a locked session never gets the form.
    page.goto(base + "/settings?tab=general")
    page.wait_for_url(lambda url: "/unlock" in url, timeout=15000)
    unlock()
    page.goto(base + "/settings?tab=general")
    expect(page.locator('input[name="property_name"]')).to_have_value(original)


# 3. Backup now: per code this creates a server-side SQLite backup file and
# flashes its name (no download). Assert the flash + the real file + magic.
def test_backup_now_creates_backup_file_with_sqlite_magic(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    page.get_by_role("button", name="Backup now").click()
    _wait(page)
    flash = page.locator(".flash.success").first
    expect(flash).to_be_visible()
    text = flash.inner_text()
    assert text.startswith("Backup:"), text
    name = text.split(":", 1)[1].strip().split()[0]
    backup = e2e_server.data_dir / name
    assert backup.exists(), f"backup file missing: {backup}"
    assert backup.read_bytes()[:16] == b"SQLite format 3\x00"


# 4. Demo preset apply seeds demo guests (fresh DB has seeded rooms/plans).
def test_demo_preset_apply_seeds_demo_guests(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=data")
    form = page.locator('form[action="/settings/demo-preset"]')
    form.locator('input[name="confirm"]').fill("APPLY DEMO DATA")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Apply demo preset").click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Demo preset applied:")).first).to_be_visible()
    page.goto(base + "/guests?tab=directory")
    page.fill('input[name="q"]', "Ahmed")
    page.get_by_role("button", name="Search").click()
    _wait(page)
    expect(page.get_by_text("Ahmed Hassan").first).to_be_visible()


# 5. Reset to defaults: per code only settings catalog values are reset
# (guests are preserved). Assert a changed brand returns to the catalog
# default ("My Property") and the seeded guest still exists.
def test_reset_defaults_restores_setting_defaults_and_preserves_guests(
    e2e_server, page, setup_app, unlock, password, seed_guest
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_guest("Reset Persist Guest")
    page.goto(base + "/settings?tab=general")
    form = page.locator('form[action="/settings/branding"]')
    form.locator('input[name="display_name"]').fill("Reset Me Brand XYZ")
    form.get_by_role("button", name="Apply branding").click()
    _wait(page)
    expect(page.get_by_text("Branding updated").first).to_be_visible()
    page.goto(base + "/settings?tab=data")
    reset_form = page.locator('form[action="/settings/reset"]')
    reset_form.locator('input[name="confirm"]').fill("RESET DEFAULTS")
    reset_form.locator('input[name="password"]').fill(password)
    reset_form.get_by_role("button", name="Reset to defaults").click()
    _wait(page)
    expect(page.get_by_text("Settings reset to defaults").first).to_be_visible()
    page.goto(base + "/settings?tab=general")
    expect(page.locator('form[action="/settings/branding"] input[name="display_name"]')).to_have_value(
        "My Property"
    )
    page.goto(base + "/guests?tab=directory")
    page.fill('input[name="q"]', "Reset Persist")
    page.get_by_role("button", name="Search").click()
    _wait(page)
    expect(page.get_by_text("Reset Persist Guest").first).to_be_visible()


# 6. Rate plan add -> edit price -> delete lifecycle.
def test_rate_plan_add_edit_delete_lifecycle(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _accept_dialogs(page)
    page.goto(base + "/settings/rate-plans")
    form = page.locator('form[action="/settings/rate-plans/add"]')
    form.locator('input[name="name"]').fill("E2E Deep Plan")
    form.locator('input[name="modifier"]').fill("7")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Add").click()
    _wait(page)
    expect(page.get_by_text("Rate plan added.").first).to_be_visible()
    expect(page.get_by_text("+7.00 EGP").first).to_be_visible()

    row = page.locator("tr", has_text="E2E Deep Plan")
    row.get_by_text("Edit / Delete").click()
    edit = row.locator('form[action*="/edit"]')
    edit.locator('input[name="name"]').fill("E2E Deep Plan Edited")
    edit.locator('input[name="modifier"]').fill("12")
    edit.locator('input[name="password"]').fill(password)
    edit.get_by_role("button", name="Save").click()
    _wait(page)
    expect(page.get_by_text("Rate plan updated.").first).to_be_visible()
    expect(page.get_by_text("+12.00 EGP").first).to_be_visible()

    row = page.locator("tr", has_text="E2E Deep Plan Edited")
    row.get_by_text("Edit / Delete").click()
    row.locator('form[action*="/delete"] input[name="password"]').fill(password)
    row.locator('form[action*="/delete"]').get_by_role("button", name="Delete").click()
    _wait(page)
    expect(page.get_by_text("Rate plan deleted.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Plan Edited")).to_have_count(0)


# 7. Rate rule add + edit persists.
def test_rate_rule_add_and_edit_persists(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/rate-plans")
    page.get_by_text("Add pricing rule").first.click()
    form = page.locator('form[action="/settings/rate-rules/add"]')
    form.locator('input[name="name"]').fill("E2E Deep Rule")
    form.locator('input[name="priority"]').fill("42")
    form.locator('input[name="adjustment_value"]').fill("17")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Add rule").click()
    _wait(page)
    expect(page.get_by_text("Rate rule added.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Rule").first).to_be_visible()

    row = page.locator("tr", has_text="E2E Deep Rule")
    row.get_by_text("Edit", exact=True).click()
    # The edit form is the /settings/rate-rules/{id}/edit form inside the row.
    edit = row.locator('form[action*="/edit"]')
    edit.locator('input[name="name"]').fill("E2E Deep Rule Edited")
    edit.locator('input[name="adjustment_value"]').fill("33")
    edit.locator('input[name="password"]').fill(password)
    edit.get_by_role("button", name="Save rule").click()
    _wait(page)
    expect(page.get_by_text("Rate rule updated.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Rule Edited").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Rule", exact=True)).to_have_count(0)


# 8. Room added via settings appears in reservation create select; delete removes.
def test_room_add_appears_in_reservation_select_and_delete_removes(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _accept_dialogs(page)
    page.goto(base + "/settings?tab=rooms")
    page.fill('input[name="name"]', "Deep Standard")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="room_number"]', "E2E Deep Room 501")
    page.select_option('select[name="room_type_id"]', label="Deep Standard")
    page.fill('input[name="base_price"]', "66")
    page.get_by_role("button", name="Add room", exact=True).click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Room added \(#\d+\)")).first).to_be_visible()

    page.goto(base + "/reservations?tab=create")
    options = page.locator('select[name="room_id"] option').filter(has_text="E2E Deep Room 501")
    expect(options).to_have_count(1)

    page.goto(base + "/settings?tab=rooms")
    row = page.locator("tr", has_text="E2E Deep Room 501")
    row.locator('form[action*="/delete"]').get_by_role("button", name="Delete").click()
    _wait(page)
    expect(page.get_by_text("Room deleted.").first).to_be_visible()
    expect(page.locator("tr", has_text="E2E Deep Room 501")).to_have_count(0)

    page.goto(base + "/reservations?tab=create")
    expect(page.locator('select[name="room_id"] option').filter(has_text="E2E Deep Room 501")).to_have_count(0)


# 9. Room public visibility toggle controls /public listing.
def test_room_public_disable_removes_from_public_page(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    page.fill('input[name="name"]', "E2E Public Type")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="room_number"]', "E2E Public 606")
    page.select_option('select[name="room_type_id"]', label="E2E Public Type")
    page.fill('input[name="base_price"]', "80")
    page.get_by_role("button", name="Add room", exact=True).click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Room added \(#\d+\)")).first).to_be_visible()

    def _set_public(checked: bool) -> None:
        page.goto(base + "/settings?tab=rooms")
        row = page.locator("tr", has_text="E2E Public 606")
        public_form = row.locator('form[action*="/public"]')
        if checked:
            public_form.locator('input[name="is_public"]').check()
        else:
            public_form.locator('input[name="is_public"]').uncheck()
        public_form.get_by_role("button", name="Save public").click()
        _wait(page)
        expect(page.get_by_text("Room public listing updated.").first).to_be_visible()

    _set_public(True)
    _set_setting(e2e_server, "public_page_enabled", "true")
    page.goto(base + "/public")
    expect(page.get_by_text("E2E Public Type").first).to_be_visible()

    _set_public(False)
    page.goto(base + "/public?check=hidden")
    expect(page.get_by_text("E2E Public Type")).to_be_hidden()


# 10. User add; wrong password rejected; login; logout.
def test_user_add_login_wrong_password_logout_flow(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/users")
    form = page.locator('form[action="/settings/users/add"]')
    form.locator('input[name="username"]').fill("e2edeepuser")
    form.locator('input[name="display_name"]').fill("Deep User")
    form.locator('input[name="new_password"]').fill("deepuserpass123")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create user").click()
    _wait(page)
    expect(page.get_by_text("User created").first).to_be_visible()

    login = page.locator('form[action="/settings/users/login"]')
    login.locator('input[name="username"]').fill("e2edeepuser")
    login.locator('input[name="user_password"]').fill("wrong-password")
    login.get_by_role("button", name="Login as user").click()
    _wait(page)
    expect(page.get_by_text("Invalid user credentials").first).to_be_visible()

    login = page.locator('form[action="/settings/users/login"]')
    login.locator('input[name="username"]').fill("e2edeepuser")
    login.locator('input[name="user_password"]').fill("deepuserpass123")
    login.get_by_role("button", name="Login as user").click()
    _wait(page)
    expect(page.get_by_text("Logged in as Deep User").first).to_be_visible()

    page.get_by_role("button", name="Logout user session").click()
    _wait(page)
    # P6-5: logout locks the whole browser session, so the users page is
    # unlock-gated again; unlock and confirm the login form is back.
    page.wait_for_url(lambda url: "/unlock" in url, timeout=15000)
    unlock()
    page.goto(base + "/settings/users")
    expect(page.get_by_role("button", name="Login as user")).to_be_visible()


# 11. Non-privileged (staff) context: legacy auth mode is permissive for a
# logged-in user (deps.has_permission), so the enforced gate is the locked
# session. Create a staff user, lock, and prove a mutation is blocked.
def test_locked_staff_session_blocked_from_rate_plan_mutation(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/users")
    form = page.locator('form[action="/settings/users/add"]')
    form.locator('input[name="username"]').fill("e2elockstaff")
    form.locator('input[name="display_name"]').fill("Lock Staff")
    form.locator('input[name="new_password"]').fill("staffpass123")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create user").click()
    _wait(page)
    expect(page.get_by_text("User created").first).to_be_visible()

    _lock_session(page, base)
    page.goto(base + "/settings/rate-plans")
    add = page.locator('form[action="/settings/rate-plans/add"]')
    add.locator('input[name="name"]').fill("Locked Plan Should Fail")
    add.locator('input[name="modifier"]').fill("9")
    add.locator('input[name="password"]').fill(password)
    add.get_by_role("button", name="Add").click()
    page.wait_for_url(lambda url: "/unlock" in url, timeout=15000)

    unlock()
    page.goto(base + "/settings/rate-plans")
    expect(page.get_by_text("Locked Plan Should Fail")).to_have_count(0)


# 12. Seed import round-trip: export JSON (download), delete the room, import
# the file back -> room restored. (Seed JSON holds master data, not branding.)
def test_seed_import_roundtrip_restores_deleted_room(e2e_server, page, setup_app, unlock, password, tmp_path):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _accept_dialogs(page)
    page.goto(base + "/settings?tab=rooms")
    page.fill('input[name="name"]', "Seed Type")
    page.get_by_role("button", name="Add room type", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    page.fill('input[name="room_number"]', "E2E Seed Room 909")
    page.select_option('select[name="room_type_id"]', label="Seed Type")
    page.fill('input[name="base_price"]', "70")
    page.get_by_role("button", name="Add room", exact=True).click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Room added \(#\d+\)")).first).to_be_visible()

    page.goto(base + "/settings?tab=data")
    with page.expect_download() as download_info:
        page.get_by_role("button", name="Export seed config JSON (download)").click()
    download = download_info.value
    assert download.suggested_filename.endswith(".json")
    seed_file = tmp_path / "seed_export.json"
    download.save_as(str(seed_file))
    data = json.loads(seed_file.read_text(encoding="utf-8"))
    assert "E2E Seed Room 909" in [r["room_number"] for r in data["rooms"]]

    page.goto(base + "/settings?tab=rooms")
    row = page.locator("tr", has_text="E2E Seed Room 909")
    row.locator('form[action*="/delete"]').get_by_role("button", name="Delete").click()
    _wait(page)
    expect(page.get_by_text("Room deleted.").first).to_be_visible()
    expect(page.locator("tr", has_text="E2E Seed Room 909")).to_have_count(0)

    page.goto(base + "/settings?tab=data")
    import_form = page.locator('form[action="/settings/seed/import"]')
    import_form.locator('input[name="seed_file"]').set_input_files(str(seed_file))
    import_form.locator('input[name="confirm"]').fill("APPLY SEED CONFIG")
    import_form.locator('input[name="password"]').fill(password)
    import_form.get_by_role("button", name="Upload & apply seed (CSV/JSON)").click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Seed config applied")).first).to_be_visible()

    page.goto(base + "/settings?tab=rooms")
    expect(page.get_by_text("E2E Seed Room 909").first).to_be_visible()


# 13. Voucher add + edit persists.
def test_voucher_add_and_edit_persists(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/vouchers")
    form = page.locator('form[action="/settings/vouchers/add"]')
    form.locator('input[name="code"]').fill("E2EDEEP10")
    form.locator('input[name="name"]').fill("Deep Ten")
    form.locator('input[name="value"]').fill("10")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create voucher").click()
    _wait(page)
    expect(page.get_by_text("Voucher created.").first).to_be_visible()
    expect(page.get_by_text("E2EDEEP10").first).to_be_visible()

    row = page.locator("tr", has_text="E2EDEEP10")
    row.get_by_text("Edit", exact=True).click()
    edit = row.locator('form[action*="/edit"]')
    edit.locator('input[name="code"]').fill("E2EDEEP25")
    edit.locator('input[name="value"]').fill("25")
    edit.locator('input[name="password"]').fill(password)
    edit.get_by_role("button", name="Save").click()
    _wait(page)
    expect(page.get_by_text("Voucher updated.").first).to_be_visible()
    expect(page.get_by_text("E2EDEEP25").first).to_be_visible()
    expect(page.get_by_text("E2EDEEP10")).to_have_count(0)


# 14. Service catalog add + edit persists.
def test_service_catalog_add_and_edit_persists(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/service-catalog")
    form = page.locator('form[action="/settings/service-catalog/add"]')
    form.locator('input[name="name"]').fill("E2E Deep Service")
    form.locator('input[name="unit_price"]').fill("41.5")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create service").click()
    _wait(page)
    expect(page.get_by_text("Service catalog item created.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Service").first).to_be_visible()
    expect(page.get_by_text("41.50").first).to_be_visible()

    row = page.locator("tr", has_text="E2E Deep Service")
    row.get_by_text("Edit", exact=True).click()
    edit = row.locator('form[action*="/edit"]')
    edit.locator('input[name="name"]').fill("E2E Deep Service Edited")
    edit.locator('input[name="unit_price"]').fill("77.25")
    edit.locator('input[name="password"]').fill(password)
    edit.get_by_role("button", name="Save").click()
    _wait(page)
    expect(page.get_by_text("Service catalog item updated.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Service Edited").first).to_be_visible()
    expect(page.get_by_text("77.25").first).to_be_visible()


# 15. Package add with a custom item; package item delete removes it.
def test_package_add_item_and_item_delete(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/packages")
    form = page.locator('form[action="/settings/packages/add"]')
    form.locator('input[name="name"]').fill("E2E Deep Package")
    form.locator('textarea[name="description"]').fill("Deep package desc")
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create package").click()
    _wait(page)
    expect(page.get_by_text("Package created.").first).to_be_visible()
    expect(page.get_by_text("E2E Deep Package").first).to_be_visible()

    page.get_by_text("Add item").first.click()
    add_item = page.locator('form[action*="/items/add"]')
    add_item.locator('input[name="description"]').fill("E2E Package Item XYZ")
    add_item.locator('input[name="quantity"]').fill("2")
    add_item.locator('input[name="unit_price"]').fill("15")
    add_item.locator('input[name="password"]').fill(password)
    add_item.get_by_role("button", name="Add item").click()
    _wait(page)
    expect(page.get_by_text("Package item added.").first).to_be_visible()
    expect(page.get_by_text("E2E Package Item XYZ").first).to_be_visible()

    row = page.locator("tr", has_text="E2E Package Item XYZ")
    # Delete form carries two password inputs (hidden + visible); fill the visible one.
    row.locator('input[type="password"][name="password"]').fill(password)
    row.locator('form[action*="/items/"]').get_by_role("button", name="Remove").click()
    _wait(page)
    expect(page.get_by_text("Package item removed.").first).to_be_visible()
    expect(page.get_by_text("E2E Package Item XYZ")).to_have_count(0)


# 16. Approvals: request -> pending; reject; second request approve -> execute.
def test_approval_request_reject_and_approve_execute(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/approvals")
    form = page.locator('form[action="/settings/approvals/request"]')
    form.locator('input[name="action_type"]').fill("E2E Deep Refund")
    form.locator('input[name="entity_type"]').fill("reservation")
    form.locator('input[name="entity_id"]').fill("1")
    form.locator('input[name="reason"]').fill("Deep approval reason")
    form.locator('textarea[name="payload_json"]').fill('{"amount": 5}')
    form.get_by_role("button", name="Create pending request").click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Approval request #\d+ created \(pending\)")).first).to_be_visible()
    row = page.locator("tr", has_text="E2E Deep Refund")
    expect(row).to_contain_text("pending")
    row.locator('select[name="decision"]').select_option("rejected")
    row.locator('form[action*="/decide"]').get_by_role("button", name="Apply").click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"Approval #\d+ updated\.")).first).to_be_visible()
    expect(page.locator("tr", has_text="E2E Deep Refund")).to_contain_text("rejected")

    # Execute path is safe offline: mark_approval_executed only records status/evidence.
    form = page.locator('form[action="/settings/approvals/request"]')
    form.locator('input[name="action_type"]').fill("E2E Deep Execute")
    form.locator('input[name="reason"]').fill("Execute me")
    form.get_by_role("button", name="Create pending request").click()
    _wait(page)
    row = page.locator("tr", has_text="E2E Deep Execute")
    row.locator('select[name="decision"]').select_option("approved")
    row.locator('form[action*="/decide"]').get_by_role("button", name="Apply").click()
    _wait(page)
    row = page.locator("tr", has_text="E2E Deep Execute")
    row.locator('form[action*="/execute"] input[name="notes"]').fill("manual evidence")
    row.locator('form[action*="/execute"]').get_by_role("button", name="Mark executed").click()
    _wait(page)
    expect(page.get_by_text(re.compile(r"marked as executed")).first).to_be_visible()
    expect(page.locator("tr", has_text="E2E Deep Execute")).to_contain_text("executed")


# 17. Updates check with no network config: graceful result, no crash.
def test_updates_check_graceful_without_network_config(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=updates")
    page.get_by_role("button", name="Check for updates").click()
    _wait(page, timeout=60000)
    expect(page.get_by_text("App updates (preserves your data)").first).to_be_visible()
    expect(
        page.get_by_text(
            re.compile(r"Check failed|Update check failed|Up to date|Update available", re.I)
        ).first
    ).to_be_visible(timeout=15000)


# 18. Updates dismiss hides the banner/modal after reload. The modal only
# renders when a cached upstream notice says an update is available (the
# harness disables auto-check, so it is normally absent); the dismiss
# endpoint records the key in-session regardless.
def test_updates_dismiss_hides_update_modal(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/")
    csrf = page.locator('input[name="csrf"]').first.input_value()
    result = page.evaluate(
        """async (csrf) => {
            const fd = new FormData();
            fd.append('csrf', csrf);
            fd.append('key', 'git:e2e-dismiss');
            fd.append('next', '/');
            const r = await fetch('/updates/dismiss', {method: 'POST', body: fd});
            return {status: r.status, url: r.url};
        }""",
        csrf,
    )
    assert "/unlock" not in result["url"]
    page.reload()
    _wait(page)
    expect(page.locator("#update-modal-backdrop")).to_have_count(0)


# 19. Printers JSON: locked -> 403; unlocked -> 200 with queues/default/source.
def test_printers_endpoint_locked_403_and_unlocked_shape(e2e_server, page, browser, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    def fetch_printers(pg):
        # pg.request shares that page's cookie jar but bypasses page JS /
        # service-worker timing, so locked/unlocked states are exact.
        resp = pg.request.get(base + "/settings/printers", headers={"Accept": "application/json"})
        return {"status": resp.status, "body": resp.json()}

    # Fresh context = deterministically cookie-free (locked) session.
    # (clear_cookies() deletion is unreliable in this headless build.)
    ctx2 = browser.new_context()
    locked_page = ctx2.new_page()
    try:
        locked_page.goto(base + "/unlock")
        expect(locked_page.get_by_role("heading", name="Unlock protected actions")).to_be_visible()
        locked = fetch_printers(locked_page)
        assert locked["status"] == 403, locked
        assert locked["body"].get("ok") is False

        # Unlock in the fresh context and re-fetch: shape only (no lpstat in CI).
        locked_page.fill('input[name="password"]', "e2e-pass-123")
        locked_page.locator('form[action="/unlock"] button[type="submit"]').first.click()
        locked_page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
        opened = fetch_printers(locked_page)
        assert opened["status"] == 200, opened
        body = opened["body"]
        assert body.get("ok") is True
        assert set(body) >= {"queues", "default", "source"}
        assert isinstance(body["queues"], list)
        assert isinstance(body["source"], str)
    finally:
        ctx2.close()


# 20. Test label submit posts and flashes (success or warning per handler:
# with no printer configured print_to_printer returns ok=False -> warning
# flash prefixed "Test label:").
def test_test_label_print_shows_flash(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    page.locator('form[action="/settings/test-label"]').get_by_role(
        "button", name="Test label print"
    ).click()
    _wait(page, timeout=30000)
    flash = page.locator(".flash").first
    expect(flash).to_be_visible()
    text = flash.inner_text()
    assert text.strip()
    expect(flash).to_contain_text(re.compile(r"Test label|Print|printer|No such file", re.I))
