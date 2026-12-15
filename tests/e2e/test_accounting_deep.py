"""tests/e2e/test_accounting_deep.py — deeper accounting flows (app issue #42).

New coverage beyond test_accounting_reports.py: shift close with counted
cash/variance, cash_in/cash_out movement totals, night-audit re-run, void
with wrong password, double-void rejection, ledger rows (see note in that
test: the accounting route/template expose no ledger filter, so unsupported
filter params are asserted to be ignored), and overpayment behaviour.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect


def _set_setting(e2e_server, key, value):
    root = Path(__file__).resolve().parents[2]
    code = f"from app_core import services\nservices.set_setting({key!r}, {value!r})\n"
    env = {
        **os.environ,
        "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x" * 48,
        "PYTHONPATH": f"{root / 'src'}{os.pathsep}{root}",
        "PM_DATA_DIR": str(e2e_server.data_dir),
    }
    subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=root, env=env)


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")


def _record_expense(page, base, param: str, amount: str) -> None:
    page.goto(base + "/accounting?tab=expenses")
    page.fill('input[name="param"]', param)
    page.fill('input[name="amount"]', amount)
    page.select_option('select[name="cat_id"]', index=0)
    page.get_by_role("button", name="Record expense").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Expense recorded")).to_be_visible()


def _create_reservation(page, base, guest_name: str, rate: str = "100") -> int:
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


def _open_shift(page, e2e_server, base, name: str, opening_float: str) -> int:
    # Shifts are owner-enabled; opening happens via the forced post-unlock
    # modal, not from the accounting tab.
    _set_setting(e2e_server, "cash_shifts_enabled", "true")
    page.goto(base + "/")
    modal = page.locator("#shift-open-modal")
    expect(modal).to_be_visible()
    modal.locator('input[name="name"]').fill(name)
    modal.locator('input[name="opening_float"]').fill(opening_float)
    modal.get_by_role("button", name="Open shift & continue").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Cash shift opened")).to_be_visible()
    page.goto(base + "/accounting?tab=shifts")
    expect(page.get_by_role("button", name="Record movement")).to_be_visible()
    action = page.locator('form[action$="/movement"]').first.get_attribute("action")
    return int(action.split("/")[3])


def _record_movement(page, movement_type: str, amount: str) -> None:
    form = page.locator('form[action$="/movement"]').first
    form.locator('select[name="movement_type"]').select_option(movement_type)
    form.locator('input[name="amount"]').fill(amount)
    form.get_by_role("button", name="Record movement").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Cash movement recorded").first).to_be_visible()


def _ledger_row_count(page, base, suffix: str = "") -> int:
    page.goto(base + "/accounting?tab=ledger" + suffix, wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="Recent ledger")).to_be_visible()
    return page.locator("table tr").count() - 1  # header row


def test_shift_close_with_counted_cash_shows_expected_and_variance(
    e2e_server, page, setup_app, unlock
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _open_shift(page, e2e_server, base, "Deep Close Shift", "100.00")
    _record_movement(page, "cash_in", "50.00")

    # Close form lives in a collapsed <details>; expand it first.
    page.locator("summary", has_text="Close shift").click()
    close_form = page.locator('form[action$="/close"]')
    close_form.locator('input[name="counted_cash"]').fill("140.00")
    close_form.get_by_role("button", name="Close shift").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Cash shift closed")).to_be_visible()

    # expected = opening float 100 + cash_in 50 = 150; variance = 140 - 150 = -10.
    body = page.locator("body").inner_text()
    assert "closed" in body
    assert "150.00" in body
    assert "140.00" in body
    assert re.search(r"Variance\s+-10\.00", body)
    expect(page.get_by_text(re.compile(r"Shift reconciliation details"))).to_be_visible()


def test_shift_movements_in_and_out_reflected_in_totals(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _open_shift(page, e2e_server, base, "Deep Movements Shift", "200.00")
    _record_movement(page, "cash_in", "50.00")
    _record_movement(page, "cash_out", "30.00")

    # cash_out is stored negated (-30), so movements total +20 and
    # reconciled expected = 200 + 20 = 220.
    body = page.locator("body").inner_text()
    assert "cash_in" in body
    assert "cash_out" in body
    assert "-30.00" in body
    assert "Movements total 20.00" in body
    assert "Reconciled expected 220.00" in body
    expect(page.get_by_text(re.compile(r"Reconciled expected\s+220\.00")).first).to_be_visible()


def test_night_audit_rerun_no_error_and_no_new_ledger_entries(
    e2e_server, page, setup_app, unlock, seed_expense_category
):
    """Actual behaviour: run_night_audit() always inserts a new snapshot row
    (no dedupe on business_date) and posts no ledger entries, so a re-run
    succeeds, adds a second audit row, and leaves the ledger unchanged."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_expense_category("E2E Expense")
    _record_expense(page, base, "Deep Night Audit Ledger", "9.00")
    ledger_before = _ledger_row_count(page, base)
    assert ledger_before >= 1

    page.goto(base + "/accounting?tab=night_audit")
    form = page.locator('form[action="/accounting/night-audit/run"]')
    for _ in range(2):
        form.locator('input[name="business_date"]').fill(_today())
        form.get_by_role("button", name="Run & record snapshot").click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text("Night audit snapshot recorded (advisory)")).to_be_visible()
        form = page.locator('form[action="/accounting/night-audit/run"]')

    # Two runs for the same business date -> two completed snapshot rows.
    assert page.locator("table tr").count() - 1 == 2
    expect(page.get_by_text("completed").first).to_be_visible()

    # Ledger untouched by the audit runs.
    assert _ledger_row_count(page, base) == ledger_before


