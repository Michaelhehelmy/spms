"""Public booking flow E2E (desktop public site + public APIs).

Complements tests/e2e/test_public_page_mobile.py, which covers only the
mobile availability widget estimate. These tests cover the catalog /
calendar / availability JSON APIs, the room-type page, the full public
booking submission, booking-status page, .ics download, guest cancel,
robots/sitemap, offers, UTM retention, media upload/serving, a 360px
viewport pass, and seasonal (rate-rule) pricing on the confirmation page.
"""

from __future__ import annotations

import base64
import calendar
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
_PW = "e2e-pass-123"  # same deterministic password conftest seeds
_ROOM_TYPE = "E2E Public Room"
_ROOM_SLUG = "e2e-public-room"  # _room_type_slug("E2E Public Room") in public_pages.py
_PHONE = "01001234567"
# 1x1 transparent PNG (stdlib-generated fixture bytes; needs no Pillow).
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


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


def _seed_room(
    data_dir: Path,
    *,
    enabled: bool = True,
    room_number: str = "E2E001",
    room_type: str = _ROOM_TYPE,
    price: float = 120.0,
    capacity: int = 4,
    description: str = "A calm test room with a garden view.",
    amenities: str = "WiFi, Breakfast",
) -> int:
    code = "\n".join(
        [
            "from app_core import services",
            f"services.set_setting('public_page_enabled', {'true' if enabled else 'false'!r})",
            "services.set_setting('property_phone', '+20 100 200 3000')",
            f"rid = services.add_room({room_number!r}, {room_type!r}, {float(price)!r})",
            (
                f"services.update_room_public_fields(rid, {_PW!r}, description={description!r},"
                f" capacity_guests={int(capacity)!r}, amenities={amenities!r}, is_public=True)"
            ),
            "print(rid)",
        ]
    )
    return int(_run_seed(data_dir, code).splitlines()[-1])


def _prepare(e2e_server, setup_app, unlock, **room_kw) -> int:
    setup_app("E2E Property")
    unlock()
    return _seed_room(e2e_server.data_dir, **room_kw)


def _booking_count(data_dir: Path) -> int:
    code = "from app_core import services\nprint(len(services.list_booking_requests(limit=200)))\n"
    return int(_run_seed(data_dir, code).splitlines()[-1])


def _booking_query(data_dir: Path, reference: str) -> dict:
    code = (
        f"import json\nfrom app_core import services\nprint(json.dumps(services.get_booking_request({reference!r}, phone={_PHONE!r})))\n"
    )
    return json.loads(_run_seed(data_dir, code).splitlines()[-1])


def _submit_booking(
    page,
    base: str,
    *,
    name: str = "Public Guest",
    phone: str = _PHONE,
    url_path: str = "/public",
    check_in: str | None = None,
    check_out: str | None = None,
) -> str:
    """Fill the public booking form and submit; return the booking reference."""
    page.goto(base + url_path)
    page.fill("#bk-ci", check_in or _date(30))
    page.fill("#bk-co", check_out or _date(32))
    page.fill('input[name="guest_name"]', name)
    page.fill('input[name="guest_phone"]', phone)
    page.locator('form[action="/public/book"] button[type="submit"]').click()
    page.wait_for_url(lambda u: "/public/booking/" in u, timeout=15000)
    return page.url.split("/public/booking/")[1].split("?")[0].split("/")[0]


def _estimated_total(page) -> float:
    txt = page.locator("body").inner_text()
    m = re.search(r"estimated total\s*([0-9]+(?:\.[0-9]+)?)", txt, re.I)
    assert m, f"no estimated total on booking page:\n{txt}"
    return float(m.group(1))


