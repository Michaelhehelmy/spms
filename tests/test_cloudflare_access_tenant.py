"""Cloudflare Access -> tenant derivation (explicit claim / tenant-<slug> groups)."""

from __future__ import annotations

import sys
import types

from app_core import cloudflare


def test_tenant_id_from_explicit_claim():
    assert cloudflare.cloudflare_access_tenant_id({"tenant_id": "sunrise-camp"}) == "sunrise-camp"


def test_tenant_id_from_group_prefix():
    details = {"groups": ["staff", "tenant-sunrise-camp", "tenant-other"]}
    assert cloudflare.cloudflare_access_tenant_id(details) == "sunrise-camp"


def test_tenant_id_skips_reserved_and_invalid_groups():
    details = {"groups": ["tenant-www", "tenant-../evil", "tenant-UPPER", "tenant-good-one"]}
    assert cloudflare.cloudflare_access_tenant_id(details) == "good-one"


def test_tenant_id_none_without_match():
    assert cloudflare.cloudflare_access_tenant_id({"groups": ["staff"]}) is None
    assert cloudflare.cloudflare_access_tenant_id({"email": "a@b.example"}) is None
    assert cloudflare.cloudflare_access_tenant_id(None) is None
    assert cloudflare.cloudflare_access_tenant_id("nope") is None


def test_tenant_id_custom_prefix_env(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_TENANT_GROUP_PREFIX_ENV, "camp:")
    assert cloudflare.cloudflare_access_tenant_id({"groups": ["camp:delta"]}) == "delta"
    assert cloudflare.cloudflare_access_tenant_id({"groups": ["tenant-delta"]}) is None


def _fake_jwt_module(claims):
    mod = types.ModuleType("jwt")

    class _Key:
        key = "fake-key"

    class _Client:
        def __init__(self, url):
            self.url = url

        def get_signing_key_from_jwt(self, token):
            return _Key()

    def decode(token, key, algorithms=None, audience=None, options=None):
        return dict(claims)

    mod.PyJWKClient = _Client
    mod.decode = decode
    return mod


def test_jwt_verify_surfaces_groups_and_tenant(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "test-aud")
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.example.com")
    claims = {"email": "owner@sunrise.example", "groups": ["tenant-sunrise-camp"], "sub": "abc"}
    monkeypatch.setitem(sys.modules, "jwt", _fake_jwt_module(claims))
    headers = {
        cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "fake.jwt.token",
        cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: "owner@sunrise.example",
    }
    ok, reason, details = cloudflare.verify_cloudflare_access_request(headers)
    assert ok is True
    assert reason == "jwt_verified"
    assert details["groups"] == ["tenant-sunrise-camp"]
    assert cloudflare.cloudflare_access_tenant_id(details) == "sunrise-camp"


def test_jwt_verify_multiple_audiences(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "aud-a,aud-b")
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.example.com")
    headers = {
        cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "fake.jwt.token",
        cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: "owner@sunrise.example",
    }
    claims_ok = {"email": "owner@sunrise.example", "groups": ["tenant-sunrise-camp"], "aud": "aud-b"}
    monkeypatch.setitem(sys.modules, "jwt", _fake_jwt_module(claims_ok))
    ok, reason, details = cloudflare.verify_cloudflare_access_request(headers)
    assert ok is True and reason == "jwt_verified"

    claims_bad = {"email": "owner@sunrise.example", "groups": [], "aud": "aud-x"}
    monkeypatch.setitem(sys.modules, "jwt", _fake_jwt_module(claims_bad))
    ok, reason, details = cloudflare.verify_cloudflare_access_request(headers)
    assert ok is False and reason == "jwt_aud_mismatch"
