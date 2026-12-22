import sqlite3
import json
from pathlib import Path

import pytest
from app_core import db, services, paths


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(paths, "BASE_DIR", tmp_path)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db")
    monkeypatch.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path / "exports" / "invoices")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "_session", {"unlocked": False, "last_activity": None}, raising=False)
    services.init_db()
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM app_metadata WHERE key IN ('super_password_hash','super_password_salt','failed_attempts','lockout_until','recovery_codes')"
        )
    services.set_super_password("secret123")
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "_conn", None, raising=False)


def test_apply_demo_preset_refused_with_operational_data(temp_db):
    # create minimal operational data (reservation)
    room_id = db.connect().execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()["id"]
    with db.transaction() as conn:
        conn.execute("INSERT INTO guests (canonical_name) VALUES ('G')")
        gid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO reservations (guest_id, guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date, status) VALUES (?,?,?,?,?,?,?)",
            (gid, "G", room_id, 100.0, "2026-01-01", "2026-01-02", "Reserved"),
        )
    with pytest.raises(ValueError):
        services.apply_demo_data_preset("business_starter", "secret123", "APPLY DEMO DATA")


def test_import_seed_config_merges_with_operational_data(temp_db):
    # export is fine
    path = services.export_seed_config()
    # create operational data
    room_id = db.connect().execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()["id"]
    with db.transaction() as conn:
        conn.execute("INSERT INTO guests (canonical_name) VALUES ('G')")
        gid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO reservations (guest_id, guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date, status) VALUES (?,?,?,?,?,?,?)",
            (gid, "G", room_id, 100.0, "2026-01-01", "2026-01-02", "Reserved"),
        )
    result = services.import_seed_config(path, "secret123", "APPLY SEED CONFIG")
    assert result["summary"]["mode"] == "merge"
    # operational rows are never deleted by a merge import
    assert db.connect().execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 1


def test_seed_config_roundtrip_preserves_business_fields(temp_db):
    room = db.connect().execute("SELECT id, room_number FROM rooms ORDER BY id LIMIT 1").fetchone()
    services.update_room_public_fields(
        room["id"],
        "secret123",
        capacity_guests=3,
        included_guests=1,
        extra_guest_price=250.0,
        description="Sea view",
        amenities="AC, Wi-Fi",
        is_public=True,
    )
    services.set_setting("whatsapp_number", "+20100111222")
    services.set_setting("assistant_llm_api_key", "SHOULD-NOT-EXPORT")
    plan = db.connect().execute("SELECT id, name FROM rate_plans ORDER BY id LIMIT 1").fetchone()
    services.add_rate_rule(
        "Summer boost", adjustment_type="percent", adjustment_value=10, rate_plan_id=plan["id"], room_type="Standard Room"
    )
    svc_id = services.create_service_catalog_item("Airport pickup", "Transport", 250.0, "Pickup", True, True)
    pkg_id = services.create_package("Arrival Pack", "Pickup + water")
    services.add_package_item(pkg_id, service_id=svc_id, quantity=1)

    path = services.export_seed_config()
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["version"] == 3
    assert "assistant_llm_api_key" not in data.get("settings", {})
    assert data["settings"]["whatsapp_number"] == "+20100111222"
    exported_room = next(r for r in data["rooms"] if r["room_number"] == room["room_number"])
    assert exported_room["capacity_guests"] == 3
    assert exported_room["included_guests"] == 1
    assert exported_room["extra_guest_price"] == 250.0
    assert exported_room["is_public"] == 1

    # Wipe the configured business bits, then import the download back.
    with db.transaction() as conn:
        conn.execute("DELETE FROM rate_rules")
        conn.execute("DELETE FROM package_items")
        conn.execute("DELETE FROM packages")
        conn.execute("DELETE FROM service_catalog")
        conn.execute("UPDATE rooms SET capacity_guests=2, included_guests=NULL, extra_guest_price=0, is_public=0")
        conn.execute("DELETE FROM settings WHERE key='whatsapp_number'")
    result = services.import_seed_config(path, "secret123", "APPLY SEED CONFIG")
    assert result["summary"]["rate_rules"] >= 1
    assert result["summary"]["service_catalog"] >= 1
    assert result["summary"]["packages"] >= 1

    restored = next(
        dict(r) for r in db.connect().execute("SELECT * FROM rooms WHERE room_number=?", (room["room_number"],))
    )
    assert restored["capacity_guests"] == 3
    assert restored["included_guests"] == 1
    assert restored["extra_guest_price"] == 250.0
    assert restored["is_public"] == 1
    assert services.get_setting("whatsapp_number") == "+20100111222"
    rules = services.list_rate_rules()
    assert any(
        r["name"] == "Summer boost" and r.get("rate_plan_name") == plan["name"] for r in rules
    )
    pkg = db.connect().execute("SELECT * FROM packages WHERE name='Arrival Pack'").fetchone()
    assert pkg is not None
    items = db.connect().execute(
        "SELECT sc.name AS service_name FROM package_items pi LEFT JOIN service_catalog sc ON sc.id=pi.service_id WHERE pi.package_id=?",
        (pkg["id"],),
    ).fetchall()
    assert [i["service_name"] for i in items] == ["Airport pickup"]


def test_seed_config_v2_file_still_imports(temp_db):
    path = services.export_seed_config()
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    # Simulate an old v2 download: only the original sections/room fields.
    v2 = {
        "format": data["format"],
        "version": 2,
        "rooms": [
            {k: r[k] for k in ("room_number", "room_type", "base_price", "housekeeping_status")} for r in data["rooms"]
        ],
        "rate_plans": data["rate_plans"],
        "inventory": data["inventory"],
        "expense_categories": data["expense_categories"],
        "meals": data["meals"],
        "activities": data["activities"],
    }
    v2_path = Path(temp_db) / "seed_v2.json"
    v2_path.write_text(json.dumps(v2), encoding="utf-8")
    result = services.import_seed_config(str(v2_path), "secret123", "APPLY SEED CONFIG")
    assert result["summary"]["rooms"] == len(v2["rooms"])
    room = db.connect().execute("SELECT capacity_guests, extra_guest_price FROM rooms ORDER BY id LIMIT 1").fetchone()
    assert room["capacity_guests"] == 2
    assert room["extra_guest_price"] == 0


def test_collect_seed_config_includes_inventory_categories(temp_db):
    services.add_inventory_item("Cola", "F&B", "pcs", 5, 1.0, 5.0, 0, 10, "secret123")
    services.add_inventory_item("Soap", "Housekeeping", "pcs", 5, 1.0, 3.0, 0, 10, "secret123")
    services.add_inventory_item("Cola Zero", "F&B", "pcs", 5, 1.0, 5.0, 0, 10, "secret123")
    data = services._collect_seed_config_data()
    assert {"F&B", "Housekeeping"} <= set(data["inventory_categories"])
    # Expense categories are exported as their own list too.
    assert isinstance(data["expense_categories"], list) and data["expense_categories"]
    # And round-trip: applying the collected data keeps item categories.
    assert {"F&B", "Housekeeping"} <= {i["category"] for i in data["inventory"]}
