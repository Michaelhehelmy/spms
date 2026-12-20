from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core import commands, services
from app_core.commands import ActionContext, ActionError


def test_int_empty_required_and_read_limit_default():
    with pytest.raises(ActionError):
        commands._int("", field_name="x", required=True)
    # 715: when _int returns None, _read_limit falls back to default
    assert commands._read_limit(None, field_name="limit", default=20) == 20


def test_inventory_for_row_keys_and_resolve_barcode_exception(monkeypatch):
    # 252: row is not Mapping but has keys()
    class RowLike:
        def keys(self):
            return ["id", "item_name", "selling_price"]
        def __getitem__(self, k):
            return {"id": 1, "item_name": "Soda", "selling_price": 50.0}[k]
    monkeypatch.setattr(commands.services, "get_inventory_item", lambda inv_id: RowLike())
    got = commands._inventory_for(1)
    assert got["item_name"] == "Soda"

    # 287: resolve_barcode exception
    monkeypatch.setattr(commands.services, "resolve_barcode", lambda code: (_ for _ in ()).throw(RuntimeError("bad")))
    assert commands._resolve_barcode("abc") is None


def test_add_pos_item_missing_desc_price_and_activity_id(clean_db, monkeypatch):
    # missing desc (320/322)
    monkeypatch.setattr(commands.services, "get_inventory_item", lambda inv_id: {"id": 1, "item_name": "", "selling_price": 10.0})
    res = commands.execute_action(
        "add_pos_item",
        {"reservation_id": 1, "qty": 1, "inv_id": 1, "desc": "", "price": 10.0},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res.ok is False
    assert "desc is required" in str(res.error)

    # price required when cannot infer (332)
    monkeypatch.setattr(commands.services, "get_inventory_item", lambda inv_id: {"id": 1, "item_name": "Thing", "selling_price": None})
    res2 = commands.execute_action(
        "add_pos_item",
        {"reservation_id": 1, "qty": 1, "inv_id": 1, "desc": "Thing"},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res2.ok is False
    assert "price is required" in str(res2.error)

    # negative price (334)
    res3 = commands.execute_action(
        "add_pos_item",
        {"reservation_id": 1, "qty": 1, "inv_id": 1, "desc": "Thing", "price": -1},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res3.ok is False
    assert "price cannot be negative" in str(res3.error)

    # activity_id included in kwargs (346) - use real reservation/inventory? easier monkeypatch add_pos_item
    captured = {}
    monkeypatch.setattr(commands.services, "add_pos_item", lambda *a, **k: captured.update({"a": a, "k": k}) or {"pos_id": 9})
    monkeypatch.setattr(commands.services, "get_inventory_item", lambda inv_id: {"id": 1, "item_name": "Thing", "selling_price": 10.0})
    res = commands.execute_action(
        "add_pos_item",
        {"reservation_id": 1, "qty": 1, "inv_id": 1, "desc": "Thing", "price": 10.0, "activity_id": 7},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res.ok is True
    assert captured["k"]["activity_id"] == 7


def test_walkin_keys_and_item_price_branches(monkeypatch):
    # 369,373-374: _walkin_keys returns name and extras; also covers nested spec lookup
    keys = commands._walkin_keys("inv_id", "inv_id", "extra")
    assert "inv_id" in keys
    assert "extra" in keys
    # 404/406 price required/negative
    monkeypatch.setattr(commands.services, "get_inventory_item", lambda inv_id: {"id": 1, "item_name": "X", "selling_price": None})
    with pytest.raises(ActionError, match="price is required"):
        commands._walkin_item({"inv_id": 1, "qty": 1, "desc": "X"}, 0)
    with pytest.raises(ActionError, match="price cannot be negative"):
        commands._walkin_item({"inv_id": 1, "qty": 1, "desc": "X", "price": -5}, 0)


def test_record_payment_book_activity_create_reservation_branches(clean_db, monkeypatch):
    # 454 amount must be positive
    res = commands.execute_action(
        "record_payment",
        {"reservation_id": 1, "amount": 0, "method": "Cash"},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res.ok is False
    assert "amount must be positive" in str(res.error)

    # 509 quantity invalid for book_activity
    resb = commands.execute_action(
        "book_activity",
        {"reservation_id": 1, "activity_id": 1, "quantity": 0},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert resb.ok is False
    assert "quantity must be a positive integer" in str(resb.error)

    # 512 scheduled_at coerced to str
    captured = {}
    monkeypatch.setattr(commands.services, "book_activity", lambda *a, **k: captured.update(k) or {"pos_id": 1})
    res = commands.execute_action(
        "book_activity",
        {"reservation_id": 1, "activity_id": 2, "quantity": 1, "scheduled_at": 20261201},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res.ok is True
    assert captured["scheduled_at"] == "20261201"

    # 533-534 guest_id lookup fills guest_name
    monkeypatch.setattr(commands.services, "get_guest_by_id", lambda gid: {"id": gid, "name": "Guest A"})
    monkeypatch.setattr(commands.services, "get_all_rooms", lambda: [{"id": 5, "room_number": "101", "base_price": 100.0}])
    monkeypatch.setattr(commands.services, "get_room", lambda rid: {"id": rid, "base_price": 100.0})
    monkeypatch.setattr(commands.services, "create_reservation", lambda *a, **k: 77)
    res2 = commands.execute_action(
        "create_reservation",
        {"guest_id": 9, "room_id": 5, "rate": 100.0, "check_in": "2026-12-01", "check_out": "2026-12-02"},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res2.ok is True
    assert res2.effects["guest_id"] == 9

    # 555-556 room lookup exception falls back
    monkeypatch.setattr(commands.services, "get_room", lambda rid: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(commands.services, "create_reservation", lambda *a, **k: 78)
    res3 = commands.execute_action(
        "create_reservation",
        {"guest_name": "Walk In", "room_id": 5, "rate": 120.0, "check_in": "2026-12-01", "check_out": "2026-12-02"},
        context=ActionContext(confirmed=True, actor="test", unlocked=True),
        service_provider=services,
    )
    assert res3.ok is True


def test_check_for_updates_defaults(monkeypatch):
    # 637,640
    from app_core import commands as cmd
    from app_core import updater

    captured = {}
    monkeypatch.setattr(updater, "check_for_updates", lambda branch="main", limit=20, timeout=12: captured.update({"branch": branch, "limit": limit, "timeout": timeout}) or {"ok": True})
    out = cmd._check_for_updates({"branch": "dev", "limit": None, "timeout": None}, ActionContext())
    assert out["result"]["ok"] is True
    assert captured["limit"] == 20
    assert captured["timeout"] == 12


def test_permission_and_proof_helpers(monkeypatch):
    # 1129: no explicit perms, not admin, not unlocked/confirmed -> False
    ctx = ActionContext(actor_role="viewer", permissions=None, unlocked=False, confirmed=False)
    assert commands._permission_granted(ctx, "write") is False

    # 1164/1166: confirmation satisfied by ctx.confirmed / by proof key
    assert commands._confirmation_satisfied(ActionContext(confirmed=True), {}) is True
    assert commands._confirmation_satisfied(ActionContext(confirmed=False), {"ui_confirmed": True}) is True

    # 1180: session unlocked via service provider callable
    monkeypatch.setattr(commands, "_service_provider", lambda: SimpleNamespace(is_session_unlocked=lambda: True))
    assert commands._session_unlocked() is True

    # 1217: session/auth satisfied falls back to session_unlocked()
    monkeypatch.setattr(commands, "_session_unlocked", lambda: True)
    assert commands._session_or_auth_satisfied(ActionContext(actor="", actor_user_id=None, session_id=None, unlocked=False), {}) is True


def test_execute_action_demo_mode_and_nonmapping_result(monkeypatch):
    # 1261: demo mode blocks non-read action
    res = commands.execute_action(
        "record_payment",
        {"reservation_id": 1, "amount": 10, "method": "Cash"},
        context=ActionContext(demo_mode=True, confirmed=True, unlocked=True),
        service_provider=services,
    )
    assert res.ok is False
    assert res.error is not None
    assert res.error.code == "denied"

    # 1267-1268: handler returns a non-mapping value
    spec = commands.ActionSpec("dummy_nonmap", lambda raw, ctx: "plain-result", read_only=True, permission="read")
    monkeypatch.setitem(commands._ACTIONS, "dummy_nonmap", spec)
    try:
        res2 = commands.execute_action("dummy_nonmap", {}, context=ActionContext(actor_role="admin", permissions={"*"}))
        assert res2.ok is True
        assert res2.data == "plain-result"
        assert res2.effects == {}
    finally:
        commands._ACTIONS.pop("dummy_nonmap", None)