def test_public_catalog_api_shape(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    resp = page.request.get(base + "/api/public/catalog")
    assert resp.status == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["property"]["name"]
    entries = [t for t in data["room_types"] if t["room_type"] == _ROOM_TYPE]
    assert entries, f"seeded room type missing from catalog: {data['room_types']!r}"
    entry = entries[0]
    assert entry["capacity_per_room"] == 4
    assert float(entry["from_price"]) == 120.0
    assert entry["units"] >= 1
    assert {"menu", "activities", "offers"} <= set(data)
    assert "services" in data["offers"] and "packages" in data["offers"]


def test_public_calendar_month_navigation(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    current = datetime.now().strftime("%Y-%m")
    nxt = (datetime.now().replace(day=1) + timedelta(days=35)).strftime("%Y-%m")

    resp = page.request.get(f"{base}/api/public/calendar?month={current}")
    assert resp.status == 200
    data = resp.json()
    assert data["ok"] is True and data["month"] == current
    year, month = (int(x) for x in current.split("-"))
    assert len(data["days"]) == calendar.monthrange(year, month)[1]
    assert data["days"][0]["date"] == f"{current}-01"
    for day in data["days"]:
        assert day["total"] >= 1
        assert 0 <= day["available"] <= day["total"]

    resp_next = page.request.get(f"{base}/api/public/calendar?month={nxt}")
    assert resp_next.status == 200
    data_next = resp_next.json()
    assert data_next["month"] == nxt
    assert data_next["days"][0]["date"] == f"{nxt}-01"
    assert data_next["days"][0]["date"] != data["days"][0]["date"]

    bad = page.request.get(base + "/api/public/calendar?month=not-a-month")
    assert bad.status == 400
    assert bad.json()["ok"] is False


def test_public_availability_api(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ci, co = _date(30), _date(32)
    resp = page.request.get(
        base + "/api/public/availability",
        params={"check_in": ci, "check_out": co, "guests": 2, "rooms": 1},
    )
    assert resp.status == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["available"] is True
    assert data["nights"] == 2
    per_type = [t for t in data["per_type"] if t["room_type"] == _ROOM_TYPE]
    assert per_type and per_type[0]["available_count"] >= 1
    assert len(data["rooms"]) == 1
    assert data["rooms"][0]["room_type"] == _ROOM_TYPE
    assert float(data["rooms"][0]["nightly_rate"]) == 120.0
    assert float(data["estimate"]["nightly_subtotal"]) == 240.0
    assert float(data["estimate"]["total_amount"]) > 0

    bad = page.request.get(
        base + "/api/public/availability",
        params={"check_in": co, "check_out": ci, "guests": 2, "rooms": 1},
    )
    assert bad.status == 400
    body = bad.json()
    assert body["ok"] is False
    assert "after check-in" in body["detail"]


def test_public_room_type_page(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    page.goto(f"{base}/public/rooms/{_ROOM_SLUG}")
    expect(page.get_by_role("heading", name=_ROOM_TYPE)).to_be_visible()
    body = page.locator("body")
    expect(body).to_contain_text("A calm test room with a garden view.")
    expect(body).to_contain_text("Sleeps 4")
    expect(body).to_contain_text("120.00")
    expect(body).to_contain_text("WiFi")
    expect(body).to_contain_text("Breakfast")
    expect(body).to_contain_text("1 unit(s)")
    expect(page.get_by_role("link", name="Check availability & book")).to_be_visible()


def test_public_booking_happy_path(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base, name="Happy Path Guest")
    assert re.fullmatch(r"BK-\d{8}-[0-9A-F]{6}", ref), ref
    expect(page.locator("h1")).to_contain_text(ref)
    expect(page.locator("body")).to_contain_text("Happy Path Guest")
    expect(page.locator("body")).to_contain_text("confirmed")
    assert _estimated_total(page) > 0
    stored = _booking_query(e2e_server.data_dir, ref)
    assert stored["status"] == "confirmed"
    assert stored["reservation_ids"]
    assert float(stored["total_amount"]) > 0


def test_public_booking_validation(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    submit = page.locator('form[action="/public/book"] button[type="submit"]')

    # Past dates: values are set without dispatching `change` (which would
    # drag the min attributes down), so the min=today validation blocks submit.
    page.goto(base + "/public")
    page.evaluate(
        "() => { const ci = document.getElementById('bk-ci'), co = document.getElementById('bk-co');"
        " ci.value = '2020-01-01'; co.value = '2020-01-03'; }"
    )
    page.fill('input[name="guest_name"]', "Past Guest")
    page.fill('input[name="guest_phone"]', _PHONE)
    submit.click()
    assert page.locator("#bk-ci").evaluate("el => el.matches(':invalid')") is True
    assert "/public/booking/" not in page.url
    assert _booking_count(e2e_server.data_dir) == 0

    # Missing name: HTML-required blocks submission, nothing is created.
    page.goto(base + "/public")
    page.fill("#bk-ci", _date(30))
    page.fill("#bk-co", _date(32))
    page.fill('input[name="guest_phone"]', _PHONE)
    submit.click()
    assert page.locator('input[name="guest_name"]').evaluate("el => el.matches(':invalid')") is True
    assert "/public/booking/" not in page.url
    assert _booking_count(e2e_server.data_dir) == 0

    # Missing phone: same required-field blocking.
    page.goto(base + "/public")
    page.fill("#bk-ci", _date(30))
    page.fill("#bk-co", _date(32))
    page.fill('input[name="guest_name"]', "No Phone Guest")
    submit.click()
    assert page.locator('input[name="guest_phone"]').evaluate("el => el.matches(':invalid')") is True
    assert "/public/booking/" not in page.url
    assert _booking_count(e2e_server.data_dir) == 0

    # Check-out not after check-in: server rejects and redirects to /public
    # (the error flash is queued but the public template does not render it).
    page.goto(base + "/public")
    page.evaluate(
        "([ci, co]) => { document.getElementById('bk-ci').value = ci; document.getElementById('bk-co').value = co; }",
        [_date(32), _date(30)],
    )
    page.fill('input[name="guest_name"]', "Inverted Guest")
    page.fill('input[name="guest_phone"]', _PHONE)
    submit.click()
    page.wait_for_load_state("networkidle", timeout=15000)
    assert "/public/booking/" not in page.url
    assert _booking_count(e2e_server.data_dir) == 0


def test_public_booking_status_reload(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base)
    url = page.url
    page.reload()
    expect(page.locator("h1")).to_contain_text(ref)
    expect(page.locator("body")).to_contain_text("confirmed")
    page.goto(url)
    expect(page.locator("h1")).to_contain_text(ref)
    assert _estimated_total(page) > 0


def test_public_booking_ics_download(e2e_server, page, setup_app, unlock, tmp_path):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base)
    wrong = page.request.get(f"{base}/public/booking/{ref}.ics?phone=999999")
    assert wrong.status == 404

    with page.expect_download(timeout=15000) as dl_info:
        page.locator(f'a[href^="/public/booking/{ref}.ics"]').click()
    download = dl_info.value
    assert download.suggested_filename == f"{ref}.ics"
    out = tmp_path / f"{ref}.ics"
    download.save_as(str(out))
    content = out.read_text(encoding="utf-8")
    assert "BEGIN:VCALENDAR" in content
    assert "BEGIN:VEVENT" in content
    assert f"UID:{ref}@" in content
    assert "END:VCALENDAR" in content


def test_public_booking_guest_cancel(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(page, base)

    # The cancel button asks for confirmation (receipt UX); accept dialogs.
    page.on("dialog", lambda d: d.accept())

    # Wrong phone: the cancel is rejected and the guest lands on the
    # phone-gated booking page, which 404s for the wrong phone.
    cancel_form = page.locator(f'form[action="/public/booking/{ref}/cancel"]')
    cancel_form.locator('input[name="phone"]').evaluate("el => { el.value = '999999'; }")
    cancel_form.locator('button[type="submit"]').click()
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    expect(page.locator("body")).to_contain_text("Booking not found")
    assert _booking_query(e2e_server.data_dir, ref)["status"] == "confirmed"

    # Correct phone (from the booking URL) cancels the confirmed booking.
    page.goto(f"{base}/public/booking/{ref}?phone={_PHONE}")
    expect(page.locator("body")).to_contain_text("confirmed")
    page.get_by_role("button", name="Cancel booking").click()
    page.wait_for_url(lambda u: "/public/booking/" in u, timeout=15000)
    expect(page.locator("body")).to_contain_text("cancelled")
    assert page.locator(f'form[action="/public/booking/{ref}/cancel"]').count() == 0
    assert _booking_query(e2e_server.data_dir, ref)["status"] == "cancelled"


def test_public_disabled_returns_404(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    _seed_room(e2e_server.data_dir, enabled=False)
    resp = page.goto(base + "/public")
    assert resp is not None and resp.status == 404
    assert "Public page is not enabled" in resp.text()
    catalog = page.request.get(base + "/api/public/catalog")
    assert catalog.status == 404


def test_public_robots_and_sitemap(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    robots = page.request.get(base + "/robots.txt")
    assert robots.status == 200
    rtxt = robots.text()
    assert "User-agent: *" in rtxt
    assert "Allow: /public/" in rtxt
    assert "Allow: /media/" in rtxt
    assert f"Sitemap: {base}/sitemap.xml" in rtxt

    sitemap = page.request.get(base + "/sitemap.xml")
    assert sitemap.status == 200
    stxt = sitemap.text()
    assert "<urlset" in stxt
    assert f"<loc>{base}/</loc>" in stxt
    assert f"<loc>{base}/public</loc>" not in stxt


def test_public_offers_section(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    code = "\n".join(
        [
            "from app_core import services",
            "sid = services.create_service_catalog_item('E2E Sunset Ride', 'Activity', 45.0, 'Guided sunset ride')",
            f"services.update_service_public_fields(sid, {_PW!r}, is_public=True, description='Guided sunset ride')",
            "print(sid)",
        ]
    )
    _run_seed(e2e_server.data_dir, code)
    page.goto(base + "/public")
    expect(page.locator("#offers")).to_be_visible()
    expect(page.locator("#offers")).to_contain_text("E2E Sunset Ride")
    expect(page.locator("#offers")).to_contain_text("Guided sunset ride")
    expect(page.locator("#offers")).to_contain_text("45.00")


def test_public_booking_utm_retention(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ref = _submit_booking(
        page,
        base,
        url_path="/public?utm_source=e2eads&utm_medium=social&utm_campaign=spring&gclid=gclid-xyz-123",
    )
    stored = _booking_query(e2e_server.data_dir, ref)
    assert stored["gclid"] == "gclid-xyz-123"
    utm = json.loads(stored["utm_json"] or "{}")
    assert utm["utm_source"] == "e2eads"
    assert utm["utm_medium"] == "social"
    assert utm["utm_campaign"] == "spring"


def test_public_media_upload_and_serving(e2e_server, page, setup_app, unlock, tmp_path):
    base = e2e_server.base_url
    rid = _prepare(e2e_server, setup_app, unlock)
    png_path = tmp_path / "room.png"
    png_path.write_bytes(_PNG_1X1)

    page.goto(base + "/")
    csrf = page.locator("#csrf-global").input_value()
    resp = page.request.post(
        base + "/settings/public-media/upload",
        multipart={
            "csrf": csrf,
            "file": {"name": "room.png", "mimeType": "image/png", "buffer": png_path.read_bytes()},
        },
    )
    assert resp.status == 200, resp.text()
    payload = resp.json()
    assert payload["ok"] is True
    key = payload["key"]
    assert key

    code = (
        "from app_core import services\n"
        f"services.update_room_public_fields({int(rid)}, {_PW!r}, image_path={key!r}, gallery_keys=[{key!r}])\n"
    )
    _run_seed(e2e_server.data_dir, code)

    page.goto(f"{base}/public/rooms/{_ROOM_SLUG}")
    img = page.locator("#gallery img").first
    expect(img).to_be_visible()
    img.scroll_into_view_if_needed()  # lazy images only load near the viewport
    assert int(img.evaluate("el => el.naturalWidth")) > 0

    card = page.request.get(f"{base}/media/{key}?size=card")
    assert card.status == 200
    assert (card.headers.get("content-type") or "").startswith("image/")


def test_public_mobile_booking_no_overflow(e2e_server, browser, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    ctx = browser.new_context(viewport={"width": 360, "height": 800})
    mpage = ctx.new_page()
    try:
        mpage.goto(base + "/public")
        expect(mpage.locator("#bk-ci")).to_be_visible()
        metrics = mpage.evaluate(
            "() => ({bw: document.body.scrollWidth, dw: document.documentElement.scrollWidth,"
            " cw: document.documentElement.clientWidth})"
        )
        assert metrics["bw"] <= metrics["cw"] + 1, metrics
        assert metrics["dw"] <= metrics["cw"] + 1, metrics
        ref = _submit_booking(mpage, base)
        expect(mpage.locator("h1")).to_contain_text(ref)
    finally:
        ctx.close()


def test_public_booking_seasonal_pricing_total(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(
        e2e_server,
        setup_app,
        unlock,
        room_number="E2E002",
        room_type="E2E Seasonal Room",
        price=100.0,
    )
    ci, co = _date(40), _date(43)  # 3 nights, rule window ends at ci+1
    code = "\n".join(
        [
            "from app_core import services",
            (
                "services.add_rate_rule('E2E seasonal boost', adjustment_type='percent', adjustment_value=50,"
                f" room_type='E2E Seasonal Room', start_date={ci!r}, end_date={_date(41)!r},"
                " priority=10, active=True)"
            ),
            "print('ok')",
        ]
    )
    _run_seed(e2e_server.data_dir, code)
    # Rate rules resolve by check-in date (see _rate_rule_applies), so the
    # whole stay is priced at the resolved nightly rate: 100 * 1.5 * 3 = 450.
    ref = _submit_booking(page, base, check_in=ci, check_out=co)
    expect(page.locator("body")).to_contain_text("450.00")
    assert _estimated_total(page) >= 450.0
    stored = _booking_query(e2e_server.data_dir, ref)
    assert abs(float(stored["nightly_subtotal"]) - 450.0) < 0.01
    assert float(stored["total_amount"]) >= 450.0 - 0.01


def test_public_room_card_links_to_room_type_page(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    page.goto(base + "/public")
    link = page.locator(f'a.room-link[href="/public/rooms/{_room_slug()}"]').first
    expect(link).to_be_visible()
    link.click()
    page.wait_for_url(lambda u: "/public/rooms/" in u, timeout=15000)
    expect(page.get_by_role("heading", name=_ROOM_TYPE)).to_be_visible()


def test_public_sitemap_includes_room_type_urls(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    resp = page.request.get(base + "/sitemap.xml")
    assert resp.status == 200
    body = resp.text()
    assert f"/rooms/{_room_slug()}" in body
    assert f"/public/rooms/{_room_slug()}" not in body


def test_public_booking_room_type_select_and_extras(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    code = "\n".join(
        [
            "from app_core import services",
            "sid = services.create_service_catalog_item('E2E Breakfast Box', 'Food', 15.0, 'Breakfast box')",
            f"services.update_service_public_fields(sid, {_PW!r}, is_public=True, description='Breakfast box')",
            "print(sid)",
        ]
    )
    _run_seed(e2e_server.data_dir, code)

    page.goto(base + "/public")
    page.fill("#bk-ci", _date(30))
    page.fill("#bk-co", _date(32))
    page.select_option("#bk-room-type", _ROOM_TYPE)
    page.fill('input[name="guest_name"]', "Select Guest")
    page.fill('input[name="guest_phone"]', _PHONE)
    extra = page.locator('input[name="extras"][value^="E2E Breakfast Box"]')
    expect(extra).to_be_visible()
    extra.check()
    page.locator('form[action="/public/book"] button[type="submit"]').click()
    page.wait_for_url(lambda u: "/public/booking/" in u, timeout=15000)
    ref = page.url.split("/public/booking/")[1].split("?")[0].split("/")[0]
    row = _booking_query(e2e_server.data_dir, ref)
    assert row["room_type"] == _ROOM_TYPE, row
    assert "E2E Breakfast Box" in str(row.get("notes") or ""), row


def test_public_room_card_cta_preselects_room_type(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    page.goto(base + "/public")
    page.locator(".book-room-btn").first.click()
    expect(page.locator("#bk-room-type")).to_have_value(_ROOM_TYPE, timeout=10000)


def _room_slug() -> str:
    import re as _re

    return _re.sub(r"[^a-z0-9]+", "-", _ROOM_TYPE.lower()).strip("-")


def test_public_hero_overlay_and_cta(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    code = "\n".join(
        [
            "from app_core import services",
            "services.set_setting('property_hero_image', 'rooms/e2e-hero.jpg')",
            "print('ok')",
        ]
    )
    _run_seed(e2e_server.data_dir, code)
    page.goto(base + "/public")
    hero_img = page.locator('.public-hero-bg img[src*="e2e-hero.jpg"]')
    expect(hero_img).to_be_visible()
    expect(hero_img).to_have_attribute("src", "/media/rooms/e2e-hero.jpg?size=hero")
    expect(page.get_by_role("link", name="Check availability")).to_be_visible()


def test_public_testimonial_and_amenities_strip(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    _prepare(e2e_server, setup_app, unlock)
    code = "\n".join(
        [
            "from app_core import services",
            "services.set_setting('public_testimonial_text', 'Quiet nights and the best sunrise coffee.')",
            "services.set_setting('public_testimonial_author', 'Mariam, stayed March')",
            "print('ok')",
        ]
    )
    _run_seed(e2e_server.data_dir, code)
    page.goto(base + "/public")
    expect(page.locator("blockquote.testimonial")).to_contain_text("Quiet nights and the best sunrise coffee.")
    expect(page.locator("blockquote.testimonial")).to_contain_text("Mariam, stayed March")
    # Seeded room amenities WiFi/Breakfast appear in the included strip.
    expect(page.locator("#included .amenity", has_text="WiFi")).to_be_visible()
    expect(page.locator("#included .amenity", has_text="Breakfast")).to_be_visible()


def test_public_empty_rooms_warm_copy(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    code = "from app_core import services\nservices.set_setting('public_page_enabled', 'true')\nprint('ok')\n"
    _run_seed(e2e_server.data_dir, code)
    page.goto(base + "/public")
    expect(page.get_by_text("putting the finishing touches on our rooms")).to_be_visible()
