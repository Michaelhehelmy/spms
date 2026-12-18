"""MFA unlock E2E: password alone fails, password + TOTP unlocks.

MFA is enabled in the running server's DB from a subprocess (same
``PM_DATA_DIR`` pattern as the other e2e seeds) via the real
``app_core.mfa`` enrollment service. The browser then proves the unlock gate
and the /settings/mfa page.

Codes are computed with ``mfa.totp_at(secret, now + 30)``: enrollment stores
the confirming time-step for replay protection, so the next step is the first
one the server will accept. That keeps the test deterministic (no sleeps).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
_PW = "e2e-pass-123"


def _run_seed(data_dir: Path, code: str) -> str:
    env = {
        **os.environ,
        "PM_DATA_DIR": str(data_dir),
        "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x" * 48,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    env.pop("SPMS_TENANT_ID", None)
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(f"seed subprocess failed:\n{out.stdout[-1000:]}\n{out.stderr[-2000:]}")
    return out.stdout.strip()


def _enable_mfa(data_dir: Path) -> str:
    """Enroll + confirm TOTP via app_core.mfa; return the shared secret."""
    code = "\n".join(
        [
            "from app_core import mfa",
            "info = mfa.start_enrollment()",
            "secret = info['secret']",
            "mfa.confirm_enrollment(mfa.totp_at(secret))",
            "print(secret)",
        ]
    )
    return _run_seed(data_dir, code).splitlines()[-1]


def _next_totp(secret: str) -> str:
    from app_core import mfa

    # +1 time-step: the enrollment already consumed the current step.
    return mfa.totp_at(secret, time.time() + 30)


def test_unlock_requires_password_and_otp(e2e_server, page, setup_app):
    base = e2e_server.base_url
    setup_app("E2E Property")
    secret = _enable_mfa(e2e_server.data_dir)

    # Password only: the OTP field is now part of the unlock form, and the
    # server refuses the unlock (no session). Drop the client-side `required`
    # flag so the server-side gate is what gets exercised.
    page.goto(base + "/unlock")
    otp_input = page.locator('input[name="otp"]')
    expect(otp_input).to_be_visible()
    page.fill('input[name="password"]', _PW)
    otp_input.evaluate("el => el.removeAttribute('required')")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator(".flash.error")).to_contain_text("Invalid super password or authenticator code")
    assert "/unlock" in page.url

    # Password + valid TOTP unlocks.
    page.fill('input[name="password"]', _PW)
    page.fill('input[name="otp"]', _next_totp(secret))
    page.get_by_role("button", name="Unlock").click()
    page.wait_for_url(lambda url: url == base + "/", timeout=15000)

    # The MFA settings page renders once unlocked and shows the enabled state.
    page.goto(base + "/settings/mfa")
    expect(page.get_by_role("heading", name="Two-factor authentication")).to_be_visible()
    expect(page.locator(".badge.ok")).to_contain_text("Enabled")
    expect(page.get_by_role("button", name="Disable 2FA")).to_be_visible()
