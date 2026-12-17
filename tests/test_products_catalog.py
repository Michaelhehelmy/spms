"""Catalog slice tests (issue #150 Phase 1.1 + 1.3): products module only.

Uses plain ``sqlite3`` connections (no ``row_factory``) against tmp DBs,
with legacy tables created from the CREATE statements in
``src/app_core/db.py`` (base schema plus the v29/v30 additive columns).
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app_core.services.products import (
    PRODUCT_TYPES,
    apply_products_schema,
    find_product_by_legacy,
    get_product,
    list_products,
    products_schema_sql,
    sync_catalog_from_legacy,
    validate_parameters,
)

_LEGACY_SCHEMA = """
CREATE TABLE rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_number TEXT NOT NULL UNIQUE,
    room_type TEXT NOT NULL,
    base_price REAL NOT NULL,
    housekeeping_status TEXT NOT NULL DEFAULT 'Clean',
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    description TEXT NOT NULL DEFAULT '',
    capacity_guests INTEGER NOT NULL DEFAULT 2,
    amenities TEXT NOT NULL DEFAULT '',
    size_sqm REAL NOT NULL DEFAULT 0,
    image_path TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_public INTEGER NOT NULL DEFAULT 0,
    gallery_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    stock_qty REAL NOT NULL DEFAULT 0,
    unit TEXT NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    selling_price REAL NOT NULL DEFAULT 0,
    low_stock_threshold REAL,
    overstock_threshold REAL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    sku TEXT,
    barcode TEXT,
    barcode_type TEXT NOT NULL DEFAULT 'code128',
    track_batches INTEGER NOT NULL DEFAULT 0,
    shelf_life_days INTEGER,
    default_supplier TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image_path TEXT NOT NULL DEFAULT '',
    is_public INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE service_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Service',
    unit_price REAL NOT NULL DEFAULT 0,
    taxable INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    image_path TEXT NOT NULL DEFAULT '',
    is_public INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Trip',
    unit_price REAL NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    image_path TEXT NOT NULL DEFAULT '',
    is_public INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    image_path TEXT NOT NULL DEFAULT '',
    is_public INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE package_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL,
    service_id INTEGER,
    description TEXT NOT NULL DEFAULT '',
    quantity REAL NOT NULL DEFAULT 1,
    unit_price REAL,
    taxable INTEGER,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def _connect(tmp_path, *, legacy=False):
    conn = sqlite3.connect(str(tmp_path / "catalog.db"))
    if legacy:
        conn.executescript(_LEGACY_SCHEMA)
    return conn


def _seed_legacy(conn):
    ids = {}
    cur = conn.execute(
        "INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price,"
        " active, sku, barcode, track_batches, shelf_life_days, description, image_path, is_public)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("Mineral Water", "Beverage", 24, "bottle", 2, 10, 1, "MW-001", "12345", 1, 365,
         "Still 600ml", "img/water.jpg", 1),
    )
    ids["water"] = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO inventory (item_name, category, stock_qty, unit, selling_price, active,"
        " track_batches) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("Old Menu", "Food", 0, "pcs", 5, 0, 0),
    )
    ids["old_menu"] = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO service_catalog (name, description, category, unit_price, taxable, active,"
        " image_path, is_public) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("Airport Pickup", "Pickup", "Transport", 25.5, 1, 1, "img/pickup.jpg", 1),
    )
    ids["pickup"] = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO service_catalog (name, description, category, unit_price, taxable, active,"
        " image_path, is_public) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("Late Checkout", "Late out", "Front Desk", 15, 0, 1, "", 0),
    )
    ids["late_checkout"] = cur.lastrowid
    conn.executemany(
        "INSERT INTO rooms (room_number, room_type, base_price, description, capacity_guests,"
        " amenities, image_path, is_public) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("101", "Standard", 100, "Standard room", 2, "Wi-Fi, TV", "img/std.jpg", 1),
            ("102", "Standard", 120, "", 3, "Wi-Fi; Mini Bar", "", 0),
            ("201", "Deluxe", 250, "Deluxe room", 4, "Wi-Fi, Sea View", "img/deluxe.jpg", 1),
        ],
    )
    cur = conn.execute(
        "INSERT INTO activities (name, description, category, unit_price, active, image_path, is_public)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("Desert Safari", "Dunes trip", "Trip", 300, 1, "img/safari.jpg", 1),
    )
    ids["safari"] = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO packages (name, description, active, image_path, is_public) VALUES (?, ?, ?, ?, ?)",
        ("Honeymoon", "Romantic bundle", 1, "img/honeymoon.jpg", 1),
    )
    ids["honeymoon"] = cur.lastrowid
    conn.executemany(
        "INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, sort_order)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (ids["honeymoon"], ids["pickup"], "", 1, None, 0),
            (ids["honeymoon"], None, "Bouquet", 2, 20, 1),
        ],
    )
    cur = conn.execute(
        "INSERT INTO packages (name, description, active, image_path, is_public) VALUES (?, ?, ?, ?, ?)",
        ("Unpriced Package", "", 1, "", 0),
    )
    ids["empty_package"] = cur.lastrowid
    conn.commit()
    return ids


