from __future__ import annotations

import pytest

from app_core import commands as c


def test_resolve_barcode_and_inventory_helpers(monkeypatch):
    monkeypatch.setattr(c.services, "resolve_barcode", lambda v: {"type": "batch", "item": {"item_id": 7, "inventory_item_id": 9}})
    assert c._resolve_barcode("abc") == 7

    monkeypatch.setattr(c.services, "resolve_barcode", lambda v: {"inventory_item_id": 5})
    assert c._resolve_barcode("abc") == 5

    monkeypatch.setattr(c.services, "resolve_barcode", lambda v: (_ for _ in ()).throw(RuntimeError("boom")))
    assert c._resolve_barcode("abc") is None
    assert c._resolve_barcode("") is None

    monkeypatch.setattr(c.services, "get_inventory_item", lambda i: {"item_name": "Tea", "selling_price": 3.5})
    assert c._infer_desc(1) == "Tea"
    assert c._infer_price(1) == 3.5


def test_reservation_id_and_add_pos_item_errors(monkeypatch):
    with pytest.raises(c.ActionError):
        c._reservation_id({}, required=True, action="add_pos_item")
    assert c._reservation_id({}, required=False, action="add_pos_item") is None

    # add_pos_item missing required qty
    with pytest.raises(c.ActionError):
        c._add_pos_item({"reservation_id": 1, "desc": "X", "price": 1}, c.ActionContext())

    # negative/zero qty
    with pytest.raises(c.ActionError):
        c._add_pos_item({"reservation_id": 1, "desc": "X", "price": 1, "qty": 0}, c.ActionContext())


def test_walkin_item_price_inference(monkeypatch):
    # desc/price required when cannot infer
    with pytest.raises(c.ActionError):
        c._walkin_item({"inventory_item_id": 999999, "qty": 1}, 1)

    monkeypatch.setattr(c.services, "get_inventory_item", lambda i: {"item_name": "Tea", "selling_price": 4.0})
    item = c._walkin_item({"inventory_item_id": 1, "qty": 2}, 1)
    assert item["desc"] == "Tea"
    assert item["price"] == 4.0
