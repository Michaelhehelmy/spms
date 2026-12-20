"""P0 security-gate regression tests (web level).

Covers the fail-open findings from issue #152:
- client-supplied ``__session__`` is never trusted,
- MFA backend errors deny unlock instead of silently skipping MFA,
- the settings page never renders stored secrets and saving the redacted
  placeholder never overwrites the real secret,
- POST /setup requires the existing super password.
"""

from __future__ import annotations

import pytest

from app_core import mfa, services
from tests.web.conftest import get_csrf, set_session
from ui.web import deps


def test_client_supplied_session_sentinel_is_stripped(monkeypatch):
    # Locked browser: a client-typed "__session__" must not become a proof.
    monkeypatch.setattr(deps, "is_unlocked", lambda request: False)
    assert deps.service_password(object(), {"password": "__session__"}, allow_session_sentinel=True) == ""
    # Unlocked browser: the sentinel may only be re-issued server-side.
    monkeypatch.setattr(deps, "is_unlocked", lambda request: True)
    monkeypatch.setattr(deps, "sync_backend_session_if_possible", lambda: None)
    assert deps.service_password(object(), {"password": "__session__"}, allow_session_sentinel=True) == "__session__"
    # Without the opt-in, even an unlocked session gets no sentinel.
    assert deps.service_password(object(), {"password": "__session__"}, allow_session_sentinel=False) == ""


def test_mfa_backend_error_denies_unlock(client, monkeypatch):
    set_session(client, unlocked=False)
    monkeypatch.setattr(services, "verify_password", lambda pw: True)
    monkeypatch.setattr(mfa, "is_enabled", lambda: True)

    def boom(code):
        raise RuntimeError("mfa backend down")

    monkeypatch.setattr(mfa, "verify_code", boom)
    assert deps.unlock(_UnlockedRequest(), "pw", otp="123456") is False


class _UnlockedRequest:
    """Request stub for deps.unlock: session reads go through get_session."""

    def __init__(self):
        self.scope = {"type": "http"}
        self.headers = {}
        self.state = type("S", (), {})()
        self._session = {"unlocked": False, "csrf": "t"}


def test_settings_redacts_secret_and_save_does_not_overwrite(client, web_env):
    services.set_setting("assistant_llm_api_key", "sk-test-secret-value")
    token = set_session(client, unlocked=True)

    page = client.get("/settings")
    assert page.status_code == 200
    assert "sk-test-secret-value" not in page.text
    assert "***REDACTED***" in page.text

    csrf = get_csrf(page.text) or token
    r = client.post(
        "/settings/save",
        data={"csrf": csrf, "password": "testpass", "assistant_llm_api_key": "***REDACTED***"},
        follow_redirects=True,
    )
    assert r.status_code == 200
    assert services.get_setting("assistant_llm_api_key") == "sk-test-secret-value"


def test_setup_requires_existing_super_password(client, web_env, monkeypatch):
    monkeypatch.setattr(services, "is_branding_configured", lambda: False)
    token = set_session(client, unlocked=False)

    r = client.post(
        "/setup",
        data={"csrf": token, "display_name": "Hijack Property", "tagline": "x", "animation": "reveal"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/setup")
    assert services.get_app_display_name() != "Hijack Property"

    r = client.post(
        "/setup",
        data={
            "csrf": token,
            "display_name": "Legit Property",
            "tagline": "x",
            "animation": "reveal",
            "password": "testpass",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert services.get_app_display_name() == "Legit Property"
