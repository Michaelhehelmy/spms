"""G1 coverage: pure helpers and safe print/batch edges."""
from __future__ import annotations

import pytest

from app_core import db
from app_core.services import _monolith


def test_row_to_dict_and_opening_lot(clean_db):
    assert _monolith._row_to_dict(None) is None
    assert _monolith._row_to_dict({"a": 1}) == {"a": 1}
    assert _monolith._row_to_dict(object()) is not None
    assert _monolith._opening_batch_lot("initial", 3) == "OPEN-3"
    assert _monolith._opening_batch_lot("seed", 3) == "SEED-3"
    conn = db.connect()
    assert _monolith._unique_lot_code(conn, "LOT") == "LOT"


def test_validate_print_target_branches():
    assert _monolith._validate_print_target("") == ("", None)
    assert _monolith._validate_print_target("cups:my_printer") == ("cups", "my_printer")
    assert _monolith._validate_print_target("win:My Printer") == ("win", "My Printer")
    assert _monolith._validate_print_target("raw:127.0.0.1:9100") == ("raw", ("127.0.0.1", 9100))
    assert _monolith._validate_print_target("raw:[::1]:9100") == ("raw", ("::1", 9100))
    for bad in ("x" * 201, "cups:", "cups:bad name!", "win:", "win:bad\nname", "raw:nope", "raw:host:x",
                "raw:host:0", "raw:host:99999", "raw:bad host:1"):
        with pytest.raises(ValueError):
            _monolith._validate_print_target(bad)


def test_front_desk_row_flags(clean_db):
    row = {"id": None, "room_id": None, "status": "Checked In", "housekeeping_status": "Dirty"}
    d = _monolith._front_desk_row(row, "2026-01-01", "arrival")
    assert d["unpaid"] is False and d["room_dirty"] is True and d["balance_due"] == 0.0  # type: ignore
    assert d["housekeeping_status"] is None or d["housekeeping_status"] == "Dirty"  # type: ignore


def test_normalize_meal_ingredients(clean_db):
    conn = db.connect()
    conn.execute("INSERT INTO inventory (item_name, category, unit, stock_qty, unit_cost, selling_price, active) VALUES ('Flour','x','kg',1,1,1,1)")
    iid = conn.execute("SELECT id FROM inventory WHERE item_name='Flour'").fetchone()[0]
    conn.commit()
    norm = _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": iid, "qty_per_sale": "0.5", "note": "n"}])
    assert norm[0]["qty_per_sale"] == 0.5 and norm[0]["ingredient_name"] == "Flour"  # type: ignore
    with pytest.raises(ValueError): _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": iid, "qty_per_sale": 0}])
    with pytest.raises(ValueError): _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": iid, "qty_per_sale": 1}] * 2)
    with pytest.raises(ValueError): _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": 9999, "qty_per_sale": 1}])
    with pytest.raises(ValueError): _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": "x", "qty_per_sale": 1}])
    with pytest.raises(ValueError): _monolith._normalize_meal_ingredients(conn, [{"inventory_item_id": iid, "qty_per_sale": 1}], exclude_inventory_id=iid)


def test_actor_context_defaults():
    tok = _monolith.set_current_actor("mgr", actor_user_id="u", actor_role="manager")
    assert _monolith._actor_context_defaults()["actor"] == "mgr"  # type: ignore
    _monolith.reset_current_actor(tok)
    assert _monolith._actor_context_defaults()["actor"] == ""  # type: ignore
