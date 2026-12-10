from __future__ import annotations
import json
from datetime import datetime
import pytest
from app_core import db
from app_core.services import _monolith as m


def test_report_daily_ops_covers_lines(clean_db, monkeypatch):
    day = '2026-02-10'
    # monkeypatch get_front_desk_ops to return crafted rows with exceptions/room numbers
    monkeypatch.setattr(m, 'get_front_desk_ops', lambda date: {
        'date': date,
        'arrivals': [{'id': 1, 'guest_name': 'A', 'room_number': '101', 'exceptions': ['Unpaid']},
                     {'id': 2, 'guest_name': 'B', 'room_number': '', 'exceptions': []}],
        'departures': [{'id': 3, 'guest_name': 'C', 'room_number': '102', 'exceptions': ['Dirty']},
                       {'id': 4, 'guest_name': 'D', 'room_number': '', 'exceptions': []}],
        'in_house': [{'id': 5, 'guest_name': 'E', 'room_number': '103', 'check_in_date':'2026-02-01','check_out_date':'2026-02-11','exceptions':['x']},
                     {'id': 6, 'guest_name': 'F', 'room_number': '', 'check_in_date':'2026-02-01','check_out_date':'2026-02-11','exceptions':[]}],
        'counts': {'exceptions': 1, 'unpaid': 1, 'dirty_rooms': 1, 'not_checked_in': 0, 'not_checked_out': 0},
    })
    txt = m.report_daily_ops(day)
    assert 'DAILY OPS' in txt
    assert '#1' in txt and '#5' in txt


def test_report_reservation_groups_covers_lines(clean_db, monkeypatch):
    monkeypatch.setattr(m, 'list_reservation_groups', lambda status='': [
        {
            'id': 10,
            'name': 'Team',
            'status': 'active',
            'group_type': 'tour',
            'member_count': 2,
            'contact_name': 'Boss',
            'contact_phone': '123',
            'contact_email': 'a@b.com',
            'totals': {'total_charges': 100.0, 'total_paid': 40.0, 'balance_due': 60.0},
            'members': [
                {'reservation_id': 1, 'guest_name': 'M1', 'room_number': '101', 'reservation_status': 'Checked In', 'check_in_date': '2026-01-01', 'check_out_date': '2026-01-02', 'balance_due': 30.0},
                {'reservation_id': 2, 'guest_name': 'M2', 'room_number': None, 'reservation_status': 'Reserved', 'check_in_date': '2026-01-01', 'check_out_date': '2026-01-02', 'balance_due': 30.0},
            ],
        },
        {
            'id': 11,
            'name': 'Solo',
            'status': 'active',
            'group_type': 'corp',
            'member_count': 0,
            'contact_name': '',
            'contact_phone': '',
            'contact_email': '',
            'totals': {'total_charges': 0.0, 'total_paid': 0.0, 'balance_due': 0.0},
            'members': [],
        },
    ])
    txt = m.report_reservation_groups()
    assert 'RESERVATION GROUPS SUMMARY' in txt
    assert 'Team' in txt
    assert 'Contact:' in txt
    assert 'Res #1' in txt


def test_report_cash_shifts_summary_exception(clean_db, monkeypatch):
    monkeypatch.setattr(m, 'list_cash_shifts', lambda limit=50: [
        {'id': 1, 'name': 'S1', 'status': 'open', 'opened_at': 'now', 'closed_at': None, 'opening_float': 100.0, 'expected_cash': 120.0, 'counted_cash': None, 'variance': None}
    ])
    def boom(sid):
        raise RuntimeError('fail')
    monkeypatch.setattr(m, 'get_cash_shift_reconciliation', boom)
    txt = m.report_cash_shifts_summary()
    assert 'CASH SHIFTS SUMMARY' in txt
    assert '#1' in txt


def test_report_night_audit_summary_covers_branches(clean_db, monkeypatch):
    # craft runs with json strings and object forms, and exception list > 8
    excs = [{'type': 'unpaid', 'reservation_id': i, 'room_number': str(i), 'balance_due': 10} for i in range(10)]
    runs = [
        {
            'id': 1,
            'business_date': '2026-02-01',
            'status': 'completed',
            'completed_at': '2026-02-01 23:00',
            'started_at': '2026-02-01 22:00',
            'summary_json': json.dumps({'checks': {'housekeeping_status': {'Clean': 1, 'Dirty': 2}, 'open_cash_shift': {'id': 9}, 'active_room_blocks': 3, 'housekeeping_tasks': {'open': 2}}, 'front_desk_counts': {'arrivals': 1, 'in_house': 2, 'departures': 3, 'unpaid': 4}, 'exception_count': 10}),
            'exceptions_json': json.dumps(excs),
            'notes': 'note1',
        },
        {
            'id': 2,
            'business_date': '2026-02-02',
            'status': 'completed',
            'completed_at': None,
            'started_at': '2026-02-02 22:00',
            'summary_json': '{bad json',
            'exceptions_json': '{bad json',
            'notes': '',
        },
    ]
    monkeypatch.setattr(m, 'list_night_audit_runs', lambda limit=30: runs)
    txt = m.report_night_audit_summary()
    assert 'NIGHT AUDIT RUNS' in txt
    assert 'Open cash shift' in txt
    assert '... and 2 more' in txt
    assert '#2' in txt
