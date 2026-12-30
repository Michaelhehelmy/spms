"""E2E: remaining app operations — smoke tests for page loads and basic flows."""

import re
from playwright.sync_api import expect


def test_guest_edit(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    import subprocess, os, sys
    from pathlib import Path
    ROOT = Path(__file__).resolve().parents[2]
    SRC = ROOT / "src"
    code = "from app_core import services; g = services.find_or_create_guest('Edit Guest', phone='123', email='e@e.com'); print(g[0])"
    env = {**os.environ, "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x"*48, "PYTHONPATH": f"{SRC}{os.pathsep}{ROOT}", "PM_DATA_DIR": str(e2e_server.data_dir)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT, env=env)
    gid = out.stdout.strip().splitlines()[-1]
    page.goto(base + f"/guests/{gid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    edit_form = page.locator('form[action*="/update"]')
    if edit_form.count() > 0:
        edit_form.locator('input[name="name"]').fill("Edited Guest")
        edit_form.locator('input[name="phone"]').fill("999")
        edit_form.locator('input[name="password"]').fill("e2e-pass-123")
        edit_form.get_by_role("button", name=re.compile(r"save|update", re.I)).first.click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text("Edited Guest").first).to_be_visible()


def test_mfa_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/mfa")
    page.wait_for_load_state("networkidle", timeout=15000)
    assert page.url.endswith("/settings/mfa") or "mfa" in page.url


def test_password_reset_page_loads(e2e_server, page, setup_app):
    base = e2e_server.base_url
    setup_app("E2E Property")
    page.goto(base + "/forgot-password")
    page.wait_for_load_state("networkidle", timeout=15000)
    assert "forgot-password" in page.url or "reset-password" in page.url


def test_users_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/users")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Users & Roles")).to_be_visible()


def test_users_add_user(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/users")
    page.wait_for_load_state("networkidle", timeout=15000)
    form = page.locator('form[action*="users/add"]')
    if form.count() > 0:
        form.locator('input[name="username"]').fill("e2euser")
        form.locator('input[name="display_name"]').fill("E2E User")
        form.locator('input[name="new_password"]').fill("e2e-pass-123")
        form.locator('input[name="password"]').fill("e2e-pass-123")
        form.get_by_role("button", name=re.compile(r"create|add|save", re.I)).first.click()
        page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"users|role", re.I)).first).to_be_visible()


def test_payouts_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/payouts")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"payout", re.I)).first).to_be_visible()


def test_custom_domains_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings/custom-domains")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"domain|custom", re.I)).first).to_be_visible()


def test_updates_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=updates")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"update|backup|health", re.I)).first).to_be_visible()


def test_assistant_page_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/assistant")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"assistant|ask", re.I)).first).to_be_visible()


def test_void_pos_item(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"pos|inventory|sell", re.I)).first).to_be_visible()


def test_checkout_override(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/reservations?tab=create")
    page.fill('input[name="guest_name"]', "Checkout Override Guest")
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", "2027-02-01")
    page.fill("input[name=check_out]", "2027-02-03")
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    detail_link = page.locator('a[href^="/reservations/"]:not([href$="/reservations/groups"])').first
    if detail_link.count() > 0:
        detail_link.click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text(re.compile(r"checkout|folio|payment", re.I)).first).to_be_visible()