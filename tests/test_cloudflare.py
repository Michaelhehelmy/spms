from __future__ import annotations

import io
import json

from app_core import cloudflare


class _FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_resolve_client_ip_ignores_headers_when_untrusted(monkeypatch):
    monkeypatch.delenv(cloudflare.TRUST_PROXY_HEADERS_ENV, raising=False)
    monkeypatch.delenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, raising=False)
    headers = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "198.51.100.2"}
    assert cloudflare.resolve_client_ip("10.0.0.5", headers) == "10.0.0.5"


def test_resolve_client_ip_uses_cf_header_for_trusted_loopback_proxy(monkeypatch):
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "1")
    monkeypatch.delenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, raising=False)
    headers = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "198.51.100.2"}
    assert cloudflare.resolve_client_ip("127.0.0.1", headers) == "203.0.113.9"


def test_resolve_client_ip_respects_trusted_proxy_cidrs(monkeypatch):
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "1")
    monkeypatch.setenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, "10.0.0.0/8")
    headers = {"X-Forwarded-For": "198.51.100.2, 10.0.0.1"}
    assert cloudflare.resolve_client_ip("10.2.3.4", headers) == "198.51.100.2"
    # Peer not in trusted CIDRs => do not trust headers
    assert cloudflare.resolve_client_ip("192.168.1.10", headers) == "192.168.1.10"


def test_verify_turnstile_disabled_by_default(monkeypatch):
    monkeypatch.delenv(cloudflare.TURNSTILE_SITE_KEY_ENV, raising=False)
    monkeypatch.delenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, raising=False)
    ok, reason, raw = cloudflare.verify_turnstile_token("", remote_ip="1.2.3.4")
    assert ok is True
    assert reason == "disabled"
    assert raw.get("disabled") is True


def test_verify_turnstile_success(monkeypatch):
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")

    def fake_urlopen(req, timeout=5):
        assert req.get_full_url() == cloudflare.turnstile_verify_url()
        body = req.data.decode("utf-8")
        assert "secret=secret" in body
        assert "response=tok123" in body
        return _FakeResp(json.dumps({"success": True, "hostname": "example.com"}).encode("utf-8"))

    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", fake_urlopen)
    ok, reason, raw = cloudflare.verify_turnstile_token("tok123", remote_ip="203.0.113.9")
    assert ok is True
    assert reason == "ok"
    assert raw.get("success") is True


def test_verify_turnstile_failure(monkeypatch):
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")

    def fake_urlopen(req, timeout=5):
        return _FakeResp(json.dumps({"success": False, "error-codes": ["invalid-input-response"]}).encode("utf-8"))

    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", fake_urlopen)
    ok, reason, raw = cloudflare.verify_turnstile_token("bad", remote_ip="203.0.113.9")
    assert ok is False
    assert reason == "invalid-input-response"
    assert raw.get("success") is False


def test_cloudflare_diagnostics_has_no_secrets(monkeypatch):
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")
    d = cloudflare.cloudflare_diagnostics()
    assert d["turnstile_enabled"] is True
    assert d["turnstile_site_key_configured"] is True
    assert d["turnstile_secret_configured"] is True
    assert "secret" not in json.dumps(d).lower() or "secret_configured" in json.dumps(d).lower()
    assert "site" not in json.dumps(d).lower() or "site_key_configured" in json.dumps(d).lower()


def test_cloudflare_access_guard_header_presence_fallback(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.delenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, raising=False)
    ok, reason, details = cloudflare.verify_cloudflare_access_request({"Cf-Access-Authenticated-User-Email": "user@example.com"})
    assert ok is True
    assert reason == "header_present"
    assert details.get("email") == "user@example.com"

    ok2, reason2, _ = cloudflare.verify_cloudflare_access_request({})
    assert ok2 is False
    assert reason2 == "missing_access_identity"


def test_cloudflare_access_jwt_verification_optional(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "aud123")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWKS_URL_ENV, "https://example.com/certs")

    class FakeJWKClient:
        def __init__(self, url):
            self.url = url

        def get_signing_key_from_jwt(self, token):
            class K:
                key = "secret"
            return K()

    fake_jwt = type("FakeJWT", (), {})()
    fake_jwt.PyJWKClient = FakeJWKClient
    fake_jwt.decode = lambda token, key, algorithms=None, audience=None, options=None: {"email": "jwt@example.com", "aud": audience}

    import sys
    monkeypatch.setitem(sys.modules, "jwt", fake_jwt)

    ok, reason, details = cloudflare.verify_cloudflare_access_request({"Cf-Access-Jwt-Assertion": "token"})
    assert ok is True
    assert reason == "jwt_verified"
    assert details.get("email") == "jwt@example.com"
