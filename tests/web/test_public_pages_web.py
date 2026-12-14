"""Public tenant page + booking flow + media upload/serving + manager inbox."""

from __future__ import annotations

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
    assert "Allow: /public/" in robots.text
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "<loc>http://testserver/public</loc>" in sitemap.text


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
    assert "google.com/maps/search" in r.text
    assert "tel:" in r.text
    assert "IntersectionObserver" in r.text
    tpl = (
        Path(__file__).resolve().parents[2] / "ui" / "web" / "templates" / "public" / "site.html"
    ).read_text(encoding="utf-8")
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
    booking = services.get_booking_request(ref)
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
