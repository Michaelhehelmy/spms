from __future__ import annotations

from app_core import cloudflare


class BadHeaders:
    def get(self, *a, **k):
        raise RuntimeError("no")


def test_cloudflare_remaining_edges(monkeypatch):
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "1")
    monkeypatch.setenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, "10.0.0.0/8")
    assert cloudflare._env_int("X", 3, min_v=1, max_v=10) == 3
    monkeypatch.setenv("X", "x"); assert cloudflare._env_int("X", 3, min_v=1, max_v=10) == 3
    assert cloudflare._ip_in_networks("1.1.1.1", [cloudflare._parse_trusted_proxy_networks()[0]]) is False
    net = cloudflare._parse_trusted_proxy_networks()[0]
    class BadNet:
        def __contains__(self, value): raise RuntimeError("x")
    assert cloudflare._ip_in_networks("10.0.0.1", [BadNet()]) is False  # type: ignore
    assert cloudflare._first_forwarded_ip(",, junk, ,") is None
    assert cloudflare._first_forwarded_ip('"" , 1.1.1.1') == "1.1.1.1"
    assert cloudflare.resolve_client_ip("10.0.0.1", BadHeaders()) == "10.0.0.1"
    class XFFOnly:
        def get(self, k, d=None):
            if k == "CF-Connecting-IP": return "bad"
            if k == "X-Forwarded-For": return "junk"
            if k == "X-Real-IP": return "bad"
            return d
    assert cloudflare.resolve_client_ip("10.0.0.1", XFFOnly()) == "10.0.0.1"
    class XReal:
        def get(self, k, d=None):
            if k == "X-Real-IP": return "198.51.100.1"
            return d
    assert cloudflare.resolve_client_ip("10.0.0.1", XReal()) == "198.51.100.1"
