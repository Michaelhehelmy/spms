from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app_core import db, services
from app_core.services import _monolith as monolith
from tests.conftest import make_reservation


def _insert_tracked_item(name="Tracked Beer", stock=5.0, cost=2.0, price=7.0):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, track_batches, barcode, sku, barcode_type, active)
               VALUES (?, 'Bar', ?, 'unit', ?, ?, 1, ?, ?, 'code128', 1)""",
            (name, float(stock), float(cost), float(price), f"BC-{name}", f"SKU-{name}"),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _insert_batch(item_id, qty=5.0, lot="LOT-A", expiry=None, received_at=None):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO inventory_batches
               (item_id, lot_code, expiry_date, quantity_received, quantity_remaining, unit_cost, received_at, supplier, reference, notes, barcode_value, barcode_type, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
            (
                int(item_id),
                lot,
                expiry,
                float(qty),
                float(qty),
                2.0,
                received_at or datetime.now().isoformat(timespec="seconds"),
                "Supplier",
                "test",
                "",
                f"BV-{lot}",
                "code128",
            ),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_select_batches_for_sale_specific_batch_insufficient_raises(clean_db):
    # Covers _monolith.py line 4114
    item_id = _insert_tracked_item(stock=2.0)
    batch_id = _insert_batch(item_id, qty=2.0, lot="LOT-SMALL")
    conn = db.connect()
    try:
        with pytest.raises(ValueError) as e:
            monolith._select_batches_for_sale(conn, item_id, 5, specific_batch_id=batch_id, allow_negative=False)
        assert "Insufficient quantity in batch" in str(e.value)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def test_add_pos_item_batch_loop_break_on_remaining_qty(clean_db, monkeypatch):
    # Covers _monolith.py line 4413 (defensive break when remaining_qty already satisfied)
    rid = make_reservation()
    item_id = _insert_tracked_item(name="Beer2", stock=10.0)
    b1 = _insert_batch(item_id, qty=5.0, lot="LOT-1")
    b2 = _insert_batch(item_id, qty=5.0, lot="LOT-2")
    conn = db.connect()
    row1 = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (b1,)).fetchone()
    row2 = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (b2,)).fetchone()

    # Force allocator to return an extra alloc even though first satisfies qty.
    def fake_select(conn_, item_id_, qty_needed, specific_batch_id=None, allow_negative=False):
        return ([(row1, 2.0), (row2, 1.0)], 0.0)

    monkeypatch.setattr(monolith, "_select_batches_for_sale", fake_select)

    res = services.add_pos_item(rid, "Beer2", 2, 7.0, item_id)
    assert res["batch_tracked"] is True
    # only first allocation should be consumed
    assert len(res["pos_ids"]) == 1


def test_verify_reservation_financials_non_active_balance_check_exception(clean_db, monkeypatch):
    # Covers _monolith.py lines 7958-7959 (defensive except in cancelled/no-show balance check)
    rid = make_reservation()
    # make reservation cancelled so the block is entered
    services.update_reservation_status(rid, "Cancelled")

    real_calc = monolith.calculate_guest_balance

    def bad_balance(res_id):
        # return a non-numeric string to trigger float() failure inside the guarded block
        if int(res_id) == int(rid):
            return "not-a-number"
        return real_calc(res_id)

    monkeypatch.setattr(monolith, "calculate_guest_balance", bad_balance)
    out = services.verify_reservation_financials(rid)
    # function should still return a structured result (exception swallowed by that block)
    assert isinstance(out, dict)
    assert out.get("reservation_id") == rid


def test_apply_demo_data_preset_hits_future_deposit_and_activity_exception(clean_db, monkeypatch):
    # Covers _monolith.py lines 8479-8480 and 8497-8499 in apply_demo_data_preset.
    # ensure there is at least one active activity so the activity booking branch runs
    try:
        services.add_activity("Sunset Cruise", "Trip", 50.0)
    except Exception:
        pass
    # also make book_activity fail sometimes to hit the except/pass (8479-8480)
    real_book = monolith.book_activity
    calls = {"n": 0}

    def flaky_book(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return real_book(*args, **kwargs)

    monkeypatch.setattr(monolith, "book_activity", flaky_book)

    # Use a preset that creates enough reservations to include future deposit case (i % 2 == 0)
    preset_name = "event_weekend" if "event_weekend" in services.DEMO_DATA_PRESETS else next(iter(services.DEMO_DATA_PRESETS.keys()))
    # pick a preset with reservations
    chosen = None
    for name, p in services.DEMO_DATA_PRESETS.items():
        if int(p.get("reservations", 0)) >= 4:
            chosen = name
            break
    assert chosen is not None
    res = services.apply_demo_data_preset(chosen, "testpass", "APPLY DEMO DATA", allow_existing=True)
    assert isinstance(res, dict)
    assert res.get("preset") == chosen
    # line 8497-8499 should have been hit for at least one future even-index reservation
    assert res.get("created", {}).get("payments", 0) >= 1
    # flaky_book raised once (covers 8479-8480) and then succeeded
    assert calls["n"] >= 1
    assert res.get("created", {}).get("reservations", 0) >= 1


def test_parse_inventory_seed_csv_skips_none_key_and_empty_rows(clean_db, tmp_path):
    # Covers _monolith.py lines 8782 and 8786
    csv_path = tmp_path / "inv.csv"
    # Header has two columns but rows include an extra column -> DictReader uses restkey None.
    # Also include a fully empty row.
    content = "item_name,category\nApple,Food,EXTRA\n,,\nBanana,Food\n"
    csv_path.write_text(content, encoding="utf-8")
    rows = monolith._parse_inventory_seed_csv(str(csv_path))
    names = [r["item_name"] for r in rows]
    assert "Apple" in names
    assert "Banana" in names
    # empty row was skipped, extra col did not crash
    assert len(rows) == 2


def test_list_reservation_packages_returns_empty_on_bad_input(clean_db):
    # Covers _monolith.py lines 10329-10330
    out = services.list_reservation_packages("not-an-int")
    assert out == []
