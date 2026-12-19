"""Public catalog/menu only lists selling items; operational ingredients never leak."""

from __future__ import annotations

from app_core import db, services


def _ingredient_and_meal() -> int:
    """Create an ingredient, mark it public, and use it in a public meal."""
    services.add_inventory_item("Tomato", "F&B", "kg", 10, 2.0, 5.0, 1, 20, "testpass")
    conn = db.connect()
    ingredient_id = conn.execute("SELECT id FROM inventory WHERE item_name='Tomato'").fetchone()[0]
    conn.execute("UPDATE inventory SET is_public=1 WHERE id=?", (ingredient_id,))
    conn.commit()
    services.create_meal(
        "Salad", "Fresh", "Mix", 40.0, [{"inventory_item_id": ingredient_id, "qty_per_sale": 1}], "testpass"
    )
    from app_core.services import products

    products.sync_catalog_from_legacy(conn)
    return int(ingredient_id)


def test_ingredient_never_in_public_catalog(clean_db):
    _ingredient_and_meal()
    names = [p["name"] for p in services.list_public_products()]
    assert "Tomato" not in names
    # Internal operations still see it (POS/stock/recipes unaffected).
    assert db.connect().execute("SELECT 1 FROM inventory WHERE item_name='Tomato'").fetchone()


def test_ingredient_never_in_public_menu(clean_db):
    _ingredient_and_meal()
    menu = services.list_public_menu()
    assert "Tomato" not in [i["name"] for i in menu["items"]]
    assert [m["name"] for m in menu["meals"]].count("Salad") == 1


def test_directly_sold_ingredient_stays_sellable(clean_db):
    ingredient_id = _ingredient_and_meal()
    rid = services.create_reservation("G", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-02")
    services.add_pos_item(rid, "Tomato", 1, 5.0, inv_id=ingredient_id)
    from app_core.services import products

    products.sync_catalog_from_legacy(db.connect())
    names = [p["name"] for p in services.list_public_products()]
    assert "Tomato" in names  # sold directly -> no longer operational-only


def test_meal_linked_inventory_not_duplicated_in_menu(clean_db):
    services.create_meal("Soup", "", "", 30.0, [], "testpass")
    conn = db.connect()
    linked = conn.execute("SELECT linked_inventory_id FROM meals WHERE name='Soup'").fetchone()[0]
    conn.execute("UPDATE inventory SET is_public=1 WHERE id=?", (linked,))
    conn.commit()
    menu = services.list_public_menu()
    assert "Soup" not in [i["name"] for i in menu["items"]]
