from __future__ import annotations

from tests.web.conftest import get_csrf, set_session


def _patch_base(monkeypatch):
    import ui.web.routes.assistant as ar

    monkeypatch.setattr(
        ar.assistant,
        "get_llm_config",
        lambda: {
            "provider": "auto",
            "response_mode": "talking",
            "local_available": False,
            "enabled": False,
            "external": False,
        },
    )
    monkeypatch.setattr(ar.assistant, "INTENT_LABELS", {"capabilities_help": "Help"}, raising=False)
    monkeypatch.setattr(ar.services, "get_setting", lambda k, d=None: "true" if k == "assistant_require_unlock" else d)
    return ar


def test_assistant_state_locked_returns_json(client, monkeypatch):
    _patch_base(monkeypatch)
    set_session(client, unlocked=False)
    r = client.get("/assistant/state", headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"})
    assert r.status_code == 403
    j = r.json()
    assert j["ok"] is False
    assert j["error"] == "unlock_required"


def test_assistant_state_returns_shared_history(client, monkeypatch):
    ar = _patch_base(monkeypatch)
    hist = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": "hi",
            "meta": "m",
            "intent": "capabilities_help",
            "source": "mock",
            "tools_used": ["t1"],
            "ui_actions": [{"type": "toast"}],
            "proposed_action": {"id": "pa1", "type": "x"},
            "feedback": {"rating": 1},
            "policy": {"effect": "allow"},
            "action_result": {"ok": True, "status": "ok"},
        },
    ]
    token = set_session(client, unlocked=True, extra={"assistant_history": hist})
    r = client.get("/assistant/state", headers={"Accept": "application/json"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert len(j["history"]) == 2
    assert j["history"][1]["feedback"]["rating"] == 1
    assert j["history"][1]["policy"]["effect"] == "allow"
    assert j["history"][1]["action_result"]["ok"] is True
    assert j["history"][1]["proposed_action"]["id"] == "pa1"
    assert "csrf_token" in j
    # ensure session still valid for follow-up
    assert token


def test_assistant_feedback_json_paths(client, monkeypatch):
    ar = _patch_base(monkeypatch)

    # locked
    token = set_session(client, unlocked=False)
    r = client.post(
        "/assistant/feedback",
        data={"csrf": token, "msg_index": 0, "rating": 1, "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 403
    assert r.json()["error"] == "unlock_required"

    # not found
    token = set_session(client, unlocked=True, extra={"assistant_history": [{"role": "user", "content": "hi"}]})
    r = client.post(
        "/assistant/feedback",
        data={"csrf": token, "msg_index": 0, "rating": 1, "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 404
    assert r.json()["ok"] is False

    # success
    hist = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "answer", "intent": "capabilities_help", "confidence": 0.9, "tools_used": [], "slots": {}, "source": "mock", "user_message": "hello"},
    ]
    token = set_session(client, unlocked=True, extra={"assistant_history": hist})
    monkeypatch.setattr(ar.assistant, "record_feedback", lambda **kwargs: None)
    r = client.post(
        "/assistant/feedback",
        data={"csrf": token, "msg_index": 1, "rating": 1, "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert j["feedback"]["rating"] == 1


def test_assistant_clear_json(client, monkeypatch):
    _patch_base(monkeypatch)
    token = set_session(client, unlocked=True, extra={"assistant_history": [{"role": "user", "content": "hi"}]})
    r = client.post(
        "/assistant/clear",
        data={"csrf": token, "widget": "1"},
        headers={"Accept": "application/json", "X-Requested-With": "assistant-widget"},
    )
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert j["history"] == []
