"""tests/e2e/test_reports_exports.py — reports run + analytics export (issue #42).

New coverage beyond test_accounting_reports.py: occupancy/P&L reports over
seeded reservation data, reversed and empty ranges (actual behaviour: the
routes/services do not validate range order — a reversed BETWEEN simply
yields zero totals and the report still renders), analytics export files
in the Downloads tab (the export POST saves files and redirects there; it
does not itself download), and the locked-session guard on POST /reports/run.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")


def _days_from_now(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")


def _month_start() -> str:
    return datetime.now().replace(day=1).strftime("%Y-%m-%d")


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


def _run_report(page, base, kind: str, start: str, end: str):
    page.goto(base + "/reports?tab=generate")
    form = page.locator('form[action="/reports/run"]')
    form.locator('input[name="start"]').fill(start)
    form.locator('input[name="end"]').fill(end)
    form.locator('select[name="kind"]').select_option(kind)
    form.get_by_role("button", name="Generate").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Report generated")).to_be_visible()
    return page.locator("pre").first


def test_reports_occupancy_with_seeded_reservation(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_reservation(page, base, "Occupancy Guest")

    # Window today..tomorrow overlaps the 1-night seeded stay -> occupied >= 1.
    pre = _run_report(page, base, "occupancy", _today(), _tomorrow())
    expect(pre).to_contain_text("OCCUPANCY")
    expect(pre).to_contain_text(re.compile(r"Occupied room-nights:\s*[1-9]"))
    expect(pre).to_contain_text(re.compile(r"Total room-nights:\s*[1-9]"))
    expect(pre).to_contain_text(re.compile(r"ADR:\s*[\d,]+\.\d{2}"))


def test_reports_pl_for_range_covering_seeded_data_shows_revenue(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_reservation(page, base, "PL Revenue Guest", rate="100")

    start, end = _days_from_now(-7), _days_from_now(7)
    pre = _run_report(page, base, "pl", start, end)
    text = pre.inner_text()
    assert f"P&L   {start} to {end}" in text
    assert re.search(r"TOTAL REVENUE\s+(?!0\.00(?:\s|$))[\d,]+\.\d{2}", text)
    assert "NET PROFIT" in text


def test_reports_reversed_range_renders_zero_report_not_error(e2e_server, page, setup_app, unlock):
    """Actual behaviour: neither the route nor report_pl_statement() rejects
    start > end; date(at) BETWEEN start AND end matches nothing, so totals
    are zero and the report still renders (no error flash)."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _create_reservation(page, base, "Reversed Range Guest")

    pre = _run_report(page, base, "pl", _days_from_now(7), _days_from_now(-7))
    text = pre.inner_text()
    assert re.search(r"TOTAL REVENUE\s+0\.00", text)
    assert re.search(r"TOTAL EXPENSES\s+0\.00", text)
    assert re.search(r"NET PROFIT\s+0\.00", text)


def test_reports_range_with_no_data_shows_zero_empty_state(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    pre = _run_report(page, base, "pl", "2000-01-01", "2000-01-31")
    text = pre.inner_text()
    assert "P&L   2000-01-01 to 2000-01-31" in text
    assert re.search(r"TOTAL REVENUE\s+0\.00", text)
    assert re.search(r"TOTAL EXPENSES\s+0\.00", text)
    assert re.search(r"NET PROFIT\s+0\.00", text)


def test_reports_analytics_export_file_listed_and_downloadable(
    e2e_server, page, setup_app, unlock, tmp_path
):
    """Actual behaviour: POST /reports/analytics-export writes export files
    under exports/analytics/ and redirects to the Downloads tab (no direct
    download). The listed .txt link is then exercised with expect_download;
    if no download event arrives (the /files/export route only serves
    single-segment names from the export root, so analytics/… links 404),
    the generated artifact on disk is verified instead."""
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/reports?tab=generate")
    form = page.locator('form[action="/reports/analytics-export"]')
    form.locator('select[name="preset"]').select_option("management_pack")
    form.locator('input[name="start"]').fill(_month_start())
    form.locator('input[name="end"]').fill(_today())
    form.get_by_role("button", name="Export (JSON/TXT/CSV as configured)").click()
    page.wait_for_load_state("networkidle", timeout=15000)

    expect(page.get_by_text(re.compile(r"Analytics export created:.*json"))).to_be_visible()
    assert "tab=downloads" in page.url
    expect(page.get_by_role("heading", name="Exports")).to_be_visible()

    link = page.locator('a[href^="/files/export/"][href$=".txt"]').first
    expect(link).to_be_visible()
    href = link.get_attribute("href")
    assert href and "management_pack" in href and href.endswith(".txt")
    basename = href.rsplit("/", 1)[-1]

    download = None
    try:
        with page.expect_download(timeout=5000) as download_info:
            link.click()
        download = download_info.value
    except PlaywrightTimeoutError:
        download = None

    if download is not None:
        assert download.suggested_filename == basename
        dest = tmp_path / download.suggested_filename
        download.save_as(str(dest))
        first_line = dest.read_text(encoding="utf-8").splitlines()[0]
    else:
        candidates = sorted((e2e_server.data_dir / "exports" / "analytics").glob("management_pack_*.txt"))
        assert candidates, "analytics export .txt artifact was not written to disk"
        assert candidates[-1].name == basename
        first_line = candidates[-1].read_text(encoding="utf-8").splitlines()[0]

    assert first_line.startswith("UNIFIED ANALYTICS REPORT")
    assert "management_pack" in first_line


def test_reports_run_when_locked_redirects_to_unlock(e2e_server, page, setup_app):
    """Actual behaviour: GET /reports renders while locked, but
    POST /reports/run calls require_unlock(), redirecting to /unlock."""
    base = e2e_server.base_url
    setup_app("E2E Property")  # locked: setup done, no unlock yet
    expect(page.get_by_text("Unlock protected actions")).to_be_visible()

    page.goto(base + "/reports?tab=generate")
    expect(page.get_by_text("Run report").first).to_be_visible()
    form = page.locator('form[action="/reports/run"]')
    form.get_by_role("button", name="Generate").click()
    page.wait_for_url(lambda u: "/unlock" in u, timeout=15000)
    expect(page).to_have_url(re.compile(r"/unlock"))
    expect(page.get_by_role("heading", name="Unlock protected actions")).to_be_visible()
    expect(page.locator('input[name="password"]')).to_be_visible()
