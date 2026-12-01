"""Full SPMS app walkthrough tutorial (single combined demo video).

Records one captioned end-to-end walkthrough covering the main SPMS flows.
Run with: E2E_DEMO=1 pytest tests/e2e/test_demo_full_app_walkthrough.py -s
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("playwright")

if os.environ.get("E2E_DEMO", "").lower() not in ("1", "true", "yes", "on", "demo"):
    pytest.skip("Demo video recording; set E2E_DEMO=1", allow_module_level=True)

from conftest import (
    TEST_PASSWORD,
    caption,
    demo_install_cursor,
    demo_move,
    demo_type,
    hide_update_modal,
    record_video,
)


def _prep(page):
    try:
        page.wait_for_selector("body", state="attached", timeout=5000)
    except Exception:
        pass
    try:
        page.add_style_tag(content="#update-modal-backdrop,.modal-backdrop{display:none!important}")
    except Exception:
        pass
    hide_update_modal(page)
    demo_install_cursor(page)
    page.wait_for_timeout(800)


def _nav(page, href: str, label: str):
    caption(page, f"Navigate: {label}", duration=1.2)
    sel = f'a.nav-link[href="{href}"]'
    loc = page.locator(sel).first
    if loc.count() == 0:
        # fallback: direct navigation
        from urllib.parse import urlsplit

        parts = urlsplit(page.url)
        page.goto(f"{parts.scheme}://{parts.netloc}{href}", wait_until="domcontentloaded")
        _prep(page)
        return
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    if box:
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=15)
    loc.click()
    page.wait_for_load_state("domcontentloaded")
    _prep(page)


def _click_btn(page, name: str, exact: bool = False):
    loc = page.get_by_role("button", name=name, exact=exact)
    if loc.count() > 1:
        loc = loc.first
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    if box:
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=15)
    loc.click()
    page.wait_for_timeout(300)


def _type_loc(page, selector: str, text: str, delay: int = 55):
    loc = page.locator(selector).first
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    if box:
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=15)
    loc.click()
    page.wait_for_timeout(120)
    t = (loc.get_attribute("type") or "").lower()
    if t in {"date", "datetime-local", "time", "number"}:
        loc.fill(text)
    else:
        loc.fill("")
        page.keyboard.type(text, delay=delay)
    page.wait_for_timeout(200)


def _select_overlay(page, selector: str, value: str):
    demo_move(page, selector)
    page.locator(selector).click()
    page.evaluate(
        """({selector, value}) => {
            const sel = document.querySelector(selector);
            const r = sel.getBoundingClientRect();
            const overlay = document.createElement('div');
            overlay.id = 'demo-select-overlay';
            Object.assign(overlay.style, {
                position:'fixed', left:r.left+'px', top:(r.bottom+4)+'px',
                width:Math.max(r.width,220)+'px', background:'#fff', color:'#111',
                border:'1px solid #bbb', borderRadius:'6px',
                boxShadow:'0 8px 24px rgba(0,0,0,.18)', zIndex:'2147483647',
                font:'14px/1.4 sans-serif', overflow:'hidden', maxHeight:'260px', overflowY:'auto'
            });
            Array.from(sel.options).forEach((o) => {
                const item = document.createElement('div');
                item.textContent = o.textContent.trim();
                Object.assign(item.style,{padding:'8px 12px',cursor:'pointer'});
                if (o.value === value) item.style.background = '#e8f0fe';
                overlay.appendChild(item);
            });
            document.body.appendChild(overlay);
        }""",
        {"selector": selector, "value": value},
    )
    page.wait_for_timeout(600)
    box = page.locator(selector).bounding_box()
    if box:
        options = page.locator(f"{selector} option")
        idx = 0
        for i in range(options.count()):
            if options.nth(i).get_attribute("value") == value:
                idx = i
                break
        y = box["y"] + box["height"] + 20 + min(idx, 6) * 34
        page.mouse.move(box["x"] + box["width"] / 2, y, steps=15)
        page.wait_for_timeout(200)
        page.mouse.click(box["x"] + box["width"] / 2, y)
    page.select_option(selector, value)
    page.evaluate("() => { const el = document.getElementById('demo-select-overlay'); if (el) el.remove(); }")
    page.wait_for_timeout(300)


def test_full_app_walkthrough_tutorial(e2e_server_fresh, page):
    """One full SPMS tutorial walkthrough covering core app flows."""
    base = e2e_server_fresh.base_url

    # --- 1) Setup wizard ---
    page.add_init_script("""
        (() => {
            const css = '#update-modal-backdrop,.modal-backdrop{display:none!important}';
            const add = () => {
                if (!document.getElementById('demo-hide-modal-style')) {
                    const s = document.createElement('style'); s.id='demo-hide-modal-style'; s.textContent=css;
                    (document.head||document.documentElement).appendChild(s);
                }
            };
            if (document.head) add(); else document.addEventListener('DOMContentLoaded', add, {once:true});
        })();
    """)
    page.goto(base + "/setup", wait_until="domcontentloaded")
    page.add_style_tag(content="#update-modal-backdrop,.modal-backdrop{display:none!important}")
    page.wait_for_selector('form[action="/setup"]', state="visible", timeout=15000)
    hide_update_modal(page)
    demo_install_cursor(page)
    page.wait_for_timeout(1500)

    caption(page, "SPMS Tutorial: Full App Walkthrough", duration=2.0)
    caption(page, "1. Setup — brand your property", duration=1.8)
    _type_loc(page, 'input[name="display_name"]', "Acadia Camp", delay=65)
    _type_loc(page, 'input[name="tagline"]', "Desert comfort, thoughtfully hosted.", delay=45)
    _select_overlay(page, 'select[name="animation"]', "reveal")
    caption(page, "Save setup", duration=1.0)
    demo_move(page, 'form[action="/setup"] button[type="submit"]')
    page.evaluate('document.querySelector(\'form[action="/setup"] button[type="submit"]\').click()')
    page.wait_for_url(lambda u: u.rstrip("/") == base, timeout=20000)
    page.wait_for_load_state("domcontentloaded")
    _prep(page)
    caption(page, "Setup complete — dashboard ready", duration=1.5)

    # --- 2) Unlock / security ---
    caption(page, "2. Security — create super password and unlock", duration=1.8)
    page.locator('a[href="/unlock"]').first.click()
    page.wait_for_load_state("domcontentloaded")
    _prep(page)
    if page.locator('input[name="confirm_password"]').count() > 0:
        _type_loc(page, 'input[name="password"]', TEST_PASSWORD, delay=60)
        _type_loc(page, 'input[name="confirm_password"]', TEST_PASSWORD, delay=60)
        _click_btn(page, "Create password & unlock")
    else:
        _type_loc(page, 'input[name="password"]', TEST_PASSWORD, delay=60)
        _click_btn(page, "Unlock")
    page.wait_for_load_state("domcontentloaded")
    _prep(page)
    caption(page, "Unlocked — protected actions available", duration=1.5)

    # --- 3) Dashboard ---
    _nav(page, "/", "Dashboard")
    caption(page, "3. Dashboard — arrivals, departures, occupancy, snapshot", duration=2.0)
    page.mouse.wheel(0, 450)
    page.wait_for_timeout(1000)
    page.mouse.wheel(0, -450)
    page.wait_for_timeout(700)

    # --- 4) Guests ---
    _nav(page, "/guests", "Guests")
    caption(page, "4. Guests — search and manage guest profiles", duration=1.8)
    try:
        search = page.locator('input[name="q"], input[placeholder*="Search" i]').first
        if search.count() > 0:
            _type_loc(page, 'input[name="q"], input[placeholder*="Search" i]', "Acadia", delay=60)
            page.keyboard.press("Enter")
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(500)
            _prep(page)
            page.wait_for_timeout(800)
    except Exception:
        pass
    try:
        page.wait_for_selector("body", state="attached", timeout=5000)
    except Exception:
        pass
    caption(page, "Guest directory and 360° portfolio available", duration=1.5)

    # --- 5) Reservations ---
    _nav(page, "/reservations", "Reservations")
    caption(page, "5. Reservations — create, quote, check-in, folio", duration=1.8)
    try:
        # go to create tab
        create_tab = page.locator('a[href*="tab=create"], button:has-text("Create")').first
        if create_tab.count() > 0:
            create_tab.click()
            page.wait_for_load_state("domcontentloaded")
            _prep(page)
        page.wait_for_timeout(600)
        # Fill minimal reservation form if present
        if page.locator('input[name="guest_name"]').count() > 0:
            _type_loc(page, 'input[name="guest_name"]', "Alex Rivera", delay=55)
        if page.locator('select[name="room_id"]').count() > 0:
            # select first real option
            opts = page.locator('select[name="room_id"] option')
            for i in range(opts.count()):
                val = opts.nth(i).get_attribute("value") or ""
                if val.strip():
                    page.select_option('select[name="room_id"]', val)
                    break
        if page.locator('input[name="check_in"]').count() > 0:
            page.locator('input[name="check_in"]').fill("2026-12-10")
        if page.locator('input[name="check_out"]').count() > 0:
            page.locator('input[name="check_out"]').fill("2026-12-12")
        if page.locator('input[name="rate"]').count() > 0:
            page.locator('input[name="rate"]').fill("150")
        caption(page, "Fill guest, room, dates, rate — then create reservation", duration=1.8)
        page.wait_for_timeout(800)
    except Exception:
        pass
    caption(page, "Reservations: quote, create, check-in, group folio", duration=1.5)

    # --- 6) Housekeeping ---
    _nav(page, "/housekeeping", "Housekeeping")
    caption(page, "6. Housekeeping — room status and tasks", duration=1.8)
    page.mouse.wheel(0, 300)
    page.wait_for_timeout(800)
    page.mouse.wheel(0, -300)
    page.wait_for_timeout(500)
    caption(page, "Track clean/dirty rooms and assign tasks", duration=1.5)

    # --- 7) POS / Inventory ---
    _nav(page, "/pos", "POS / Inventory")
    caption(page, "7. POS & Inventory — sell items, stock, batches, activities", duration=2.0)
    for tab, label in [("inventory", "Inventory"), ("batches", "Batches"), ("activities", "Activities"), ("history", "History")]:
        try:
            loc = page.locator(f'a[href*="tab={tab}"]').first
            if loc.count() > 0:
                caption(page, f"POS tab: {label}", duration=1.0)
                loc.click()
                page.wait_for_load_state("domcontentloaded")
                _prep(page)
                page.wait_for_timeout(700)
        except Exception:
            pass
    caption(page, "POS supports walk-in sales, receipts, and inventory traceability", duration=1.5)

    # --- 8) Accounting ---
    _nav(page, "/accounting", "Accounting")
    caption(page, "8. Accounting — payments, expenses, shifts, ledger", duration=1.8)
    page.mouse.wheel(0, 350)
    page.wait_for_timeout(900)
    page.mouse.wheel(0, -350)
    page.wait_for_timeout(600)
    caption(page, "Record financial operations with audit trail", duration=1.5)

    # --- 9) Reports ---
    _nav(page, "/reports", "Reports & Analytics")
    caption(page, "9. Reports & Analytics — P&L, exports, insights", duration=1.8)
    page.mouse.wheel(0, 300)
    page.wait_for_timeout(800)
    page.mouse.wheel(0, -300)
    page.wait_for_timeout(500)

    # --- 10) Assistant ---
    _nav(page, "/assistant", "Assistant")
    caption(page, "10. Co-Camp Assistant — grounded help and safe actions", duration=1.8)
    try:
        msg = page.locator('textarea[name="message"], input[name="message"]').first
        if msg.count() > 0:
            _type_loc(page, 'textarea[name="message"], input[name="message"]', "What can you help me with?", delay=45)
            send = page.get_by_role("button", name="Send message")
            if send.count() > 0:
                send.first.click()
                page.wait_for_load_state("domcontentloaded")
                _prep(page)
                page.wait_for_timeout(1500)
    except Exception:
        pass
    caption(page, "Assistant answers from SPMS data with policy/confirmation gates", duration=1.5)

    # --- 11) Settings ---
    _nav(page, "/settings", "Settings / Branding")
    caption(page, "11. Settings — branding, rooms, rates, users, updates, backups", duration=1.8)
    page.mouse.wheel(0, 350)
    page.wait_for_timeout(800)
    page.mouse.wheel(0, -350)
    page.wait_for_timeout(500)

    # --- 12) Support ---
    _nav(page, "/support/report", "Report issue")
    caption(page, "12. Support — report issues with sanitized diagnostics", duration=1.8)
    page.wait_for_timeout(900)

    # --- Wrap up ---
    _nav(page, "/", "Dashboard")
    caption(page, "Full SPMS walkthrough complete", duration=2.0)
    caption(page, "Local-first. Grounded assistant. Safe operations.", duration=2.0)
    page.wait_for_timeout(1200)
    record_video(page, "full_app_walkthrough_tutorial", trim_start=1.5, speed=0.9)
