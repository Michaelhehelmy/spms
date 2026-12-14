"""tests/e2e/test_support_files.py — support reports + protected file downloads.

Covers (distinct from test_settings_support.py page-load smoke):
generate/preview/download a support report, send it offline (share unchecked
=> recorded locally, never uploaded), delete/clear recorded reports, invoice
download headers/body, traversal rejection, and missing-file 404s.

Real behavior per code:
- ``POST /support/report/send`` (ui/web/routes/support.py): records locally via
  ``record_support_report``; uploads only when the per-report ``share`` flag is
  set. These tests leave share unchecked, so no network dependency.
- ``GET /files/{kind}/{name}`` (ui/web/routes/files.py) requires unlock,
  rejects separator/traversal/bad-kind names with 400, missing files with 404,
  and serves existing files as attachments with ``nosniff``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _tomorrow() -> str:
    return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")


def _generate(page, title: str) -> None:
    page.fill("#f-title", title)
    page.fill("#f-steps", "1. Open the page\n2. Click the thing")
    page.fill("#f-actual", "It broke in the E2E harness.")
    page.click("#btn-generate")
    expect(page.locator("#gen-status")).to_contain_text("Report generated", timeout=15000)
    expect(page.locator("#btn-send")).to_be_enabled()
    expect(page.locator("#btn-download-json")).to_be_enabled()


def _send_locally(page, title: str) -> None:
    """Generate + send with sharing explicitly off (offline: local record only)."""
    share = page.locator("#f-share-report")
    if share.is_checked():
        share.uncheck()
    _generate(page, title)
    page.click("#btn-send")
    expect(page.locator("#gen-status")).to_contain_text("Report recorded locally", timeout=15000)


def _recorded_section(page):
    return page.locator('section.card:has(h3:has-text("Locally recorded support reports"))')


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


def test_support_generate_report_preview_and_json_download(e2e_server, page, setup_app, unlock, tmp_path):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/support/report")
    expect(page.get_by_role("heading", name="Report an issue")).to_be_visible()

    _generate(page, "E2E generate probe")

    preview = page.locator("#report-preview").input_value()
    assert "E2E generate probe" in preview
    assert "Issue report" in preview
    expect(page.locator("#diag-preview")).to_contain_text("E2E generate probe")
    for button_id in ("#btn-copy", "#btn-download", "#btn-download-json", "#btn-send"):
        expect(page.locator(button_id)).to_be_enabled()

    with page.expect_download(timeout=15000) as download_info:
        page.locator("#btn-download-json").click()
    download = download_info.value
    assert download.suggested_filename == "property-manager-issue-report.json"
    saved = tmp_path / "generated-report.json"
    download.save_as(str(saved))
    payload = json.loads(Path(saved).read_text(encoding="utf-8"))
    assert payload["user_report"]["title"] == "E2E generate probe"
    assert payload["user_report"]["actual_behavior"] == "It broke in the E2E harness."


def test_support_send_report_records_locally_without_share_upload(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/support/report")
    send_responses = []
    page.on(
        "response",
        lambda r: send_responses.append(r) if r.url == base + "/support/report/send" else None,
    )

    # Share unchecked (see _send_locally): handler records locally and skips upload.
    _send_locally(page, "E2E offline send probe")

    assert send_responses, "no /support/report/send response captured"
    assert send_responses[0].status == 200
    body = send_responses[0].json()
    assert body["ok"] is True
    assert body["recorded"] is True
    assert body["uploaded"] is False
    assert body["path"]  # recorded filename echoed back in the status line
    recorded_name = body["path"]
    assert recorded_name in page.locator("#gen-status").inner_text()

    page.goto(base + "/support/report", wait_until="domcontentloaded")
    expect(_recorded_section(page).get_by_text(recorded_name)).to_be_visible()
    expect(_recorded_section(page).locator("table tr")).to_have_count(2)  # header + 1 report


def test_support_delete_report_removes_from_list(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/support/report")
    _send_locally(page, "E2E delete probe")

    page.goto(base + "/support/report", wait_until="domcontentloaded")
    section = _recorded_section(page)
    filename = section.locator("table code").first.inner_text().strip()
    assert filename.startswith("report-") and filename.endswith(".json")
    expect(section.get_by_text(filename)).to_be_visible()

    section.locator('form[action="/support/report/delete"] button[type="submit"]').first.click()
    expect(page.get_by_text("Support report deleted.")).to_be_visible()
    expect(page.get_by_text(filename)).to_have_count(0)
    expect(page.get_by_text("No local support reports recorded yet.")).to_be_visible()


def test_support_clear_all_reports_empties_list(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/support/report")
    _send_locally(page, "E2E clear probe one")
    _send_locally(page, "E2E clear probe two")

    page.goto(base + "/support/report", wait_until="domcontentloaded")
    section = _recorded_section(page)
    expect(section.locator("table tr")).to_have_count(3)  # header + 2 reports

    section.locator('form[action="/support/report/clear"] button[type="submit"]').first.click()
    expect(page.get_by_text("Cleared 2 local support report(s).")).to_be_visible()
    expect(page.get_by_text("No local support reports recorded yet.")).to_be_visible()
    expect(_recorded_section(page).locator("table")).to_have_count(0)
    # Server-side truth: the recorded-reports dir really is empty.
    reports_dir = e2e_server.data_dir / "support_reports"
    assert list(reports_dir.glob("report-*.json")) == []


def test_invoice_download_attachment_disposition_and_body(e2e_server, page, setup_app, unlock, tmp_path):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    rid = _create_and_open_reservation(page, base, "Invoice Download Guest")
    assert rid > 0

    invoice_responses = []
    page.on("response", lambda r: invoice_responses.append(r) if r.url.startswith(base + "/files/invoice/") else None)
    page.get_by_role("button", name="Generate invoice").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert invoice_responses and invoice_responses[0].status == 200
    disposition = invoice_responses[0].headers.get("content-disposition", "")
    assert "attachment" in disposition
    invoice_name = invoice_responses[0].url.split("/files/invoice/")[-1].split("?")[0]
    assert invoice_name in disposition

    # Same file re-fetched through the API session: headers + real invoice body.
    resp = page.request.get(base + f"/files/invoice/{invoice_name}")
    assert resp.status == 200
    assert "attachment" in resp.headers.get("content-disposition", "")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    body = resp.body()
    assert b"INVOICE" in body
    assert b"Invoice Download Guest" in body

    # And through the Reports-page invoice link as a browser download
    # (invoice links live on the Downloads tab).
    page.goto(base + "/reports?tab=downloads")
    link = page.locator(f'a[href="/files/invoice/{invoice_name}"]')
    expect(link.first).to_be_visible()
    with page.expect_download(timeout=15000) as download_info:
        link.first.click()
    download = download_info.value
    assert download.suggested_filename == invoice_name
    saved = tmp_path / invoice_name
    download.save_as(str(saved))
    assert b"INVOICE" in saved.read_bytes()


def test_files_traversal_names_rejected_without_file_content(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()  # /files/* requires unlock (files.py: deps.require_unlock)

    traversal_urls = [
        base + "/files/invoice/..%2f..%2fetc%2fpasswd",
        base + "/files/invoice/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        base + "/files/invoice/..%5c..%5cetc%5cpasswd",
        base + "/files/invoice/..%2f..%2fexports%2fsecret.txt",
        base + "/files/secret/report.txt",  # kind outside the export|invoice allowlist
    ]
    for url in traversal_urls:
        resp = page.request.get(url)
        # Encoded separators may 400 in _safe_download_name or 404 at routing;
        # either way no file content may leak.
        assert resp.status in (400, 404), f"{url} -> {resp.status}"
        assert b"root:" not in resp.body(), f"{url} leaked /etc/passwd content"


def test_missing_invoice_and_export_files_return_404(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()

    for path in ("/files/invoice/no-such-invoice-404.txt", "/files/export/no-such-export-404.csv"):
        resp = page.request.get(base + path)
        assert resp.status == 404, f"{path} -> {resp.status}"
        assert b"root:" not in resp.body()

    # Page-navigation form of the same guard (invoice flavour).
    nav_resp = page.goto(base + "/files/invoice/no-such-invoice-404.txt")
    assert nav_resp is not None and nav_resp.status == 404
