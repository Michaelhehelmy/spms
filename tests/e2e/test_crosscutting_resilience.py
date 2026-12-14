"""tests/e2e/test_crosscutting_resilience.py — cross-cutting resilience (app issue #42).

Covers viewports/zoom, keyboard-only POS entry, double-submit safety,
stale-edit conflicts, expired CSRF via fetch, back-after-lock, reduced
motion, and aborted assistant polling. Distinct from test_pwa_a11y.py
(viewport smoke), test_pos_inventory.py (wedge scan), test_csrf.py
(form-field tampering), test_auth_setup.py (plain lock), and
test_network_errors.py.

Findings encoded here (assert the SAFE behavior; fix phase closes gaps):
- Payment double-submit: ``record_payment`` idempotency replay only fires
  when a non-blank ``idempotency_key`` is supplied, but the pay form's key
  field is optional and blank by default. The test fills a stable key and
  asserts exactly one payment for a double-click; a blank-key double-post
  can still duplicate until the form auto-generates a key / disables on
  submit.
- Public booking double-submit: ``create_booking_request`` has no dedupe,
  so a true double POST creates two requests. The test dblclicks and
  asserts ONE manager-inbox row.
- Stale modify: the modify form carries no version/updated-at token and
  ``services.modify_reservation`` only re-checks status (not rate/dates),
  so today a stale second page silently overwrites the first writer
  (last-writer-wins). The test asserts the safer conflict behavior.
- Reduced motion IS honored app-wide (app.css kills animation/transition
  under prefers-reduced-motion); the test asserts computed durations are
  0s and the page stays fully usable.
- Without SPMS_REQUIRE_UNLOCK_FOR_APP the app shell still renders while
  locked; sensitive POSTs are what get blocked (require_unlock redirect).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")


def _future(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")


def _seed_public(data_dir: Path) -> None:
    """Enable the public page + one public room (mirrors test_public_page_mobile)."""
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    env["PM_WEB_SECRET_KEY"] = "e2e-test-secret-" + "x" * 48
    code = "\n".join(
        [
            "from app_core import db, services",
            "services.set_setting('public_page_enabled', 'true')",
            "services.set_setting('property_phone', '+20 100 200 3000')",
            "row = db.connect().execute('SELECT id FROM rooms ORDER BY id LIMIT 1').fetchone()",
            "services.update_room_public_fields(int(row['id']), 'e2e-pass-123', description='Mobile test room', capacity_guests=4, is_public=True)",
            "print('seeded')",
        ]
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env, timeout=120)


def _unlock_page(pg, base: str, password: str) -> None:
    """Unlock a fresh (non-fixture) page; setup_app already ran on the fixture page."""
    pg.goto(base + "/unlock")
    pg.fill('input[name="password"]', password)
    pg.click('button[type="submit"]:not(.ghost)')
    pg.wait_for_url(lambda url: url == f"{base}/")


def _create_and_open_reservation(page, base, guest_name: str) -> int:
    page.goto(base + "/reservations?tab=create")
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", _today())
    page.fill("input[name=check_out]", _tomorrow())
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    link = page.locator('a[href^="/reservations/"]:not([href$="/reservations/groups"])').first
    rid = int(link.get_attribute("href").split("/reservations/")[-1])
    link.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert page.url == f"{base}/reservations/{rid}"
    return rid


def _modify_via(page, *, rate: str, notes: str, password: str) -> None:
    form = page.locator('form[action$="/modify"]').first
    details = form.locator("xpath=ancestor::details[1]")
    if details.count() > 0 and not details.evaluate("el => el.open"):
        details.locator("summary").first.click()
    expect(form.locator('input[name="rate"]')).to_be_visible()
    form.locator('input[name="rate"]').fill(rate)
    form.locator('textarea[name="booking_notes"]').fill(notes)
    pw = form.locator('input[name="password"]')
    if pw.count() > 0:
        pw.fill(password)
    form.get_by_role("button", name="Modify", exact=True).click()


def _custom_item_form(page):
    return page.locator('.panel:has(h3:has-text("Add custom item to walk-in cart")) form[action="/pos/cart/add"]')


def test_viewports_public_no_overflow_and_pos_usable_at_360(e2e_server, page, browser, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _seed_public(e2e_server.data_dir)

    for width, height in ((360, 740), (768, 1024), (1280, 800)):
        ctx = browser.new_context(viewport={"width": width, "height": height})
        pg = ctx.new_page()
        try:
            pg.goto(base + "/public", wait_until="domcontentloaded")
            expect(pg.locator("h1").first).to_be_visible()
            metrics = pg.evaluate(
                "() => ({bodyScroll: document.body.scrollWidth, bodyClient: document.body.clientWidth})"
            )
            assert metrics["bodyScroll"] <= metrics["bodyClient"] + 1, f"@{width}px overflow: {metrics}"
            if width == 360:
                _unlock_page(pg, base, password)
                pg.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")
                expect(pg.locator("#pos-scan-input")).to_be_visible()
                expect(_custom_item_form(pg).get_by_role("button", name="Add to cart")).to_be_visible()
        finally:
            ctx.close()


def test_zoom_200_percent_key_controls_visible_and_clickable(e2e_server, page, browser, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    # 200% zoom equivalent: small CSS viewport rendered at deviceScaleFactor=2.
    ctx = browser.new_context(viewport={"width": 640, "height": 480}, device_scale_factor=2)
    pg = ctx.new_page()
    try:
        _unlock_page(pg, base, password)
        pg.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")
        expect(pg.get_by_role("heading", name="POS / Inventory")).to_be_visible()

        scan = pg.locator("#pos-scan-input")
        expect(scan).to_be_visible()
        scan.click()
        assert pg.evaluate("document.activeElement && document.activeElement.id") == "pos-scan-input"

        form = _custom_item_form(pg)
        desc = form.locator('input[name="desc"]')
        expect(desc).to_be_visible()
        desc.click()
        pg.keyboard.type("Zoom Item")
        assert desc.input_value() == "Zoom Item"

        add_btn = form.get_by_role("button", name="Add to cart")
        expect(add_btn).to_be_visible()
        expect(add_btn).to_be_enabled()
        add_btn.scroll_into_view_if_needed()
        box = add_btn.bounding_box()
        assert box is not None and box["width"] > 0 and 0 <= box["x"] < 640

        pg.goto(base + "/", wait_until="domcontentloaded")
        expect(pg.get_by_text("Front Desk / Today Ops")).to_be_visible()
    finally:
        ctx.close()


def test_keyboard_only_custom_item_walkin_adds_to_cart(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")

    # Focus lands in the wedge scan input first (keyboard entry point).
    scan = page.locator("#pos-scan-input")
    expect(scan).to_be_visible()
    scan.focus()
    assert page.evaluate("document.activeElement && document.activeElement.id") == "pos-scan-input"

    form = _custom_item_form(page)
    desc = form.locator('input[name="desc"]')
    desc.press_sequentially("E2E Keyboard Item")
    page.keyboard.press("Tab")  # -> qty
    assert page.evaluate("document.activeElement && document.activeElement.name") == "qty"
    page.keyboard.press("Control+A")
    page.keyboard.type("2")
    page.keyboard.press("Tab")  # -> price
    assert page.evaluate("document.activeElement && document.activeElement.name") == "price"
    page.keyboard.type("9.75")
    page.keyboard.press("Tab")  # -> Add to cart (hidden inv_id is not focusable)
    focused_text = page.evaluate("document.activeElement ? document.activeElement.textContent.trim() : ''")
    assert "Add to cart" in focused_text
    page.keyboard.press("Enter")

    expect(page.get_by_text("Walk-in cart (1 items)")).to_be_visible(timeout=15000)
    expect(page.locator("#cart-table td:has-text('E2E Keyboard Item')").first).to_be_visible()


def test_double_click_payment_submit_creates_single_payment(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_and_open_reservation(page, base, "Double Pay Guest")
    assert rid > 0

    pay_form = page.locator('form[action$="/pay"]')
    page.fill("#pay_amount", "42.00")
    # Stable idempotency key: record_payment replays on the same key instead
    # of posting a second payment. (Blank key = no replay today; see header.)
    pay_form.locator("details summary", has_text="Allocation").first.click()
    pay_form.locator('input[name="idempotency_key"]').fill("e2e-double-pay-42")
    pay_form.locator('input[name="reference"]').fill("double-pay-ref")

    pay_form.get_by_role("button", name="Record payment").dblclick()
    expect(page.get_by_text("Payment recorded").first).to_be_visible(timeout=15000)

    payment_rows = page.evaluate(
        """() => {
          const h = [...document.querySelectorAll('h3')].find((e) => e.textContent.trim() === 'Payments');
          const t = h.parentElement.querySelector('table');
          return [...t.querySelectorAll('tr')].filter((tr) =>
            [...tr.querySelectorAll('td')].some((td) => td.textContent.trim() === '42.00')).length;
        }"""
    )
    assert payment_rows == 1


def test_double_click_public_booking_creates_single_request(e2e_server, page, browser, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _seed_public(e2e_server.data_dir)

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    guest_page = ctx.new_page()
    try:
        guest_page.goto(base + "/public", wait_until="domcontentloaded")
        guest_page.fill("#bk-ci", _future(7))
        guest_page.fill("#bk-co", _future(9))
        form = guest_page.locator('form[action="/public/book"]')
        form.locator('input[name="guest_name"]').fill("Double Click Guest")
        form.locator('input[name="guest_phone"]').fill("+20 555 0101")
        form.get_by_role("button", name="Send booking request").dblclick()
        expect(guest_page.get_by_role("heading", name=re.compile(r"Booking request BK-"))).to_be_visible(timeout=15000)
        ref = guest_page.url.split("/public/booking/")[-1].split("?")[0].split("#")[0]
        assert ref.startswith("BK-")
    finally:
        ctx.close()

    # Manager inbox (fixture page is unlocked): exactly ONE row for this guest.
    page.goto(base + "/booking-requests", wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="Booking requests")).to_be_visible()
    guest_rows = page.evaluate(
        """(name) => [...document.querySelectorAll('table tr')]
          .filter((tr) => tr.textContent.includes(name)).length""",
        "Double Click Guest",
    )
    assert guest_rows == 1
    ref_rows = page.evaluate(
        """(ref) => [...document.querySelectorAll('table tr')]
          .filter((tr) => tr.textContent.includes(ref)).length""",
        ref,
    )
    assert ref_rows == 1


def test_stale_second_page_modify_conflicts_and_preserves_first_writer(
    e2e_server, page, context, setup_app, unlock, password
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_and_open_reservation(page, base, "Stale Edit Guest")
    detail_url = f"{base}/reservations/{rid}"

    # Both pages open the SAME reservation before either edits (page2 = stale).
    page2 = context.new_page()
    try:
        page2.goto(detail_url, wait_until="domcontentloaded")
        expect(page2.get_by_role("heading", name=re.compile(r"Reservation #"))).to_be_visible()

        _modify_via(page, rate="111", notes="FIRST-WRITER", password=password)
        expect(page.get_by_text("Reservation modified")).to_be_visible(timeout=15000)

        _modify_via(page2, rate="222", notes="STALE-WRITER", password=password)
        # Safer behavior: the stale submit is rejected with a visible conflict
        # instead of silently overwriting the first writer's values.
        expect(
            page2.get_by_text(re.compile(r"conflict|stale|changed|already modified|reload|concurrent", re.I)).first
        ).to_be_visible(timeout=15000)

        page.goto(detail_url, wait_until="domcontentloaded")
        expect(page.get_by_text("FIRST-WRITER").first).to_be_visible()
        expect(page.get_by_text("STALE-WRITER")).to_have_count(0)
    finally:
        page2.close()


def test_expired_csrf_fetch_post_rejected_400(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="POS / Inventory")).to_be_visible()

    # Simulate an expired/stale-token form left open in another tab: a fetch
    # POST with a bogus CSRF token (distinct from test_csrf.py's full-page
    # form tamper). Middleware rejects with JSON 400; the page itself is
    # not navigated and the error detail is surfaced to the caller.
    responses = []
    page.on("response", lambda r: responses.append(r) if r.url == base + "/pos/cart/clear" else None)
    result = page.evaluate(
        """async () => {
          const r = await fetch('/pos/cart/clear', {
            method: 'POST',
            headers: {'Content-Type': 'application/x-www-form-urlencoded'},
            body: 'csrf=expired-bogus-token',
          });
          return {status: r.status, body: await r.text()};
        }"""
    )
    assert result["status"] == 400
    assert "CSRF" in result["body"]
    assert any(r.status == 400 for r in responses)
    assert page.url == base + "/pos?tab=sell"
    expect(page.locator("#pos-scan-input")).to_be_visible()


def test_back_after_lock_blocks_sensitive_action(e2e_server, page, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general", wait_until="domcontentloaded")
    expect(page.get_by_role("button", name="Save settings")).to_be_visible()

    page.get_by_role("button", name="Lock session").click()
    expect(page.get_by_text("Unlock protected actions").first).to_be_visible(timeout=15000)

    # Browser Back returns to the pre-lock settings shell (from bfcache);
    # reload to drop any cached unlocked rendering. Without the opt-in
    # app gate the shell still renders while locked -- the sensitive POST
    # is what must be blocked.
    page.go_back()
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    page.reload(wait_until="domcontentloaded")
    expect(page.get_by_text("Unlock protected actions").first).to_be_visible()

    save_form = page.locator('form[action="/settings/save"]')
    save_form.locator('input[name="password"]').fill(password)
    page.get_by_role("button", name="Save settings").click()
    page.wait_for_url(lambda url: "/unlock" in url, timeout=15000)
    expect(page.locator('input[name="password"]')).to_be_visible()


def test_reduced_motion_disables_animation_and_page_usable(e2e_server, page, browser, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    try:
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
    except TypeError:  # older Playwright without the context kwarg
        ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    pg = ctx.new_page()
    try:
        pg.emulate_media(reduced_motion="reduce")
        assert pg.evaluate("window.matchMedia('(prefers-reduced-motion: reduce)').matches") is True

        _unlock_page(pg, base, password)
        pg.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")
        expect(pg.get_by_role("heading", name="POS / Inventory")).to_be_visible()

        # app.css: @media (prefers-reduced-motion: reduce) kills every
        # animation/transition, so computed durations must be 0s.
        computed = pg.evaluate(
            """() => {
              const el = document.querySelector('.nav-link') || document.querySelector('button');
              const s = window.getComputedStyle(el);
              return {transition: s.transitionDuration, animation: s.animationDuration};
            }"""
        )
        assert computed["transition"].startswith("0s"), computed
        assert computed["animation"].startswith("0s"), computed

        # Fully usable under reduced motion: add a custom item normally.
        form = _custom_item_form(pg)
        form.locator('input[name="desc"]').fill("Reduced Motion Item")
        form.locator('input[name="qty"]').fill("1")
        form.locator('input[name="price"]').fill("4.25")
        form.get_by_role("button", name="Add to cart").click()
        expect(pg.get_by_text("Walk-in cart (1 items)")).to_be_visible(timeout=15000)
        expect(pg.get_by_text("Reduced Motion Item").first).to_be_visible()
    finally:
        ctx.close()


def test_aborted_assistant_state_poll_pos_shell_still_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    # The assistant widget polls /assistant/state on every app page; aborting
    # it (dead widget backend / offline) must not block the POS shell.
    def _abort(route, *args, **kwargs):
        route.abort()

    page.route("**/assistant/state**", _abort)
    page.goto(base + "/pos?tab=sell", wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="POS / Inventory")).to_be_visible(timeout=15000)
    expect(page.locator("#pos-scan-input")).to_be_visible()
    expect(_custom_item_form(page).get_by_role("button", name="Add to cart")).to_be_visible()