def _params(row):
    return json.loads(row["parameters_json"])


def _config(row):
    return json.loads(row["configuration_json"])


def _by_name(rows, name):
    return next(row for row in rows if row["name"] == name)


def test_products_schema_sql_and_apply_idempotent(tmp_path):
    sql = products_schema_sql()
    joined = "\n".join(sql)
    assert "CREATE TABLE IF NOT EXISTS products" in joined
    assert "idx_products_type" in joined
    assert "idx_products_category" in joined
    assert "idx_products_sku" in joined
    assert "idx_products_barcode" in joined
    assert "UNIQUE" in joined and "legacy_id IS NOT NULL" in joined

    conn = _connect(tmp_path)
    apply_products_schema(conn)
    apply_products_schema(conn)  # idempotent re-apply

    columns = {row[1]: row for row in conn.execute("PRAGMA table_info(products)").fetchall()}
    assert set(columns) == {
        "id", "tenant_id", "type", "name", "description", "category", "base_price",
        "currency", "sku", "barcode", "track_stock", "stock_qty", "is_active",
        "is_public", "parameters_json", "configuration_json", "legacy_source",
        "legacy_id", "created_at", "updated_at",
    }
    assert columns["tenant_id"][4] == "'local-default'"
    assert columns["parameters_json"][4] == "'{}'"
    assert columns["configuration_json"][4] == "'{}'"

    cur = conn.execute("INSERT INTO products (type, name) VALUES ('product', 'Widget')")
    row = get_product(conn, cur.lastrowid)
    assert row["tenant_id"] == "local-default"
    assert row["base_price"] == 0
    assert row["is_active"] == 1 and row["is_public"] == 0
    assert row["parameters_json"] == "{}" and row["created_at"]
    conn.close()


def test_products_unique_legacy_partial_index(tmp_path):
    conn = _connect(tmp_path)
    apply_products_schema(conn)
    insert = "INSERT INTO products (type, name, legacy_source, legacy_id) VALUES ('product', ?, 'inventory', ?)"
    conn.execute(insert, ("A", 1))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("B", 1))
    # NULL legacy_id rows (grouped room types) are exempt from the unique index.
    null_insert = (
        "INSERT INTO products (type, name, legacy_source, legacy_id)"
        " VALUES ('reservable', ?, 'room_types', NULL)"
    )
    conn.execute(null_insert, ("Standard",))
    conn.execute(null_insert, ("Standard again",))
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 3
    conn.close()


