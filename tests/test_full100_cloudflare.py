from __future__ import annotations

from typing import Any

import pytest

from app_core import cloudflare


class ExplodingHeaders:
    def __init__(self, fail_on: str) -> None:
        self.fail_on = fail_on

    def get(self, key: str, default: Any = None) -> Any:
        if key == self.fail_on:
            raise RuntimeError("header read failed")
        return default


def test_env_bool_returns_bool_default_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPMS_TEST_BOOL", raising=False)
    assert cloudflare._env_bool("SPMS_TEST_BOOL", default=True) is True
    assert cloudflare._env_bool("SPMS_TEST_BOOL", default=False) is False
    assert cloudflare._env_bool("SPMS_TEST_BOOL") is False
    monkeypatch.setenv("SPMS_TEST_BOOL", "not-a-bool")
    assert cloudflare._env_bool("SPMS_TEST_BOOL", default=True) is True
    monkeypatch.setenv("SPMS_TEST_BOOL", "off")
    assert cloudflare._env_bool("SPMS_TEST_BOOL", default=True) is False


def test_verify_turnstile_token_real_invalid_verify_response_for_non_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")
    monkeypatch.setattr(cloudflare, "_http_request", lambda *a, **k: (200, "[]"))
    assert cloudflare.verify_turnstile_token("tok") == (False, "invalid_verify_response", {"error": "invalid_verify_response"})


def test_cloudflare_access_authenticated_email_swallows_header_errors() -> None:
    assert cloudflare.cloudflare_access_authenticated_email({}) is None
    assert cloudflare.cloudflare_access_authenticated_email({cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: " user@example.com "}) == "user@example.com"
    assert cloudflare.cloudflare_access_authenticated_email({cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: ""}) is None
    assert cloudflare.cloudflare_access_authenticated_email(ExplodingHeaders(cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER)) is None


def test_verify_cloudflare_access_request_swallows_jwt_assertion_header_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "true")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "false")
    # Email read itself is guarded inside cloudflare_access_authenticated_email; JWT read fails separately.
    result = cloudflare.verify_cloudflare_access_request(ExplodingHeaders(cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER))
    assert result == (False, "missing_access_identity", {"error": "missing_access_identity"})
