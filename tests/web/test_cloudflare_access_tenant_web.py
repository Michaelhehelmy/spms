"""Web integration: verified Access identity selects the tenant DB."""

from __future__ import annotations

import sys
import types

from app_core import cloudflare, tenant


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


def _access_env(monkeypatch):
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWT_VERIFY_ENV, "1")
    monkeypatch.setenv(cloudflare.CF_ACCESS_AUD_ENV, "test-aud")
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.example.com")


def test_access_identity_without_jwt_is_blocked(client, monkeypatch):
    _access_env(monkeypatch)
    claims = {"email": "owner@sunrise.example", "groups": ["tenant-sunrise-camp"]}
    monkeypatch.setitem(sys.modules, "jwt", _fake_jwt_module(claims))
    r = client.get("/")
    assert r.status_code == 403


def test_access_tenant_group_selects_tenant_db(client, monkeypatch):
    _access_env(monkeypatch)
    tenant.provision_tenant_data("sunrise-camp", name="Sunrise Camp")
    claims = {"email": "owner@sunrise.example", "groups": ["tenant-sunrise-camp"]}
    monkeypatch.setitem(sys.modules, "jwt", _fake_jwt_module(claims))
    headers = {
        cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "fake.jwt.token",
        cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: "owner@sunrise.example",
    }
    r = client.get("/", headers=headers, follow_redirects=False)
    # Fresh tenant DB has no branding configured yet -> first-run setup redirect,
    # proving the request was served from the tenant DB (default tenant would 200).
    assert r.status_code == 303
    assert "/setup" in r.headers.get("location", "")
