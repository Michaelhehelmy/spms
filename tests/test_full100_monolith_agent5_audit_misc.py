
import json
from datetime import datetime

import pytest

import app_core.services._monolith as m
from app_core import db, services


def test_cash_and_audit_list_exception_fallbacks(clean_db, monkeypatch):
    # happy paths
    assert m.get_open_cash_shift() is None
    sid = m.open_cash_shift("S", 0)
    assert m.get_open_cash_shift()["id"] == sid
    assert isinstance(m.list_cash_shifts(), list)
    assert isinstance(m.list_cash_movements(sid), list)
    assert m.list_night_audit_runs() == []

    # exception fallbacks
    class BadConn:
        def execute(self, *a, **k):
            raise RuntimeError("boom")
    monkeypatch.setattr(db, "connect", lambda: BadConn())
    assert m.get_open_cash_shift() is None
    assert m.list_cash_shifts() == []
    assert m.list_cash_movements(sid) == []
    assert m.list_night_audit_runs() == []


def test_night_audit_exception_and_unpaid_branches(clean_db, monkeypatch):
    # create an in-house reservation with balance due and a checked-out unpaid departure
    rid1 = services.create_reservation("InHouse", "Direct", 1, None, 100.0, "2099-01-01", "2099-01-03", 0.0)
    services.update_reservation_status(rid1, "Checked In")
    # checked-out departure with unpaid balance: create another reservation and mark checked out but leave balance
    rid2 = services.create_reservation("Depart", "Direct", 2, None, 120.0, "2099-01-01", "2099-01-02", 0.0)
    services.update_reservation_status(rid2, "Checked In")
    services.update_reservation_status(rid2, "Checked Out")

    # make get_front_desk_ops return crafted data to hit branches 9569-9570,9579,9586? and 9476-9477
    def fake_ops(day):
        return {
            "counts": {},
            "exceptions": ["plain-exception"],
            "in_house": [{"id": rid1, "guest_name": "InHouse", "room_number": "101", "balance_due": 50.0}],
            "departures": [{"id": rid2, "guest_name": "Depart", "status": "Checked Out", "balance_due": 30.0}],
        }
    monkeypatch.setattr(m, "get_front_desk_ops", fake_ops)
    monkeypatch.setattr(m, "get_general_ledger_summary", lambda: {})
    # open cash shift triggers reconciliation attempt; make it fail to hit 9476-9477
    m.open_cash_shift("AuditShift", 10)
    monkeypatch.setattr(m, "get_cash_shift_reconciliation", lambda sid: (_ for _ in ()).throw(RuntimeError("recon fail")))

    run_id = m.run_night_audit(business_date="2099-01-01", notes="n", run_by="u")
    assert run_id
    runs = m.list_night_audit_runs(limit=10)
    assert any(r["id"] == run_id for r in runs)


def test_night_audit_outer_exception_branches(clean_db, monkeypatch):
    # force various sections to throw to cover exception handlers
    monkeypatch.setattr(m, "get_front_desk_ops", lambda d: {"counts": {}, "exceptions": [], "in_house": None, "departures": None})
    monkeypatch.setattr(m, "get_general_ledger_summary", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(m, "get_open_cash_shift", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    # break housekeeping/tasks/blocks queries by monkeypatching db.connect
    real_connect = db.connect
    class _Proxy:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            s = str(sql)
            if "FROM rooms GROUP BY housekeeping_status" in s:
                raise RuntimeError("hk")
            if "FROM housekeeping_tasks GROUP BY status" in s:
                raise RuntimeError("tasks")
            if "FROM room_blocks WHERE status='active'" in s:
                raise RuntimeError("blocks")
            return self._inner.execute(sql, params)
        def __getattr__(self, n):
            return getattr(self._inner, n)
    monkeypatch.setattr(db, "connect", lambda: _Proxy(real_connect()))
    run_id = m.run_night_audit(business_date="2099-02-01")
    assert run_id
