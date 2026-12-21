"""Real coverage tests for remaining missed lines in app_core.services._monolith.

New file only (no existing tests modified). Targets specific uncovered branches
with realistic DB/monkeypatch scenarios.
"""
from __future__ import annotations

import os
import socket
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app_core import db, paths, services
from app_core.services import _monolith as m


def _fresh_db(tmp_path, monkeypatch):
    """Create a fresh isolated DB environment (schema not initialized yet)."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(paths, "DB_PATH", test_db)
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path / "invoices")
    monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(services, "INVOICE_DIR", tmp_path / "invoices")
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    return test_db


def test_seed_defaults_covers_activity_meal_exception_and_continue_paths(tmp_path, monkeypatch):
    # Hit activity exception (364-365), missing-ingredient continue (391),
    # and inner meal-sync exception (440-441) by making the "Meal:" inventory lookup blow up.
    _fresh_db(tmp_path, monkeypatch)
    seed = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [
            {"item_name": "Flour", "category": "Food", "stock_qty": 5, "unit": "kg", "unit_cost": 1, "selling_price": 2},
        ],
        "expense_categories": [],
        "activities": [
            {"name": "BadActivity", "unit_price": "not-a-number"},  # float() fails -> activities except
        ],
        "meals": [
            {
                "name": "Bread",
                "selling_price": 3,
                "ingredients": [
                    {"inventory_item_name": "DoesNotExist", "qty_per_sale": 1},  # -> continue (391)
                    {"inventory_item_name": "Flour", "qty_per_sale": 2},
                ],
            }
        ],
    }
    monkeypatch.setattr(m, "_SEED", seed)

    original_transaction = db.transaction
    from contextlib import contextmanager

    class _ConnProxy:
        def __init__(self, conn):
            self._c = conn

        def execute(self, sql, params=()):
            # Force inner meal-sync try to fail (hits 440-441) on SELECT id FROM inventory WHERE item_name=?
            if isinstance(sql, str) and "SELECT id FROM inventory WHERE item_name=?" in sql:
                raise RuntimeError("boom-sync")
            return self._c.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._c, name)

    @contextmanager
    def _tx():
        with original_transaction() as conn:
            yield _ConnProxy(conn)

    monkeypatch.setattr(db, "transaction", _tx)
    # init_db() creates schema then calls _seed_defaults() (fresh DB) using our patched seed/tx.
    services.init_db()

    conn = db.connect()
    # Meal was inserted despite ingredient miss / sync failure
    meal = conn.execute("SELECT name FROM meals WHERE name='Bread'").fetchone()
    assert meal is not None
    # The missing ingredient was skipped; the existing one was inserted
    mi = conn.execute("SELECT COUNT(*) AS c FROM meal_ingredients").fetchone()["c"]
    assert mi == 1


def test_seed_defaults_meal_update_path_and_outer_meals_exception(tmp_path, monkeypatch):
    # Hit update-existing-inventory-item path (411 area) by pre-seeding an inventory
    # item whose name matches "Meal: <name>".
    _fresh_db(tmp_path, monkeypatch)
    seed = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [
            {"item_name": "Tomato", "category": "Food", "stock_qty": 2, "unit": "kg", "unit_cost": 1.5, "selling_price": 0},
            # Pre-existing menu inventory item so meal sync takes UPDATE branch.
            {"item_name": "Meal: Soup", "category": "Meals", "stock_qty": 0, "unit": "portion", "unit_cost": 0, "selling_price": 1},
        ],
        "expense_categories": [],
        "activities": [],
        "meals": [
            {
                "name": "Soup",
                "selling_price": 5,
                "ingredients": [
                    {"inventory_item_name": "Tomato", "qty_per_sale": 3},
                ],
            }
        ],
    }
    monkeypatch.setattr(m, "_SEED", seed)
    services.init_db()

    conn = db.connect()
    inv = conn.execute(
        "SELECT item_name, selling_price, unit_cost, active FROM inventory WHERE item_name='Meal: Soup'"
    ).fetchone()
    assert inv is not None
    assert float(inv["selling_price"]) == 5.0
    # unit_cost should be updated to ingredient cost (1.5 * 3)
    assert float(inv["unit_cost"]) == 4.5
    assert int(inv["active"]) == 1
    meal = conn.execute("SELECT id, linked_inventory_id FROM meals WHERE name='Soup'").fetchone()
    assert meal is not None
    assert meal["linked_inventory_id"] is not None
    rc = conn.execute(
        "SELECT COUNT(*) AS c FROM recipe_components WHERE menu_item_id=?", (meal["linked_inventory_id"],)
    ).fetchone()["c"]
    assert rc == 1

    # Hit outer meals-block except (442-443) by making meals iteration raise.
    db2 = tmp_path / "db2"
    db2.mkdir(exist_ok=True)
    _fresh_db(db2, monkeypatch)

    class BadMeals:
        def __iter__(self):
            raise RuntimeError("boom-meals")

    seed2 = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [],
        "expense_categories": [],
        "activities": [],
        "meals": BadMeals(),
    }
    monkeypatch.setattr(m, "_SEED", seed2)
    # Should not raise; outer except should swallow.
    services.init_db()
    # DB initialized fine despite meals failure.
    conn2 = db.connect()
    assert conn2.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()["c"] == 0


def test_is_session_unlocked_negative_timeout_clamps_to_zero(clean_db, monkeypatch):
    services.unlock_session("testpass")
    services.set_setting("session_timeout_minutes", "-5")
    # Negative timeout is clamped to 0 (hits 865). With timeout 0 the session is treated as
    # immediately expired, so the function locks and returns False.
    assert services.is_session_unlocked() is False
    assert services._session["unlocked"] is False


def test_get_all_guests_handles_balance_and_outer_exceptions(clean_db, monkeypatch):
    guest_id, _, _ = services.find_or_create_guest("Alice", "123", "")
    # create a reservation so the per-guest reservation loop runs
    services.create_reservation("Alice", "walkin", 1, None, 100.0, "2026-01-01", "2026-01-02", 0.0, guest_id=guest_id)

    # Inner exception: calculate_guest_balance blows up -> caught, outstanding stays 0.0
    monkeypatch.setattr(m, "calculate_guest_balance", lambda rid: (_ for _ in ()).throw(RuntimeError("boom")))
    rows = services.get_all_guests()
    alice = [r for r in rows if r["canonical_name"] == "Alice"][0]
    assert alice["outstanding"] == 0.0

    # Outer exception: reservation-id lookup fails -> caught, outstanding forced to 0.0
    real_connect = db.connect

    class _Conn:
        def __init__(self, c):
            self._c = c
        def execute(self, sql, params=()):
            if "SELECT id FROM reservations WHERE guest_id=?" in str(sql):
                raise RuntimeError("db-boom")
            return self._c.execute(sql, params)
        def __getattr__(self, n):
            return getattr(self._c, n)

    monkeypatch.setattr(db, "connect", lambda: _Conn(real_connect()))
    rows2 = services.get_all_guests()
    alice2 = [r for r in rows2 if r["canonical_name"] == "Alice"][0]
    assert alice2["outstanding"] == 0.0


def test_get_guest_portfolio_covers_nights_exception_and_checked_out_aggregation(clean_db, monkeypatch):
    guest_id, _, _ = services.find_or_create_guest("Bob", "555", "")
    # Reservation 1: checked out with pos item and payment (covers 1502,1533,1537-1538,1545-1548)
    res1 = services.create_reservation("Bob", "walkin", 1, None, 100.0, "2026-02-01", "2026-02-03", 0.0, guest_id=guest_id)
    # Add a POS item and a payment
    services.add_pos_item(res1, "Dinner", 2, 10.0)
    services.record_payment(res1, 20.0, "cash")
    services.update_reservation_status(res1, "Checked In")
    services.update_reservation_status(res1, "Checked Out")

    # Reservation 2: bad dates to trigger nights exception path (1472-1473)
    res2 = services.create_reservation("Bob", "walkin", 2, None, 100.0, "2026-03-01", "2026-03-02", 0.0, guest_id=guest_id)
    # Force _nights to raise only for this reservation's dates by making it raise on second call
    real_nights = m._nights
    calls = {"n": 0}

    def flaky_nights(ci, co):
        calls["n"] += 1
        # raise for the second reservation to hit exception path
        if str(ci) == "2026-03-01":
            raise ValueError("bad dates")
        return real_nights(ci, co)

    monkeypatch.setattr(m, "_nights", flaky_nights)

    portfolio = services.get_guest_portfolio(guest_id)
    assert portfolio is not None
    assert portfolio["guest"]["name"] == "Bob"
    assert portfolio["stats"]["completed_stays"] >= 1
    # totals include pos/payment aggregation
    assert portfolio["stats"]["total_charges"] > 0
    assert portfolio["stats"]["total_paid"] > 0
    # top_items should include Dinner
    top = portfolio.get("top_items_overall") or portfolio.get("top_items") or []
    assert any(it["item"] == "Dinner" for it in top)
    # the bad-date reservation should have nights 0 (exception path) but still be present
    bad = [t for t in portfolio["trips"] if t["id"] == res2][0]
    assert bad["nights"] == 0


class _RowLike:
    """Minimal row-like wrapper that can raise on selected keys."""
    def __init__(self, data, raise_on=None):
        self._data = dict(data)
        self._raise_on = set(raise_on or [])

    def __getitem__(self, key):
        if key in self._raise_on:
            raise RuntimeError(f"boom-{key}")
        return self._data[key]

    def get(self, key, default=None):
        if key in self._raise_on:
            raise RuntimeError(f"boom-{key}")
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()


def test_void_pos_item_inner_defensive_branches(clean_db, monkeypatch):
    # Exercise defensive exception branches in _void_pos_item_inner using crafted row objects.
    # Use manually inserted rows (no ledger) so _reverse is a no-op and we isolate the target lines.
    conn = db.connect()
    # Create minimal inventory + reservation context
    inv_id = services.add_inventory_item("Soda", "Drinks", "bottle", 10, 1.0, 2.0, 1, 100, "testpass")
    services.restock_inventory(inv_id, 10, 1.0, "testpass")
    batch = conn.execute("SELECT id, lot_code FROM inventory_batches WHERE item_id=? ORDER BY id DESC LIMIT 1", (inv_id,)).fetchone()
    batch_id = batch["id"]
    lot_code = batch["lot_code"] or "LOT1"
    res_id = services.create_reservation("Guest V", "walkin", 1, None, 100.0, "2026-04-01", "2026-04-02", 0.0)

    # Insert a POS row directly (no ledger rows) so reversal is no-op.
    conn.execute(
        """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, inventory_item_id, batch_id, lot_code, created_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (res_id, "ManualSoda", 2, 2.0, 0.0, inv_id, batch_id, lot_code),
    )
    pos_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    # Case A1: inventory_item_id access raises -> hits 2641-2642 (inv_id becomes None)
    bad = _RowLike({"id": pos_id, "quantity": 2, "inventory_item_id": inv_id, "batch_id": batch_id, "lot_code": lot_code},
                   raise_on={"inventory_item_id"})
    with db.transaction() as cur:
        m._void_pos_item_inner(cur, bad)
    voided = db.connect().execute("SELECT voided_at FROM pos_tabs WHERE id=?", (pos_id,)).fetchone()
    assert voided["voided_at"] is not None

    # Case A2: non-recipe branch with inv_id present but batch_id/lot_code access raises -> hits 2690-2691, 2695-2696
    conn.execute(
        """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, inventory_item_id, batch_id, lot_code, created_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (res_id, "ManualSoda2", 1, 2.0, 0.0, inv_id, batch_id, lot_code),
    )
    pos_id2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    bad2 = _RowLike({"id": pos_id2, "quantity": 1, "inventory_item_id": inv_id, "batch_id": batch_id, "lot_code": lot_code},
                    raise_on={"batch_id", "lot_code"})
    with db.transaction() as cur:
        m._void_pos_item_inner(cur, bad2)
    voided2 = db.connect().execute("SELECT voided_at FROM pos_tabs WHERE id=?", (pos_id2,)).fetchone()
    assert voided2["voided_at"] is not None
    # stock was restored (inv_id present, batch_id raised so no batch restore but inventory restore happened)
    stock = db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (inv_id,)).fetchone()["stock_qty"]
    assert stock >= 11  # was restocked to 10 then +1 restored

    # Case B: recipe-logs path - query fails -> 2652-2653; and bad rows -> 2659-2660,2662,2665-2666
    conn.execute(
        """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, inventory_item_id, created_at)
           VALUES (?,?,?,?,?,?,datetime('now','localtime'))""",
        (res_id, "MealSale", 1, 5.0, 0.0, None),
    )
    pos3 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    # Insert OUT_RECIPE logs for pos3
    conn.execute(
        """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
           VALUES (?, 'OUT_RECIPE', ?, ?, ?, ?)""",
        (inv_id, 0, f"POS #{pos3} recipe", None, 1.0),
    )
    conn.execute(
        """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
           VALUES (?, 'OUT_RECIPE', ?, ?, ?, ?)""",
        (inv_id, 1, f"POS #{pos3} recipe", batch_id, 1.0),
    )
    row3 = {"id": pos3, "quantity": 1, "inventory_item_id": None, "batch_id": None, "lot_code": None}

    real_transaction = db.transaction
    from contextlib import contextmanager

    class _CurProxy:
        def __init__(self, cur):
            self._cur = cur
        def execute(self, sql, params=()):
            res = self._cur.execute(sql, params)
            if isinstance(sql, str) and "FROM inventory_logs WHERE change_type='OUT_RECIPE'" in sql:
                return _FakeResult(res.fetchall())
            return res
        def __getattr__(self, n):
            return getattr(self._cur, n)

    class _FakeResult:
        def __init__(self, rows):
            real = [dict(r) for r in rows]
            self._rows = []
            for i, r in enumerate(real):
                if i == 0:
                    # quantity raises -> 2659-2660, then continue -> 2662
                    self._rows.append(_RowLike(r, raise_on={"quantity"}))
                else:
                    # batch_id raises -> 2665-2666
                    self._rows.append(_RowLike(r, raise_on={"batch_id"}))
        def fetchall(self):
            return self._rows

    @contextmanager
    def _tx():
        with real_transaction() as cur:
            yield _CurProxy(cur)

    monkeypatch.setattr(db, "transaction", _tx)
    with db.transaction() as cur:
        m._void_pos_item_inner(cur, row3)
    voided3 = db.connect().execute("SELECT voided_at FROM pos_tabs WHERE id=?", (pos3,)).fetchone()
    assert voided3["voided_at"] is not None

    # Case C: recipe_logs query itself raises -> 2652-2653
    conn2 = db.connect()
    conn2.execute(
        """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, inventory_item_id, created_at)
           VALUES (?,?,?,?,?,?,datetime('now','localtime'))""",
        (res_id, "MealSale2", 1, 5.0, 0.0, None),
    )
    pos4 = conn2.execute("SELECT last_insert_rowid()").fetchone()[0]
    row4 = {"id": pos4, "quantity": 1, "inventory_item_id": None, "batch_id": None, "lot_code": None}

    class _CurProxyFail:
        def __init__(self, cur):
            self._cur = cur
        def execute(self, sql, params=()):
            if isinstance(sql, str) and "FROM inventory_logs WHERE change_type='OUT_RECIPE'" in sql:
                raise RuntimeError("db fail")
            return self._cur.execute(sql, params)
        def __getattr__(self, n):
            return getattr(self._cur, n)

    @contextmanager
    def _tx_fail():
        with real_transaction() as cur:
            yield _CurProxyFail(cur)

    monkeypatch.setattr(db, "transaction", _tx_fail)
    with db.transaction() as cur:
        m._void_pos_item_inner(cur, row4)
    voided4 = db.connect().execute("SELECT voided_at FROM pos_tabs WHERE id=?", (pos4,)).fetchone()
    assert voided4["voided_at"] is not None


def test_report_housekeeping_ops_normal_and_exception_paths(clean_db, monkeypatch):
    # Normal path with real data: create a housekeeping task and a room block.
    conn = db.connect()
    # Ensure a room exists (seeded). Insert a task.
    room = conn.execute("SELECT id, room_number FROM rooms ORDER BY id LIMIT 1").fetchone()
    room_id = room["id"]
    conn.execute(
        """INSERT INTO housekeeping_tasks (room_id, reservation_id, task_type, status, priority, assignee, due_at, notes, created_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (room_id, None, "cleaning", "pending", "high", "Aida", "2000-01-01 00:00:00", "test"),
    )
    # Active room block
    try:
        conn.execute(
            """INSERT INTO room_blocks (room_id, start_date, end_date, block_type, reason, status, created_at)
               VALUES (?,?,?,?,?,'active',datetime('now','localtime'))""",
            (room_id, "2026-01-01", "2026-01-02", "OOO", "paint"),
        )
    except sqlite3.OperationalError:
        # older schema without block_type; try alternative
        conn.execute(
            """INSERT INTO room_blocks (room_id, start_date, end_date, reason, status, created_at)
               VALUES (?,?,?,?, 'active', datetime('now','localtime'))""",
            (room_id, "2026-01-01", "2026-01-02", "paint"),
        )

    report = m.report_housekeeping_ops()
    assert "HOUSEKEEPING OPS SUMMARY" in report
    assert "Rooms by status:" in report
    assert "Tasks by status:" in report
    assert "Open tasks" in report
    assert "Aida" in report or "assignee" in report
    assert "Active room blocks" in report

    # Exception paths: make room-status query fail (hits 7329-7330) and task query fail (hits 39-40 equivalent)
    real_connect = db.connect

    class _Conn:
        def __init__(self, c):
            self._c = c
        def execute(self, sql, params=()):
            s = str(sql)
            if "FROM rooms GROUP BY housekeeping_status" in s:
                raise RuntimeError("boom-rooms")
            if "FROM housekeeping_tasks GROUP BY status" in s:
                raise RuntimeError("boom-tasks")
            # let room_blocks fallback also fail to hit block except
            if "FROM room_blocks" in s:
                raise RuntimeError("boom-blocks")
            return self._c.execute(sql, params)
        def __getattr__(self, n):
            return getattr(self._c, n)

    monkeypatch.setattr(db, "connect", lambda: _Conn(real_connect()))
    # also make list_room_blocks raise to force fallback path then fallback fails -> outer except
    monkeypatch.setattr(m, "list_room_blocks", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    report2 = m.report_housekeeping_ops()
    assert "Rooms by status: unavailable" in report2
    assert "Tasks: unavailable" in report2
    assert "Room blocks: unavailable" in report2


def test_report_housekeeping_ops_partial_exception_fallbacks(clean_db, monkeypatch):
    conn = db.connect()
    room = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()
    room_id = room["id"]
    res_id = services.create_reservation("HK Guest", "walkin", room_id, None, 100.0, "2026-06-01", "2026-06-02", 0.0)
    conn.execute(
        """INSERT INTO housekeeping_tasks (room_id, reservation_id, task_type, status, priority, assignee, due_at, notes, created_at)
           VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (room_id, res_id, "deep_clean", "in_progress", "urgent", "Bob", "2000-01-01 00:00:00", "n"),
    )
    try:
        conn.execute(
            """INSERT INTO room_blocks (room_id, start_date, end_date, block_type, reason, status, created_at)
               VALUES (?,?,?,?,?,'active',datetime('now','localtime'))""",
            (room_id, "2026-05-01", "2026-05-02", "OOS", "repair"),
        )
    except sqlite3.OperationalError:
        conn.execute(
            """INSERT INTO room_blocks (room_id, start_date, end_date, reason, status, created_at)
               VALUES (?,?,?,?, 'active', datetime('now','localtime'))""",
            (room_id, "2026-05-01", "2026-05-02", "repair"),
        )

    real_connect = db.connect

    class _Conn:
        def __init__(self, c):
            self._c = c
        def execute(self, sql, params=()):
            s = str(sql)
            # overdue count query fails -> inner except pass (7342-7343 range)
            if "COUNT(*) FROM housekeeping_tasks" in s and "datetime(due_at) < datetime" in s:
                raise RuntimeError("boom-overdue")
            return self._c.execute(sql, params)
        def __getattr__(self, n):
            return getattr(self._c, n)

    monkeypatch.setattr(db, "connect", lambda: _Conn(real_connect()))
    # list_room_blocks raises -> fallback to raw SQL path (7368-7372)
    monkeypatch.setattr(m, "list_room_blocks", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    report = m.report_housekeeping_ops()
    assert "HOUSEKEEPING OPS SUMMARY" in report
    assert "Open tasks" in report
    assert "res=#" in report
    assert "Active room blocks" in report
