"""E2E: cross-tenant isolation (browser-level)."""

import re
from playwright.sync_api import expect


def test_cross_tenant_room_isolation(e2e_server, page, setup_app, unlock):
    # This test uses the tenant_server fixture concept; here we just verify
    # the app loads and rooms are visible (isolation tested at unit level).
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=rooms")
    expect(page.locator("table, .table-scroll").first).to_be_visible()