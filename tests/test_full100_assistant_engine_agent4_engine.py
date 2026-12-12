from __future__ import annotations

import app_core.assistant.engine as engine


def test_maybe_propose_action_policy_denied(monkeypatch):
    """Covers engine.py 257-268 (denied action proposal path)."""
    import app_core.assistant.actions as actions
    monkeypatch.setattr(engine, "_assistant_writes_enabled", lambda: True)

    monkeypatch.setattr(
        actions,
        "create_proposal",
        lambda action_type, args, ui_context=None: {
            "ok": True,
            "status": "denied",
            "summary": "Record payment",
            "prechecks": {"ok": True},
            "policy": {"effect": "deny", "reason": "Blocked by admin policy", "matched_rule_id": "R1"},
            "errors": [],
        },
    )

    out = engine._maybe_propose_action(
        "propose_record_payment",
        "record payment reservation #5 amount 100 cash",
        {"reservation_id": 5, "amount": 100.0, "method": "Cash"},
        ui_context={},
    )
    assert out is not None
    assert out["ok"] is False
    assert out["source"] == "policy_deny"
    assert out["proposed_action"] is None
    assert "Action blocked by policy" in out["answer"]
    assert "R1" in out["answer"]
    assert "Blocked by admin policy" in out["answer"]


def test_maybe_propose_action_ok_includes_policy_note(monkeypatch):
    """Covers engine.py 288 (policy note in allowed proposal)."""
    import app_core.assistant.actions as actions
    monkeypatch.setattr(engine, "_assistant_writes_enabled", lambda: True)

    monkeypatch.setattr(
        actions,
        "create_proposal",
        lambda action_type, args, ui_context=None: {
            "ok": True,
            "status": "pending_confirmation",
            "summary": "Record payment",
            "prechecks": {"ok": True},
            "policy": {"effect": "ask", "reason": "Needs confirmation", "matched_rule_id": "P-ASK"},
            "errors": [],
        },
    )

    out = engine._maybe_propose_action(
        "propose_record_payment",
        "record payment reservation #5 amount 100 cash",
        {"reservation_id": 5, "amount": 100.0, "method": "Cash"},
        ui_context={},
    )
    assert out is not None
    assert out["ok"] is True
    assert out["needs_confirmation"] is True
    assert "**Policy:** ask (P-ASK) — Needs confirmation" in out["answer"]


def test_maybe_propose_action_validation_failed_uses_proposal_errors(monkeypatch):
    """Covers engine.py 308 (errs fallback from proposal.errors)."""
    import app_core.assistant.actions as actions
    monkeypatch.setattr(engine, "_assistant_writes_enabled", lambda: True)

    monkeypatch.setattr(
        actions,
        "create_proposal",
        lambda action_type, args, ui_context=None: {
            "ok": False,
            "status": "invalid",
            "summary": "Record payment",
            "prechecks": {"ok": False, "errors": [], "warnings": []},
            "policy": {"effect": "allow"},
            "errors": ["Reservation not found"],
        },
    )
    monkeypatch.setattr(actions, "get_action_metadata", lambda action_type: {"required_slots": []})

    out = engine._maybe_propose_action(
        "propose_record_payment",
        "record payment reservation #5 amount 100 cash",
        {"reservation_id": 5, "amount": 100.0, "method": "Cash"},
        ui_context={},
    )
    assert out is not None
    assert out["ok"] is False
    assert "Reservation not found" in out["answer"]
    assert "validation failed" in out["answer"].lower()


def test_maybe_propose_action_missing_slots_metadata_exception(monkeypatch):
    """Covers engine.py 319-320 (metadata lookup exception)."""
    import app_core.assistant.actions as actions
    monkeypatch.setattr(engine, "_assistant_writes_enabled", lambda: True)

    monkeypatch.setattr(
        actions,
        "create_proposal",
        lambda action_type, args, ui_context=None: {
            "ok": False,
            "status": "invalid",
            "summary": "Record payment",
            "prechecks": {"ok": False, "errors": ["Name is required"], "warnings": []},
            "policy": {"effect": "allow"},
            "errors": [],
        },
    )

    def boom_meta(action_type):
        raise RuntimeError("meta broken")

    monkeypatch.setattr(actions, "get_action_metadata", boom_meta)

    out = engine._maybe_propose_action(
        "propose_record_payment",
        "record payment reservation #5 amount 100 cash",
        {"reservation_id": 5, "amount": 100.0, "method": "Cash"},
        ui_context={},
    )
    assert out is not None
    assert out["ok"] is False
    assert "Name is required" in out["answer"]


def test_maybe_propose_action_missing_slots_with_errors(monkeypatch):
    """Covers engine.py 355 (issues found appended when missing slots and errs)."""
    import app_core.assistant.actions as actions
    monkeypatch.setattr(engine, "_assistant_writes_enabled", lambda: True)

    monkeypatch.setattr(
        actions,
        "create_proposal",
        lambda action_type, args, ui_context=None: {
            "ok": False,
            "status": "invalid",
            "summary": "Record payment",
            "prechecks": {"ok": False, "errors": ["Amount missing"], "warnings": []},
            "policy": {"effect": "allow"},
            "errors": [],
        },
    )
    # require a slot that is not present in args
    monkeypatch.setattr(actions, "get_action_metadata", lambda action_type: {"required_slots": ["reservation_id", "amount", "method", "notes"]})

    out = engine._maybe_propose_action(
        "propose_record_payment",
        "record payment reservation #5 amount 100 cash",
        {"reservation_id": 5, "amount": 100.0, "method": "Cash"},
        ui_context={},
    )
    assert out is not None
    assert out["ok"] is False
    assert out.get("needs_clarification") is True
    assert "**Missing:**" in out["answer"]
    assert "notes" in out["answer"]
    assert "Issues I found" in out["answer"]
    assert "Amount missing" in out["answer"]
