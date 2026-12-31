"""tests/e2e/test_assistant_widget_e2e.py — floating assistant widget E2E (issue #42).

Widget facts read from ``ui/web/static/assistant_widget.js`` + ``app.css``:
- Mounted by base.html's deferred ``assistant_widget.js`` on every page except
  ``/assistant`` itself; FAB ``#pm-aw-fab`` toggles ``.pm-aw.open`` on
  ``#pm-assistant-widget`` and panel visibility is pure CSS (``.pm-aw-panel``
  is ``display:none`` unless the root has ``open``).
- Open state persists in sessionStorage ``pm_assistant_widget_open_v1``
  (``loadOpen``/``saveOpen``), so it survives reloads in the same tab.
- Asks POST ``/assistant/ask`` (widget=1) then re-sync via ``GET
  /assistant/state``; confirm/cancel/feedback/clear follow the same pattern.
- Pending actions render via ``pendingActionHtml`` (Allow ``.pm-aw-confirm`` /
  Disallow ``.pm-aw-cancel``, real ``<button>``s inside a
  ``.pm-aw-modal-backdrop`` with ``role=dialog aria-modal=true``).
- Feedback renders thumbs only (``.pm-aw-fb[data-rating="1"|"-1"]``);
  ``sendFeedback`` sends only msg_index/rating — the widget exposes NO
  comment/note field even though ``/assistant/feedback`` accepts ``user_note``
  (the full assistant page's correction form uses it). Asserted as a finding.

Proposal phrasing (from ``engine._maybe_propose_action`` +
``_extract_write_args``/``extract_slots``): ``Record a payment of amount 10
cash for reservation #<id>`` yields reservation_id (slots), amount
(``amount <n>``) and method Cash, so with writes enabled the offline engine
returns a confirmable ``propose_record_payment`` proposal.

Findings asserted/documented, not hidden:
- The modal backdrop has NO focus trap, autofocus, or Escape handler in the
  widget JS (only the input's Enter-to-send keydown exists); buttons are
  natively focusable/Enter-activatable. Test 8 asserts focusability + Enter.
- Locked ask: ``/assistant/ask`` returns a ``navigate`` ui_action to
  ``/unlock?next=/assistant`` and the widget's ``executeActions`` follows it —
  there is no inline unlock error bubble/CTA. Test 9 asserts that behavior.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]

_READ_PROMPT = "Who owes money?"  # deterministic offline prompt used by the deep tests


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")


def _set_setting(data_dir, key: str, value: str) -> None:
    """Set a setting on the e2e server DB via a services subprocess (conftest seed pattern)."""
    env = {
        **os.environ,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
        "PM_DATA_DIR": str(data_dir),
    }
    code = f"from app_core import services\nservices.set_setting({key!r}, {value!r})\nprint('ok')\n"
    subprocess.run(
        [sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120
    )


def _enable_writes(e2e_server) -> None:
    _set_setting(e2e_server.data_dir, "assistant_writes_enabled", "true")


def _unlock_page(pg, base: str, password: str) -> None:
    """Unlock a fresh (non-fixture) page; setup_app already ran on the fixture page."""
    pg.goto(base + "/unlock")
    pg.fill('input[name="password"]', password)
    pg.click('button[type="submit"]:not(.ghost)')
    pg.wait_for_url(lambda url: url == f"{base}/")


def _dashboard(page, base: str) -> None:
    page.goto(base + "/", wait_until="domcontentloaded")


def _open_widget(page):
    """Open the widget and return the panel.

    The widget is lazy-loaded (launcher + idle injection); it may also
    auto-open from sessionStorage once injected. Accept either the FAB
    click path or an already-open panel.
    """
    panel = page.locator(".pm-aw-panel")
    try:
        expect(panel).to_be_visible(timeout=3000)
        return panel
    except AssertionError:
        pass
    expect(page.locator("#pm-aw-fab")).to_be_visible()
    page.locator("#pm-aw-fab").click()
    expect(panel).to_be_visible()
    return panel


def _ensure_widget_open(page):
    """Open the widget only if it is not already open (e.g. sessionStorage kept it open)."""
    panel = page.locator(".pm-aw-panel")
    try:
        expect(panel).to_be_visible(timeout=5000)
        return panel
    except AssertionError:
        pass
    return _open_widget(page)


def _widget_ask(page, text: str) -> int:
    """Ask via the widget; returns the assistant-bubble count after the answer renders."""
    bubbles = page.locator("#pm-aw-messages .pm-aw-msg.assistant .pm-aw-text")
    before = bubbles.count()
    page.fill("#pm-aw-input", text)
    page.locator('#pm-aw-form button[type="submit"]').click()
    expect(bubbles.last).to_be_visible()
    return before


def _state(page, base: str) -> dict:
    resp = page.request.get(base + "/assistant/state", headers={"Accept": "application/json"})
    assert resp.status == 200, resp.text()
    body = resp.json()
    assert body.get("ok") is True, body
    return body


def _create_reservation(page, base: str, guest_name: str, rate: str = "100") -> int:
    page.goto(base + "/reservations?tab=create")
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", _today())
    page.fill("input[name=check_out]", _tomorrow())
    page.fill('input[name="rate"]', rate)
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    href = page.locator('a[href^="/reservations/"]:not([href$="/reservations/groups"])').first.get_attribute("href")
    return int(href.split("/reservations/")[-1])


def _propose_record_payment(page, base: str, rid: int, amount: int = 10) -> dict:
    """Trigger a record-payment proposal via the assistant page; writes must be on."""
    page.goto(base + "/assistant")
    expect(page.get_by_role("heading", name="Manager Assistant")).to_be_visible()
    page.fill('textarea[name="message"]', f"Record a payment of amount {amount} cash for reservation #{rid}")
    page.get_by_role("button", name="Send message").click()
    expect(page.locator("#assistant-pending-action")).to_be_visible()
    pending = _state(page, base)["pending_action"]
    assert isinstance(pending, dict) and (pending.get("id") or pending.get("action_id")), pending
    return pending


# 1. Open/close on the dashboard; open state survives reload (sessionStorage) --


def test_widget_opens_closes_and_open_state_persists_after_reload(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _dashboard(page, base)
    panel = page.locator(".pm-aw-panel")
    expect(page.locator("#pm-aw-fab")).to_be_visible()
    expect(panel).to_be_hidden()

    _open_widget(page)
    expect(page.locator("#pm-aw-fab")).to_be_hidden()
    expect(page.locator("#pm-aw-input")).to_be_visible()
    assert page.evaluate("sessionStorage.getItem('pm_assistant_widget_open_v1')") == "1"

    page.locator("#pm-aw-close").click()
    expect(panel).to_be_hidden()
    expect(page.locator("#pm-aw-fab")).to_be_visible()
    assert page.evaluate("sessionStorage.getItem('pm_assistant_widget_open_v1')") == "0"

    _open_widget(page)
    page.reload(wait_until="domcontentloaded")
    # Same tab: sessionStorage OPEN_KEY="1" reopens the panel with no FAB click.
    expect(panel).to_be_visible()
    expect(page.locator("#pm-aw-fab")).to_be_hidden()
    expect(page.locator("#pm-aw-input")).to_be_visible()


# 2. Ask from the dashboard widget; answer stays on the dashboard ----------------


def test_widget_ask_from_dashboard_answers_without_navigating(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _dashboard(page, base)
    _open_widget(page)

    _widget_ask(page, _READ_PROMPT)

    expect(page.locator("#pm-aw-messages .pm-aw-msg.user").last).to_contain_text(_READ_PROMPT)
    last_text = page.locator("#pm-aw-messages .pm-aw-msg.assistant .pm-aw-text").last.inner_text().strip()
    assert last_text, "assistant bubble rendered empty"
    assert page.url == base + "/", page.url
    state = _state(page, base)
    answers = [m for m in state["history"] if m.get("role") == "assistant"]
    assert answers and answers[-1]["content"].strip(), state["history"]


# 3. Pending action persists across pages/reload; Disallow in widget clears it ---


def test_widget_pending_action_persists_across_navigation_and_reload_then_disallow(
    e2e_server, page, setup_app, unlock
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_reservation(page, base, "Widget Pending Guest")
    _enable_writes(e2e_server)
    pending = _propose_record_payment(page, base, rid)
    pending_id = str(pending.get("action_id") or pending.get("id"))

    _dashboard(page, base)
    _open_widget(page)
    widget_pending = page.locator(".pm-aw-pending")
    expect(widget_pending.first).to_be_visible()
    expect(page.locator("#pm-aw-messages")).to_contain_text("Proposed action")
    expect(page.locator(".pm-aw-confirm").first).to_be_visible()
    expect(page.locator(".pm-aw-cancel").first).to_be_visible()
    assert widget_pending.first.get_attribute("data-action-id") == pending_id

    page.reload(wait_until="domcontentloaded")
    _ensure_widget_open(page)
    # Durable/session pending survives the reload; same action id still offered.
    expect(page.locator(".pm-aw-pending").first).to_be_visible()
    assert page.locator(".pm-aw-pending").first.get_attribute("data-action-id") == pending_id
    assert _state(page, base)["pending_action"] is not None

    page.locator(".pm-aw-cancel").first.click()  # Disallow
    expect(page.locator(".pm-aw-pending")).to_have_count(0)
    assert _state(page, base)["pending_action"] is None


# 4. Feedback thumbs-down from the widget persists (widget has no comment field) --


def test_widget_feedback_thumbs_down_persisted(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _dashboard(page, base)
    _open_widget(page)
    _widget_ask(page, _READ_PROMPT)

    # Finding (asserted): the widget feedback UI is thumbs-only — there is no
    # note/comment input, unlike the full-page correction form's user_note.
    expect(page.locator('#pm-assistant-widget input[name="user_note"], #pm-assistant-widget textarea[name="user_note"]')).to_have_count(0)

    page.locator('#pm-aw-messages .pm-aw-fb[data-rating="-1"]').last.click()
    expect(page.locator("#pm-aw-messages .pm-aw-feedback").last).to_contain_text("Feedback saved")

    rated = [m for m in _state(page, base)["history"] if m.get("feedback")]
    assert rated and rated[-1]["feedback"]["rating"] == -1, rated

    page.reload(wait_until="domcontentloaded")
    _ensure_widget_open(page)
    expect(page.locator("#pm-aw-messages .pm-aw-feedback").last).to_contain_text("Feedback saved")
    rated_after = [m for m in _state(page, base)["history"] if m.get("feedback")]
    assert rated_after and rated_after[-1]["feedback"]["rating"] == -1, rated_after


# 5. Clear via the widget button empties the thread; reopening stays empty --------


def test_widget_clear_chat_empties_thread_and_reopen_shows_empty(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _dashboard(page, base)
    _open_widget(page)
    _widget_ask(page, _READ_PROMPT)
    assert _state(page, base)["history"], "expected a non-empty thread before clear"

    page.locator("#pm-aw-clear").click()
    expect(page.locator(".pm-aw-empty")).to_be_visible()
    expect(page.locator(".pm-aw-empty")).to_contain_text("Ask me anything")
    expect(page.locator("#pm-aw-messages .pm-aw-msg.assistant")).to_have_count(0)
    cleared = _state(page, base)
    assert cleared["history"] == [] and cleared["pending_action"] is None, cleared

    page.locator("#pm-aw-close").click()
    expect(page.locator(".pm-aw-panel")).to_be_hidden()
    _open_widget(page)
    expect(page.locator(".pm-aw-empty")).to_be_visible()
    expect(page.locator("#pm-aw-messages .pm-aw-msg.assistant")).to_have_count(0)
    assert _state(page, base)["history"] == []


# 6. Mobile 360px: panel fits the viewport and the input/ask flow works ----------


def test_widget_mobile_360_panel_fits_and_ask_works(e2e_server, page, browser, setup_app, unlock, password):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    ctx = browser.new_context(viewport={"width": 360, "height": 800})
    pg = ctx.new_page()
    try:
        _unlock_page(pg, base, password)
        _dashboard(pg, base)
        _open_widget(pg)
        panel = pg.locator(".pm-aw-panel")
        box = panel.bounding_box()
        assert box is not None, "panel has no bounding box at 360px"
        assert box["x"] >= -1, box
        assert box["x"] + box["width"] <= 361, box
        assert box["width"] <= 360, box
        expect(pg.locator("#pm-aw-input")).to_be_enabled()
        _widget_ask(pg, _READ_PROMPT)
        expect(pg.locator("#pm-aw-messages .pm-aw-msg.assistant").last).to_be_visible()
    finally:
        ctx.close()


# 7. Reduced motion: widget opens and answers with animation disabled -------------


def test_widget_reduced_motion_ask_works(e2e_server, page, browser, setup_app, unlock, password):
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
        _dashboard(pg, base)
        _open_widget(pg)
        _widget_ask(pg, _READ_PROMPT)
        text = pg.locator("#pm-aw-messages .pm-aw-msg.assistant .pm-aw-text").last.inner_text().strip()
        assert text, "no answer under reduced motion"
    finally:
        ctx.close()


# 8. Modal keyboard: Allow is a real <button>; focus + Enter activates it ---------
# Finding: the widget modal backdrop is NOT focus-trapped and nothing autofocuses
# it (no trap/Escape/autofocus code in assistant_widget.js) — only native button
# focusability is asserted here, plus Enter activation reaching the confirm route.


def test_widget_pending_allow_keyboard_enter_executes_or_clears(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_reservation(page, base, "Widget Keyboard Guest")
    _enable_writes(e2e_server)
    _propose_record_payment(page, base, rid)

    _dashboard(page, base)
    _open_widget(page)
    allow = page.locator(".pm-aw-confirm").first
    expect(allow).to_be_visible()
    assert (allow.evaluate("el => el.tagName") or "").upper() == "BUTTON"
    backdrop = page.locator(".pm-aw-modal-backdrop").first
    expect(backdrop).to_have_attribute("role", "dialog")

    allow.focus()
    expect(allow).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.locator(".pm-aw-pending")).to_have_count(0)
    state = _state(page, base)
    assert state["pending_action"] is None, state
    assert any(m.get("intent") == "action_confirm" for m in state["history"]), state["history"]


# 9. Locked widget: ask is refused via navigate-to-unlock, with no answer content --


def test_widget_locked_ask_navigates_to_unlock_without_answer(e2e_server, page, browser, setup_app):
    base = e2e_server.base_url
    setup_app("E2E Property")  # property exists; the fresh context below never unlocks
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    pg = ctx.new_page()
    try:
        _dashboard(pg, base)
        _open_widget(pg)
        # Locked /assistant/state (403 unlock_required) leaves the widget empty.
        expect(pg.locator(".pm-aw-empty")).to_be_visible()
        expect(pg.locator("#pm-aw-messages .pm-aw-msg.assistant")).to_have_count(0)

        pg.fill("#pm-aw-input", _READ_PROMPT)
        pg.locator('#pm-aw-form button[type="submit"]').click()

        # Actual widget behavior: the locked ask returns a navigate ui_action
        # which executeActions() follows — no inline error bubble/CTA (finding).
        pg.wait_for_url(lambda url: "/unlock" in url, timeout=15000)
        expect(pg.locator('input[name="password"]')).to_be_visible()

        resp = pg.request.get(base + "/assistant/state", headers={"Accept": "application/json"})
        assert resp.status == 403, resp.text()
        body = resp.json()
        assert body.get("ok") is False and body.get("error") == "unlock_required", body
    finally:
        ctx.close()
