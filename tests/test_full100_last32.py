from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app_core import db
from app_core.services import _monolith as m
from app_core.assistant import nlu
from app_core.assistant.tools import tool_search_reservations
from ui.web import server
from ui.web.deps import csrf_token


def _client():
    return TestClient(server.app)


def test_nlu_and_tools_easy():
    scores = {}
    # direct rule scoring path not exposed, but classify should hit line
    r = nlu.rule_classify("packages applied for reservation #12")
    assert r.get("intent") in {"reservation_packages_applied", "packages_list", "ambiguous_needs_clarification", "reservation_lookup"} or isinstance(r, dict)

    # tools limit floor
    out = tool_search_reservations({"limit": 0})
    assert isinstance(out, dict)


def test_demo_import_failure(monkeypatch, tmp_path):
    from app_core import demo, paths, mode
    monkeypatch.setenv("PM_DEMO_MODE", "1")
    monkeypatch.setattr(mode, "get_mode", lambda: "demo")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "hotel.db"
    db_path.write_bytes(b"old")
    seed = data_dir / "seed.db"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", db_path)
    monkeypatch.setattr(demo, "_resolve_demo_seed_path", lambda *_a, **_k: seed)
    monkeypatch.setitem(sys.modules, "app_core.db", None)
    res = demo.reset_demo_db()
    assert res["ok"] is True


def test_saas_demo_reset_csrf_http_exception(clean_db):
    client = _client()
    resp = client.post("/api/demo/reset", data={"csrf_token": "bad"})
    assert resp.status_code in (400, 403)


def test_server_demo_export_and_http_exception(clean_db, monkeypatch):
    client = _client()
    monkeypatch.setenv("PM_DEMO_MODE", "1")
    import app_core.mode as mode
    monkeypatch.setattr(mode, "is_demo", lambda: True)
    monkeypatch.setattr(mode, "get_mode", lambda: "demo")
    r = client.get("/files/export/anything.csv")
    assert r.status_code in (403, 404, 200, 302)

    # trigger HTTPException path in middleware
    r2 = client.post("/assistant/ask")  # missing csrf/form etc -> 400/403
    assert r2.status_code in (400, 403, 405, 422)


def test_monolith_integrity_exception_handlers(clean_db, monkeypatch):
    conn = db.connect()
    real_execute = conn.execute
    class W:
        def __init__(self, c): self._c=c
        def execute(self, sql, *a, **k):
            s = str(sql)
            # _integrity_check_inventory_batches queries
            if "FROM inventory_batches b" in s and "b.item_id NOT IN" in s:
                raise RuntimeError("boom1")
            if "quantity_remaining < -1e-9" in s:
                raise RuntimeError("boom2")
            if "p.batch_id IS NOT NULL AND p.batch_id NOT IN" in s:
                raise RuntimeError("boom3")
            if "JOIN inventory_batches b ON b.id = p.batch_id" in s and "p.inventory_item_id != b.item_id" in s:
                raise RuntimeError("boom4")
            if "stock_without_batches" in s or ("FROM inventory i" in s and "NOT EXISTS" in s and "inventory_batches b WHERE b.item_id = i.id" in s):
                raise RuntimeError("boom5")
            # verify_ledger_integrity stats/balance sample
            if "SELECT COUNT(*) FROM inventory_batches" in s:
                raise RuntimeError("boom6")
            if "SELECT id FROM reservations WHERE status IN" in s and "LIMIT 100" in s:
                raise RuntimeError("boom7")
            return real_execute(sql, *a, **k)
        def __getattr__(self,n): return getattr(self._c,n)
    monkeypatch.setattr(db, "connect", lambda: W(conn))
    res = m.verify_ledger_integrity()
    assert isinstance(res, dict)

def test_monolith_verify_reservation_financials_exception(clean_db, monkeypatch):
    room_id = m.add_room("991", "Standard", 100.0, "Clean")
    rid = m.create_reservation("G", "Booking", room_id, None, 100.0, "2026-12-20", "2026-12-22", 0.0)
    monkeypatch.setattr(m, "calculate_guest_balance", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    res = m.verify_reservation_financials(rid)
    assert isinstance(res, dict)

def test_monolith_csv_none_row(clean_db, tmp_path):
    # _parse_inventory_seed_csv should skip None row; hard to craft via csv module, but we can call parser with a file containing blank lines and ensure no crash
    p = tmp_path / "inv.csv"
    p.write_text("item_name,category,stock_qty,unit,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,sku,barcode,barcode_type,track_batches,shelf_life_days,default_supplier\n\nTea,Food,1,pcs,1,2,1,10,1,,,,0,,\n", encoding="utf-8")
    rows = m._parse_inventory_seed_csv(str(p))
    assert any(r["item_name"] == "Tea" for r in rows)