def test_sync_catalog_from_legacy_maps_each_entity_once(tmp_path):
    conn = _connect(tmp_path, legacy=True)
    ids = _seed_legacy(conn)

    counts = sync_catalog_from_legacy(conn)
    assert counts == {
        "inventory": 2,
        "service_catalog": 2,
        "room_types": 2,
        "activities": 1,
        "packages": 2,
        "total": 9,
    }
    assert PRODUCT_TYPES == {"product", "service", "reservable", "activity", "package", "bundle", "room"}

    water = find_product_by_legacy(conn, "inventory", ids["water"])
    assert water["type"] == "product" and water["name"] == "Mineral Water"
    assert water["category"] == "Beverage" and water["description"] == "Still 600ml"
    assert water["base_price"] == 10 and water["sku"] == "MW-001" and water["barcode"] == "12345"
    assert water["track_stock"] == 1 and water["stock_qty"] == 24
    assert water["is_active"] == 1 and water["is_public"] == 1
    assert _params(water) == {"unit": "bottle", "track_batches": True, "shelf_life_days": 365}
    assert _config(water) == {"image_path": "img/water.jpg"}

    old_menu = find_product_by_legacy(conn, "inventory", ids["old_menu"])
    assert old_menu["is_active"] == 0 and old_menu["is_public"] == 0
    assert _params(old_menu) == {"unit": "pcs", "track_batches": False}
    assert _config(old_menu) == {}

    pickup = find_product_by_legacy(conn, "service_catalog", ids["pickup"])
    assert pickup["type"] == "service" and pickup["base_price"] == 25.5
    assert pickup["category"] == "Transport" and pickup["is_public"] == 1
    assert _params(pickup) == {}
    assert _config(pickup) == {"image_path": "img/pickup.jpg", "taxable": True}

    rooms = list_products(conn, type="reservable", active_only=False)
    standard = _by_name(rooms, "Standard")
    assert standard["legacy_source"] == "room_types" and standard["legacy_id"] is None
    assert standard["base_price"] == 100 and standard["is_public"] == 1
    assert _params(standard) == {"capacity": 3, "amenities": ["Wi-Fi", "TV", "Mini Bar"]}
    assert _config(standard)["image_path"] == "img/std.jpg"
    assert _config(standard)["room_numbers"] == ["101", "102"]
    deluxe = _by_name(rooms, "Deluxe")
    assert deluxe["base_price"] == 250 and deluxe["description"] == "Deluxe room"
    assert _params(deluxe) == {"capacity": 4, "amenities": ["Wi-Fi", "Sea View"]}

    safari = find_product_by_legacy(conn, "activities", ids["safari"])
    assert safari["type"] == "activity" and safari["base_price"] == 300
    assert safari["is_public"] == 1 and _config(safari) == {"image_path": "img/safari.jpg"}

    honeymoon = find_product_by_legacy(conn, "packages", ids["honeymoon"])
    assert honeymoon["type"] == "package" and honeymoon["base_price"] == 65.5
    assert honeymoon["is_public"] == 1 and _config(honeymoon) == {"image_path": "img/honeymoon.jpg"}
    assert _params(honeymoon) == {
        "component_product_ids": [pickup["id"]],
        "component_names": ["Airport Pickup", "Bouquet"],
    }

    empty_package = find_product_by_legacy(conn, "packages", ids["empty_package"])
    assert empty_package["base_price"] == 0
    assert _params(empty_package) == {"component_product_ids": [], "component_names": []}
    conn.close()


def test_sync_catalog_from_legacy_idempotent_resync(tmp_path):
    conn = _connect(tmp_path, legacy=True)
    ids = _seed_legacy(conn)
    sync_catalog_from_legacy(conn)
    water_before = find_product_by_legacy(conn, "inventory", ids["water"])
    total_before = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]

    counts = sync_catalog_from_legacy(conn)
    # Item-level sources insert nothing; grouped room types are
    # deleted+reinserted, so their count is the group count again.
    assert counts == {
        "inventory": 0,
        "service_catalog": 0,
        "room_types": 2,
        "activities": 0,
        "packages": 0,
        "total": 2,
    }
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == total_before == 9
    assert find_product_by_legacy(conn, "inventory", ids["water"])["id"] == water_before["id"]
    assert conn.execute("SELECT COUNT(*) FROM products WHERE legacy_source='room_types'").fetchone()[0] == 2
    dupes = conn.execute(
        "SELECT legacy_source, legacy_id, COUNT(*) FROM products WHERE legacy_id IS NOT NULL"
        " GROUP BY legacy_source, legacy_id HAVING COUNT(*) > 1"
    ).fetchall()
    assert dupes == []
    conn.close()


