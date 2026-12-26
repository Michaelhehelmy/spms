"""tests/e2e/test_assistant_proposals_e2e.py — assistant write proposals E2E.

The proposal factory is wired: ``assistant.runtime.chat`` calls
``engine._maybe_propose_action`` when ``assistant_writes_enabled`` is truthy,
``/assistant/ask`` persists ``proposed_action`` via ``set_pending_action`` and
renders the Allow/Disallow modal (``assistant/_messages.html``), and
``POST /assistant/action/confirm|cancel`` execute/cancel it
(``PENDING_ACTION_TTL_SECONDS=600``). Unlike ``test_assistant_deep.py`` (which
used fabricated IDs because the factory had no caller), these tests trigger
real proposals with imperative phrasings that match the actual parsers:

- ``engine._extract_write_args``: amount needs an explicit word
  (``amount|price|total|sum``) before the number, so never a bare
  ``payment of 50``; item needs ``<item|product|sku|barcode|code> <value>``
  (a bare item *name* after ``add`` is captured only as ``item_name`` when no
  sku/barcode token matched first); activity needs a literal
  ``activity #<id>``; walk-in needs explicit item id + ``price`` (execution
  rejects price-less walk-in items) + a payment method word.
- ``runtime._ui_guidance`` intercepts ``add/create ... reservation`` before
  the proposal factory, so POS-to-folio uses ``charge`` (also a proposal
  gate verb) and create-reservation uses ``book``.
- Confidence gate in ``chat``: walk-in phrasing includes the scored cue
  ``walk-in sales`` and create-reservation includes ``guest #<id>``
  (strong slot) so the low-confidence capabilities branch is not taken.

Writes are enabled per test via a services subprocess snippet (same env
pattern as conftest seed fixtures), also pinning
``assistant_smart_enabled=false`` (seeded default is already ``false``).
Known gaps asserted as correct behaviour (see report): writes-OFF answers do
not currently say writes are disabled (``chat`` only calls the factory when
writes are ON), and the missing-reservation needs-info path returns no
``data.write_draft``, so the route slot-fill cannot complete test 9 yet.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from playwright.sync_api import expect

from tests.e2e.conftest import ROOT, SERVER_ENV, TEST_PASSWORD

_POST_JS = """async ([url, fields]) => {
  const csrfEl = document.getElementById('csrf-global');
  const fd = new FormData();
  fd.append('csrf', csrfEl ? csrfEl.value : '');
  for (const [k, v] of Object.entries(fields || {})) fd.append(k, String(v));
  const r = await fetch(url, {method: 'POST', body: fd, credentials: 'same-origin',
    headers: {'Accept': 'application/json', 'X-Requested-With': 'assistant-widget'}});
  const text = await r.text();
  let parsed = null;
  try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
  return {status: r.status, json: parsed, text: text.slice(0, 2000)};
}"""

_GET_JS = """async (url) => {
  const r = await fetch(url, {credentials: 'same-origin',
    headers: {'Accept': 'application/json', 'X-Requested-With': 'assistant-widget'}});
  const text = await r.text();
  let parsed = null;
  try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
  return {status: r.status, json: parsed, text: text.slice(0, 2000)};
}"""

BARCODE_COLA = "8907002"
BARCODE_SLOT_COLA = "8907009"


def _run_services(e2e_server, code: str) -> str:
    env = {**os.environ, **SERVER_ENV, "PM_DATA_DIR": str(e2e_server.data_dir)}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT, env=env
    )
    lines = out.stdout.strip().splitlines()
    return lines[-1].strip() if lines else ""


def _set_writes(e2e_server, enabled: bool) -> None:
    """Enable/disable assistant writes (+ deterministic smart OFF) via services."""
    value = "true" if enabled else "false"
    _run_services(
        e2e_server,
        "from app_core import services\n"
        f"services.set_setting('assistant_writes_enabled', {value!r})\n"
        "services.set_setting('assistant_smart_enabled', 'false')\n",
    )


def _setup_and_unlock(page, setup_app, unlock) -> None:
    setup_app("E2E Property")
    unlock()


def _open_assistant(page, base: str, e2e_server, *, writes_enabled: bool = True) -> str:
    _set_writes(e2e_server, writes_enabled)
    page.goto(base + "/assistant")
    expect(page.get_by_role("heading", name="Manager Assistant")).to_be_visible()
    if writes_enabled:
        expect(page.locator("#assistant-writes-toggle")).to_be_checked()
    else:
        expect(page.locator("#assistant-writes-toggle")).not_to_be_checked()
    return base


def _csrf(page) -> str:
    return page.locator("#csrf-global").input_value()


def _ask(page, base: str, message: str, _retry: bool = True) -> dict:
    resp = page.request.post(
        base + "/assistant/ask",
        form={"message": message, "csrf": _csrf(page)},
        headers={"Accept": "application/json"},
    )
    assert resp.status == 200, resp.text()
    body = resp.json()
    assert isinstance(body, dict), body
    if _retry and "answer" not in body and "history" in body:
        # The POST was redirected to the assistant page (transient race);
        # retry once before letting the caller fail with the state payload.
        return _ask(page, base, message, _retry=False)
    return body


def _post_fetch(page, url: str, fields: dict | None = None) -> dict:
    result = page.evaluate(_POST_JS, [url, fields or {}])
    assert result["status"] < 500, result
    assert isinstance(result["json"], dict), result
    return result


def _get_fetch(page, url: str) -> dict:
    result = page.evaluate(_GET_JS, url)
    assert isinstance(result["json"], dict), result
    return result


def _state(page, base: str) -> dict:
    result = _get_fetch(page, base + "/assistant/state")
    assert result["status"] == 200, result
    assert result["json"]["ok"] is True, result["json"]
    return result["json"]


def _date(offset: int) -> str:
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


def _create_and_open_reservation(page, base: str, guest_name: str) -> int:
    """Minimal create-reservation UI helper (pattern from test_reservations_lifecycle)."""
    page.goto(base + "/reservations?tab=create")
    expect(page.get_by_role("button", name="Create reservation")).to_be_visible()
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", _date(0))
    page.fill("input[name=check_out]", _date(1))
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation").click()
    page.wait_for_url(lambda u: "/reservations" in u)
    page.wait_for_load_state("networkidle", timeout=15000)
    page.goto(f"{base}/reservations?tab=list&q={quote_plus(guest_name)}")
    page.wait_for_load_state("networkidle", timeout=15000)
    row = page.locator("tr", has_text=guest_name).first
    expect(row).to_be_visible()
    link = row.locator('a[href^="/reservations/"]').first
    href = link.get_attribute("href")
    assert href, "reservation row link missing href"
    rid = int(href.rsplit("/", 1)[-1])
    link.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name=re.compile(rf"Reservation #{rid}\b"))).to_be_visible()
    return rid


def _open_reservation_detail(page, base: str, rid: int) -> None:
    page.goto(f"{base}/reservations/{rid}")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name=re.compile(rf"Reservation #{rid}\b"))).to_be_visible()


def _balance_due(page) -> float:
    text = (
        page.locator("xpath=//th[normalize-space()='Balance due']/following-sibling::td//strong")
        .first.inner_text()
        .replace(",", "")
        .strip()
    )
    return float(text)


def _seed_activity(e2e_server, name: str) -> int:
    code = (
        "from app_core import services\n"
        f"aid = services.create_activity({name!r}, description='Guided hike', "
        "category='Trip', unit_price=25.0, active=1)\n"
        "print(aid)\n"
    )
    return int(_run_services(e2e_server, code))


def _first_room_id(e2e_server) -> int:
    code = "from app_core import services\nprint(services.get_all_rooms()[0]['id'])\n"
    return int(_run_services(e2e_server, code))


def _stock_qty(e2e_server, item_id: int) -> float:
    code = f"from app_core import services\nprint(services.get_inventory_item({item_id})['stock_qty'])\n"
    return float(_run_services(e2e_server, code))


def _assert_proposal(page, base: str, body: dict, action_type: str) -> str:
    proposed = body.get("proposed_action") or body.get("pending_action")
    assert isinstance(proposed, dict), body
    assert body.get("source") == "action_proposal" or proposed, body
    assert (proposed.get("action_type") or proposed.get("type")) == action_type, proposed
    action_id = str(proposed.get("action_id") or proposed.get("id") or "")
    assert action_id, proposed
    # Persistence is done by the ask request; poll briefly so a slow write
    # cannot race the state read.
    deadline = time.time() + 15
    state: dict = {}
    pending = None
    while time.time() < deadline:
        state = _state(page, base)
        pending = state.get("pending_action")
        if isinstance(pending, dict) and str(pending.get("action_id") or pending.get("id")) == action_id:
            break
        time.sleep(0.5)
    assert isinstance(pending, dict), state
    assert str(pending.get("action_id") or pending.get("id")) == action_id, pending
    page.goto(base + "/assistant")
    modal = page.locator("#assistant-pending-action")
    expect(modal).to_be_visible()
    expect(modal).to_contain_text("Proposed action")
    return action_id


def _allow_via_ui(page, base: str, password: str = TEST_PASSWORD) -> dict:
    """Click the real Allow button in the /assistant pending-action modal."""
    page.goto(base + "/assistant")
    modal = page.locator("#assistant-pending-action")
    expect(modal).to_be_visible()
    pw = modal.locator('input[name="password"]')
    if pw.count() > 0:
        pw.first.fill(password)
    modal.get_by_role("button", name="Allow", exact=True).click()
    expect(page.locator("#assistant-pending-action")).to_have_count(0, timeout=15000)
    page.wait_for_timeout(500)
    state = _state(page, base)
    assert state["pending_action"] is None, state
    results = [m for m in state["history"] if isinstance(m.get("action_result"), dict)]
    if not results:
        page.wait_for_timeout(1000)
        state = _state(page, base)
        results = [m for m in state["history"] if isinstance(m.get("action_result"), dict)]
    assert results, state["history"]
    assert results[-1]["action_result"].get("ok") is True, results[-1]["action_result"]
    return state


def _confirm_fetch(page, action_id: str, password: str = TEST_PASSWORD) -> dict:
    result = _post_fetch(
        page, "/assistant/action/confirm", {"action_id": action_id, "widget": "1", "password": password}
    )
    assert result["status"] == 200, result
    return result["json"]


# 1. record_payment proposal -> Allow -> balance decreased --------------------


def test_record_payment_proposal_allow_decreases_balance(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    rid = _create_and_open_reservation(page, base, "Proposal Payment Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    body = _ask(page, base, f"record payment amount 50 cash for reservation #{rid}")
    _assert_proposal(page, base, body, "propose_record_payment")
    _allow_via_ui(page, base, password)

    _open_reservation_detail(page, base, rid)
    assert abs(_balance_due(page) - (balance_before - 50.0)) <= 0.01


# 2. add_pos_item proposal -> Allow -> folio charge ----------------------------


def test_add_pos_item_proposal_allow_posts_to_folio(
    e2e_server, page, setup_app, unlock, password, seed_inventory
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    seed_inventory("Proposal Cola", selling_price=12.5, stock_qty=5, barcode=BARCODE_COLA)
    rid = _create_and_open_reservation(page, base, "Proposal Pos Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    body = _ask(page, base, f"charge barcode {BARCODE_COLA} item quantity 1 to reservation #{rid}")
    _assert_proposal(page, base, body, "propose_add_pos_item")
    _allow_via_ui(page, base, password)

    _open_reservation_detail(page, base, rid)
    row = page.locator("tr", has_text="Proposal Cola").first
    expect(row).to_be_visible()
    assert _balance_due(page) > balance_before


# 3. complete_walkin_sale proposal -> Allow -> POS history + stock -------------


def test_complete_walkin_sale_proposal_allow_updates_history_and_stock(
    e2e_server, page, setup_app, unlock, password, seed_inventory
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    item_id = seed_inventory("Proposal Walkin Snack", selling_price=9.99, stock_qty=5)
    stock_before = _stock_qty(e2e_server, item_id)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    message = (
        f"for walk-in sales complete a walk-in sale item {item_id} "
        "quantity 1 price 9.99 paid cash"
    )
    body = _ask(page, base, message)
    _assert_proposal(page, base, body, "propose_complete_walkin_sale")
    _allow_via_ui(page, base, password)

    page.goto(base + "/pos?tab=history")
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_role("heading", name="Recent walk-in POS lines (no reservation)")).to_be_visible()
    expect(page.locator("tr", has_text="Proposal Walkin Snack").first).to_be_visible()
    assert _stock_qty(e2e_server, item_id) == stock_before - 1


# 4. create_reservation proposal -> Allow -> reservation exists ----------------


def test_create_reservation_proposal_allow_creates_reservation(
    e2e_server, page, setup_app, unlock, password, seed_guest
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    guest_name = "Assistant Proposal Guest"
    guest_id = seed_guest(guest_name)
    room_id = _first_room_id(e2e_server)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    message = (
        f"book a reservation guest #{guest_id} room {room_id} amount 80 "
        f"from {_date(30)} to {_date(31)} for {guest_name}"
    )
    body = _ask(page, base, message)
    _assert_proposal(page, base, body, "propose_create_reservation")
    _allow_via_ui(page, base, password)

    page.goto(f"{base}/reservations?tab=list&q={quote_plus(guest_name)}")
    page.wait_for_load_state("networkidle", timeout=15000)
    row = page.locator("tr", has_text=guest_name).first
    expect(row).to_be_visible()
    href = row.locator('a[href^="/reservations/"]').first.get_attribute("href")
    assert href, "created reservation row link missing href"
    _open_reservation_detail(page, base, int(href.rsplit("/", 1)[-1]))


# 5. book_activity proposal -> Allow -> folio line -----------------------------


def test_book_activity_proposal_allow_posts_to_folio(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    activity_name = "Proposal Desert Hike"
    activity_id = _seed_activity(e2e_server, activity_name)
    rid = _create_and_open_reservation(page, base, "Proposal Activity Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    body = _ask(page, base, f"book activity #{activity_id} for reservation #{rid}")
    _assert_proposal(page, base, body, "propose_book_activity")
    _allow_via_ui(page, base, password)

    _open_reservation_detail(page, base, rid)
    row = page.locator("tr", has_text=activity_name).first
    expect(row).to_be_visible()
    expect(row).to_contain_text("Activity/Trip")
    assert _balance_due(page) > balance_before


# 6. Disallow -> pending cleared, balance unchanged ----------------------------


def test_disallow_clears_pending_and_balance_unchanged(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    rid = _create_and_open_reservation(page, base, "Proposal Disallow Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    body = _ask(page, base, f"record payment amount 25 cash for reservation #{rid}")
    _assert_proposal(page, base, body, "propose_record_payment")

    page.goto(base + "/assistant")
    modal = page.locator("#assistant-pending-action")
    expect(modal).to_be_visible()
    modal.get_by_role("button", name="Disallow", exact=True).click()
    expect(page.locator("#assistant-pending-action")).to_have_count(0)
    state = _state(page, base)
    assert state["pending_action"] is None, state

    _open_reservation_detail(page, base, rid)
    assert abs(_balance_due(page) - balance_before) <= 0.01


# 7. Double-Allow -> second confirm graceful, no double payment ---------------


def test_double_allow_second_confirm_graceful_no_double_payment(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    rid = _create_and_open_reservation(page, base, "Proposal Double Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    body = _ask(page, base, f"record payment amount 50 cash for reservation #{rid}")
    action_id = _assert_proposal(page, base, body, "propose_record_payment")

    first = _confirm_fetch(page, action_id, password)
    assert first["ok"] is True, first
    state = _state(page, base)
    assert state["pending_action"] is None, state

    _open_reservation_detail(page, base, rid)
    assert abs(_balance_due(page) - (balance_before - 50.0)) <= 0.01

    page.goto(base + "/assistant")
    second = _confirm_fetch(page, action_id, password)
    assert second["ok"] is False, second
    assert "No pending assistant action" in second["error"], second

    _open_reservation_detail(page, base, rid)
    assert abs(_balance_due(page) - (balance_before - 50.0)) <= 0.01


# 8. Writes OFF imperative -> no proposal / no pending -------------------------
# Correct behaviour: the answer states writes are disabled. Currently
# runtime.chat only calls the proposal factory when writes are ON, so the
# reply falls through to a read intent and never mentions the toggle.


def test_writes_off_imperative_no_proposal(
    e2e_server, page, setup_app, unlock, password
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    rid = _create_and_open_reservation(page, base, "Proposal WritesOff Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=False)
    body = _ask(page, base, f"record payment amount 50 cash for reservation #{rid}")
    assert not body.get("proposed_action"), body
    assert not body.get("pending_action"), body
    assert "disabled" in str(body.get("answer") or "").lower(), body
    state = _state(page, base)
    assert state["pending_action"] is None, state
    assert state["writes_enabled"] is False, state

    _open_reservation_detail(page, base, rid)
    assert abs(_balance_due(page) - balance_before) <= 0.01


# 9. Multi-turn slot fill: missing reservation -> follow-up -> proposal --------
# Correct behaviour: the route persists a write draft from the needs-info
# reply and merges ``reservation_id=<id>``. Currently the engine's
# missing-reservation return carries no ``data.write_draft`` (only the
# validation-failed path does), so the follow-up cannot complete the draft.


def test_multi_turn_slot_fill_reservation_id_then_allow(
    e2e_server, page, setup_app, unlock, password, seed_guest, seed_inventory
):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    seed_inventory("Proposal Slot Cola", selling_price=12.5, stock_qty=5, barcode=BARCODE_SLOT_COLA)
    guest_id = seed_guest("Slot Fill Guest")
    rid = _create_and_open_reservation(page, base, "Proposal Slot Guest")
    balance_before = _balance_due(page)

    _open_assistant(page, base, e2e_server, writes_enabled=True)
    first = _ask(
        page,
        base,
        f"charge barcode {BARCODE_SLOT_COLA} item quantity 1 to reservation guest #{guest_id}",
    )
    assert not first.get("proposed_action"), first
    assert "reservation" in str(first.get("answer") or "").lower(), first
    state = _state(page, base)
    assert state["pending_action"] is None, state

    body = _ask(page, base, f"reservation_id={rid}")
    _assert_proposal(page, base, body, "propose_add_pos_item")
    _allow_via_ui(page, base, password)

    _open_reservation_detail(page, base, rid)
    expect(page.locator("tr", has_text="Proposal Slot Cola").first).to_be_visible()
    assert _balance_due(page) > balance_before


# 10. Proposal while locked: fresh context -> unlock required ------------------


def test_proposal_while_locked_unlock_required(e2e_server, page, browser, setup_app, unlock):
    base = e2e_server.base_url
    _setup_and_unlock(page, setup_app, unlock)
    _set_writes(e2e_server, True)

    ctx2 = browser.new_context()
    locked_page = ctx2.new_page()
    try:
        locked_page.goto(base + "/unlock")
        expect(locked_page.get_by_role("heading", name="Unlock protected actions")).to_be_visible()
        result = _post_fetch(
            locked_page,
            "/assistant/ask",
            {"message": "record payment amount 50 cash for reservation #1", "widget": "1"},
        )
        assert result["status"] == 200, result
        body = result["json"]
        assert body["ok"] is False, body
        assert "Unlock required" in body["error"], body
        assert not body.get("proposed_action"), body
        assert not body.get("pending_action"), body

        state = _get_fetch(locked_page, "/assistant/state")
        assert state["status"] == 403, state
        assert state["json"]["ok"] is False, state
        assert state["json"]["error"] == "unlock_required", state
    finally:
        ctx2.close()
