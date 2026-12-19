"""Single-password gate mode (SPMS_REQUIRE_UNLOCK_FOR_APP=1)."""

from __future__ import annotations

import pytest

from app_core import services
from tests.web.conftest import get_csrf, set_session


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setenv("SPMS_REQUIRE_UNLOCK_FOR_APP", "1")


def test_app_pages_redirect_to_unlock_when_locked(client, gate_on):
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303
    assert "/unlock?next=" in r.headers.get("location", "/")
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers.get("location", "").startswith("/unlock")


def test_unlock_and_health_stay_reachable_when_locked(client, gate_on):
    assert client.get("/unlock").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_unlocked_session_passes_gate(client, gate_on):
    set_session(client, unlocked=True)
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 200


def test_gate_off_by_default_serves_pages(client, monkeypatch):
    monkeypatch.delenv("SPMS_REQUIRE_UNLOCK_FOR_APP", raising=False)
    # The app-wide gate is off by default: public pages are served...
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200
    # ...but handler-level gates still apply (/settings renders stored settings).
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303
    assert "/unlock" in r.headers.get("location", "")
    set_session(client, unlocked=True)
    assert client.get("/settings", follow_redirects=False).status_code == 200


def test_public_paths_exempt_from_gate(client, gate_on):
    services.set_setting("public_page_enabled", "true")
    r = client.get("/public")
    assert r.status_code == 200
    cat = client.get("/api/public/catalog")
    assert cat.status_code == 200


def test_mutation_requires_unlock_under_gate(client, gate_on):
    token = set_session(client, unlocked=False)
    r = client.post(
        "/settings/save",
        data={"csrf": token, "password": "testpass"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "/unlock" in r.headers.get("location", "")
