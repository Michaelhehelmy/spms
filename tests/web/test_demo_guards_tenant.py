from __future__ import annotations

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

from app_core import demo, mode, tenant
from tests.web.conftest import get_csrf, set_session


def test_tenant_context_defaults_and_set_reset():
    # Default
    assert tenant.get_current_tenant_id() == "local-default"
    tok = tenant.set_current_tenant_id("tenant-a")
    try:
        assert tenant.get_current_tenant_id() == "tenant-a"
    finally:
        tenant.reset_current_tenant_id(tok)
    assert tenant.get_current_tenant_id() == "local-default"

    tok2 = tenant.set_current_tenant_id("")
    try:
        assert tenant.get_current_tenant_id() == "local-default"
    finally:
        tenant.reset_current_tenant_id(tok2)

    diag = tenant.tenant_diagnostics()
    assert diag["tenant_id"] == "local-default"
    assert diag["default_tenant_id"] == "local-default"
    assert diag["source"] == "contextvar"


def test_tenant_middleware_sets_request_context(client, web_app):
    @web_app.get("/__test_tenant")
    def _tenant_probe(request: Request):
        return JSONResponse(
            {
                "tenant_id": tenant.get_current_tenant_id(),
                "state_tenant": getattr(request.state, "tenant_id", None),
            }
        )

    r = client.get("/__test_tenant")
    assert r.status_code == 200
    data = r.json()
    assert data["tenant_id"] == "local-default"
    assert data["state_tenant"] == "local-default"


def test_demo_banner_visible_in_demo_mode(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    r = client.get("/login" if False else "/unlock")
    # unlock page extends base and is accessible
    assert r.status_code == 200
    assert "Demo environment — data may reset periodically." in r.text


def test_demo_banner_hidden_in_local_mode(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    r = client.get("/unlock")
    assert r.status_code == 200
    assert "Demo environment — data may reset periodically." not in r.text


def test_demo_guard_blocks_update_apply_html_with_flash(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    r = client.post(
        "/settings/updates/apply",
        data={"csrf": csrf, "confirm": "UPDATE APP"},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers.get("location", "")
    assert "/settings" in loc
    # Follow redirect to see flash
    r2 = client.get(loc)
    assert r2.status_code == 200
    assert "App updates are disabled in demo mode." in r2.text


def test_demo_guard_blocks_update_apply_now_json_403(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    r = client.post(
        "/updates/apply-now",
        data={"csrf": csrf},
        headers={"Accept": "application/json", "X-CSRF-Token": csrf},
    )
    assert r.status_code == 403
    body = r.json()
    assert body.get("demo_mode") is True
    assert body.get("action") == "update_apply"
    assert "disabled in demo mode" in body.get("detail", "").lower()


def test_demo_guard_blocks_dangerous_patterns_even_without_route(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    # backup restore
    r = client.post(
        "/settings/backup/restore",
        data={"csrf": csrf},
        headers={"Accept": "application/json", "X-CSRF-Token": csrf},
    )
    assert r.status_code == 403
    assert r.json().get("action") == "restore_backup"

    csrf = set_session(client, unlocked=True)
    r = client.post(
        "/settings/factory-reset",
        data={"csrf": csrf},
        headers={"Accept": "application/json", "X-CSRF-Token": csrf},
    )
    assert r.status_code == 403
    assert r.json().get("action") == "factory_reset"

    csrf = set_session(client, unlocked=True)
    r = client.post(
        "/settings/secret/rotate",
        data={"csrf": csrf},
        headers={"Accept": "application/json", "X-CSRF-Token": csrf},
    )
    assert r.status_code == 403
    assert r.json().get("action") == "secret_rotation"


def test_demo_guard_does_not_block_in_local_mode(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    csrf = set_session(client, unlocked=True)
    r = client.post(
        "/settings/updates/apply",
        data={"csrf": csrf, "confirm": "UPDATE APP"},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    # Should not be blocked by demo guard; it may redirect to settings with update result (git not repo -> error flash),
    # but must not contain demo-disabled message.
    assert r.status_code == 303
    loc = r.headers.get("location", "")
    r2 = client.get(loc)
    assert "App updates are disabled in demo mode." not in r2.text


def test_demo_guard_allows_safe_post_in_demo_mode(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    # A normal safe endpoint should not be blocked by demo guard. /lock is safe.
    csrf = set_session(client, unlocked=True)
    r = client.post("/lock", data={"csrf": csrf}, follow_redirects=False)
    # /lock redirects; should not be 403 demo guard
    assert r.status_code != 403
    assert "disabled in demo mode" not in r.text.lower()