def test_sync_catalog_from_legacy_without_legacy_tables(tmp_path):
    conn = _connect(tmp_path)
    counts = sync_catalog_from_legacy(conn)
    assert counts == {
        "inventory": 0,
        "service_catalog": 0,
        "room_types": 0,
        "activities": 0,
        "packages": 0,
        "total": 0,
    }
    assert list_products(conn, active_only=False) == []
    conn.close()


def test_sync_catalog_from_legacy_base_columns_only(tmp_path):
    conn = _connect(tmp_path)
    conn.executescript(
        """
        CREATE TABLE rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_number TEXT NOT NULL UNIQUE,
            room_type TEXT NOT NULL,
            base_price REAL NOT NULL,
            housekeeping_status TEXT NOT NULL DEFAULT 'Clean',
            tenant_id TEXT NOT NULL DEFAULT 'local-default'
        );
        CREATE TABLE inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL,
            stock_qty REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL,
            unit_cost REAL NOT NULL DEFAULT 0,
            selling_price REAL NOT NULL DEFAULT 0,
            low_stock_threshold REAL,
            overstock_threshold REAL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            sku TEXT,
            barcode TEXT,
            barcode_type TEXT NOT NULL DEFAULT 'code128',
            track_batches INTEGER NOT NULL DEFAULT 0,
            shelf_life_days INTEGER,
            default_supplier TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.execute(
        "INSERT INTO inventory (item_name, category, stock_qty, unit, selling_price, sku,"
        " track_batches, shelf_life_days) VALUES ('Soap', 'Amenity', 5, 'pcs', 3, 'SP-1', 0, 30)"
    )
    conn.execute("INSERT INTO rooms (room_number, room_type, base_price) VALUES ('1', 'Single', 40)")

    counts = sync_catalog_from_legacy(conn)
    assert counts["inventory"] == 1 and counts["room_types"] == 1 and counts["total"] == 2

    soap = find_product_by_legacy(conn, "inventory", 1)
    assert _params(soap) == {"unit": "pcs", "track_batches": False, "shelf_life_days": 30}
    assert soap["description"] == "" and soap["is_public"] == 0 and _config(soap) == {}

    single = _by_name(list_products(conn, type="reservable", active_only=False), "Single")
    assert single["base_price"] == 40 and _params(single) == {}
    assert _config(single) == {"room_numbers": ["1"]}
    conn.close()


@pytest.mark.parametrize(
    "product_type,params,expected",
    [
        ("product", {}, {}),
        ("product", {"unit": " pcs ", "shelf_life_days": 0, "track_batches": 1},
         {"unit": "pcs", "shelf_life_days": 0, "track_batches": True}),
        ("product", {"shelf_life_days": 90.5}, {"shelf_life_days": 90.5}),
        ("service", {"duration_min": 30, "staff_required": 2}, {"duration_min": 30, "staff_required": 2}),
        ("reservable", {"capacity": 2, "min_nights": 1, "max_nights": 3, "amenities": ("Wi-Fi", " TV ", "Wi-Fi", "")},
         {"capacity": 2, "min_nights": 1, "max_nights": 3, "amenities": ["Wi-Fi", "TV"]}),
        ("room", {"capacity": 1}, {"capacity": 1}),
        ("activity", {"duration_min": 60, "max_participants": 12}, {"duration_min": 60, "max_participants": 12}),
        ("package", {"component_product_ids": [1, 2, 2], "discount_percent": 10},
         {"component_product_ids": [1, 2], "discount_percent": 10}),
        ("bundle", {"component_product_ids": [], "component_names": ["A", "A"], "discount_percent": 0},
         {"component_product_ids": [], "component_names": ["A", "A"], "discount_percent": 0}),
        ("package", {"discount_percent": 100}, {"discount_percent": 100}),
    ],
)
def test_validate_parameters_accepts_valid_per_type(product_type, params, expected):
    assert validate_parameters(product_type, params) == expected


@pytest.mark.parametrize(
    "product_type,params",
    [
        ("unknown", {}),
        ("product", ["unit"]),
        ("product", {"bogus": 1}),
        ("product", {"unit": 3}),
        ("product", {"shelf_life_days": -1}),
        ("product", {"shelf_life_days": True}),
        ("product", {"shelf_life_days": "30"}),
        ("product", {"track_batches": "yes"}),
        ("service", {"duration_min": 0}),
        ("service", {"duration_min": -5}),
        ("service", {"staff_required": 0}),
        ("service", {"staff_required": 1.5}),
        ("service", {"capacity": 2}),
        ("reservable", {"capacity": 0}),
        ("reservable", {"min_nights": 0}),
        ("reservable", {"min_nights": 3, "max_nights": 2}),
        ("reservable", {"amenities": "Wi-Fi"}),
        ("reservable", {"amenities": ["Wi-Fi", 2]}),
        ("room", {"capacity": "2"}),
        ("activity", {"duration_min": "60"}),
        ("activity", {"max_participants": 0}),
        ("package", {"component_product_ids": "1"}),
        ("package", {"component_product_ids": ["1"]}),
        ("package", {"component_product_ids": [True]}),
        ("package", {"component_product_ids": [0]}),
        ("package", {"discount_percent": 101}),
        ("package", {"discount_percent": -1}),
        ("bundle", {"unknown": 1}),
    ],
)
def test_validate_parameters_rejects_invalid_per_type(product_type, params):
    with pytest.raises(ValueError):
        validate_parameters(product_type, params)


def test_validate_parameters_does_not_mutate_input():
    params = {"capacity": 2, "amenities": [" Wi-Fi ", "TV"]}
    result = validate_parameters("reservable", params)
    assert params == {"capacity": 2, "amenities": [" Wi-Fi ", "TV"]}
    assert result is not params
    assert result["amenities"] == ["Wi-Fi", "TV"]
    assert validate_parameters("product", None) == {}


def test_list_products_filters(tmp_path):
    conn = _connect(tmp_path, legacy=True)
    _seed_legacy(conn)
    sync_catalog_from_legacy(conn)

    def names(rows):
        return {row["name"] for row in rows}

    assert len(list_products(conn)) == 8  # inactive Old Menu excluded by default
    assert len(list_products(conn, active_only=False)) == 9
    assert names(list_products(conn, type="product")) == {"Mineral Water"}
    assert names(list_products(conn, type="product", active_only=False)) == {"Mineral Water", "Old Menu"}
    assert names(list_products(conn, category="Beverage")) == {"Mineral Water"}
    assert names(list_products(conn, category="Food", active_only=False)) == {"Old Menu"}
    assert names(list_products(conn, type="service", public_only=True)) == {"Airport Pickup"}
    assert names(list_products(conn, public_only=True)) == {
        "Mineral Water", "Airport Pickup", "Desert Safari", "Honeymoon", "Standard", "Deluxe",
    }
    assert list_products(conn, type="service", category="Beverage") == []
    with pytest.raises(ValueError):
        list_products(conn, type="bogus")
    conn.close()


def test_get_and_find_product_by_legacy(tmp_path):
    conn = _connect(tmp_path, legacy=True)
    ids = _seed_legacy(conn)
    sync_catalog_from_legacy(conn)

    water = find_product_by_legacy(conn, "inventory", ids["water"])
    assert water is not None
    assert get_product(conn, water["id"]) == water
    assert get_product(conn, 999999) is None
    assert find_product_by_legacy(conn, "inventory", 999999) is None
    assert find_product_by_legacy(conn, "nope", ids["water"]) is None
    # Grouped room types have no single legacy id.
    assert find_product_by_legacy(conn, "room_types", None) is None
    conn.close()
