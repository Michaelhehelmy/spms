"""Design-assessment regression tests (web layer)."""

from __future__ import annotations

from app_core import services
from tests.web.conftest import get_csrf, set_session


def _enable_public_with_room():
    services.set_setting("public_page_enabled", "true")
    rid = services.add_room("DAW1", "Deluxe", 100.0)
    services.update_room_public_fields(
        rid,
        "testpass",
        description="Design assessment web room",
        capacity_guests=2,
        is_public=True,
    )
    return rid


def test_public_book_auto_confirms_and_creates_reservation(client):
    _enable_public_with_room()
    page = client.get("/public")
    csrf = get_csrf(page.text)
    assert csrf
    r = client.post(
        "/public/book",
        data={
            "csrf": csrf,
            "guest_name": "Web Auto",
            "guest_phone": "+20 111 000 0001",
            "guest_email": "webauto@example.com",
            "check_in": "2027-11-01",
            "check_out": "2027-11-03",
            "guests": "2",
            "rooms": "1",
            "website": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers.get("location", "")
    assert "/public/booking/BK-" in loc
    ref = loc.split("/public/booking/")[1].split("?")[0]
    booking = services.get_booking_request(ref, phone="+20 111 000 0001")
    assert booking["status"] == "confirmed"
    assert booking["reservation_ids"]


def test_payout_update_requires_explicit_super_password(client):
    csrf = set_session(client, unlocked=True)
    missing = client.post(
        "/settings/payouts",
        data={"csrf": csrf, "destination_type": "bank", "details": "{}"},
        follow_redirects=False,
    )
    assert missing.status_code == 303
    ok = client.post(
        "/settings/payouts",
        data={
            "csrf": csrf,
            "destination_type": "bank",
            "details": "{}",
            "currency": "EGP",
            "password": "testpass",
        },
        follow_redirects=False,
    )
    assert ok.status_code == 303
    page = client.get("/settings/payouts")
    assert "Payout settings updated." in page.text


def test_rotate_api_key_rejects_sentinel_and_wrong_password(client):
    csrf = set_session(client, unlocked=True)
    for bad_password in ("__session__", "wrong"):
        r = client.post(
            "/settings/high-risk/rotate-api-key",
            data={
                "csrf": csrf,
                "key_name": "assistant_llm_api_key",
                "new_api_key": "rotated-secret",
                "password": bad_password,
            },
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        assert r.status_code == 400
    assert services.get_setting("assistant_llm_api_key", "") != "rotated-secret"

    ok = client.post(
        "/settings/high-risk/rotate-api-key",
        data={
            "csrf": csrf,
            "key_name": "assistant_llm_api_key",
            "new_api_key": "rotated-secret",
            "password": "testpass",
        },
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert services.get_setting("assistant_llm_api_key", "") == "rotated-secret"


def test_sensitive_pages_and_assistant_admin_require_unlock(client):
    set_session(client, unlocked=False)
    settings_page = client.get("/settings/rate-plans", follow_redirects=False)
    assert settings_page.status_code == 303
    assert "/unlock" in (settings_page.headers.get("location") or "")

    training = client.get(
        "/assistant/training/sources",
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert training.status_code == 403
