"""P1-5: seed-config import must never destroy operational inventory history.

``import_seed_config`` used to treat ``inventory_logs``/``inventory_batches`` as
master data and delete them. They are movement history: the import must keep
them (and the inventory rows they reference) while still being able to replace
untouched, seed-generated master data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core import db, services


def _write_seed(tmp_path: Path, **sections) -> Path:
    seed = {"rooms": [], "inventory": [], **sections}
    path = tmp_path / "seed.json"
    path.write_text(json.dumps(seed), encoding="utf-8")
    return path


def _add_item_with_history(change_type: str, log_reference: str, batch_reference: str):
    """Create an inventory item plus one batch/log row, return (item_id, batch_id)."""
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, active)
               VALUES ('Historic Item', 'Misc', 5, 'pcs', 1.0, 2.0, 1)"""
        )
        item_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """INSERT INTO inventory_batches
               (item_id, lot_code, quantity_received, quantity_remaining, unit_cost, reference)
               VALUES (?, 'HIST-LOT-1', 5, 5, 1.0, ?)""",
            (item_id, batch_reference),
        )
        batch_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
               VALUES (?, ?, 5, ?, ?, 1.0)""",
            (item_id, change_type, log_reference, batch_id),
        )
    return item_id, batch_id


def test_seed_import_preserves_inventory_batches_and_logs(clean_db, tmp_path):
    # An opening balance entered outside the seeder (migrated/manual data) is
    # not a stock movement for the guard, but it is still history that a seed
    # import must never delete.
    item_id, batch_id = _add_item_with_history("OPENING", "manual opening", "manual-opening")
    path = _write_seed(
        tmp_path,
        inventory=[
            # Same item, with a bogus stock figure: master fields may update,
            # but the stock/batch ledger must stay authoritative.
            {"item_name": "Historic Item", "category": "Renamed", "unit": "pcs", "stock_qty": 99},
            {"item_name": "Seed Item", "category": "Misc", "unit": "pcs", "stock_qty": 2},
        ],
    )

    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    assert result["ok"] is True
    assert result["summary"]["inventory_preserved"] == 1
    conn = db.connect()
    item = conn.execute("SELECT * FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert item is not None
    assert item["category"] == "Renamed"  # master data refreshed
    assert float(item["stock_qty"]) == 5.0  # stock not overwritten from the seed
    assert conn.execute("SELECT 1 FROM inventory_batches WHERE id=?", (batch_id,)).fetchone() is not None
    assert (
        conn.execute(
            "SELECT 1 FROM inventory_logs WHERE item_id=? AND batch_id=?", (item_id, batch_id)
        ).fetchone()
        is not None
    )
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_seed_import_refused_when_inventory_has_real_movement(clean_db, tmp_path):
    item_id = services.add_inventory_item(
        "Movement Item", "Misc", "pcs", 0, 1.0, 2.0, 0, 10, "testpass", track_batches=1
    )
    batch = services.create_inventory_batch(item_id, 3, unit_cost=1.0, password="testpass")
    path = _write_seed(
        tmp_path, inventory=[{"item_name": "Seed Item", "category": "Misc", "unit": "pcs"}]
    )

    assert services.has_operational_data() is True
    with pytest.raises(ValueError, match="operational data"):
        services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    conn = db.connect()
    assert conn.execute("SELECT 1 FROM inventory_batches WHERE id=?", (batch["id"],)).fetchone() is not None
    assert (
        conn.execute(
            "SELECT 1 FROM inventory_logs WHERE batch_id=? AND change_type='IN_RECEIVE'",
            (batch["id"],),
        ).fetchone()
        is not None
    )


def test_repeated_seed_import_still_allowed(clean_db, tmp_path):
    # Opening batches/logs written by a previous seed import are not operational
    # data: the documented first-time/customization flow must keep working.
    path = _write_seed(
        tmp_path,
        inventory=[{"item_name": "Seed Item", "category": "Misc", "unit": "pcs", "stock_qty": 2}],
    )
    first = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    assert first["ok"] is True

    assert services.has_operational_data() is False
    second = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    assert second["ok"] is True
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM inventory WHERE item_name='Seed Item'").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
