"""Contracts for the canonical app + assistant action layer."""

from __future__ import annotations

import pytest

from app_core import commands
from app_core.assistant import actions


def test_record_payment_canonicalizes_and_calls_service_once(monkeypatch):
    calls = []

    def fake_record_payment(*args, **kwargs):
        calls.append((args, kwargs))
        return 77

    monkeypatch.setattr(commands.services, "record_payment", fake_record_payment)
    outcome = commands.execute_action(
        "record_payment",
        {
            "rid": "1",
            "amount": "10.50",
            "payment_method": "Cash",
            "reference": "ref",
            "allocation_json": {"accommodation": 10.5},
            "idempotency_key": "pay-1",
        },
        commands.ActionContext(source="web", unlocked=True, confirmed=True),
    )
    assert outcome.ok and outcome.data == 77
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (1, 10.5, "Cash")
    assert kwargs["reference"] == "ref"
    assert kwargs["idempotency_key"] == "pay-1"
    assert kwargs["allocation_json"] == {"accommodation": 10.5}
    assert outcome.effects["payment_id"] == 77


def test_add_pos_item_rejects_fractional_quantity_without_side_effect(monkeypatch):
    called = False

    def fail(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("must not execute")

    monkeypatch.setattr(commands.services, "add_pos_item", fail)
    outcome = commands.execute_action(
        "add_pos_item",
        {"reservation_id": 1, "desc": "X", "qty": 1.5, "price": 1},
        commands.ActionContext(confirmed=True, unlocked=True, session_id="t", actor="tester"),
    )
    assert not outcome.ok and outcome.status == "validation_failed"
    assert not called


def test_assistant_payment_is_thin_adapter_over_same_action(monkeypatch):
    calls = []
    monkeypatch.setattr(
        commands.services,
        "record_payment",
        lambda *args, **kwargs: calls.append((args, kwargs)) or 88,
    )
    out = actions._exec_record_payment(
        {"reservation_id": 1, "amount": 5, "method": "Cash", "reference": "assistant"},
        {"reservation": {"id": 1}, "ui_context": {"source": "assistant", "unlocked": True, "confirmed": True, "proofs": {"confirmed": True}}},
    )
    assert out["result"] == 88
    assert out["affected_ids"]["payment_id"] == 88
    assert len(calls) == 1 and calls[0][1]["reference"] == "assistant"


def test_book_activity_does_not_silently_default_invalid_quantity(monkeypatch):
    monkeypatch.setattr(commands.services, "book_activity", lambda *a, **k: pytest.fail("must not execute"))
    outcome = commands.execute_action(
        "book_activity",
        {"reservation_id": 1, "activity_id": 2, "quantity": "junk"},
        commands.ActionContext(confirmed=True, unlocked=True, session_id="t", actor="tester"),
    )
    assert not outcome.ok and outcome.status == "validation_failed"


def test_create_reservation_preserves_notes_and_uses_shared_service(monkeypatch):
    captured = {}
    monkeypatch.setattr(commands.services, "get_room", lambda room_id: {"id": room_id, "base_price": 50})
    monkeypatch.setattr(commands.services, "create_reservation", lambda **kwargs: captured.update(kwargs) or 9)
    outcome = commands.execute_action(
        "create_reservation",
        {
            "guest_name": "A",
            "room_id": 1,
            "check_in": "2026-12-01",
            "check_out": "2026-12-02",
            "source_detail": "web",
            "market_segment": "direct",
            "booking_notes": "booking",
            "notes": "notes",
        },
        commands.ActionContext(confirmed=True, unlocked=True, session_id="t", actor="tester"),
    )
    assert outcome.ok and outcome.data == 9
    assert captured["agreed_nightly_rate"] == 50
    assert captured["source_detail"] == "web"
    assert captured["market_segment"] == "direct"
    assert captured["booking_notes"] == "booking"
    assert captured["notes"] == "notes"
