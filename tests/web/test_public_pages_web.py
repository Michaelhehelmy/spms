"""Public tenant page + booking flow + media upload/serving + manager inbox."""

from __future__ import annotations

import pytest

from app_core import services
from tests.web.conftest import get_csrf, set_session

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _enable_public_with_room():
    services.set_setting("public_page_enabled", "true")
    services.set_setting("property_phone", "+20 100 200 3000")
    rid = services.add_room("W1", "Deluxe", 100.0)
    services.update_room_public_fields(
        rid,
        "testpass",
        description="Sea-view deluxe",
        capacity_guests=3,
        amenities="AC, Wi-Fi",
        is_public=True,
    )
    return rid


def test_public_page_disabled_by_default_404(client):
    r = client.get("/public")
    assert r.status_code == 404


def test_public_page_and_catalog(client):
    _enable_public_with_room()
    r = client.get("/public")
    assert r.status_code == 200
    assert "Deluxe" in r.text
    assert "Sea-view deluxe" in r.text
    assert "+20 100 200 3000" in r.text

    cat = client.get("/api/public/catalog")
    assert cat.status_code == 200
    body = cat.json()
    assert body["ok"] is True
    assert body["room_types"][0]["room_type"] == "Deluxe"
    assert body["property"]["phone"] == "+20 100 200 3000"


