"""Assistant writes toggle + Allow/Disallow modal + proposal gate."""

from __future__ import annotations

import time
from pathlib import Path

from app_core import services
from tests.web.conftest import get_csrf, set_session

ROOT = Path(__file__).resolve().parents[2]


def _setting() -> str:
    return str(services.get_setting("assistant_writes_enabled", "false")).lower()


def test_writes_toggle_locked_is_redirected_to_unlock(client):
    services.set_setting("assistant_writes_enabled", "false")
    token = set_session(client, unlocked=False)
    r = client.post(
        "/assistant/writes-toggle",
        data={"csrf": token, "writes_enabled": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "/unlock?next=" in r.headers.get("location", "")
    assert _setting() == "false"

    # Widget/JSON callers get a structured refusal instead of a redirect.
    token = set_session(client, unlocked=False)
    r = client.post(
        "/assistant/writes-toggle",
        data={"csrf": token, "enabled": "1", "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["writes_enabled"] is False
    assert _setting() == "false"


def test_writes_toggle_json_flips_persisted_setting(client):
    token = set_session(client, unlocked=True)
    r = client.post(
        "/assistant/writes-toggle",
        data={"csrf": token, "enabled": "1", "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True, "writes_enabled": True}
    assert _setting() == "true"

    token = set_session(client, unlocked=True)
    r = client.post(
        "/assistant/writes-toggle",
        data={"csrf": token, "enabled": "0", "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True, "writes_enabled": False}
    assert _setting() == "false"


def test_writes_toggle_page_form(client):
    services.set_setting("assistant_writes_enabled", "false")
    token = set_session(client, unlocked=True)
    r = client.post(
        "/assistant/writes-toggle",
        data={"csrf": token, "writes_enabled": "1"},
        follow_redirects=True,
    )
    assert r.status_code == 200
    assert _setting() == "true"
    assert "Assistant writes enabled" in r.text
    assert 'id="assistant-writes-toggle"' in r.text
    assert "checked" in r.text


def test_assistant_page_renders_writes_toggle_off_by_default(client):
    services.set_setting("assistant_writes_enabled", "false")
    set_session(client, unlocked=True)
    r = client.get("/assistant")
    assert r.status_code == 200
    assert 'id="assistant-writes-toggle"' in r.text
    assert "Assistant writes" in r.text
    assert "off — read-only chat" in r.text


def test_engine_proposal_blocked_when_writes_disabled(clean_db, monkeypatch):
    from app_core.assistant import actions, engine

    services.set_setting("assistant_writes_enabled", "false")

    def boom(*args, **kwargs):
        raise AssertionError("create_proposal must not run while writes are disabled")

    monkeypatch.setattr(actions, "create_proposal", boom)
    res = engine._maybe_propose_action(
        "propose_add_pos_item",
        "add item to reservation #1",
        {"reservation_id": 1, "item_id": 1, "qty": 1},
        ui_context={},
    )
    assert res is not None
    assert res["source"] == "writes_disabled"
    assert res["proposed_action"] is None
    assert res["data"]["writes_enabled"] is False
    assert "disabled" in res["answer"].lower()


def test_engine_proposal_allowed_when_writes_enabled(clean_db, monkeypatch):
    from app_core.assistant import actions, engine

    services.set_setting("assistant_writes_enabled", "true")
    calls = []

    def fake_create(action_type, args, ui_context=None):
        calls.append((action_type, dict(args or {})))
        return {
            "ok": True,
            "id": "act-toggle-1",
            "action_id": "act-toggle-1",
            "action_type": action_type,
            "type": action_type,
            "summary": "Add POS item",
            "prechecks": {"ok": True},
            "policy": {"effect": "ask", "requires_confirmation": True},
        }

    monkeypatch.setattr(actions, "create_proposal", fake_create)
    res = engine._maybe_propose_action(
        "propose_add_pos_item",
        "add item to reservation #1",
        {"reservation_id": 1, "item_id": 1, "qty": 1},
        ui_context={},
    )
    assert calls and calls[0][0] == "propose_add_pos_item"
    assert res is not None
    assert res["proposed_action"] is not None
    assert res["needs_confirmation"] is True


def test_write_draft_blocked_when_writes_disabled(client, monkeypatch):
    import ui.web.routes.assistant as ar

    services.set_setting("assistant_writes_enabled", "false")

    def boom(*args, **kwargs):
        raise AssertionError("create_proposal must not run while writes are disabled")

    monkeypatch.setattr(ar, "create_proposal", boom)
    draft = {"action_type": "propose_add_pos_item", "args": {"reservation_id": 1}}
    token = set_session(
        client,
        unlocked=True,
        extra={ar.PENDING_WRITE_DRAFT_SESSION_KEY: dict(draft), "assistant_history": []},
    )
    r = client.post(
        "/assistant/ask",
        data={"csrf": token, "message": "item_id=1 qty=2"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "writes are currently" in r.text and "disabled" in r.text
    assert "assistant-action-modal-backdrop" not in r.text


def _pending(**over):
    pending = {
        "id": "act-modal-1",
        "type": "propose_add_pos_item",
        "summary": "Add POS item",
        "resolved": {"reservation": {"id": 2}, "item": {"id": 5}},
        "preview": {"qty": 1},
        "prechecks": {"ok": True, "errors": [], "warnings": [], "checks": []},
        "policy": {
            "effect": "ask",
            "matched_rule_id": "safety-ask-sensitive-writes",
            "reason": "Sensitive/write actions require explicit confirmation.",
            "requires_confirmation": True,
        },
        "expires_at_ts": int(time.time()) + 600,
        "expires_at": "2099-01-01T00:00:00Z",
    }
    pending.update(over)
    return pending


def test_pending_action_renders_allow_disallow_modal(client):
    import ui.web.routes.assistant as ar

    set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: _pending(), "assistant_history": []})
    r = client.get("/assistant")
    assert r.status_code == 200
    assert "assistant-action-modal-backdrop" in r.text
    assert ">Allow<" in r.text
    assert ">Disallow<" in r.text


def test_denied_pending_renders_modal_without_allow(client):
    import ui.web.routes.assistant as ar

    pending = _pending(
        policy={
            "effect": "deny",
            "matched_rule_id": "deny-payments",
            "reason": "Payments blocked by property policy",
            "requires_confirmation": True,
        }
    )
    set_session(client, unlocked=True, extra={ar.PENDING_ACTION_SESSION_KEY: pending, "assistant_history": []})
    page = client.get("/assistant")
    csrf = get_csrf(page.text)
    r = client.post("/assistant/ask", data={"csrf": csrf, "message": ""}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "assistant-action-modal-backdrop" in r.text
    assert ">Allow<" not in r.text
    assert ">Disallow<" in r.text


def test_widget_static_has_writes_toggle_and_allow_modal():
    js = (ROOT / "ui" / "web" / "static" / "assistant_widget.js").read_text(encoding="utf-8")
    assert "pm-aw-writes-toggle" in js
    assert "pm-aw-modal-backdrop" in js
    assert "/assistant/writes-toggle" in js
    assert ">Allow<" in js
    assert ">Disallow<" in js
