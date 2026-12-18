"""MFA unlock gate + settings page web tests (issue #150 phase 4.8)."""

from __future__ import annotations

import time

from app_core import mfa, services
from tests.web.conftest import set_session


def _enable_mfa() -> str:
    info = mfa.start_enrollment()
    secret = info["secret"]
    mfa.confirm_enrollment(mfa.totp_at(secret))
    return secret


def test_unlock_requires_otp_when_mfa_enabled(client):
    secret = _enable_mfa()
    csrf = set_session(client, unlocked=False)
    # Password alone is not enough.
    r = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "testpass", "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert "unlock" in r.headers["location"]
    # Password + valid OTP unlocks.
    otp = mfa.totp_at(secret, time.time() + 30)
    r2 = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "testpass", "otp": otp, "next": "/"},
        follow_redirects=False,
    )
    assert r2.status_code in (302, 303)
    assert r2.headers["location"] in ("/", "http://testserver/")


def test_unlock_rejects_bad_otp(client):
    _enable_mfa()
    csrf = set_session(client, unlocked=False)
    r = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "testpass", "otp": "000000", "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert "unlock" in r.headers["location"]


def test_mfa_settings_page(client):
    csrf = set_session(client, unlocked=True)
    r = client.get("/settings/mfa")
    assert r.status_code == 200
    assert "Start enrollment" in r.text

    start = client.post("/settings/mfa/start", data={"csrf": csrf})
    assert start.status_code in (302, 303)
    enroll_page = client.get("/settings/mfa")
    assert "Confirm enrollment" in enroll_page.text

    _enable_mfa()
    page = client.get("/settings/mfa")
    assert "Enabled" in page.text
    assert "Disable 2FA" in page.text


def test_unlock_still_requires_otp_after_password_change(client):
    _enable_mfa()
    services.change_password("testpass", "newpass", "newpass")
    csrf = set_session(client, unlocked=False)
    r = client.post(
        "/unlock",
        data={"csrf": csrf, "password": "newpass", "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert "unlock" in r.headers["location"]