def test_root_redirects_to_public_on_alias_host(client, monkeypatch):
    _enable_public_with_room()
    monkeypatch.setenv("SPMS_TENANT_HOST_ALIASES", "acaciacamp.com=local-default")
    r = client.get("/", headers={"Host": "acaciacamp.com"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers.get("location") == "/public"
    # Non-alias hosts keep serving the app dashboard at root.
    r2 = client.get("/", headers={"Host": "testserver"}, follow_redirects=False)
    assert r2.status_code == 200


def test_robots_and_sitemap(client):
    _enable_public_with_room()
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "/sitemap.xml" in robots.text
    assert "Allow: /" in robots.text
    for _path in ("/spms", "/admin", "/api", "/files", "/assistant"):
        assert f"Disallow: {_path}" in robots.text
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "<loc>http://testserver/</loc>" in sitemap.text
    assert "<lastmod>" in sitemap.text


def test_sitemap_excludes_app_routes(client):
    _enable_public_with_room()
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    for bad in ("/spms", "/admin", "/assistant"):
        assert bad not in sitemap.text


def test_robots_sitemap_canonical_host(client, monkeypatch):
    _enable_public_with_room()
    monkeypatch.setenv("SPMS_TENANT_HOST_ALIASES", "example.com=local-default")
    robots = client.get("/robots.txt", headers={"Host": "testserver"})
    assert "Sitemap: http://example.com/sitemap.xml" in robots.text
    sitemap = client.get("/sitemap.xml", headers={"Host": "testserver"})
    assert "<loc>http://example.com/" in sitemap.text


def test_public_page_mobile_markers(client):
    from pathlib import Path

    _enable_public_with_room()
    services.set_setting("whatsapp_number", "+20 100 200 3000")
    services.set_setting("property_address", "1 Beach Road, Dahab")
    r = client.get("/public")
    assert r.status_code == 200
    assert "bottom-bar" in r.text
    assert "data-step" in r.text  # guest/room steppers
    assert "wa.me/201002003000" in r.text
    # WhatsApp message is built from the live booking form at click time.
    assert "buildWaText" in r.text and "refreshWaLinks" in r.text
    assert "google.com/maps/search" in r.text
    assert "tel:" in r.text
    assert "IntersectionObserver" in r.text
    root = Path(__file__).resolve().parents[2]
    tpl = (root / "ui" / "web" / "templates" / "public" / "site.html").read_text(encoding="utf-8")
    tpl += (root / "ui" / "web" / "templates" / "public" / "_style.html").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in tpl
    assert "unpkg.com" not in tpl and "cdn." not in tpl


def test_public_availability_api(client):
    _enable_public_with_room()
    r = client.get(
        "/api/public/availability",
        params={"check_in": "2027-05-01", "check_out": "2027-05-03", "guests": 2, "rooms": 1},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["estimate"]["total_amount"] > 0
    bad = client.get(
        "/api/public/availability",
        params={"check_in": "2027-05-03", "check_out": "2027-05-01", "guests": 2, "rooms": 1},
    )
    assert bad.status_code == 400


def test_public_booking_flow_and_manager_inbox(client):
    _enable_public_with_room()
    services.set_setting("whatsapp_number", "+20 100 200 3000")
    page = client.get("/public")
    csrf = get_csrf(page.text)
    assert csrf
    r = client.post(
        "/public/book",
        data={
            "csrf": csrf,
            "guest_name": "Web Guest",
            "guest_phone": "+20 111 222 3333",
            "guest_email": "web@example.com",
            "check_in": "2027-06-01",
            "check_out": "2027-06-03",
            "guests": "2",
            "rooms": "1",
            "notes": "Late arrival",
            "website": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers.get("location", "")
    assert "/public/booking/BK-" in loc
    ref = loc.split("/public/booking/")[1].split("?")[0]

    status_page = client.get(loc)
    assert status_page.status_code == 200
    assert ref in status_page.text
    assert "pending" in status_page.text.lower()
    # Receipt WhatsApp link carries the full reservation in its message text.
    assert "wa.me/201002003000?text=" in status_page.text
    assert "2027-06-01" in status_page.text and "2027-06-03" in status_page.text
    assert "Web" in status_page.text and "Guest" in status_page.text
    assert "Late" in status_page.text and "arrival" in status_page.text
    # Wrong phone -> booking hidden.
    assert client.get(f"/public/booking/{ref}?phone=999").status_code == 404

    # Manager inbox: locked first, then unlocked list + confirm.
    locked = client.get("/booking-requests", follow_redirects=False)
    assert locked.status_code == 303
    token = set_session(client, unlocked=True)
    inbox = client.get("/booking-requests")
    assert inbox.status_code == 200
    assert ref in inbox.text
    csrf2 = get_csrf(inbox.text) or token
    r2 = client.post(
        f"/booking-requests/{ref}/confirm",
        data={"csrf": csrf2, "password": "testpass"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    booking = services.get_booking_request(ref, phone="+20 111 222 3333")
    assert booking["status"] == "confirmed"
    assert booking["reservation_ids"]


def test_media_upload_and_serve(client):
    _enable_public_with_room()
    token = set_session(client, unlocked=True)
    r = client.post(
        "/settings/public-media/upload",
        data={"csrf": token},
        files={"file": ("room.png", PNG_BYTES, "image/png")},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["key"].startswith("tenants/")
    served = client.get(body["url"])
    assert served.status_code == 200
    assert served.headers.get("content-type", "").startswith("image/png")
    assert served.content[:8] == PNG_BYTES[:8]

    bad = client.post(
        "/settings/public-media/upload",
        data={"csrf": token},
        files={"file": ("notes.txt", b"hello not an image", "text/plain")},
        headers={"Accept": "application/json"},
    )
    assert bad.status_code == 400


def test_media_cross_tenant_key_404(client):
    _enable_public_with_room()
    r = client.get("/media/tenants/other-camp/medias/nope.png")
    assert r.status_code == 404


def test_room_type_page_and_seo(client):
    _enable_public_with_room()
    services.set_setting("faq_text", "Q: Are pets allowed?\nA: Small dogs welcome.\n\nQ: Parking?\nA: Free on site.")
    services.set_setting("google_business_url", "https://www.google.com/maps/place/Acacia")
    r = client.get("/public/rooms/deluxe")
    assert r.status_code == 200
    assert 'rel="canonical"' in r.text
    assert "/public/rooms/deluxe" in r.text
    assert '"@type":"Room"' in r.text
    missing = client.get("/public/rooms/no-such-type")
    assert missing.status_code == 404

    home = client.get("/public")
    assert "Are pets allowed?" in home.text
    assert '"@type":"FAQPage"' in home.text
    assert "https://www.google.com/maps/place/Acacia" in home.text


def test_calendar_api_and_ics_and_export(client):
    _enable_public_with_room()
    cal = client.get("/api/public/calendar", params={"month": "2027-01"})
    assert cal.status_code == 200
    days = cal.json()["days"]
    assert len(days) == 31
    assert days[0]["total"] >= 1

    booking = services.create_booking_request(
        "Export Guest", "+20 555", "export@example.com", "2027-07-01", "2027-07-03", 2, 1,
        utm_json='{"utm_source":"google","utm_medium":"cpc","utm_campaign":"summer"}', gclid="gclid-123",
    )
    ics = client.get(f"/public/booking/{booking['reference']}.ics", params={"phone": "+20 555"})
    assert ics.status_code == 200
    assert "BEGIN:VEVENT" in ics.text
    assert booking["reference"] in ics.text

    token = set_session(client, unlocked=True)
    exported = client.get("/booking-requests/export.csv", headers={"x-csrf-token": token})
    # Confirm first so the confirmed-only export includes it.
    from tests.web.conftest import get_csrf as _gc

    inbox = client.get("/booking-requests")
    csrf = _gc(inbox.text) or token
    client.post(
        f"/booking-requests/{booking['reference']}/confirm",
        data={"csrf": csrf, "password": "testpass"},
        follow_redirects=False,
    )
    exported = client.get("/booking-requests/export.csv")
    assert exported.status_code == 200
    assert booking["reference"] in exported.text
    assert "gclid-123" in exported.text
    assert "summer" in exported.text
    assert "Export Guest" not in exported.text
    assert "export@example.com" not in exported.text


def test_media_upload_generates_thumbs(client):
    import io as _io

    Image = pytest.importorskip("PIL.Image")

    _enable_public_with_room()
    token = set_session(client, unlocked=True)
    buf = _io.BytesIO()
    Image.new("RGB", (32, 24), (200, 100, 50)).save(buf, format="PNG")
    r = client.post(
        "/settings/public-media/upload",
        data={"csrf": token},
        files={"file": ("room.png", buf.getvalue(), "image/png")},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["key"].endswith(".webp")
    assert body["thumbs"]
    card = client.get(f"{body['url']}?size=card")
    assert card.status_code == 200
    assert card.headers.get("content-type", "").startswith("image/webp")


def test_public_html_pages_are_no_store(client):
    # HTML pages embed a per-session CSRF token; shared caching served stale
    # tokens and broke every booking POST with 400 Invalid CSRF token.
    _enable_public_with_room()
    r = client.get("/public")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "")

    r2 = client.get("/public/rooms/deluxe")
    assert r2.status_code == 200
    assert "no-store" in r2.headers.get("cache-control", "")


def test_public_booking_page_is_no_store(client):
    _enable_public_with_room()
    page = client.get("/public")
    csrf = get_csrf(page.text)
    assert csrf
    r = client.post(
        "/public/book",
        data={
            "csrf": csrf,
            "check_in": "2027-03-01",
            "check_out": "2027-03-03",
            "guests": "2",
            "rooms": "1",
            "guest_name": "Cache Probe",
            "guest_phone": "01000000000",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text[:200]
    ref = r.headers["location"].split("/public/booking/")[1].split("?")[0]
    page2 = client.get(f"/public/booking/{ref}?phone=01000000000")
    assert page2.status_code == 200
    assert "no-store" in page2.headers.get("cache-control", "")


def test_register_page_is_no_store(client, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_REGISTRATION_ENABLED", "1")
    r = client.get("/register")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "")
