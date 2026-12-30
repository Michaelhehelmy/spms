"""Manager booking-request inbox E2E (/booking-requests).

Submits public booking requests through the public site, then exercises the
unlocked manager inbox: listing, confirm (creates reservations), reject,
double-decide protection, the PII-free confirmed-bookings CSV export, and
the locked-session confirm block.
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
_PW = "e2e-pass-123"  # same deterministic password conftest seeds
_PHONE = "01001234567"


def _date(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")


def _run_seed(data_dir: Path, code: str) -> str:
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    env["PM_WEB_SECRET_KEY"] = "e2e-test-secret-" + "x" * 48
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), env=env, timeout=120
    )
    if out.returncode != 0:
        raise RuntimeError(f"seed subprocess failed:\n{out.stdout[-1000:]}\n{out.stderr[-2000:]}")
    return out.stdout.strip()


def _seed_room(data_dir: Path) -> int:
    code = "\n".join(
        [
            "from app_core import services",
            "services.set_setting('public_page_enabled', 'true')",
            "services.set_setting('property_phone', '+20 100 200 3000')",
            "rid = services.add_room('E2E001', 'E2E Public Room', 120.0)",
            (
                f"services.update_room_public_fields(rid, {_PW!r}, description='Manager inbox test room',"
                " capacity_guests=4, amenities='WiFi', is_public=True)"
            ),
            "print(rid)",
        ]
    )
    return int(_run_seed(data_dir, code).splitlines()[-1])


def _booking_query(data_dir: Path, reference: str) -> dict:
    code = (
        f"import json\nfrom app_core import services\nprint(json.dumps(services.get_booking_request({reference!r}, phone={_PHONE!r})))\n"
    )
    return json.loads(_run_seed(data_dir, code).splitlines()[-1])


def _seed_pending_booking(data_dir: Path, name: str = "Pending Guest") -> str:
    """Create a still-pending request via the service (manual-decide path)."""
    code = "\n".join(
        [
            "from app_core import services",
            (
                f"b = services.create_booking_request({name!r}, {_PHONE!r}, '', "
                f"{_date(30)!r}, {_date(32)!r}, 2, 1, room_type='E2E Public Room')"
            ),
            "print(b['reference'])",
        ]
    )
    return _run_seed(data_dir, code).splitlines()[-1].strip()


def _submit_booking(
    page, base: str, *, name: str = "Manager Guest", phone: str = _PHONE, email: str = "", url_path: str = "/public"
) -> str:
    page.goto(base + url_path)
    page.fill("#bk-ci", _date(30))
    page.fill("#bk-co", _date(32))
    page.fill('input[name="guest_name"]', name)
    page.fill('input[name="guest_phone"]', phone)
    if email:
        page.fill('input[name="guest_email"]', email)
    page.locator('form[action="/public/book"] button[type="submit"]').click()
    page.wait_for_url(lambda u: "/public/booking/" in u, timeout=15000)
    return page.url.split("/public/booking/")[1].split("?")[0].split("/")[0]


def _prepare(e2e_server, setup_app, unlock) -> None:
    setup_app("E2E Property")
    unlock()
    _seed_room(e2e_server.data_dir)


def _decide_via_inbox(page, base: str, reference: str, action: str) -> "object":
    """Confirm/reject from the inbox row; returns the row locator afterwards."""
    page.goto(base + "/booking-requests")
    form = page.locator(f'form[action="/booking-requests/{reference}/{action}"]')
    expect(form).to_be_visible()
    page.locator("#super-pw").fill(_PW)  # single toolbar password, injected on submit
    form.locator('button[type="submit"]').click()
    expect(page.locator(".flash").first).to_contain_text(reference, timeout=15000)
    return page.locator("tr", has_text=reference)


def test_manager_lists_auto_confirmed_booking_request(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base, name="Pending Guest")
    page.goto(base + "/booking-requests")
    row = page.locator("tr", has_text=ref)
    expect(row).to_be_visible()
    expect(row).to_contain_text("Pending Guest")
    expect(row).to_contain_text("confirmed")
    expect(row).to_contain_text(_date(30))


def test_manager_booking_auto_confirms_reservation(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base, name="Confirm Guest")
    page.goto(base + "/booking-requests")
    row = page.locator("tr", has_text=ref)
    expect(row).to_contain_text("confirmed")
    expect(row).to_contain_text("res:")
    stored = _booking_query(e2e_server.data_dir, ref)
    assert stored["status"] == "confirmed"
    assert len(stored["reservation_ids"]) >= 1


def test_manager_reject_booking_request(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _seed_pending_booking(e2e_server.data_dir, name="Reject Guest")
    row = _decide_via_inbox(page, base, ref, "reject")
    expect(page.locator(".flash").first).to_contain_text("rejected.")
    expect(row).to_contain_text("rejected")
    expect(page.locator(f'form[action="/booking-requests/{ref}/confirm"]')).to_have_count(0)
    stored = _booking_query(e2e_server.data_dir, ref)
    assert stored["status"] == "rejected"
    assert stored["reservation_ids"] == []


def test_manager_double_decide_blocked(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _seed_pending_booking(e2e_server.data_dir, name="Twice Guest")
    _decide_via_inbox(page, base, ref, "confirm")
    # The inbox hides decide forms for decided requests...
    expect(page.locator(f'form[action="/booking-requests/{ref}/confirm"]')).to_have_count(0)
    # ...and a repeated direct confirm POST is rejected with a flash error.
    csrf = page.locator("#csrf-global").input_value()
    resp = page.request.post(
        f"{base}/booking-requests/{ref}/confirm",
        form={"csrf": csrf, "password": _PW},
    )
    assert resp.status == 200
    assert "/booking-requests" in resp.url
    assert "already decided" in resp.text()
    stored = _booking_query(e2e_server.data_dir, ref)
    assert stored["status"] == "confirmed"
    assert len(stored["reservation_ids"]) == 1


def test_manager_csv_export_has_no_pii(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(
        page,
        base,
        name="Csv Guest",
        phone="01005554433",
        email="csvguest@example.test",
        url_path="/public?utm_source=e2eads&utm_medium=cpc&utm_campaign=spring&gclid=csv-gclid-999",
    )
    # Public submission auto-confirms the booking, so it is exportable now.
    # No UI link to the export exists on the inbox page, so fetch it directly.
    resp = page.request.get(base + "/booking-requests/export.csv")
    assert resp.status == 200
    assert "confirmed-bookings.csv" in (resp.headers.get("content-disposition") or "")
    text = resp.text()
    rows = list(csv.reader(io.StringIO(text)))
    assert rows, "empty CSV export"
    header = [h.strip().lower() for h in rows[0]]
    assert rows[0] == [
        "reference",
        "created_at",
        "check_in",
        "check_out",
        "status",
        "total_amount",
        "currency",
        "gclid",
        "utm_source",
        "utm_medium",
        "utm_campaign",
    ]
    for forbidden in ("phone", "email", "guest"):
        assert all(forbidden not in h for h in header), header
    for pii in ("Csv Guest", "01005554433", "csvguest@example.test"):
        assert pii not in text
    assert ref in text
    assert "csv-gclid-999" in text
    assert "e2eads" in text
    assert any(r and r[0] == ref and r[4] == "confirmed" for r in rows[1:])


def test_locked_manager_cannot_confirm(e2e_server, page, browser, setup_app):
    base = e2e_server.base_url
    setup_app("E2E Property")  # deliberately no unlock() on the main page
    _seed_room(e2e_server.data_dir)

    # A fresh browser context has no unlocked session cookie.
    ctx = browser.new_context()
    locked_page = ctx.new_page()
    try:
        ref = _seed_pending_booking(e2e_server.data_dir, name="Locked Guest")
        locked_page.goto(f"{base}/public/booking/{ref}?phone={_PHONE}")
        csrf = locked_page.locator('input[name="csrf"]').first.input_value()
        resp = locked_page.request.post(
            f"{base}/booking-requests/{ref}/confirm",
            form={"csrf": csrf, "password": _PW},
        )
        assert "/unlock" in resp.url, resp.url
        assert _booking_query(e2e_server.data_dir, ref)["status"] == "pending"
    finally:
        ctx.close()
