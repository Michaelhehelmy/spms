"""tests/e2e/test_auth_recovery_gate.py — setup password rules, recovery codes, locked gate.

Covers (app issue #42 follow-up): setup-wizard password length/mismatch
rejection, one-time recovery-code display, recovery unlock (happy path,
reuse, wrong code), the locked-state gate for /settings vs /public +
/healthz, password creation from /unlock on a fresh install, wrong-password
flash, and lock surviving back-button/refresh.

Server notes:
- ``e2e_server`` is pre-seeded WITH the super password (``e2e-pass-123``), so
  the setup wizard there shows no password fields and generates no codes.
  Password-creation/recovery flows therefore use ``e2e_server_fresh`` (no
  password set) with the helpers below.
- The single-password app gate env (``SPMS_REQUIRE_UNLOCK_FOR_APP=1``) is
  fixed in the server subprocess env at launch and cannot be toggled from a
  test, so the env-dependent live-server variant is not exercised here; the
  locked-state page behaviour is asserted instead (see test 7a).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]

SETUP_PASSWORD = "setup-pass-123"


def _submit(page, action: str) -> None:
    """Click the submit button of a specific form (never the sidebar lock form)."""
    page.locator(f'form[action="{action}"] button[type="submit"]').first.click()


def _fill_setup_form(page, *, password: str, confirm_password: str, name: str = "Recovery Gate Camp") -> None:
    page.fill('input[name="display_name"]', name)
    page.fill('input[name="tagline"]', "E2E property")
    page.select_option('select[name="animation"]', "reveal")
    expect(page.locator('input[name="password"]')).to_be_visible()
    expect(page.locator('input[name="confirm_password"]')).to_be_visible()
    page.fill('input[name="password"]', password)
    page.fill('input[name="confirm_password"]', confirm_password)


def _submit_fresh_setup(page, base: str, *, password: str = SETUP_PASSWORD) -> list[str]:
    """Submit the wizard on a fresh server; stop on /recovery-codes, return codes."""
    page.goto(base + "/setup", wait_until="domcontentloaded")
    _fill_setup_form(page, password=password, confirm_password=password)
    _submit(page, "/setup")
    page.wait_for_url(lambda url: "/recovery-codes" in url, timeout=15000)
    page.wait_for_load_state("domcontentloaded")
    expect(page.locator(".panel").get_by_text("Save your recovery codes")).to_be_visible()
    codes = [text.strip() for text in page.locator(".panel code").all_inner_texts() if text.strip()]
    assert codes, "setup success must show recovery codes"
    return codes


def _continue_from_recovery_codes(page, base: str) -> None:
    page.get_by_role("link", name="Continue").click()
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)


def _expect_unlocked(page) -> None:
    expect(page.get_by_text("🔒 Lock session")).to_be_visible()
    expect(page.get_by_text("🔓 Unlock protected actions")).to_have_count(0)


def _expect_locked(page) -> None:
    expect(page.get_by_text("🔓 Unlock protected actions")).to_be_visible()
    expect(page.get_by_text("🔒 Lock session")).to_have_count(0)


def _lock_via_button(page) -> None:
    page.get_by_role("button", name="Lock session").click()
    page.wait_for_load_state("domcontentloaded")


def _submit_recovery(page, base: str, *, code: str, new_password: str, confirm_password: str | None = None) -> None:
    page.goto(base + "/unlock/recovery", wait_until="domcontentloaded")
    expect(page.locator(".panel").get_by_text("Recover access with recovery code")).to_be_visible()
    page.fill('input[name="code"]', code)
    page.fill('input[name="new_password"]', new_password)
    page.fill('input[name="confirm_password"]', confirm_password or new_password)
    _submit(page, "/unlock/recovery")
    page.wait_for_load_state("domcontentloaded")


def _submit_unlock(page, base: str, *, password: str) -> None:
    page.goto(base + "/unlock", wait_until="domcontentloaded")
    page.fill('input[name="password"]', password)
    _submit(page, "/unlock")
    page.wait_for_load_state("domcontentloaded")


def _seed_public_enabled(data_dir: Path) -> None:
    """Enable the public page via the seed subprocess pattern used by other fixtures."""
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    env["PM_WEB_SECRET_KEY"] = "e2e-test-secret-" + "x" * 48
    code = "\n".join(
        [
            "from app_core import services",
            "services.set_setting('public_page_enabled', 'true')",
        ]
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env, timeout=120)


def test_setup_wizard_rejects_password_too_short(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    page.goto(base + "/setup", wait_until="domcontentloaded")
    _fill_setup_form(page, password="short", confirm_password="short")
    _submit(page, "/setup")
    page.wait_for_load_state("domcontentloaded")
    # Rejected: native minlength validation and/or the server check keep us here.
    assert page.url == f"{base}/setup"
    expect(page.locator('input[name="password"]')).to_be_visible()

    # Bypass native validation (form is re-rendered empty if the server already
    # rejected it) so the server-side length rule produces a visible flash.
    page.evaluate("() => { document.querySelector('form[action=\"/setup\"]').noValidate = true; }")
    _fill_setup_form(page, password="short", confirm_password="short")
    _submit(page, "/setup")
    page.wait_for_load_state("domcontentloaded")
    assert page.url == f"{base}/setup"
    expect(page.get_by_text("Super password must be at least 8 characters.")).to_be_visible()


def test_setup_wizard_rejects_password_confirm_mismatch(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    page.goto(base + "/setup", wait_until="domcontentloaded")
    _fill_setup_form(page, password="valid-pass-123", confirm_password="other-pass-123")
    _submit(page, "/setup")
    page.wait_for_load_state("domcontentloaded")
    assert page.url == f"{base}/setup"
    expect(page.get_by_text("Passwords do not match.")).to_be_visible()
    expect(page.locator('input[name="password"]')).to_be_visible()


def test_setup_success_shows_recovery_codes_exactly_once(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    codes = _submit_fresh_setup(page, base)
    assert len(codes) == 8
    expect(page.get_by_text("they will not be shown again")).to_be_visible()
    expect(page.locator(".panel code").get_by_text(codes[0], exact=True)).to_be_visible()

    # Reload: codes were popped from the session on first display.
    page.reload(wait_until="domcontentloaded")
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    expect(page.locator(".panel").get_by_text("Save your recovery codes")).to_have_count(0)
    expect(page.get_by_text(codes[0], exact=True)).to_have_count(0)

    # Navigate away and back: still not shown again.
    page.goto(base + "/", wait_until="domcontentloaded")
    page.goto(base + "/recovery-codes", wait_until="domcontentloaded")
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    expect(page.locator(".panel").get_by_text("Save your recovery codes")).to_have_count(0)
    expect(page.get_by_text(codes[0], exact=True)).to_have_count(0)


def test_recovery_unlock_happy_path_old_password_fails_new_works(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    codes = _submit_fresh_setup(page, base, password=SETUP_PASSWORD)
    _continue_from_recovery_codes(page, base)

    new_password = "recovered-pass-123"
    _submit_recovery(page, base, code=codes[0], new_password=new_password)
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    expect(page.get_by_text("Password reset with recovery code. Unlocked.")).to_be_visible()
    _expect_unlocked(page)

    # Lock, then the old (setup) password must fail ...
    _lock_via_button(page)
    _expect_locked(page)
    _submit_unlock(page, base, password=SETUP_PASSWORD)
    assert "/unlock" in page.url
    expect(page.get_by_text("Invalid super password")).to_be_visible()
    _expect_locked(page)

    # ... and the recovery-set password must work.
    page.fill('input[name="password"]', new_password)
    _submit(page, "/unlock")
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    _expect_unlocked(page)


def test_recovery_code_reuse_fails(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    codes = _submit_fresh_setup(page, base, password=SETUP_PASSWORD)
    _continue_from_recovery_codes(page, base)

    first_new_password = "first-recovery-123"
    _submit_recovery(page, base, code=codes[0], new_password=first_new_password)
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    _expect_unlocked(page)
    _lock_via_button(page)
    _expect_locked(page)

    # Same code a second time must be rejected and must not change the password.
    _submit_recovery(page, base, code=codes[0], new_password="second-recovery-123")
    assert "/unlock/recovery" in page.url
    expect(page.get_by_text("Invalid or already-used recovery code.")).to_be_visible()

    _submit_unlock(page, base, password=first_new_password)
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    _expect_unlocked(page)


def test_recovery_with_wrong_code_shows_error(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    codes = _submit_fresh_setup(page, base, password=SETUP_PASSWORD)
    _continue_from_recovery_codes(page, base)
    _lock_via_button(page)
    bogus_code = "ZZZZZZZZ"
    assert bogus_code not in codes

    _submit_recovery(page, base, code=bogus_code, new_password="should-not-set-123")
    assert "/unlock/recovery" in page.url
    expect(page.get_by_text("Invalid or already-used recovery code.")).to_be_visible()
    _expect_locked(page)

    # A bogus recovery attempt must not have changed the password.
    _submit_unlock(page, base, password=SETUP_PASSWORD)
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    _expect_unlocked(page)


def test_locked_settings_redirects_to_unlock_with_app_gate_env(gated_server, page):
    """With SPMS_REQUIRE_UNLOCK_FOR_APP=1, locked GET /settings -> /unlock?next=...

    Uses the gated_server fixture (subprocess env fixed at launch). The
    password is pre-seeded by the fixture, so unlock afterwards must work
    and land back on /settings via the next parameter.
    """
    base = gated_server.base_url
    page.goto(base + "/settings", wait_until="domcontentloaded")
    page.wait_for_url(lambda url: "/unlock" in url and "next=" in url, timeout=15000)
    expect(page.get_by_role("heading", name="Unlock protected actions")).to_be_visible()

    page.fill('input[name="password"]', "e2e-pass-123")  # conftest TEST_PASSWORD seeded by gated_server
    _submit(page, "/unlock")
    page.wait_for_url(lambda url: url == f"{base}/settings", timeout=15000)
    _expect_unlocked(page)


def test_locked_public_and_healthz_reachable(e2e_server, page, setup_app):
    """While locked, /public (opt-in) and /healthz stay reachable."""
    base = e2e_server.base_url
    setup_app("E2E Property")  # lands on / locked (no unlock yet)
    _expect_locked(page)
    _seed_public_enabled(e2e_server.data_dir)

    response = page.goto(base + "/public", wait_until="domcontentloaded")
    assert response is not None and response.status == 200
    assert page.url == f"{base}/public"
    expect(page.get_by_role("heading", name="E2E Property")).to_be_visible()
    expect(page.get_by_role("heading", name="Rooms")).to_be_visible()

    health = page.goto(base + "/healthz", wait_until="domcontentloaded")
    assert health is not None and health.status == 200
    expect(page.locator("body")).to_contain_text("property-manager-web")


def test_unlock_page_shows_create_password_when_no_password_fresh_server(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    page.goto(base + "/unlock", wait_until="domcontentloaded")
    expect(page.locator(".panel").get_by_text("Create super password")).to_be_visible()
    expect(page.locator('form[action="/unlock"] button[type="submit"]')).to_contain_text("Create password & unlock")

    page.fill('input[name="password"]', "fresh-unlock-123")
    page.fill('input[name="confirm_password"]', "fresh-unlock-123")
    _submit(page, "/unlock")
    page.wait_for_url(lambda url: "/recovery-codes" in url, timeout=15000)
    expect(page.locator(".panel").get_by_text("Save your recovery codes")).to_be_visible()
    assert page.locator(".panel code").count() == 8

    page.get_by_role("link", name="Continue").click()
    page.wait_for_url(lambda url: url == f"{base}/" or "/setup" in url, timeout=15000)
    _expect_unlocked(page)


def test_unlock_wrong_password_stays_on_unlock_fresh_server(e2e_server_fresh, page):
    base = e2e_server_fresh.base_url
    codes = _submit_fresh_setup(page, base, password=SETUP_PASSWORD)
    assert codes
    _continue_from_recovery_codes(page, base)
    _lock_via_button(page)

    _submit_unlock(page, base, password="definitely-wrong")
    assert "/unlock" in page.url
    expect(page.get_by_text("Invalid super password")).to_be_visible()
    _expect_locked(page)


def test_lock_then_back_button_and_refresh_still_locked(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _expect_unlocked(page)

    page.goto(base + "/settings?tab=general", wait_until="domcontentloaded")
    _expect_unlocked(page)
    _lock_via_button(page)
    page.wait_for_url(lambda url: url == f"{base}/", timeout=15000)
    _expect_locked(page)

    # Refresh on the post-lock page: still locked.
    page.reload(wait_until="domcontentloaded")
    _expect_locked(page)

    # Back-button to the pre-lock (unlocked) page: still locked, no revival.
    page.go_back()
    page.wait_for_load_state("domcontentloaded")
    _expect_locked(page)

    page.reload(wait_until="domcontentloaded")
    _expect_locked(page)
