import json
import os
from pathlib import Path

import pytest

from app_core import db, services
from app_core.services import _monolith as m


def _mk_room(number="A801", rtype="Std", price=100.0):
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status) VALUES (?,?,?,?)",
            (number, rtype, float(price), "Clean"),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _mk_res(room_id, guest="G", ci="2026-12-01", co="2026-12-03", rate=100.0):
    return services.create_reservation(guest, "Direct", room_id, None, rate, ci, co, 0.0)


def _mk_inv(name="ItemX", stock=10, unit_cost=2.0, sell=5.0, track=1):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active, track_batches)
               VALUES (?,?,?,?,?,?,?,?,1,?)""",
            (name, "General", float(stock), "pcs", float(unit_cost), float(sell), 0.0, 9999.0, int(track)),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _mk_batch(item_id, lot="LOT1", qty=5, remaining=5, expiry="2099-12-31"):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO inventory_batches (item_id, lot_code, expiry_date, quantity_received, quantity_remaining, unit_cost, status, received_at, reference, supplier, notes)
               VALUES (?,?,?,?,?,?, 'active', datetime('now','localtime'), 't', 'S', '')""",
            (int(item_id), lot, expiry, float(qty), float(remaining), 1.0),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_select_batches_for_sale_insufficient_specific_batch(clean_db):
    item = _mk_inv("BatchItem", stock=5, track=1)
    bid = _mk_batch(item, lot="B1", qty=2, remaining=2)
    with pytest.raises(ValueError, match="Insufficient quantity"):
        with db.transaction() as conn:
            m._select_batches_for_sale(conn, item, 5, specific_batch_id=bid, allow_negative=False)


def test_add_inventory_item_opening_batch_failure_swallowed(clean_db, monkeypatch):
    # Force _create_opening_stock_batch to fail so lines 5021-5022 are exercised.
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(m, "_create_opening_stock_batch", boom)
    item_id = m.add_inventory_item(
        name="SwallowItem",
        category="General",
        unit="pcs",
        stock=3,
        unit_cost=1.0,
        selling_price=2.0,
        low=0,
        over=100,
        password="testpass",
    )
    # item should still be created; opening batch failure is swallowed
    assert item_id is not None
    row = db.connect().execute("SELECT item_name, stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert row["item_name"] == "SwallowItem"


def test_create_activity_non_unique_reraise(clean_db, monkeypatch):
    # Hit the "raise" on non-UNIQUE exception (line 6055)
    real_transaction = db.transaction

    class FakeConn:
        def execute(self, sql, params=()):
            if sql.strip().upper().startswith("INSERT INTO ACTIVITIES"):
                raise RuntimeError("db locked")
            return real_transaction().__enter__().execute(sql, params)

    class Ctx:
        def __enter__(self):
            return FakeConn()
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(db, "transaction", lambda: Ctx())
    with pytest.raises(RuntimeError, match="db locked"):
        m.create_activity("ActX", "d", "Trip", 10.0, 1)


def test_update_activity_non_unique_reraise(clean_db, monkeypatch):
    aid = m.create_activity("ActUpd", "d", "Trip", 10.0, 1)
    real_transaction = db.transaction

    class FakeConn:
        def execute(self, sql, params=()):
            if sql.strip().upper().startswith("UPDATE ACTIVITIES SET"):
                raise RuntimeError("db locked")
            # for SELECT checks use real conn
            with real_transaction() as c:
                return c.execute(sql, params)

    class Ctx:
        def __enter__(self):
            return FakeConn()
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(db, "transaction", lambda: Ctx())
    with pytest.raises(RuntimeError, match="db locked"):
        m.update_activity(aid, "ActUpd2", "d", "Trip", 10.0, 1, password=None)


def test_book_activity_bad_quantity_and_negative(clean_db):
    aid = m.create_activity("Boat", "d", "Trip", 25.0, 1)
    room = _mk_room("A802")
    rid = _mk_res(room, guest="GuestA")
    # bad quantity string -> int() fails => qty fallback to 1 (lines 6118-6119)
    res = m.book_activity(rid, aid, quantity="bad", notes="x")
    assert res["quantity"] == 1
    # negative quantity -> hits line 6121
    with pytest.raises(ValueError, match="positive integer"):
        m.book_activity(rid, aid, quantity=-2)


def test_validate_print_filepath_stat_failure(clean_db, monkeypatch, tmp_path):
    # create a real file inside approved data/export/invoice directories then make stat() fail
    p = tmp_path / "exports" / "x.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("hi", encoding="utf-8")
    target = str(p.resolve())
    real_stat = Path.stat
    calls = {"n": 0}

    def bad_stat(self, *a, **k):
        if str(self) == target:
            calls["n"] += 1
            # First calls are from resolve()/is_file() checks; fail on later size check.
            if calls["n"] >= 3:
                raise OSError("no stat")
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", bad_stat)
    out = m._validate_print_filepath(str(p))
    assert str(out) == target
