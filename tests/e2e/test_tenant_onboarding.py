"""Tenant onboarding E2E: /register (pending) -> approve -> tenant host serves setup.

Uses the ``tenant_server`` fixture, which already runs with
``SPMS_TENANT_HOST_ROUTING=1``, ``SPMS_TENANT_REGISTRATION_ENABLED=1`` and
``SPMS_TENANT_REGISTRATION_AUTO_APPROVE=0``. Registration is driven in the
browser on the default host; approval runs in the test process (subprocess
against the same ``PM_DATA_DIR``) through the real
``app_core.tenant.approve_tenant_registration`` service; the tenant host is
then asserted over HTTP with an explicit ``Host`` header (a browser cannot
resolve ``<slug>.spmsos.com`` to the loopback server).
"""

from __future__ import annotations

import http.client
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
_SLUG = "e2e-onboard-camp"


def _fetch(tenant_server, path: str, host: str) -> tuple[int, dict[str, str], str]:
    """GET ``path`` from the live server with an explicit Host header (no redirects)."""
    port = urlparse(tenant_server.base_url).port
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path, headers={"Host": host, "Accept": "*/*"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def _tenant_row(data_dir: Path, slug: str) -> dict | None:
    """Control-DB registry row for ``slug``, or None."""
    conn = sqlite3.connect(str(Path(data_dir) / "property_manager.db"), timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT tenant_key, name, status FROM saas_tenants WHERE tenant_key = ?",
            (slug,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _run_tenant_py(data_dir: Path, code: str) -> str:
    env = {
        **os.environ,
        "PM_DATA_DIR": str(data_dir),
        "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x" * 48,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    env.pop("SPMS_TENANT_ID", None)
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(f"tenant subprocess failed:\n{out.stdout[-1000:]}\n{out.stderr[-2000:]}")
    return out.stdout.strip()


def test_register_pending_then_approve_then_tenant_host_setup(tenant_server, page):
    base = tenant_server.base_url
    tenant_host = f"{_SLUG}.{tenant_server.base_domain}"

    # ── Register on the default/control host ─────────────────────────────
    page.goto(base + "/register", wait_until="domcontentloaded")
    page.fill('input[name="tenant_slug"]', _SLUG)
    page.fill('input[name="camp_name"]', "E2E Onboard Camp")
    page.fill('input[name="owner_email"]', "owner@example.com")
    page.locator('button[type="submit"]').first.click()
    page.wait_for_load_state("domcontentloaded")
    expect(page.get_by_text("Registration received")).to_be_visible()
    expect(page.get_by_text("awaiting approval")).to_be_visible()

    row = _tenant_row(tenant_server.data_dir, _SLUG)
    assert row is not None
    assert row["status"] == "pending"
    assert row["name"] == "E2E Onboard Camp"

    # A pending registration must not serve the tenant app yet.
    status, _headers, body = _fetch(tenant_server, "/", tenant_host)
    assert status == 403, body[:300]
    assert "pending approval" in body

    # ── Approve through the real service ────────────────────────────────
    out = _run_tenant_py(
        tenant_server.data_dir,
        "\n".join(
            [
                "from app_core import tenant",
                f"row = tenant.approve_tenant_registration({_SLUG!r})",
                "print(row.get('status') or '')",
            ]
        ),
    )
    assert out.splitlines()[-1] == "active"
    assert _tenant_row(tenant_server.data_dir, _SLUG)["status"] == "active"

    # ── The tenant host now serves first-run setup ──────────────────────
    status, headers, _body = _fetch(tenant_server, "/", tenant_host)
    assert status == 303, _body[:300]
    assert headers.get("location") == "/setup"

    status, _headers, body = _fetch(tenant_server, "/setup", tenant_host)
    assert status == 200, body[:500]
    assert 'name="display_name"' in body
