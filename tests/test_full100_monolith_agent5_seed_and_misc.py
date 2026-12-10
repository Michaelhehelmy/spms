import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import app_core.services._monolith as m
from app_core import db, services


def _noop_pw(*a, **k):
    return None


def test_export_seed_config_and_mirror_exception(clean_db, monkeypatch, tmp_path):
    # force mirror to raise to cover swallow branch
    import app_core.storage as storage

    monkeypatch.setattr(storage, "mirror_local_file_to_storage", lambda p: (_ for _ in ()).throw(RuntimeError("mirror fail")))
    out = m.export_seed_config()
    assert out.endswith(".json")
    p = Path(out)
    assert p.exists()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["format"] == m.SEED_CONFIG_FORMAT
    assert isinstance(data["rooms"], list)


def test_export_inventory_seed_csv_template_and_data(clean_db, tmp_path):
    # template path
    p1 = Path(m.export_inventory_seed_csv(template=True))
    assert p1.exists()
    txt1 = p1.read_text(encoding="utf-8-sig")
    assert "item_name" in txt1
    assert "Bottled Water" in txt1

    # data path (uses inventory table)
    p2 = Path(m.export_inventory_seed_csv(template=False))
    assert p2.exists()
    txt2 = p2.read_text(encoding="utf-8-sig")
    assert "item_name" in txt2


