"""Cloudflare Access identity verification and JWKS URL handling (no network)."""
from __future__ import annotations

import sys
import types

from app_core import cloudflare


def _clear(monkeypatch):
    for name in [
        cloudflare.CF_ACCESS_ENABLED_ENV,
        cloudflare.CF_ACCESS_JWT_VERIFY_ENV,
        cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV,
        cloudflare.CF_ACCESS_AUD_ENV,
        cloudflare.CF_ACCESS_JWKS_URL_ENV,
    ]:
        monkeypatch.delenv(name, raising=False)


def test_access_disabled_and_missing_identity(monkeypatch):
    _clear(monkeypatch)
    assert cloudflare.cloudflare_access_enabled() is False
    assert cloudflare.verify_cloudflare_access_request({})[0] is True  # disabled

    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    ok, reason, _ = cloudflare.verify_cloudflare_access_request({})
    assert ok is False and reason == "missing_access_identity"


def test_access_header_fallback(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    ok, reason, raw = cloudflare.verify_cloudflare_access_request({cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: "user@example.com"})
    assert ok is True and reason == "header_present" and raw["email"] == "user@example.com"
    ok, reason, raw = cloudflare.verify_cloudflare_access_request({cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "token"})
    assert ok is True and reason == "header_present"


def test_jwks_url_resolution(monkeypatch):
    _clear(monkeypatch)
    assert cloudflare._cloudflare_access_jwks_url() == ""
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.cloudflareaccess.com")
    assert cloudflare._cloudflare_access_jwks_url() == "https://team.cloudflareaccess.com/cdn-cgi/access/certs"
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "https://team.cloudflareaccess.com/")
    assert cloudflare._cloudflare_access_jwks_url() == "https://team.cloudflareaccess.com/cdn-cgi/access/certs"
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWKS_URL_ENV, "https://example.com/jwks")
    assert cloudflare._cloudflare_access_jwks_url() == "https://example.com/jwks"


def test_access_jwt_verified_with_fake_pyjwt(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "aud")
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.cloudflareaccess.com")

    mod = types.ModuleType("jwt")
    class Key:
        key = "k"
    class PyJWKClient:
        def __init__(self, url): self.url = url
        def get_signing_key_from_jwt(self, token): return Key()
    def decode(token, key, algorithms, audience, options):
        assert algorithms == ["RS256"] and audience == "aud"
        assert options == {"require": ["exp", "iat"]}
        return {"email": "jwt@example.com"}
    mod.PyJWKClient = PyJWKClient
    mod.decode = decode
    monkeypatch.setitem(sys.modules, "jwt", mod)

    ok, reason, raw = cloudflare.verify_cloudflare_access_request({cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "t"})
    assert ok is True and reason == "jwt_verified" and raw["email"] == "jwt@example.com"


def test_access_jwt_verification_failure(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "aud")
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.cloudflareaccess.com")
    mod = types.ModuleType("jwt")
    class PyJWKClient:
        def __init__(self, url): pass
        def get_signing_key_from_jwt(self, token): raise ValueError("bad")
    mod.PyJWKClient = PyJWKClient
    mod.decode = lambda *a, **k: {}
    monkeypatch.setitem(sys.modules, "jwt", mod)
    ok, reason, _ = cloudflare.verify_cloudflare_access_request({cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "t"})
    assert ok is False and reason == "jwt_verification_failed"
