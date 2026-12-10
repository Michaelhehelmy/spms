from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app_core import db
from app_core.services import _monolith as m


def _today():
    return date.today().isoformat()


def _future(days=2):
    return (date.today() + timedelta(days=days)).isoformat()


def _mk_room(number, price=100.0):
    return m.add_room(number, "Standard", price, "Clean")


def _mk_res(room_id, guest="Guest T", status="Reserved", ci=None, co=None, rate=100.0):
    rid = m.create_reservation(guest, "Booking", room_id, None, rate, ci or _today(), co or _future(2), 0.0)
    if status != "Reserved":
        m.update_reservation_status(rid, status)
    return rid


def test_session_unlock_timeout_and_seed_defaults(clean_db, monkeypatch):
    m.lock_session()
    assert m.is_session_unlocked() is False
    assert m.verify_password("") is False
    assert m.verify_password("__session__") is False

    conn = db.connect()
    conn.execute("INSERT OR REPLACE INTO app_metadata(key,value) VALUES('session_timeout_minutes','bad')")
    conn.commit()
    m._session["unlocked"] = True
    m._session["last_activity"] = datetime.now() - timedelta(hours=5)
    assert m.is_session_unlocked() is False

    conn.execute("INSERT OR REPLACE INTO app_metadata(key,value) VALUES('session_timeout_minutes','-1')")
    conn.commit()
    m._session["unlocked"] = True
    m._session["last_activity"] = datetime.now()
    assert m.is_session_unlocked() is True
    m.lock_session()

    monkeypatch.setattr(m, "_SEED", {"activities": [object()], "meals": [{"name": "BadMeal", "ingredients": [object()]}], "expense_categories": []}, raising=False)
    m._seed_defaults()


def test_guest_portfolio_and_guest_queries(clean_db):
    gid, _name, _created = m.find_or_create_guest("Portfolio Guest", "010", "p@example.com")
    room_id = _mk_room("811")
    rid = _mk_res(room_id, "Portfolio Guest", status="Reserved", ci=(date.today() - timedelta(days=3)).isoformat(), co=(date.today() - timedelta(days=1)).isoformat(), rate=50)
    m.add_pos_item(rid, "Soda", 2, 10.0)
    m.record_payment(rid, 5.0, "Cash")

    portfolio = m.get_guest_portfolio(gid)
    assert portfolio["guest"]["id"] == gid
    assert portfolio["stats"]["stays_total"] >= 1

    guests = m.get_all_guests(search="Portfolio")
    assert any(g["id"] == gid for g in guests)
    assert m.get_guest_by_id(gid)["name"] == "Portfolio Guest"


def test_housekeeping_blocks_and_tasks(clean_db):
    room_id = _mk_room("812")
    m.update_housekeeping_status(room_id, "Inspected")
    m.update_housekeeping_status(room_id, "Clean")

    bid = m.create_room_block(room_id, "weird", "reason", _today(), _future(1), notes="n")
    assert m._room_has_active_block(room_id, _today(), _future(1)) is True
    m.resolve_room_block(bid)
    assert m._room_has_active_block(room_id, _today(), _future(1)) is False

    class BadConn:
        def execute(self, *a, **k):
            raise RuntimeError("boom")
    assert m._room_has_active_block(room_id, _today(), _future(1), conn=BadConn()) is False

    tid = m.create_housekeeping_task(room_id, task_type="cleaning", priority="normal", notes="n")
    with pytest.raises(Exception):
        m.update_housekeeping_task_status(tid, "bad-status")


def test_rate_rules_and_quote_paths(clean_db):
    room_id = _mk_room("813", price=100)
    rr = m.add_rate_rule("R1", "percent", 10, None, "Standard", "", "", _today(), _future(10), 1, 5, 100, True)
    m.update_rate_rule(rr, adjustment_type="bad", adjustment_value=5)
    rules = m.list_rate_rules()
    assert any(r["id"] == rr and r["adjustment_type"] == "amount" for r in rules)

    q = m.quote_reservation_pricing(room_id, None, _today(), _future(2), 100, "Booking", "")
    assert isinstance(q, dict)


def test_reservation_policy_preview_and_reports(clean_db):
    room_id = _mk_room("814")
    rid = _mk_res(room_id, "Policy Guest")
    pol = m.get_reservation_edit_policy(rid)
    assert isinstance(pol, dict)
    row = db.connect().execute("SELECT room_id, check_in_date, check_out_date, agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
    prev = m.preview_reservation_modification(rid, row["check_in_date"], row["check_out_date"], row["room_id"], row["agreed_nightly_rate"])
    assert isinstance(prev, dict)

    # cancelled reservation modify path
    rid2 = _mk_res(_mk_room("815"), "Cancelled Guest")
    m.update_reservation_status(rid2, "Cancelled")
    with pytest.raises(Exception):
        m.modify_reservation(rid2, {"notes": "x"}, "__session__")

    # reports
    assert m.report_daily_ops(_today()) is not None
    assert m.report_housekeeping_ops() is not None
    assert m.report_reservation_groups() is not None
    assert m.report_cash_shifts_summary() is not None
    assert m.report_night_audit_summary() is not None
    assert m.get_front_desk_in_house(_today()) is not None


def test_integrity_and_user_listing(clean_db):
    room_id = _mk_room("816")
    rid = _mk_res(room_id, "Integrity Guest")
    fin = m.verify_reservation_financials(rid)
    assert isinstance(fin, dict)
    integ = m.verify_ledger_integrity()
    assert isinstance(integ, dict)
    assert isinstance(m.list_reservation_groups(), list)
    assert isinstance(m.list_packages(), list)
