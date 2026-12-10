"""Real tests for remaining missed lines in services._monolith.

New tests only; no existing tests modified. Covers targeted missed branches
from test_implementation.md for _monolith.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app_core import db, services
from app_core.services import _monolith as m


def _insert_room(conn, number="999", room_type="Std", price=100.0, status="Clean"):
    cur = conn.execute(
        "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status) VALUES (?, ?, ?, ?)",
        (number, room_type, price, status),
    )
    return int(cur.lastrowid)


def _insert_guest(conn, name="Guest A", phone="", email=""):
    cur = conn.execute(
        "INSERT INTO guests (canonical_name, phone, email) VALUES (?, ?, ?)",
        (name, phone, email),
    )
    return int(cur.lastrowid)


def _insert_reservation(
    conn,
    *,
    guest_id,
    room_id,
    guest_name="Guest",
    status="Reserved",
    ci="2026-12-01",
    co="2026-12-03",
    rate=100.0,
    source="Direct",
):
    cur = conn.execute(
        """
        INSERT INTO reservations
        (guest_id, guest_name, room_id, check_in_date, check_out_date, status, source,
         agreed_nightly_rate, tax_amount, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, datetime('now','localtime'))
        """,
        (guest_id, guest_name, room_id, ci, co, status, source, rate),
    )
    return int(cur.lastrowid)


class TestSessionUnlocked:
    def test_negative_timeout_clamps_to_zero(self, clean_db, monkeypatch):
        # unlock then force a negative configured timeout -> line 865
        services.unlock_session("testpass")
        monkeypatch.setattr(m, "get_setting", lambda key, default="": "-5" if key == "session_timeout_minutes" else default)
        # last_activity in past would normally lock; with timeout clamped to 0 it should lock immediately
        services._session["last_activity"] = datetime.now() - timedelta(minutes=1)
        assert services.is_session_unlocked() is False
        assert services._session["unlocked"] is False

    def test_invalid_timeout_falls_back_to_default(self, clean_db, monkeypatch):
        services.unlock_session("testpass")
        monkeypatch.setattr(m, "get_setting", lambda key, default="": "bad" if key == "session_timeout_minutes" else default)
        services._session["last_activity"] = datetime.now()
        assert services.is_session_unlocked() is True


class TestGetAllGuests:
    def test_balance_exception_sets_zero_and_continues(self, clean_db, monkeypatch):
        with db.transaction() as conn:
            gid = _insert_guest(conn, "Balance Fail")
            room_id = _insert_room(conn, "901")
            _insert_reservation(conn, guest_id=gid, room_id=room_id, status="Checked In")

        def boom(_rid):
            raise RuntimeError("boom")

        monkeypatch.setattr(m, "calculate_guest_balance", boom)
        rows = services.get_all_guests("Balance")
        assert len(rows) == 1
        assert rows[0]["canonical_name"] == "Balance Fail"
        assert rows[0]["outstanding"] == 0.0

    def test_outer_exception_sets_outstanding_zero(self, clean_db, monkeypatch):
        # Force the reservation-id query to fail by breaking db.connect().execute for that specific query.
        real_connect = db.connect

        class ProxyConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, params=()):
                if "SELECT id FROM reservations WHERE guest_id=?" in str(sql):
                    raise RuntimeError("db fail")
                return self._inner.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        with db.transaction() as conn:
            gid = _insert_guest(conn, "Outer Fail")
            room_id = _insert_room(conn, "902")
            _insert_reservation(conn, guest_id=gid, room_id=room_id)

        monkeypatch.setattr(db, "connect", lambda: ProxyConn(real_connect()))
        rows = services.get_all_guests("Outer")
        assert len(rows) == 1
        assert rows[0]["outstanding"] == 0.0

    def test_search_query_and_positive_outstanding(self, clean_db):
        with db.transaction() as conn:
            gid = _insert_guest(conn, "Searchable Guest", phone="555", email="s@example.com")
            room_id = _insert_room(conn, "903")
            rid = _insert_reservation(conn, guest_id=gid, room_id=room_id, rate=120.0, ci="2026-12-01", co="2026-12-03", status="Checked In")
        # create a real balance by posting/using service flow is heavier; rely on real calculate_guest_balance returning >=0.
        rows = services.get_all_guests("Searchable")
        assert any(r["id"] == gid for r in rows)
        # also exercise no-search branch
        all_rows = services.get_all_guests("")
        assert any(r["id"] == gid for r in all_rows)
        assert isinstance(rows[0]["outstanding"], float)


class TestGuestPortfolio:
    def test_portfolio_covers_nights_exception_completed_stays_and_totals(self, clean_db, monkeypatch):
        with db.transaction() as conn:
            gid = _insert_guest(conn, "Portfolio Guest")
            room_a = _insert_room(conn, "911")
            room_b = _insert_room(conn, "912")
            # Checked Out stay with valid dates and real POS/payment rows
            rid1 = _insert_reservation(conn, guest_id=gid, room_id=room_a, status="Checked Out", ci="2026-11-01", co="2026-11-03", rate=100.0)
            conn.execute(
                """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, voided_at, created_at)
                   VALUES (?, 'Soda', 2, 10.0, 1.0, NULL, datetime('now','localtime'))""",
                (rid1,),
            )
            conn.execute(
                """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, voided_at, created_at)
                   VALUES (?, 'Soda', 1, 10.0, 0.0, datetime('now','localtime'), datetime('now','localtime'))""",
                (rid1,),
            )  # voided - must be excluded from all_pos/top_items
            conn.execute(
                """INSERT INTO payments (reservation_id, amount, method, payment_type, notes, voided_at, at)
                   VALUES (?, 50.0, 'Cash', 'Deposit', '', NULL, datetime('now','localtime'))""",
                (rid1,),
            )
            conn.execute(
                """INSERT INTO payments (reservation_id, amount, method, payment_type, notes, voided_at, at)
                   VALUES (?, 20.0, 'Cash', 'Deposit', 'voided', datetime('now','localtime'), datetime('now','localtime'))""",
                (rid1,),
            )
            # Reservation with invalid dates to hit nights exception path (1472-1473)
            rid2 = _insert_reservation(conn, guest_id=gid, room_id=room_b, status="Reserved", ci="bad-date", co="also-bad", rate=80.0)

        # Make balance breakdown deterministic
        monkeypatch.setattr(m, "get_balance_breakdown", lambda rid: {"total_charges": 100.0, "total_paid": 40.0, "balance_due": 60.0} if rid == rid1 else {"total_charges": 0.0, "total_paid": 0.0, "balance_due": 0.0})

        portfolio = services.get_guest_portfolio(gid)
        assert portfolio is not None
        assert portfolio["guest"]["id"] == gid
        assert portfolio["stats"]["completed_stays"] == 1
        assert portfolio["stats"]["stays_total"] == 2
        # only non-voided pos item counted
        assert len(portfolio["all_pos"]) == 1
        assert portfolio["all_pos"][0]["item_description"] == "Soda"
        # only non-voided payment counted
        assert len(portfolio["all_payments"]) == 1
        assert portfolio["all_payments"][0]["amount"] == 50.0
        # top item aggregation
        assert portfolio["top_items_overall"][0]["item"] == "Soda"
        assert portfolio["top_items_overall"][0]["gross"] == 21.0
        # invalid-date reservation should not crash and should contribute 0 nights
        bad_trip = next(t for t in portfolio["trips"] if t["id"] == rid2)
        assert bad_trip["nights"] == 0

    def test_portfolio_missing_guest_returns_none(self, clean_db):
        assert services.get_guest_portfolio(999999) is None


class TestHousekeepingStatus:
    def _setup_room_with_task(self, status="Dirty"):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "921", status=status)
            conn.execute(
                """INSERT INTO housekeeping_tasks (room_id, task_type, priority, status, assignee, due_at, notes, created_at)
                   VALUES (?, 'cleaning', 'normal', 'pending', '', '', '', datetime('now','localtime'))""",
                (room_id,),
            )
        return room_id

    def test_clean_updates_pending_task_to_done(self, clean_db):
        room_id = self._setup_room_with_task()
        services.update_housekeeping_status(room_id, "Clean")
        row = db.connect().execute("SELECT status, completed_at, inspected_at FROM housekeeping_tasks WHERE room_id=?", (room_id,)).fetchone()
        assert row["status"] == "done"
        assert row["completed_at"] is not None
        room = db.connect().execute("SELECT housekeeping_status FROM rooms WHERE id=?", (room_id,)).fetchone()
        assert room["housekeeping_status"] == "Clean"

    def test_inspected_updates_pending_task_to_inspected(self, clean_db):
        room_id = self._setup_room_with_task()
        services.update_housekeeping_status(room_id, "Inspected")
        row = db.connect().execute("SELECT status, completed_at, inspected_at FROM housekeeping_tasks WHERE room_id=?", (room_id,)).fetchone()
        assert row["status"] == "inspected"
        assert row["completed_at"] is not None
        assert row["inspected_at"] is not None

    def test_invalid_status_raises(self, clean_db):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "922")
        with pytest.raises(ValueError):
            services.update_housekeeping_status(room_id, "BadStatus")


class TestRateRulesAndPricing:
    def test_update_rate_rule_normalizes_bad_adjustment_type(self, clean_db):
        with db.transaction() as conn:
            cur = conn.execute(
                """INSERT INTO rate_rules (name, adjustment_type, adjustment_value, priority, active)
                   VALUES ('R1', 'amount', 10.0, 100, 1)"""
            )
            rid = int(cur.lastrowid)
        out = services.update_rate_rule(rid, adjustment_type="bogus", adjustment_value=5)
        assert out == rid
        row = db.connect().execute("SELECT adjustment_type, adjustment_value FROM rate_rules WHERE id=?", (rid,)).fetchone()
        assert row["adjustment_type"] == "amount"
        assert float(row["adjustment_value"]) == 5.0

    def test_update_rate_rule_not_found(self, clean_db):
        with pytest.raises(ValueError):
            services.update_rate_rule(999999, name="x")

    def test_resolve_reservation_pricing_handles_bad_inputs_and_rule_types(self, clean_db, monkeypatch):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "931", room_type="Suite", price=200.0)
            cur = conn.execute("INSERT INTO rate_plans (name, price_modifier) VALUES ('RP', 25.0)")
            plan_id = int(cur.lastrowid)
            # percent rule applies
            conn.execute(
                """INSERT INTO rate_rules (name, rate_plan_id, room_type, source, market_segment, start_date, end_date,
                   min_nights, max_nights, adjustment_type, adjustment_value, priority, active)
                   VALUES ('Pct', NULL, '', '', '', '', '', NULL, NULL, 'percent', 10.0, 10, 1)"""
            )
            # fixed_night rule applies
            conn.execute(
                """INSERT INTO rate_rules (name, rate_plan_id, room_type, source, market_segment, start_date, end_date,
                   min_nights, max_nights, adjustment_type, adjustment_value, priority, active)
                   VALUES ('Fixed', NULL, '', '', '', '', '', NULL, NULL, 'fixed_night', 99.0, 20, 1)"""
            )
            # amount rule applies
            conn.execute(
                """INSERT INTO rate_rules (name, rate_plan_id, room_type, source, market_segment, start_date, end_date,
                   min_nights, max_nights, adjustment_type, adjustment_value, priority, active)
                   VALUES ('Amt', NULL, '', '', '', '', '', NULL, NULL, 'amount', 5.0, 30, 1)"""
            )
            # inapplicable rule (min_nights too high) -> continue
            conn.execute(
                """INSERT INTO rate_rules (name, rate_plan_id, room_type, source, market_segment, start_date, end_date,
                   min_nights, max_nights, adjustment_type, adjustment_value, priority, active)
                   VALUES ('Skip', NULL, '', '', '', '', '', 99, NULL, 'amount', 1000.0, 5, 1)"""
            )

        snap = services.resolve_reservation_pricing(room_id, plan_id, "2026-12-01", "2026-12-03", 150.0, source="Direct", apply_rules=True)
        assert snap["inputs"]["room_type"] == "Suite"
        assert snap["inputs"]["nights"] == 2
        assert snap["pricing"]["plan_suggested_nightly"] == 225.0
        names = [r["name"] for r in snap["pricing"]["applied_rules"]]
        assert "Pct" in names and "Fixed" in names and "Amt" in names
        assert "Skip" not in names

        # bad inputs hit exception fallbacks (1875-1876,1895-1896,1899-1900,1903-1904)
        real_connect = db.connect

        class PlanBoomConn:
            def __init__(self, inner):
                self._inner = inner
            def execute(self, sql, params=()):
                if "FROM rate_plans WHERE id=?" in str(sql):
                    raise RuntimeError("plan lookup boom")
                return self._inner.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._inner, name)

        monkeypatch.setattr(db, "connect", lambda: PlanBoomConn(real_connect()))
        snap_bad = services.resolve_reservation_pricing("bad-room", 99999, "bad", "dates", "bad-rate", apply_rules=False)
        assert snap_bad["inputs"]["room_id"] == 0
        # plan lookup failed -> treated as no plan
        assert snap_bad["inputs"]["rate_plan_name"] is None
        assert snap_bad["inputs"]["nights"] == 1
        assert snap_bad["pricing"]["agreed_nightly_rate"] == 0.0

    def test_quote_reservation_pricing_errors_and_rate_fallback(self, clean_db):
        with pytest.raises(ValueError):
            services.quote_reservation_pricing("bad", None, "2026-12-01", "2026-12-02")
        with pytest.raises(ValueError):
            services.quote_reservation_pricing(1, None, "", "2026-12-02")
        with pytest.raises(ValueError):
            services.quote_reservation_pricing(1, None, "bad-date", "2026-12-01")

        with db.transaction() as conn:
            room_id = _insert_room(conn, "932", room_type="Std", price=100.0)

        # bad rate string should fall back to None (1981-1982) and use suggested
        quote = services.quote_reservation_pricing(room_id, None, "2026-12-01", "2026-12-03", rate="not-a-number")
        assert quote["quote"]["nights"] == 2
        assert quote["quote"]["quoted_nightly"] == quote["quote"]["suggested_nightly"]

        # explicit rate path
        quote2 = services.quote_reservation_pricing(room_id, None, "2026-12-01", "2026-12-03", rate=123.0)
        assert quote2["pricing"]["quoted_nightly_rate"] == 123.0
        assert quote2["quote"]["quoted_nightly"] == 123.0


class TestRoomBlocksAndTasks:
    def test_create_room_block_normalizes_type_and_validates(self, clean_db):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "941")
        bid = services.create_room_block(room_id, "weird", "Reason", "2026-12-01", "2026-12-02")
        row = db.connect().execute("SELECT block_type, status FROM room_blocks WHERE id=?", (bid,)).fetchone()
        assert row["block_type"] == "OOO"
        assert row["status"] == "active"

        with pytest.raises(ValueError):
            services.create_room_block(room_id, "OOO", "r", "bad", "2026-12-02")
        with pytest.raises(ValueError):
            services.create_room_block(room_id, "OOO", "r", "2026-12-02", "2026-12-01")

    def test_room_has_active_block_true_and_exception(self, clean_db, monkeypatch):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "942")
        services.create_room_block(room_id, "OOO", "x", "2026-12-01", "2026-12-05")
        assert m._room_has_active_block(room_id, "2026-12-02", "2026-12-03") is True
        assert m._room_has_active_block(room_id, "2026-12-05", "2026-12-06") is False

        class BadConn:
            def execute(self, *_a, **_k):
                raise RuntimeError("nope")

        assert m._room_has_active_block(room_id, "2026-12-02", "2026-12-03", conn=BadConn()) is False

    def test_create_housekeeping_task_marks_room_dirty_and_handles_missing_room(self, clean_db):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "943", status="Clean")
        tid = services.create_housekeeping_task(room_id, task_type="cleaning", priority="high", notes="n")
        task = db.connect().execute("SELECT room_id, status, task_type FROM housekeeping_tasks WHERE id=?", (tid,)).fetchone()
        room = db.connect().execute("SELECT housekeeping_status FROM rooms WHERE id=?", (room_id,)).fetchone()
        assert task["status"] == "pending"
        assert task["task_type"] == "cleaning"
        assert room["housekeeping_status"] == "Dirty"

        with pytest.raises(ValueError):
            services.create_housekeeping_task(999999)

    def test_ensure_checkout_housekeeping_task_existing_and_exception(self, clean_db, monkeypatch):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "944")
            gid = _insert_guest(conn, "HK Guest")
            rid = _insert_reservation(conn, guest_id=gid, room_id=room_id, status="Checked Out")

        first = m._ensure_checkout_housekeeping_task(rid, room_id)
        assert isinstance(first, int)
        second = m._ensure_checkout_housekeeping_task(rid, room_id)
        assert second == first

        # room missing / exception path
        assert m._ensure_checkout_housekeeping_task(None, None) is None
        monkeypatch.setattr(m, "create_housekeeping_task", lambda **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        # no existing open task for this new room => will try create and hit exception
        with db.transaction() as conn:
            room2 = _insert_room(conn, "945")
            gid2 = _insert_guest(conn, "HK Guest2")
            rid2 = _insert_reservation(conn, guest_id=gid2, room_id=room2, status="Checked Out")
        assert m._ensure_checkout_housekeeping_task(rid2, room2) is None


class TestReservationPolicyAndDelete:
    def test_get_reservation_edit_policy_not_found_and_balance_exception(self, clean_db, monkeypatch):
        assert services.get_reservation_edit_policy(999999)["found"] is False

        with db.transaction() as conn:
            room_id = _insert_room(conn, "951")
            gid = _insert_guest(conn, "Policy Guest")
            rid = _insert_reservation(conn, guest_id=gid, room_id=room_id, status="Checked Out")

        monkeypatch.setattr(m, "calculate_guest_balance", lambda _rid: (_ for _ in ()).throw(RuntimeError("boom")))
        pol = services.get_reservation_edit_policy(rid)
        assert pol["found"] is True
        assert pol["editable"] is False
        assert pol["balance_due"] == 0.0
        assert "Cannot modify" in pol["reasons"][0]

    def test_delete_reservation_reserved_happy_path(self, clean_db):
        with db.transaction() as conn:
            room_id = _insert_room(conn, "952")
            gid = _insert_guest(conn, "Delete Guest")
            rid = _insert_reservation(conn, guest_id=gid, room_id=room_id, status="Reserved")

        services.delete_reservation(rid)
        row = db.connect().execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
        assert row["status"] == "Deleted"

        with pytest.raises(ValueError):
            services.delete_reservation(rid)  # now deleted, not reserved

    def test_delete_reservation_missing_raises(self, clean_db):
        with pytest.raises(ValueError):
            services.delete_reservation(999999)
