"""CSRF exemption allowlist: exemptions are exactly the expected set."""

from __future__ import annotations

import pytest

from tests.web.test_csrf_matrix import CSRF_EXEMPT

EXPECTED_CSRF_EXEMPTIONS = {
    ("POST", "/api/paymob/webhook"),
    ("POST", "/api/paymob/webhook/payout"),
}


def test_csrf_exemptions_are_exactly_expected_set():
    assert set(CSRF_EXEMPT) == EXPECTED_CSRF_EXEMPTIONS


def test_paymob_webhook_is_csrf_exempt(client):
    # The Paymob webhook callback carries no browser CSRF token.
    r = client.post("/api/paymob/webhook", data={"foo": "bar"}, follow_redirects=False)
    # It must not be rejected by the CSRF middleware as an invalid token.
    if r.status_code == 400:
        assert "csrf" not in (r.text or "").lower()
