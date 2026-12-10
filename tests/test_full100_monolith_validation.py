from __future__ import annotations

import pytest

from app_core.services import _monolith as m


def test_import_seed_config_validation_errors(clean_db):
    bad = {"format": "x", "rooms": [], "rate_plans": [], "inventory": [], "expense_categories": [], "meals": [], "activities": []}
    with pytest.raises(Exception):
        m.import_seed_config(bad)
    bad2 = {"format": "spms_seed_config", "version": 2, "rooms": [], "rate_plans": [], "inventory": [], "expense_categories": [], "meals": [], "activities": []}
    with pytest.raises(Exception):
        m.import_seed_config(bad2)

    base = {"format": "spms_seed_config", "version": 1, "rooms": [], "rate_plans": [], "inventory": [], "expense_categories": [], "meals": [], "activities": []}
    with pytest.raises(Exception):
        m.import_seed_config({**base, "rooms": [{"room_number": ""}]})
    with pytest.raises(Exception):
        m.import_seed_config({**base, "rooms": [{"room_number": "1"}, {"room_number": "1"}]})
    with pytest.raises(Exception):
        m.import_seed_config({**base, "rate_plans": [{"name": ""}]})
    with pytest.raises(Exception):
        m.import_seed_config({**base, "rate_plans": [{"name": "A"}, {"name": "A"}]})
    with pytest.raises(Exception):
        m.import_seed_config({**base, "inventory": [{"item_name": ""}]})
    with pytest.raises(Exception):
        m.import_seed_config({**base, "inventory": [{"item_name": "Tea"}, {"item_name": "Tea"}]})


def test_inventory_add_update_validation(clean_db):
    pw = "testpass"
    with pytest.raises(Exception):
        m.add_inventory_item("", "Food", "pcs", 0, 1.0, 2.0, 1, 10, pw)
    item_id = m.add_inventory_item("Tea", "Food", "pcs", 5, 1.0, 2.0, 1, 10, pw)
    with pytest.raises(Exception):
        m.update_inventory_item(item_id, "", "Food", "pcs", 2.0, 1, 10, pw)
    m.update_inventory_item(item_id, "Tea 2", "Drink", "box", 3.0, 1, 9, pw, sku="SKU1", barcode="abc", barcode_type="code128", track_batches=1, shelf_life_days=30, default_supplier="Sup")
    got = m.get_inventory_item(item_id)
    assert got is not None


def test_room_delete_and_create_guards(clean_db):
    room_id = m.add_room("931", "Standard", 100.0, "Clean")
    assert room_id > 0
    with pytest.raises(Exception):
        m.add_room("931", "Standard", 100.0, "Clean")
    m.create_reservation("Guest", "Booking", room_id, None, 100.0, "2026-12-20", "2026-12-22", 0.0)
    with pytest.raises(Exception):
        m.delete_room(room_id)
