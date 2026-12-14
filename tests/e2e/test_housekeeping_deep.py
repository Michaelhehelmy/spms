"""tests/e2e/test_housekeeping_deep.py — housekeeping deep flows (app issue #42).

Covers beyond test_housekeeping.py / test_housekeeping_blocks.py: status
transitions, task edit, status filtering, overlapping blocks, checkout task
creation + generate, and locked-session behaviour.

Actual-behaviour notes (verified against routes/services):
- The task edit form has no room field; editing cannot change a task's room.
- The tasks filter form exposes status only (no room filter); room is per-row.
- create_room_block performs no overlap check, so overlapping blocks coexist.
- Task status/create/edit/generate routes are unlock-gated with
  require_unlocked_form, same as block routes.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from playwright.sync_api import expect


def _create_task(page, base, *, room_index=0, assignee, notes, task_type="cleaning", priority="normal"):
    page.goto(base + "/housekeeping")
    page.locator('details summary:has-text("Create task")').click()
    form = page.locator('form[action="/housekeeping/tasks/create"]')
    form.locator('select[name="room_id"]').select_option(index=room_index)
    form.locator('input[name="task_type"]').fill(task_type)
    form.locator('select[name="priority"]').select_option(priority)
    form.locator('input[name="assignee"]').fill(assignee)
    form.locator('textarea[name="notes"]').fill(notes)
    form.get_by_role("button", name="Create task", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Housekeeping task created").first).to_be_visible()


def _task_row(page, marker):
    return page.locator("tr", has_text=marker).first


def _set_task_status(page, marker, status):
    row = _task_row(page, marker)
    form = row.locator('form[action$="/status"]')
    form.locator('select[name="status"]').select_option(status)
    form.get_by_role("button", name="Update status", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Task updated").first).to_be_visible()


def _create_block(page, base, password, *, room_index, start_date, end_date, reason):
    page.goto(base + "/housekeeping")
    page.get_by_text("Create room block").click()
    form = page.locator('form[action="/housekeeping/blocks/create"]')
    form.locator('select[name="room_id"]').select_option(index=room_index)
    form.locator('input[name="start_date"]').fill(start_date)
    form.locator('input[name="end_date"]').fill(end_date)
    form.locator('input[name="reason"]').fill(reason)
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Create block", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Room block created").first).to_be_visible()


def _create_and_open_reservation(page, base, guest_name):
    page.goto(base + "/reservations?tab=create")
    page.fill('input[name="guest_name"]', guest_name)
    page.select_option("select[name=room_id]", index=0)
    page.fill("input[name=check_in]", datetime.now().strftime("%Y-%m-%d"))
    page.fill("input[name=check_out]", (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d"))
    page.fill('input[name="rate"]', "100")
    page.get_by_role("button", name="Create reservation", exact=True).click()
    page.wait_for_url(lambda url: "/reservations" in url)
    page.wait_for_load_state("networkidle", timeout=15000)
    link = page.locator('a[href^="/reservations/"]:not([href$="/reservations/groups"])').first
    href = link.get_attribute("href") or ""
    rid = href.rsplit("/", 1)[-1]
    link.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    return rid


def test_housekeeping_task_status_transitions_pending_in_progress_done(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_task(page, base, assignee="E2E HK Transition", notes="transition notes")
    row = _task_row(page, "E2E HK Transition")
    expect(row.locator("td").nth(3)).to_have_text("pending")
    _set_task_status(page, "E2E HK Transition", "in_progress")
    row = _task_row(page, "E2E HK Transition")
    expect(row.locator("td").nth(3)).to_have_text("in_progress")
    expect(row).to_contain_text("Room: Dirty")
    _set_task_status(page, "E2E HK Transition", "done")
    row = _task_row(page, "E2E HK Transition")
    expect(row.locator("td").nth(3)).to_have_text("done")
    expect(row).to_contain_text("Room: Clean")


def test_housekeeping_task_edit_updates_notes_and_assignee(e2e_server, page, setup_app, unlock):
    # The edit form exposes type/priority/assignee/due/reservation/notes only:
    # there is no room field, so the room is asserted unchanged after editing.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_task(page, base, assignee="E2E HK Before", notes="before notes")
    room_before = _task_row(page, "E2E HK Before").locator("td").nth(1).inner_text().strip()
    row = _task_row(page, "E2E HK Before")
    row.locator("summary", has_text="Edit details").click()
    form = row.locator('form[action$="/edit"]')
    form.locator('input[name="task_type"]').fill("deep_cleaning")
    form.locator('select[name="priority"]').select_option("urgent")
    form.locator('input[name="assignee"]').fill("E2E HK After")
    form.locator('textarea[name="notes"]').fill("after notes edited")
    form.get_by_role("button", name="Save details", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Task details updated").first).to_be_visible()
    row = _task_row(page, "E2E HK After")
    expect(row.locator("td").nth(2)).to_have_text("deep_cleaning")
    expect(row.locator("td").nth(4)).to_have_text("urgent")
    expect(row.locator("td").nth(5)).to_have_text("E2E HK After")
    expect(row.locator("td").nth(7)).to_contain_text("after notes edited")
    assert row.locator("td").nth(1).inner_text().strip() == room_before


def test_housekeeping_tasks_filter_by_status(e2e_server, page, setup_app, unlock):
    # Filter form exposes status only (no room parameter in the route);
    # each row still shows its room number, asserted below.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_task(page, base, room_index=0, assignee="E2E HK Filter Pending", notes="pending one")
    _create_task(page, base, room_index=1, assignee="E2E HK Filter Done", notes="done one")
    _set_task_status(page, "E2E HK Filter Done", "done")
    page.goto(base + "/housekeeping")
    filter_form = page.locator('form[method="get"]').filter(has=page.locator('select[name="status"]')).first
    filter_form.locator('select[name="status"]').select_option("pending")
    filter_form.get_by_role("button", name="Filter", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("E2E HK Filter Pending").first).to_be_visible()
    expect(page.get_by_text("E2E HK Filter Done")).to_have_count(0)
    expect(_task_row(page, "E2E HK Filter Pending")).to_contain_text("101")
    filter_form = page.locator('form[method="get"]').filter(has=page.locator('select[name="status"]')).first
    filter_form.locator('select[name="status"]').select_option("done")
    filter_form.get_by_role("button", name="Filter", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("E2E HK Filter Done").first).to_be_visible()
    expect(page.get_by_text("E2E HK Filter Pending")).to_have_count(0)
    expect(_task_row(page, "E2E HK Filter Done")).to_contain_text("102")


def test_housekeeping_overlapping_block_current_behavior(e2e_server, page, setup_app, unlock, password):
    # Current behaviour: create_room_block inserts without any overlap check
    # (overlap is only consulted for reservation availability), so a second
    # overlapping active block for the same room is created, not rejected.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    today = datetime.now()
    _create_block(
        page,
        base,
        password,
        room_index=0,
        start_date=today.strftime("%Y-%m-%d"),
        end_date=(today + timedelta(days=2)).strftime("%Y-%m-%d"),
        reason="E2E Overlap First",
    )
    _create_block(
        page,
        base,
        password,
        room_index=0,
        start_date=(today + timedelta(days=1)).strftime("%Y-%m-%d"),
        end_date=(today + timedelta(days=3)).strftime("%Y-%m-%d"),
        reason="E2E Overlap Second",
    )
    first_row = page.locator("tr", has_text="E2E Overlap First").first
    second_row = page.locator("tr", has_text="E2E Overlap Second").first
    expect(first_row).to_contain_text("active")
    expect(second_row).to_contain_text("active")


def test_housekeeping_checkout_creates_task_for_room_and_generate_keeps_it(e2e_server, page, setup_app, unlock):
    # Checkout itself auto-creates the cleaning task (notes "Auto-created
    # after checkout (reservation #N)"); Generate then skips rooms that
    # already have an open task instead of duplicating it.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_and_open_reservation(page, base, "E2E Checkout Guest")
    page.get_by_role("button", name="Check in", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked in").first).to_be_visible()
    page.get_by_role("button", name="Check out", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Checked out").first).to_be_visible()
    page.goto(base + "/housekeeping")
    row = page.locator("tr", has_text="Auto-created after checkout").first
    expect(row).to_be_visible()
    expect(row).to_contain_text("101")
    expect(row).to_contain_text("cleaning")
    expect(row).to_contain_text("pending")
    expect(row).to_contain_text(f"Res #{rid}")
    expect(row).to_contain_text("Room: Dirty")
    page.get_by_role("button", name="Generate tasks for dirty rooms", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text(re.compile(r"Generated \d+ task\(s\) for dirty rooms")).first).to_be_visible()
    expect(page.locator("tr", has_text="Auto-created after checkout")).to_have_count(1)


def test_housekeeping_locked_session_task_status_blocked(e2e_server, page, setup_app, unlock):
    # Task mutations are unlock-gated (same as block create/resolve): a
    # locked session is redirected to /unlock and the status is unchanged.
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_task(page, base, assignee="E2E HK Locked", notes="locked notes")
    page.get_by_role("button", name=re.compile(r"Lock session")).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Unlock protected actions").first).to_be_visible()
    page.goto(base + "/housekeeping")
    _row = _task_row(page, "E2E HK Locked")
    _form = _row.locator('form[action$="/status"]')
    _form.locator('select[name="status"]').select_option("in_progress")
    _form.get_by_role("button", name="Update status", exact=True).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert "/unlock" in page.url
    unlock()
    page.goto(base + "/housekeeping")
    expect(_task_row(page, "E2E HK Locked").locator("td").nth(3)).to_have_text("pending")
