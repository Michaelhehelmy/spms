from __future__ import annotations

import pytest
import sqlite3

from app_core import db, paths, services
from ui.web.routes import pos_inventory


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setenv("PM_WEB_SECRET_KEY", "test-secret")
    test_db = tmp_path / "test.db"
    export_dir = tmp_path / "exports"
    invoice_dir = tmp_path / "invoices"
    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", tmp_path, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", tmp_path, raising=False)
    export_dir.mkdir(parents=True, exist_ok=True)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "analytics").mkdir(parents=True, exist_ok=True)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    services.init_db()
    services.set_super_password("testpass")
    try:
        services.set_setting("expiry_warn_days", "7")
    except sqlite3.Error:
        pass
    yield
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _mk_item(*, item_name="Item"):
    conn = db.connect()
    cur = conn.execute(
        """
        INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, active)
        VALUES (?, 'General', 10, 'pcs', 1.0, 2.0, 1)
        """,
        (item_name,),
    )
    conn.commit()
    return int(cur.lastrowid)


def _mk_batch(*, lot="LOT-1", expiry="2099-12-31", supplier="Acme", item_name="BatchItem"):
    item_id = _mk_item(item_name=item_name)
    conn = db.connect()
    cur = conn.execute(
        """
        INSERT INTO inventory_batches (item_id, lot_code, received_at, expiry_date, quantity_received, quantity_remaining, supplier)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (item_id, lot, "2026-01-01 00:00:00", expiry, 10, 10, supplier),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_enrich_pos_rows_with_batch_ids_and_batch_lookup(web_env):
    # covers 31-32,40-45,47-57
    batch_id = _mk_batch(lot="LOT-A", expiry="2099-12-31", supplier="SuppA")
    rows = [
        {
            "id": 1,
            "name": "Item 1",
            "batch_id": batch_id,
            "qty": 2,
            "price": 10.0,
        }
    ]
    out = pos_inventory._enrich_pos_rows(rows)
    assert len(out) == 1
    d = out[0]
    # from batch enrichment (lines 50-57)
    assert d["lot_code"] == "LOT-A"
    assert d["batch_lot_code"] == "LOT-A"
    assert d["batch_received_at"] == "2026-01-01 00:00:00"
    assert d["batch_expiry_date"] == "2099-12-31"
    assert d["batch_supplier"] == "SuppA"
    assert "batch_expiry_state" in d
    assert "batch_days_to_expiry" in d
    # original fields preserved
    assert d["id"] == 1
    assert d["name"] == "Item 1"


def test_batch_trace_by_id_and_by_lot(web_env):
    # covers 96-98
    batch_id = _mk_batch(lot="LOT-B", expiry="2099-06-30", supplier="SuppB")

    by_id = pos_inventory._batch_trace(batch_id=batch_id)
    assert by_id["batch_id"] == batch_id
    assert by_id["lot_code"] == "LOT-B"
    assert by_id["batch_supplier"] == "SuppB"
    assert by_id["batch_expiry_date"] == "2099-06-30"
    assert "batch_expiry_state" in by_id
    assert "batch_days_to_expiry" in by_id

    by_lot = pos_inventory._batch_trace(lot_code="LOT-B")
    assert by_lot["batch_id"] == batch_id
    assert by_lot["lot_code"] == "LOT-B"


def test_cart_view_uses_persisted_trace_and_db_lookup(web_env):
    # covers 141 (persisted trace copied) and also exercises DB lookup branch
    batch_id = _mk_batch(lot="LOT-C", expiry="2099-01-01", supplier="SuppC")

    cart = [
        {
            "desc": "Widget",
            "qty": 2,
            "price": 5.0,
            "inv_id": 10,
            "batch_id": batch_id,
            "lot_code": "LOT-C",
            # persisted trace values - should be copied (line 141)
            "batch_received_at": "2026-02-02 00:00:00",
            "batch_expiry_date": "2099-01-01",
            "batch_expiry_state": "ok",
            "batch_days_to_expiry": 999,
            "batch_supplier": "SuppC",
        },
        {
            "desc": "Gadget",
            "qty": 1,
            "price": 3.0,
            "inv_id": 11,
            "batch_id": batch_id,
            "lot_code": "LOT-C",
            # no persisted trace -> should enrich from DB via _batch_trace
        },
    ]

    lines, total = pos_inventory._cart_view(cart)
    assert len(lines) == 2
    assert total > 0

    first = lines[0]
    assert first["desc"] == "Widget"
    assert first["batch_received_at"] == "2026-02-02 00:00:00"
    assert first["batch_expiry_state"] == "ok"
    assert first["batch_days_to_expiry"] == 999
    assert first["batch_supplier"] == "SuppC"

    second = lines[1]
    # enriched from DB lookup because no persisted trace
    assert second["batch_received_at"] == "2026-01-01 00:00:00"
    assert second["lot_code"] == "LOT-C"
    assert second["batch_supplier"] == "SuppC"
    assert "batch_expiry_state" in second
