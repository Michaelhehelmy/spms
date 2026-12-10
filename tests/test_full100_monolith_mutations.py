from __future__ import annotations

from datetime import date, timedelta

import pytest

from app_core import db
from app_core.services import _monolith as m


def _today():
    return date.today().isoformat()


def _future(days=2):
    return (date.today() + timedelta(days=days)).isoformat()


def _past(days=2):
    return (date.today() - timedelta(days=days)).isoformat()


def _mk_room(number, price=100.0):
    return m.add_room(number, "Standard", price, "Clean")


def _mk_res(room_id, guest="Guest M", status="Reserved", ci=None, co=None, rate=100.0):
    rid = m.create_reservation(guest, "Booking", room_id, None, rate, ci or _today(), co or _future(2), 0.0)
    if status != "Reserved":
        m.update_reservation_status(rid, status)
    return rid


def test_void_pos_item_simple_and_recipe_log(clean_db):
    room = _mk_room("941")
    rid = _mk_res(room, "POS Guest")
    # simple pos
    m.add_pos_item(rid, "Soda", 2, 10.0)
    pos = m.get_pos_items(rid)
    pid = pos[0]["id"]
    m.void_pos_item(pid, "testpass")

    # recipe-log restoration branch
    rid2 = _mk_res(_mk_room("942"), "Recipe Guest")
    m.add_pos_item(rid2, "Meal", 1, 20.0)
    pos2 = m.get_pos_items(rid2)
    pid2 = pos2[0]["id"]
    conn = db.connect()
    # create ingredient inventory + batch + OUT_RECIPE logs referencing POS id
    ing_id = m.add_inventory_item("Flour", "Food", "kg", 10, 1.0, 0.0, 1, 100, "testpass")
    conn.execute("INSERT INTO inventory_batches (item_id, lot_code, quantity_received, quantity_remaining, unit_cost, status, received_at) VALUES (?, 'LOT1', 10, 5, 1, 'active', datetime('now'))", (ing_id,))
    batch_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost) VALUES (?, 'OUT_RECIPE', 2, ?, ?, 1.0)", (ing_id, f"POS #{pid2} recipe: Meal x1 lot LOT1", batch_id))
    conn.execute("UPDATE inventory SET stock_qty = stock_qty - 2 WHERE id=?", (ing_id,))
    conn.commit()
    m.void_pos_item(pid2, "testpass")
    row = conn.execute("SELECT stock_qty FROM inventory WHERE id=?", (ing_id,)).fetchone()
    assert float(row["stock_qty"]) >= 10


def test_modify_reservation_error_branches(clean_db):
    with pytest.raises(Exception):
        m.modify_reservation(999999, {"notes": "x"}, "testpass")
    room = _mk_room("943")
    rid = _mk_res(room, "Mod Guest")
    m.update_reservation_status(rid, "Cancelled")
    with pytest.raises(Exception):
        m.modify_reservation(rid, {"notes": "x"}, "testpass")

    # bad dates
    room2 = _mk_room("944")
    rid2 = _mk_res(room2, "Mod Guest2")
    with pytest.raises(Exception):
        m.modify_reservation(rid2, {"check_in_date": "bad", "check_out_date": "also"}, "testpass")


def test_preview_modify_and_policy(clean_db):
    room = _mk_room("945")
    rid = _mk_res(room, "Prev Guest")
    row = db.connect().execute("SELECT room_id, check_in_date, check_out_date, agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
    prev = m.preview_reservation_modification(rid, row["check_in_date"], row["check_out_date"], row["room_id"], row["agreed_nightly_rate"])
    assert isinstance(prev, dict)
    bad = m.preview_reservation_modification(999999, _today(), _future(1), room, 100.0)
    assert isinstance(bad, dict)
    assert bad.get("ok") is False


def test_night_audit_run_returns_id(clean_db):
    rid = m.run_night_audit(_today(), notes="n", run_by="tester")
    assert isinstance(rid, int)
    runs = m.list_night_audit_runs(5)
    assert any(r["id"] == rid for r in runs)
