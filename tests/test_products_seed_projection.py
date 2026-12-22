"""Seed -> unified products projection + seed-config hardening (issue #150)."""

from __future__ import annotations

import json

import pytest

from app_core import db, services
from app_core.services import products


def _product_rows() -> list[dict]:
    return [dict(r) for r in db.connect().execute("SELECT * FROM products ORDER BY id").fetchall()]


def test_fresh_install_projects_seeded_catalog(clean_db):
    rows = _product_rows()
    assert rows, "fresh install must project the seeded catalog into products"
    types = {r["type"] for r in rows}
    assert "reservable" in types  # seeded rooms grouped by room type
    assert "product" in types  # seeded inventory
    inventory_total = db.connect().execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
    assert len([r for r in rows if r["legacy_source"] == "inventory"]) == inventory_total


def test_sync_refreshes_and_prunes_legacy_rows(clean_db):
    conn = db.connect()
    services.add_inventory_item("Projection Probe", "Misc", "pcs", 1, 1.0, 5.0, 0, 10, "testpass")
    inv_id = conn.execute("SELECT id FROM inventory WHERE item_name='Projection Probe'").fetchone()[0]
    products.sync_catalog_from_legacy(conn)
    before = products.find_product_by_legacy(conn, "inventory", inv_id)
    conn.execute(
        "UPDATE inventory SET selling_price=999, stock_qty=42, item_name='Renamed' WHERE id=?", (inv_id,)
    )
    conn.commit()
    products.sync_catalog_from_legacy(conn)
    after = products.find_product_by_legacy(conn, "inventory", inv_id)
    assert after["id"] == before["id"]  # same projection row, refreshed
    assert after["base_price"] == 999
    assert after["stock_qty"] == 42
    assert after["name"] == "Renamed"

    for table in ("inventory_logs", "inventory_batches"):
        conn.execute(f"DELETE FROM {table} WHERE item_id=?", (inv_id,))
    conn.execute("DELETE FROM inventory WHERE id=?", (inv_id,))
    conn.commit()
    products.sync_catalog_from_legacy(conn)
    assert products.find_product_by_legacy(conn, "inventory", inv_id) is None


def test_seed_import_reprojects_and_prunes_catalog(clean_db, tmp_path):
    config = {
        "rooms": [
            {"room_number": "X1", "room_type": "Studio", "base_price": 77, "housekeeping_status": "Clean"}
        ],
        "inventory": [
            {"item_name": "Seed Item", "category": "Misc", "unit": "pcs", "stock_qty": 3, "selling_price": 9}
        ],
    }
    path = tmp_path / "seed.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    rows = _product_rows()
    names = {r["name"] for r in rows}
    assert "Studio" in names and "Seed Item" in names
    # Re-projected, not duplicated: exactly one inventory product remains.
    assert len([r for r in rows if r["legacy_source"] == "inventory"]) == 1


def test_seed_import_rejects_foreign_format(clean_db, tmp_path):
    path = tmp_path / "bad_format.json"
    path.write_text(json.dumps({"format": "other_app", "rooms": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported seed config format"):
        services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")


def test_seed_import_rejects_newer_version(clean_db, tmp_path):
    path = tmp_path / "newer.json"
    path.write_text(
        json.dumps({"format": "pm_seed_config", "version": 99, "rooms": []}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="newer than this app supports"):
        services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")


def test_seed_import_rejects_no_known_sections(clean_db, tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({"foo": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="no recognized sections"):
        services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")


def test_seed_import_reports_invalid_settings(clean_db, tmp_path):
    path = tmp_path / "bad_setting.json"
    path.write_text(
        json.dumps({"rooms": [], "settings": {"vat_rate": "not-a-number"}}), encoding="utf-8"
    )
    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    assert result["summary"]["settings_rejected"] == 1
    assert result["settings_rejected"][0]["key"] == "vat_rate"
    assert services.get_setting("vat_rate") != "not-a-number"


def test_seed_import_merges_with_web_orders(clean_db, tmp_path):
    product_id = _product_rows()[0]["id"]
    services.create_web_order({"name": "Buyer"}, [{"product_id": product_id}])
    assert services.has_operational_data() is True
    path = tmp_path / "seed.json"
    path.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    result = services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")
    assert result["summary"]["mode"] == "merge"
    # the existing storefront order is preserved
    assert db.connect().execute("SELECT COUNT(*) FROM orders").fetchone()[0] >= 1
