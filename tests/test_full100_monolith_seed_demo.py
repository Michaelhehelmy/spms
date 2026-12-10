from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core.services import _monolith as m


def test_export_and_import_seed_config_roundtrip(clean_db, tmp_path):
    cfg = m.export_seed_config()
    path = cfg if isinstance(cfg, str) else str(tmp_path / "seed.json")
    if not isinstance(cfg, str):
        Path(path).write_text(json.dumps(cfg), encoding="utf-8")
    out = m.import_seed_config(path, "testpass", "APPLY SEED CONFIG")
    assert isinstance(out, dict)


def test_import_seed_config_csv_inventory(clean_db, tmp_path):
    csv_path = tmp_path / "inv.csv"
    csv_path.write_text("item_name,category,stock_qty,unit,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,sku,barcode,barcode_type,track_batches,shelf_life_days,default_supplier\nTea,Food,5,pcs,1,2,1,10,1,SKU1,BC1,code128,1,30,Supplier\n", encoding="utf-8")
    parsed = m._parse_inventory_seed_csv(str(csv_path))
    assert parsed and parsed[0]["item_name"] == "Tea"


def test_apply_demo_data_preset_small(clean_db):
    presets = m.list_demo_data_presets()
    assert any(p["key"] == "analysis_small" for p in presets)
    res = m.apply_demo_data_preset("analysis_small", "testpass", "APPLY DEMO DATA", allow_existing=True)
    assert isinstance(res, dict)
