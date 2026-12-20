"""tests/e2e/test_pwa_a11y.py — PWA + accessibility smoke (app issue #42).

Covers: manifest + icon assets present; no console/page errors on key app
pages (allowlisting the known-benign service-worker scope warning); mobile
viewport smoke on key pages.
"""
from __future__ import annotations

import pytest

from playwright.sync_api import expect

KEY_PAGES = ["/", "/reservations", "/guests", "/housekeeping", "/accounting", "/pos", "/reports", "/settings", "/assistant", "/support/report"]


def test_manifest_and_icons_present(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    r = page.goto(base + "/static/manifest.webmanifest")
    assert r is not None and r.status == 200
    manifest = r.json()
    assert manifest["name"]
    r = page.goto(base + "/static/icons/icon-192.png")
    assert r is not None and r.status == 200
    assert r.headers.get("content-type", "").startswith("image/")
    r = page.goto(base + "/static/icons/apple-touch-icon.png")
    assert r is not None and r.status == 200
    assert r.headers.get("content-type", "").startswith("image/")


def test_no_console_errors_on_key_pages(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app()
    unlock()
    page._console_errors.clear()
    # Capture URLs behind HTTP>=400 resource loads so a failure names the resource
    # (Chromium console text alone is just "Failed to load resource: ... 500").
    bad_responses: list[str] = []

    def _on_response(resp):
        try:
            if resp.status >= 400:
                bad_responses.append(f"{resp.status} {resp.url}")
        except Exception:
            pass

    page.on("response", _on_response)
    try:
        for path in KEY_PAGES:
            page._console_errors.clear()
            bad_responses.clear()
            page.goto(base + path)
            page.wait_for_load_state("networkidle", timeout=15000)
            errors = [
                e
                for e in page._console_errors
                if "Service Worker script" not in e
                # Benign: the widget's /assistant/state poll from the previous
                # document is aborted by this navigation (client-side ERR_ABORTED,
                # no HTTP response). Real server errors still surface via
                # bad_responses below and non-abort console errors.
                and not e.endswith("/assistant/state -> net::ERR_ABORTED")
            ]
            assert errors == [], f"console errors on {path}: {errors[:3]}; bad responses: {bad_responses[:5]}"
            assert bad_responses == [], f"HTTP>=400 responses on {path}: {bad_responses[:5]}"
    finally:
        page.remove_listener("response", _on_response)


def test_mobile_viewport_key_pages(e2e_server, browser):
    base = e2e_server.base_url
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    try:
        page.goto(base + "/setup")
        page.fill('input[name="display_name"]', "E2E Property")
        page.select_option('select[name="animation"]', "reveal")
        if page.locator('input[name="password"]').count() > 0:
            page.fill('input[name="password"]', "e2e-pass-123")
        page.click('button[type="submit"]:not(.ghost)')
        page.wait_for_url(lambda url: url == base + "/")
        page.goto(base + "/unlock")
        page.fill('input[name="password"]', "e2e-pass-123")
        page.click('button[type="submit"]:not(.ghost)')
        page.wait_for_url(lambda url: url == base + "/")
        for path in ["/guests", "/reservations", "/pos", "/assistant"]:
            page.goto(base + path)
            page.wait_for_load_state("networkidle", timeout=15000)
            expect(page.locator("nav.sidebar a.nav-link").first).to_be_visible()
    finally:
        ctx.close()


def test_keyboard_navigation_reaches_nav(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/")
    seen: list[str] = []
    for _ in range(15):
        page.keyboard.press("Tab")
        seen.append(page.evaluate("document.activeElement ? (document.activeElement.textContent || '') : ''"))
    assert any("Dashboard" in text for text in seen)
