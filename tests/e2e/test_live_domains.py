"""Live domain/route smoke tests for the hosted SPMS deployment.

These tests hit the real production hosts and are skipped unless
``SPMS_LIVE_TEST=1`` is set in the environment, so they never run in the
normal CI matrix.

Run manually:
    SPMS_LIVE_TEST=1 pytest tests/e2e/test_live_domains.py -v
"""

from __future__ import annotations

import os
import urllib.request
import urllib.error

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("SPMS_LIVE_TEST") != "1",
    reason="live tests disabled (set SPMS_LIVE_TEST=1)",
)

LIVE_HOSTS = {
    "landing": "https://spmsos.com",
    "register": "https://spmsos.com/register",
    "tenant_app": "https://acacia.spmsos.com",
    "tenant_public": "https://acacia.spmsos.com/public",
    "custom_public": "https://acaciacamp.com",
    "custom_app": "https://spms.acaciacamp.com",
}


def _get(url):
    req = urllib.request.Request(
        url, method="GET", headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def test_landing_page_live():
    status, body = _get(LIVE_HOSTS["landing"])
    assert status in (200, 301, 302, 303), status


def test_register_page_live():
    status, body = _get(LIVE_HOSTS["register"])
    # Registration may be disabled in production (404) — that's acceptable.
    assert status in (200, 404), status
    if status == 200:
        assert "register" in body.lower()


def test_tenant_app_host_live():
    status, body = _get(LIVE_HOSTS["tenant_app"])
    assert status in (200, 301, 302, 303, 401, 403), status


def test_tenant_public_page_live():
    status, body = _get(LIVE_HOSTS["tenant_public"])
    assert status == 200, status


def test_custom_domain_public_live():
    status, body = _get(LIVE_HOSTS["custom_public"])
    assert status in (200, 301, 302, 303), status


def test_custom_domain_app_host_live():
    status, body = _get(LIVE_HOSTS["custom_app"])
    assert status in (200, 301, 302, 303, 401, 403), status


def test_healthz_live():
    status, body = _get("https://acacia.spmsos.com/healthz")
    assert status in (200, 404), status