"""P1-5: seed-config import must never destroy operational inventory history.

``import_seed_config`` used to treat ``inventory_logs``/``inventory_batches`` as
master data and delete them. They are movement history: the import must keep
them (and the inventory rows they reference) while still being able to replace
untouched, seed-generated master data.
"""

from __future__ import annotations

import json
from pathlib import Path

from app_core import db, services
from tests.helpers import make_reservation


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


def test_seed_import_with_inventory_movement_merges_and_preserves_history(clean_db, tmp_path):
    item_id = services.add_inventory_item(
        "Movement Item", "Misc", "pcs", 0, 1.0, 2.0, 0, 10, "testpass", track_batches=1
    )
    batch = services.create_inventory_batch(item_id, 3, unit_cost=1.0, password="testpass")
    path = _write_seed(
        tmp_path, inventory=[{"item_name": "Seed Item", "category": "Misc", "unit": "pcs"}]
    )

    assert services.has_operational_data() is True
    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    assert result["ok"] is True
    assert result["summary"]["mode"] == "merge"

    conn = db.connect()
    assert conn.execute("SELECT 1 FROM inventory WHERE id=?", (item_id,)).fetchone() is not None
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


def test_seed_import_merges_into_operational_db(clean_db, tmp_path):
    """An in-use business can upload adjusted seed config: merge, never replace."""
    conn = db.connect()
    room = conn.execute("SELECT id, room_number FROM rooms ORDER BY id LIMIT 1").fetchone()
    untouched_room = conn.execute(
        "SELECT room_number FROM rooms WHERE id<>? ORDER BY id LIMIT 1", (room["id"],)
    ).fetchone()[0]
    plan_name = conn.execute("SELECT name FROM rate_plans ORDER BY id LIMIT 1").fetchone()[0]
    meal = conn.execute("SELECT id, name, selling_price FROM meals ORDER BY id LIMIT 1").fetchone()
    activity = conn.execute("SELECT name, unit_price FROM activities ORDER BY id LIMIT 1").fetchone()

    reservation_id = make_reservation()
    payment_id = services.record_payment(reservation_id, 25.0, "Cash")
    item_id, batch_id = _add_item_with_history("IN_RECEIVE", "manual receive", "manual-receive-1")
    log_id = conn.execute("SELECT id FROM inventory_logs WHERE batch_id=?", (batch_id,)).fetchone()[0]
    assert services.has_operational_data() is True

    path = _write_seed(
        tmp_path,
        settings={"property_name": "Merged Property"},
        rooms=[
            {"room_number": room["room_number"], "room_type": "Renamed Type", "base_price": 77.5, "capacity_guests": 4},
            {"room_number": "NEW-999", "room_type": "Suite", "base_price": 220.0},
        ],
        rate_plans=[
            {"name": plan_name, "price_modifier": 33.0},
            {"name": "Merge New Plan", "price_modifier": 5.0},
        ],
        inventory=[
            {"item_name": "Historic Item", "category": "Merged Category", "unit": "pcs", "stock_qty": 99},
            {"item_name": "Merge New Item", "category": "Misc", "unit": "pcs", "stock_qty": 3},
        ],
        expense_categories=["Merge Only Category"],
        meals=[
            {"name": meal["name"], "category": "Meals", "selling_price": 1.0, "active": 1},
            {
                "name": "Merge New Meal",
                "category": "Meals",
                "selling_price": 12.0,
                "active": 1,
                "ingredients": [{"inventory_item_name": "Historic Item", "qty_per_sale": 1}],
            },
        ],
        activities=[
            {"name": activity["name"], "category": "Trip", "unit_price": 1.0, "active": 1},
            {"name": "Merge New Activity", "category": "Trip", "unit_price": 10.0, "active": 1},
        ],
        rate_rules=[
            {"name": "Merged rule", "rate_plan_name": plan_name, "adjustment_type": "amount", "adjustment_value": 5}
        ],
        service_catalog=[{"name": "Merge Service", "category": "Service", "unit_price": 15.0}],
        packages=[
            {"name": "Merge Package", "items": [{"service_name": "Merge Service", "quantity": 1}]}
        ],
    )

    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    assert result["ok"] is True
    summary = result["summary"]
    assert summary["mode"] == "merge"
    assert summary["rooms_added"] == 1
    assert summary["rooms_updated"] == 1
    assert summary["rate_plans_added"] == 1
    assert summary["rate_plans_updated"] == 1
    assert summary["inventory_added"] == 1
    assert summary["inventory_updated"] == 1
    assert summary["expense_categories_added"] == 1
    assert summary["meals_added"] == 1
    assert summary["meals_skipped"] == 1
    assert summary["activities_added"] == 1
    assert summary["activities_skipped"] == 1
    assert summary["rate_rules_skipped"] == 1
    assert summary["service_catalog_added"] == 1
    assert summary["packages_added"] == 1

    conn = db.connect()
    # Operational history survives untouched.
    assert conn.execute("SELECT 1 FROM reservations WHERE id=?", (reservation_id,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM payments WHERE id=?", (payment_id,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM inventory_batches WHERE id=?", (batch_id,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM inventory_logs WHERE id=?", (log_id,)).fetchone() is not None
    # Rows absent from the file are not deleted.
    assert conn.execute("SELECT 1 FROM rooms WHERE room_number=?", (untouched_room,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM meals WHERE id=?", (meal["id"],)).fetchone() is not None
    # Existing master rows are updated in place (ids/references kept).
    merged_room = conn.execute("SELECT * FROM rooms WHERE id=?", (room["id"],)).fetchone()
    assert merged_room["room_type"] == "Renamed Type"
    assert float(merged_room["base_price"]) == 77.5
    assert merged_room["capacity_guests"] == 4
    assert conn.execute("SELECT 1 FROM rooms WHERE room_number='NEW-999'").fetchone() is not None
    plan = conn.execute("SELECT price_modifier FROM rate_plans WHERE name=?", (plan_name,)).fetchone()
    assert float(plan[0]) == 33.0
    assert conn.execute("SELECT 1 FROM rate_plans WHERE name='Merge New Plan'").fetchone() is not None
    # Inventory master fields update but stock/batch ledger stays authoritative.
    item = conn.execute("SELECT * FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert item["category"] == "Merged Category"
    assert float(item["stock_qty"]) == 5.0
    assert conn.execute("SELECT 1 FROM inventory WHERE item_name='Merge New Item'").fetchone() is not None
    assert conn.execute("SELECT 1 FROM expense_categories WHERE category_name='Merge Only Category'").fetchone() is not None
    assert conn.execute("SELECT 1 FROM meals WHERE name='Merge New Meal'").fetchone() is not None
    # Existing catalog rows are skipped, not overwritten.
    kept_activity = conn.execute("SELECT unit_price FROM activities WHERE name=?", (activity["name"],)).fetchone()
    assert float(kept_activity[0]) == float(activity["unit_price"])
    kept_meal = conn.execute("SELECT selling_price FROM meals WHERE name=?", (meal["name"],)).fetchone()
    assert float(kept_meal[0]) == float(meal["selling_price"])
    # Rate rules are skipped in merge mode.
    assert conn.execute("SELECT COUNT(*) FROM rate_rules WHERE name='Merged rule'").fetchone()[0] == 0
    # Settings still apply.
    assert services.get_setting("property_name") == "Merged Property"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_seed_import_fresh_db_keeps_replace_semantics(clean_db, tmp_path):
    conn = db.connect()
    seeded_room = conn.execute("SELECT room_number FROM rooms ORDER BY id LIMIT 1").fetchone()[0]
    path = _write_seed(
        tmp_path, rooms=[{"room_number": "ONLY-ROOM", "room_type": "Std", "base_price": 10}]
    )

    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    assert result["summary"]["mode"] == "replace"
    conn = db.connect()
    assert conn.execute("SELECT 1 FROM rooms WHERE room_number='ONLY-ROOM'").fetchone() is not None
    assert conn.execute("SELECT 1 FROM rooms WHERE room_number=?", (seeded_room,)).fetchone() is None


def test_seed_import_merge_reports_invalid_settings_without_aborting(clean_db, tmp_path):
    make_reservation()
    before_min_nights = services.get_setting("min_nights")
    path = _write_seed(
        tmp_path,
        settings={"property_name": "Merge Settings Property", "min_nights": "not-a-number"},
    )

    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    assert result["ok"] is True
    assert result["summary"]["mode"] == "merge"
    assert result["summary"]["settings_rejected"] == 1
    assert [r["key"] for r in result["settings_rejected"]] == ["min_nights"]
    assert services.get_setting("property_name") == "Merge Settings Property"
    assert services.get_setting("min_nights") == before_min_nights
