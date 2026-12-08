from __future__ import annotations
import json
import pytest
from app_core import db
from app_core.services import _monolith as m


def test_checkout_housekeeping_missing_and_existing(clean_db):
    assert m._ensure_checkout_housekeeping_task(1,None) is None
    conn=db.connect(); room=conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone(); rid=int(room["id"]); conn.commit(); assert room
    conn.execute("INSERT INTO housekeeping_tasks (room_id,task_type,priority,status,reservation_id) VALUES (?,?,?,?,?)",(rid,"cleaning","normal","pending",None)); existing=conn.execute("SELECT id FROM housekeeping_tasks ORDER BY id DESC LIMIT 1").fetchone()[0]; conn.commit(); assert existing
    assert m._ensure_checkout_housekeeping_task(1,rid)==existing


def test_reservation_edit_policy_terminal(clean_db):
    conn=db.connect(); room=conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()[0]; conn.execute("INSERT INTO reservations (guest_name,room_id,check_in_date,check_out_date,status,agreed_nightly_rate) VALUES ('x',?,'2026-01-01','2026-01-02','Checked Out',100)",(room,)); rid=conn.execute("SELECT id FROM reservations ORDER BY id DESC LIMIT 1").fetchone()[0]; conn.commit(); assert rid
    p=m.get_reservation_edit_policy(rid); assert p["status"]=="Checked Out" and p["editable"] is False and any("Checked Out" in x for x in p.get("reasons",[]) if isinstance(x,str)) or not p["editable"]


def test_unique_lot_code_and_meals_and_payment_reads(clean_db):
    conn=db.connect(); assert m._unique_lot_code(conn,"LOT")=="LOT"
    conn.execute("INSERT INTO inventory_batches (item_id,lot_code,quantity_remaining,quantity_received,unit_cost,received_at,status) VALUES (1,'LOT',1,1,1,datetime('now','localtime'),'active')"); conn.commit(); assert m._unique_lot_code(conn,"LOT")=="LOT-2"
    conn.execute("INSERT INTO meals (name,active) VALUES ('Inactive',0)"); conn.execute("INSERT INTO meals (name,active) VALUES ('Active',1)"); conn.commit(); names=[x["name"] for x in m.list_meals(active_only=True)]; assert "Active" in names and "Inactive" not in names
    assert m.get_payment(None) is None and m.get_payment("") is None
    with pytest.raises(ValueError): m.get_payment("bad")  # type: ignore
    with pytest.raises(ValueError): m.get_payment("1.2")  # type: ignore
    assert m.get_payment(999) is None
    assert m.get_payments_for_reservation(None)==[] and m.get_payments_for_reservation("")==[]
    assert m.get_recent_payments(0)==[] and m.get_recent_payments(-1)==[] and m.get_recent_payments("-1")==[]  # type: ignore
    assert m.list_cash_shifts("bad")==[]  # type: ignore
    assert m.list_cash_movements("bad")==[]  # type: ignore


def test_normalize_payment_allocation_remaining(clean_db):
    assert m._normalize_payment_allocation("   ",10)=="{}"
    with pytest.raises(ValueError): m._normalize_payment_allocation({"x":1},"bad",allow_empty=False)
    out=json.loads(m._normalize_payment_allocation({"x":0},"bad",allow_empty=False)); assert out["unallocated"]==0
    out=json.loads(m._normalize_payment_allocation({"x":1,"unallocated":"bad"},1)); assert out["unallocated"]==0