def test_void_expense_wrong_password_rejected_expense_remains(
    e2e_server, page, setup_app, unlock, seed_expense_category
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_expense_category("E2E Expense")
    _record_expense(page, base, "Deep Void WrongPw", "11.00")

    form = page.locator('form[action^="/accounting/expense/"][action$="/void"]').first
    form.locator('input[name="password"]').fill("definitely-wrong")
    form.get_by_role("button", name="Void").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Invalid super password.")).to_be_visible()
    expect(page.get_by_text("Expense voided")).to_have_count(0)
    expect(page.get_by_text("Deep Void WrongPw")).to_be_visible()


def test_void_already_voided_expense_rejected(
    e2e_server, page, setup_app, unlock, seed_expense_category, password
):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_expense_category("E2E Expense")
    _record_expense(page, base, "Deep Double Void", "13.00")

    form = page.locator('form[action^="/accounting/expense/"][action$="/void"]').first
    action = form.get_attribute("action")  # /accounting/expense/{id}/void
    csrf = page.locator("#csrf-global").input_value()
    form.locator('input[name="password"]').fill(password)
    form.get_by_role("button", name="Void").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Expense voided").first).to_be_visible()
    expect(page.get_by_text("Deep Double Void")).to_have_count(0)

    # The voided row no longer renders a form, so resubmit the same void
    # action through a real browser form post to surface the flash.
    page.evaluate(
        """([action, csrf, password]) => {
            const form = document.createElement("form");
            form.method = "post";
            form.action = action;
            for (const [name, value] of [["csrf", csrf], ["password", password]]) {
                const input = document.createElement("input");
                input.type = "hidden";
                input.name = name;
                input.value = value;
                form.appendChild(input);
            }
            document.body.appendChild(form);
            form.submit();
        }""",
        [action, csrf, password],
    )
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Expense not found or already voided.")).to_be_visible()
    expect(page.get_by_text("Expense voided")).to_have_count(0)
    expect(page.get_by_text("Deep Double Void")).to_have_count(0)


def test_ledger_ignores_unsupported_filter_params_shows_recent_rows(
    e2e_server, page, setup_app, unlock, seed_expense_category
):
    """Actual behaviour: GET /accounting only accepts tab/shift_id and the
    ledger template has no filter form, so date/category query params do
    not narrow the recent-ledger rows (get_recent_ledger(100), unfiltered)."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    seed_expense_category("E2E Expense")
    _record_expense(page, base, "Deep Ledger Expense", "21.00")
    _create_reservation(page, base, "Ledger Guest")

    count_before = _ledger_row_count(page, base)
    body = page.locator("body").inner_text()
    assert "Expense: Deep Ledger Expense" in body
    assert "Accommodation" in body

    count_after = _ledger_row_count(
        page, base, "&start=2000-01-01&end=2000-01-02&category=Accommodation"
    )
    assert count_after == count_before
    expect(page.get_by_text("Expense: Deep Ledger Expense")).to_be_visible()


def test_payment_exceeding_reservation_balance_accepted_not_clamped(
    e2e_server, page, setup_app, unlock
):
    """Actual behaviour: _record_payment_tx() only validates a positive
    amount and an active reservation — there is no balance cap/clamp, so a
    payment far above the balance is recorded in full."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_reservation(page, base, "Deep Overpay Guest", rate="100")

    # Recorded from the reservation side (accounting no longer has a manual
    # payment form); same recording path + flash.
    page.goto(f"{base}/reservations/{rid}")
    page.fill('#pay_amount', "9999.00")
    page.get_by_role("button", name="Record payment").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Payment recorded").first).to_be_visible()

    page.goto(f"{base}/reservations/{rid}")
    expect(page.get_by_text("Net paid: 9999.00 (deposits 0.00, refunds 0.00)")).to_be_visible()
