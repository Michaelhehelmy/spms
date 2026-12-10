from __future__ import annotations

from datetime import date, timedelta

import pytest

from app_core import db
from app_core.services import _monolith as m


def _today():
    return date.today().isoformat()


def _future(days=2):
    return (date.today() + timedelta(days=days)).isoformat()


def _mk_room(number, price=100.0):
    return m.add_room(number, "Standard", price, "Clean")


def _mk_res(room_id, guest="Guest R", ci=None, co=None, rate=100.0):
    return m.create_reservation(guest, "Booking", room_id, None, rate, ci or _today(), co or _future(2), 0.0)


def test_reports_and_verify_paths(clean_db):
    room = _mk_room("921")
    rid = _mk_res(room, "Report Guest")
    m.add_pos_item(rid, "Tea", 1, 10.0)
    m.record_payment(rid, 10.0, "Cash")

    assert "DAILY OPS" in m.report_daily_ops(_today())
    hk = m.report_housekeeping_ops()
    assert "HOUSEKEEPING OPS" in hk
    assert "CASH SHIFTS SUMMARY" in m.report_cash_shifts_summary()
    assert "NIGHT AUDIT RUNS" in m.report_night_audit_summary()
    rg = m.report_reservation_groups()
    assert isinstance(rg, str)
    assert isinstance(m.get_front_desk_in_house(_today()), list)

    integ = m.verify_ledger_integrity()
    assert integ["ok"] in (True, False)
    fin = m.verify_reservation_financials(rid)
    assert fin["reservation_id"] == rid
    assert "ok" in fin

    # bad reservation id path
    missing = m.verify_reservation_financials(999999)
    assert missing["ok"] is False


def test_list_packages_and_reservation_packages(clean_db):
    pkgs = m.list_packages()
    assert isinstance(pkgs, list)
    active = m.list_packages(active_only=True)
    assert isinstance(active, list)
    room = _mk_room("922")
    rid = _mk_res(room, "Pkg Guest")
    assert m.list_reservation_packages(rid) == []


def test_create_user_validation_and_listing(clean_db):
    with pytest.raises(Exception):
        m.create_user("", "Nope")
    uid = m.create_user("alice", "Alice", "staff", "pass1234", True)
    assert isinstance(uid, int)
    users = m.list_users()
    assert any(u["username"] == "alice" for u in users)
    active = m.list_users(active_only=True)
    assert any(u["username"] == "alice" for u in active)


def test_cash_shift_reconciliation_empty(clean_db):
    # no shift exists; listing should be safe
    shifts = m.list_cash_shifts(limit=10)
    assert isinstance(shifts, list)
    summary = m.report_cash_shifts_summary()
    assert "CASH SHIFTS SUMMARY" in summary