def test_import_seed_config_validation_branches(clean_db, monkeypatch, tmp_path):
    monkeypatch.setattr(m, "_require_super_password", _noop_pw)
    monkeypatch.setattr(m, "has_operational_data", lambda: False)

    # file not found
    with pytest.raises(ValueError, match="File not found"):
        m.import_seed_config(str(tmp_path / "missing.json"), "pw", "APPLY SEED CONFIG")

    # wrong confirm text
    f = tmp_path / "seed.json"
    f.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Confirmation text"):
        m.import_seed_config(str(f), "pw", "nope")

    # invalid JSON
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid JSON"):
        m.import_seed_config(str(bad), "pw", "APPLY SEED CONFIG")

    # must be object
    arr = tmp_path / "arr.json"
    arr.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        m.import_seed_config(str(arr), "pw", "APPLY SEED CONFIG")

    # lists validation
    bad_lists = tmp_path / "badlists.json"
    bad_lists.write_text(json.dumps({"rooms": "oops", "rate_plans": [], "inventory": [], "expense_categories": [], "meals": [], "activities": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="must be lists"):
        m.import_seed_config(str(bad_lists), "pw", "APPLY SEED CONFIG")

    # room missing number
    p = tmp_path / "room1.json"
    p.write_text(json.dumps({"rooms":[{"room_number":"  "}], "rate_plans":[], "inventory":[], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Each room requires room_number"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")

    # duplicate room
    p.write_text(json.dumps({"rooms":[{"room_number":"101"}, {"room_number":"101"}], "rate_plans":[], "inventory":[], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate room_number"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")

    # rate plan missing name
    p.write_text(json.dumps({"rooms":[], "rate_plans":[{"name":"  "}], "inventory":[], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Each rate plan requires name"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")
    # duplicate plan
    p.write_text(json.dumps({"rooms":[], "rate_plans":[{"name":"A"},{"name":"A"}], "inventory":[], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate rate plan"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")

    # inventory missing name
    p.write_text(json.dumps({"rooms":[], "rate_plans":[], "inventory":[{"item_name":"  "}], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Each inventory item requires item_name"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")
    # duplicate inventory
    p.write_text(json.dumps({"rooms":[], "rate_plans":[], "inventory":[{"item_name":"Tea"},{"item_name":"tea"}], "expense_categories":[], "meals":[], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate inventory item_name"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")

    # duplicate meal name
    p.write_text(json.dumps({"rooms":[], "rate_plans":[], "inventory":[], "expense_categories":[], "meals":[{"name":"Soup"},{"name":"soup"}], "activities":[]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate meal name"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")

    # duplicate activity name
    p.write_text(json.dumps({"rooms":[], "rate_plans":[], "inventory":[], "expense_categories":[], "meals":[], "activities":[{"name":"Trip"},{"name":"trip"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate activity name"):
        m.import_seed_config(str(p), "pw", "APPLY SEED CONFIG")


def test_import_seed_config_csv_and_success_paths(clean_db, monkeypatch, tmp_path):
    monkeypatch.setattr(m, "_require_super_password", _noop_pw)
    monkeypatch.setattr(m, "has_operational_data", lambda: False)

    # CSV inventory mode success (also exercises header sniff path and csv parsing)
    csvp = tmp_path / "inv.csv"
    csvp.write_text(
        "item_name,category,stock_qty,unit,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,sku,barcode,barcode_type,track_batches,shelf_life_days,default_supplier\n"
        "Tea,F&B,10,pcs,2,5,1,100,1,SKU1,BC1,code128,1,30,Sup\n",
        encoding="utf-8",
    )
    res = m.import_seed_config(str(csvp), "pw", "APPLY SEED CONFIG")
    assert res["ok"] is True
    assert res["summary"]["inventory"] == 1

    # JSON full config success including meals with ingredients and activities/categories
    # Need to reference existing inventory item name? we replaced inventory with Tea only
    cfg = {
        "rooms": [{"room_number": "X1", "room_type": "Std", "base_price": 50, "housekeeping_status": "Clean"}],
        "rate_plans": [{"name": "PlanA", "price_modifier": 1.0}],
        "inventory": [{"item_name": "Tea", "category": "F&B", "stock_qty": 5, "unit": "pcs", "unit_cost": 2, "selling_price": 5, "track_batches": 0, "shelf_life_days": "bad"}],
        "expense_categories": ["Food", "Food", ""],
        "meals": [{"name": "Tea Set", "selling_price": 10, "ingredients": [{"inventory_item_name": "Tea", "qty_per_sale": 1}] , "active": 1}],
        "activities": [{"name": "Walk", "unit_price": 20, "active": 1}],
    }
    jp = tmp_path / "seed.json"
    jp.write_text(json.dumps(cfg), encoding="utf-8")
    res2 = m.import_seed_config(str(jp), "pw", "APPLY SEED CONFIG")
    assert res2["ok"] is True
    assert res2["summary"]["rooms"] == 1
    assert res2["summary"]["meals"] == 1


def test_delete_room_not_found_and_integrity_error(clean_db, monkeypatch):
    with pytest.raises(ValueError, match="Room not found"):
        m.delete_room(999999)

    # create a room then force sqlite integrity error on delete
    rid = m.add_room("Z999", "Std", 10)
    real_transaction = db.transaction

    class _Proxy:
        def __init__(self, conn):
            self._conn = conn
        def execute(self, sql, *a, **k):
            if str(sql).strip().upper().startswith("DELETE FROM ROOMS"):
                raise sqlite3.IntegrityError("fk")
            return self._conn.execute(sql, *a, **k)
        def __getattr__(self, n):
            return getattr(self._conn, n)

    class _Ctx:
        def __enter__(self):
            self.conn = real_transaction().__enter__()
            return _Proxy(self.conn)
        def __exit__(self, exc_type, exc, tb):
            return real_transaction().__exit__(exc_type, exc, tb)

    monkeypatch.setattr(db, "transaction", lambda: _Ctx())
    with pytest.raises(ValueError, match="referenced by other records"):
        m.delete_room(rid)


def test_cash_shift_not_found_and_expected_fallback(clean_db, monkeypatch):
    with pytest.raises(ValueError, match="Cash shift not found"):
        m.close_cash_shift(999999)

    sid = m.open_cash_shift(name="S1", opening_float=10)
    # force expected value to be non-numeric so fallback to shift['expected_cash'] is used
    real_connect = db.connect
    class _BadExpectedRow:
        def __getitem__(self, k):
            if k == "expected":
                return object()  # float(object()) -> TypeError
            raise KeyError(k)
    class _ProxyConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            s = str(sql)
            if "AS expected FROM cash_shifts" in s:
                class _Q:
                    def fetchone(self_inner):
                        return _BadExpectedRow()
                return _Q()
            return self._inner.execute(sql, params)
        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(db, "connect", lambda: _ProxyConn(real_connect()))
    out = m.close_cash_shift(sid, counted_cash="bad", notes="n", closed_by="u")
    assert out == sid
    shift = real_connect().execute("SELECT * FROM cash_shifts WHERE id=?", (sid,)).fetchone()
    assert shift["status"] == "closed"


def test_get_cash_shift_reconciliation_exception_fallbacks(clean_db, monkeypatch):
    sid = m.open_cash_shift(name="S2", opening_float=5)
    real_connect = db.connect
    class _ProxyConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            s = str(sql)
            if "SUM(amount) AS total FROM cash_movements" in s:
                raise RuntimeError("mov fail")
            if "FROM payments WHERE shift_id=?" in s:
                raise RuntimeError("pay fail")
            return self._inner.execute(sql, params)
        def __getattr__(self, name):
            return getattr(self._inner, name)
    monkeypatch.setattr(db, "connect", lambda: _ProxyConn(real_connect()))
    rec = m.get_cash_shift_reconciliation(sid)
    assert rec["movements_total"] == 0.0
    assert rec["linked_payments"] == []
    assert rec["linked_net"] == 0.0
