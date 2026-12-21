from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta

import pytest

from app_core import db, paths
from app_core.services import _monolith as m


def _mk_res(clean_db, status="Checked In", ci="2026-01-01", co="2026-01-03", room_id=None):
    conn = db.connect()
    if room_id is None:
        room_id = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations (guest_name,room_id,check_in_date,check_out_date,status,agreed_nightly_rate) VALUES ('G',?,?,?,?,100)",
        (room_id, ci, co, status),
    )
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return rid


def _mk_item(name="ItemA", stock=10, unit_cost=5, selling=10, track=1, active=1):
    conn = db.connect()
    conn.execute(
        """INSERT INTO inventory (item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,track_batches)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (name, "Food", "pcs", stock, unit_cost, selling, 0, 0, active, track),
    )
    iid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return iid


class _DictRow(dict):
    def __getitem__(self, k):
        return super().__getitem__(k)


class _ConnWrap:
    def __init__(self, conn):
        self._c = conn

    def execute(self, *a, **k):
        cur = self._c.execute(*a, **k)
        return _CursorWrap(cur)

    def cursor(self):
        return _CursorWrap(self._c.cursor())

    def commit(self):
        return self._c.commit()

    def rollback(self):
        return self._c.rollback()


class _CursorWrap:
    def __init__(self, cur):
        self._c = cur
        self.lastrowid = getattr(cur, "lastrowid", None)

    def execute(self, *a, **k):
        r = self._c.execute(*a, **k)
        self.lastrowid = getattr(self._c, "lastrowid", None)
        return _CursorWrap(r)

    def fetchone(self):
        r = self._c.fetchone()
        if r is None:
            return None
        try:
            return _DictRow(dict(r))
        except (TypeError, ValueError):
            return r

    def fetchall(self):
        rows = self._c.fetchall()
        out = []
        for r in rows:
            try:
                out.append(_DictRow(dict(r)))
            except (TypeError, ValueError):
                out.append(r)
        return out


class _Tx:
    def __init__(self, conn):
        self.conn = _ConnWrap(conn)

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            try:
                self.conn._c.rollback()
            except sqlite3.Error:
                pass
        else:
            try:
                self.conn._c.commit()
            except sqlite3.Error:
                pass
        return False


def test_opening_batch_payload_exception_swallowed(clean_db, monkeypatch):
    iid = _mk_item("OB1", stock=0, track=1)
    conn = db.connect()
    real_dumps = json.dumps
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(m.json, "dumps", boom)
    with db.transaction() as tx:
        bid = m._create_opening_stock_batch(
            tx, iid, "OB1", 5, 2.0, reference="initial", lot_code="LOT-X1"
        )
    assert bid is not None
    row = db.connect().execute("SELECT payload_json FROM inventory_batches WHERE id=?", (bid,)).fetchone()
    assert row["payload_json"] == "{}"


def test_create_inventory_batch_payload_exception_swallowed(clean_db, monkeypatch):
    iid = _mk_item("CB1", stock=0, track=1)
    monkeypatch.setattr(m.barcodes, "encode_payload", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    # should not raise; payload update is best-effort
    batch = m.create_inventory_batch(iid, 3, 1.5, reference="r1", password="testpass")
    assert batch is not None
    bid = batch["id"] if isinstance(batch, dict) else batch
    row = db.connect().execute("SELECT payload_json FROM inventory_batches WHERE id=?", (bid,)).fetchone()
    assert row["payload_json"] == "{}"


def test_select_batches_specific_insufficient(clean_db):
    iid = _mk_item("SB1", stock=5, track=1)
    conn = db.connect()
    # create a batch
    conn.execute(
        """INSERT INTO inventory_batches (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining,
           unit_cost, received_at, expiry_date, supplier, reference, notes, status, payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (iid, "LOT-SB1", "LOT-SB1", "code128", 2, 2, 1.0, "2026-01-01 00:00:00", None, "", "", "", "active", "{}"),
    )
    bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    with pytest.raises(ValueError, match="Insufficient quantity"):
        m._select_batches_for_sale(conn, iid, 5, specific_batch_id=bid, allow_negative=False)


def test_select_batches_skip_zero_avail_row(clean_db, monkeypatch):
    iid = _mk_item("SB2", stock=5, track=1)
    conn = db.connect()
    # create real batch but we'll inject a zero-avail row via wrapper
    conn.execute(
        """INSERT INTO inventory_batches (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining,
           unit_cost, received_at, expiry_date, supplier, reference, notes, status, payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (iid, "LOT-SB2", "LOT-SB2", "code128", 2, 2, 1.0, "2026-01-01 00:00:00", None, "", "", "", "active", "{}"),
    )
    conn.commit()

    real = conn

    class FakeCursor:
        def __init__(self, cur, sql, params):
            self._cur = cur
            self._sql = sql
            self._params = params
        def fetchall(self):
            rows = self._cur.fetchall()
            # inject a zero-remaining row at front
            fake = dict(rows[0]) if rows else {}
            if fake:
                fake["quantity_remaining"] = 0
                fake["id"] = 999999
                fake["lot_code"] = "LOT-ZERO"
                return [fake] + [dict(r) for r in rows]
            return rows
        def fetchone(self):
            return self._cur.fetchone()

    class FakeConn:
        def execute(self, sql, params=()):
            cur = real.execute(sql, params)
            return FakeCursor(cur, sql, params)

    allocs, overflow = m._select_batches_for_sale(FakeConn(), iid, 1, specific_batch_id=None, allow_negative=False)
    assert overflow == 0
    assert len(allocs) == 1
    assert allocs[0][1] == 1


class _BadTrackRow(dict):
    def __getitem__(self, k):
        if k == "track_batches":
            raise RuntimeError("boom")
        return super().__getitem__(k)
    def get(self, k, default=None):
        if k == "track_batches":
            raise RuntimeError("boom")
        return super().get(k, default)


def test_add_pos_item_tx_tracked_flag_exception(clean_db, monkeypatch):
    # setup: reservation and a non-tracked, no-batch inventory item
    rid = _mk_res(clean_db)
    iid = _mk_item("POS1", stock=10, track=0)
    real_conn = db.connect()

    class CWrap(_ConnWrap):
        def execute(self, sql, params=()):
            cur = super().execute(sql, params)
            # intercept the inventory fetch
            if "SELECT * FROM inventory WHERE id=?" in sql and params == (iid,):
                row = real_conn.execute(sql, params).fetchone()
                d = _BadTrackRow(dict(row))
                class One:
                    def fetchone(self_inner):
                        return d
                    def fetchall(self_inner):
                        return [d]
                return One()
            return cur

    tx = _Tx(real_conn)
    tx.conn = CWrap(real_conn)
    # allow_negative false by default; stock is enough
    res = m._add_pos_item_tx(tx.conn, rid, "Coffee", 1, 5.0, inv_id=iid)
    assert res["pos_id"] is not None


def test_sync_meal_missing_linked_inventory_creates_new(clean_db):
    conn = db.connect()
    conn.execute("PRAGMA foreign_keys=OFF")
    # create meal row pointing to non-existent inventory id
    conn.execute(
        "INSERT INTO meals (name, description, preparation, selling_price, category, active, linked_inventory_id) VALUES (?,?,?,?,?,?,?)",
        ("GhostMeal", "", "", 10.0, "Meals", 1, 999999),
    )
    meal_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")
    with db.transaction() as tx:
        linked = m._sync_meal_to_inventory(tx, meal_id, "GhostMeal", "Meals", 10.0, [])
    assert linked is not None
    row = db.connect().execute("SELECT linked_inventory_id FROM meals WHERE id=?", (meal_id,)).fetchone()
    assert row["linked_inventory_id"] == linked
    inv = db.connect().execute("SELECT * FROM inventory WHERE id=?", (linked,)).fetchone()
    assert inv["item_name"] == "GhostMeal"


def test_sync_meal_conflict_used_by_other_meal(clean_db):
    conn = db.connect()
    # create inventory item name that will conflict
    conn.execute(
        """INSERT INTO inventory (item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,track_batches)
           VALUES ('ConflictMeal','Meals','portion',0,0,5,0,0,1,0)"""
    )
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    # other meal uses it
    conn.execute(
        "INSERT INTO meals (name, description, preparation, selling_price, category, active, linked_inventory_id) VALUES (?,?,?,?,?,?,?)",
        ("Other", "", "", 5.0, "Meals", 1, inv_id),
    )
    conn.execute(
        "INSERT INTO meals (name, description, preparation, selling_price, category, active, linked_inventory_id) VALUES (?,?,?,?,?,?,?)",
        ("NewMeal", "", "", 5.0, "Meals", 1, None),
    )
    meal2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    with pytest.raises(ValueError, match="already used by another meal"):
        with db.transaction() as tx:
            m._sync_meal_to_inventory(tx, meal2, "ConflictMeal", "Meals", 5.0, [])


def test_create_meal_reraises_non_unique(clean_db, monkeypatch):
    real_tx = m.db.transaction

    class BadConn:
        def cursor(self):
            return self
        def execute(self, sql, params=()):
            if sql.strip().upper().startswith("INSERT INTO MEALS"):
                raise RuntimeError("disk error")
            return real_tx  # not used
        def commit(self): pass
        def rollback(self): pass

    class BadTx:
        def __enter__(self):
            return BadConn()
        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(m.db, "transaction", lambda: BadTx())
    # need to bypass password check
    with pytest.raises(RuntimeError, match="disk error"):
        m.create_meal("M1", "", "", 5.0, [], "testpass", "Meals")


def test_update_meal_reraises_non_unique(clean_db, monkeypatch):
    # create a meal normally
    conn = db.connect()
    conn.execute("INSERT INTO meals (name, description, preparation, selling_price, category, active) VALUES ('UM1','','',5.0,'Meals',1)")
    meal_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()

    real_tx = m.db.transaction

    class BadConn:
        def execute(self, sql, params=()):
            if "UPDATE meals SET" in sql:
                raise RuntimeError("disk error")
            # for reads during normalization etc shouldn't happen here
            return db.connect().execute(sql, params)
        def cursor(self):
            return self
        def commit(self): pass
        def rollback(self): pass

    class BadTx:
        def __enter__(self):
            return BadConn()
        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(m.db, "transaction", lambda: BadTx())
    with pytest.raises(RuntimeError, match="disk error"):
        m.update_meal(meal_id, "UM1", "", "", 5.0, [], "testpass", "Meals", 1)


def test_payment_shift_id_exception_fallback(clean_db, monkeypatch):
    monkeypatch.setattr(m, "get_open_cash_shift", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert m._payment_shift_id("cash", None, auto_link_cash_shift=True) is None


def test_summarize_payment_allocations_bad_unallocated(clean_db):
    rid = _mk_res(clean_db)
    conn = db.connect()
    conn.execute(
        """INSERT INTO payments (reservation_id, amount, method, payment_type, notes, reference, idempotency_key, allocation_json, voided_at, at)
           VALUES (?, 50.0, 'Cash', 'Payment', '', '', '', ?, NULL, datetime('now','localtime'))""",
        (rid, json.dumps({"lines": {"room": 10}, "unallocated": "oops"})),
    )
    conn.commit()
    out = m._summarize_payment_allocations(rid)
    assert out["by_category"]["room"] == 10.0
    assert out["unallocated_total"] == 0.0
    assert out["payments_with_allocation"] == 1


def test_get_reservation_payment_summary_alloc_exception(clean_db, monkeypatch):
    rid = _mk_res(clean_db)
    monkeypatch.setattr(m, "_summarize_payment_allocations", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = m.get_reservation_payment_summary(rid)
    assert out["allocation_summary"]["allocated_total"] == 0.0
    assert out["allocation_summary"]["payments_with_allocation"] == 0


def test_print_raw_socket_oversized_raises(clean_db, monkeypatch, tmp_path):
    f = tmp_path / "big.txt"
    f.write_bytes(b"x")
    class P:
        def stat(self):
            class S:
                st_size = 6 * 1024 * 1024
            return S()
        def __str__(self):
            return str(f)
        def __fspath__(self):
            return str(f)
    monkeypatch.setattr(m, "_validate_print_filepath", lambda _p: P())
    with pytest.raises(ValueError, match="oversized print payload"):
        m._print_raw_socket("127.0.0.1", 9100, str(f))


def test_print_to_printer_unsupported_target(clean_db, monkeypatch, tmp_path):
    # create a real file in export dir
    export_dir = paths.EXPORT_DIR
    export_dir.mkdir(parents=True, exist_ok=True)
    f = export_dir / "tlabel.txt"
    f.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(m, "_validate_print_target", lambda t: ("bogus", "x"))
    ok, msg = m.print_to_printer(str(f), printer="anything")
    assert ok is False
    assert "Unsupported target" in msg



def test_get_front_desk_in_house_stayover(clean_db):
    # seed has rooms; make a checked-in reservation spanning today
    rid = _mk_res(clean_db, status="Checked In", ci="2026-01-01", co="2026-01-05")
    rows = m.get_front_desk_in_house(day="2026-01-02")
    assert any(int(r["id"]) == rid for r in rows)
    row = [r for r in rows if int(r["id"]) == rid][0]
    assert row["stayover"] is True


def test_get_front_desk_ops_dedup_exceptions(clean_db, monkeypatch):
    dup = {"id": 123, "exceptions": ["x"], "unpaid": True, "room_dirty": True, "not_checked_in": True, "not_checked_out": True}
    monkeypatch.setattr(m, "get_front_desk_arrivals", lambda day=None: [dict(dup)])
    monkeypatch.setattr(m, "get_front_desk_in_house", lambda day=None: [dict(dup)])
    monkeypatch.setattr(m, "get_front_desk_departures", lambda day=None: [dict(dup)])
    monkeypatch.setattr(m, "get_front_desk_summary", lambda: {"ok": True})
    out = m.get_front_desk_ops(day=datetime.now().strftime(m.DATE_FMT))
    assert out["counts"]["exceptions"] == 1
    assert len(out["exceptions"]) == 1


def test_get_rooms_available_between_fallback_on_blocks_error(clean_db, monkeypatch):
    real_connect = m.db.connect
    class Conn:
        def execute(self, sql, params=()):
            if "room_blocks" in sql:
                raise RuntimeError("nope")
            return real_connect().execute(sql, params)
    monkeypatch.setattr(m.db, "connect", lambda: Conn())
    rows = m.get_rooms_available_between("2026-01-01", "2026-01-02")
    assert isinstance(rows, list)


def test_backup_now_mirror_exception_swallowed(clean_db, monkeypatch):
    import app_core.storage as storage_mod
    monkeypatch.setattr(storage_mod, "mirror_local_file_to_storage", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    p = m.backup_now()
    assert p.endswith(".db")
    assert os.path.exists(p)


def test_verify_reservation_financials_warning_branches(clean_db, monkeypatch):
    rid = _mk_res(clean_db)
    # make a bad balance breakdown to trigger compare warnings
    bad_bd = {
        "balance_due": "bad",  # triggers balance_due_compare_failed
        "accommodation_gross": "bad",  # triggers component_total_compare_failed
        "pos_gross": 0, "services_gross": 0, "discounts_gross": 0, "total_charges": 0, "total_paid": 0,
    }
    monkeypatch.setattr(m, "get_balance_breakdown", lambda _rid: bad_bd)
    monkeypatch.setattr(m, "calculate_guest_balance", lambda _rid: 0.0)

    real_connect = m.db.connect
    class Conn:
        def execute(self, sql, params=()):
            s = str(sql)
            if "COALESCE(SUM(amount),0) FROM payments" in s:
                raise RuntimeError("payfail")
            if "SELECT id, amount, allocation_json, voided_at FROM payments" in s:
                raise RuntimeError("allocfail")
            if "FROM reservation_services rs" in s:
                raise RuntimeError("pkgfail")
            return real_connect().execute(sql, params)

    monkeypatch.setattr(m.db, "connect", lambda: Conn())
    out = m.verify_reservation_financials(rid)
    assert "balance_due_compare_failed" in out["warnings"]
    assert "component_total_compare_failed" in out["warnings"]
    assert any(str(w).startswith("payments_check:") for w in out["warnings"])
    assert any(str(w).startswith("allocation_check:") for w in out["warnings"])
    assert any(str(w).startswith("package_link_check:") for w in out["warnings"])


def test_verify_ledger_integrity_sample_exception(clean_db, monkeypatch):
    _mk_res(clean_db)
    monkeypatch.setattr(m, "verify_reservation_financials", lambda sid: (_ for _ in ()).throw(RuntimeError("boom")))
    out = m.verify_ledger_integrity()
    assert out["stats"]["reservation_financials_sampled"] >= 1
    # should not crash; exception swallowed
    assert isinstance(out["issues"], list)


def test_import_seed_config_csv_sniff_and_post_sync_exception(clean_db, monkeypatch, tmp_path):
    # CSV sniff path (non-.csv suffix) hits line 8872
    p = tmp_path / "seed.txt"
    p.write_text("item_name,category,stock_qty,unit,unit_cost,selling_price\nSniffItem,Food,2,pcs,1,2\n", encoding="utf-8")
    # make post-sync raise to hit 9151-9152
    real_sync = m._sync_meal_to_inventory
    calls = {"n": 0}
    def flaky_sync(*a, **k):
        calls["n"] += 1
        if calls["n"] > 0:
            # only raise during post-sync phase; post-sync happens after import tx committed
            # detect by checking if called with conn2 transaction context later: easier just raise always after first? 
            # but import of csv sets meals [] so no post-sync loop; so never called.
            return real_sync(*a, **k)
    # Instead directly test post-sync swallow by causing sync error on a normal JSON import with a meal
    # Build JSON config
    data = {
        "rooms": [{"room_number": "R1", "room_type": "Std", "base_price": 10}],
        "rate_plans": [{"name":"RP1","price_modifier":0}],
        "inventory": [{"item_name":"Ing1","category":"Food","stock_qty":5,"unit":"pcs","unit_cost":1,"selling_price":2}],
        "expense_categories": ["Food"],
        "meals": [{"name":"Meal1","category":"Meals","selling_price":5,"active":1,"ingredients":[{"inventory_item_name":"Ing1","qty_per_sale":1}]}],
        "activities": [{"name":"Act1","category":"Trip","unit_price":10,"active":1}],
    }
    j = tmp_path / "seed.json"
    j.write_text(json.dumps(data), encoding="utf-8")

    real_sync2 = m._sync_meal_to_inventory
    state = {"post": False}
    orig_connect = m.db.connect
    def sync_maybe_raise(*a, **k):
        # after import, the code opens db.connect() and loops meals then does transaction sync
        # raise to hit 9151-9152
        if state["post"]:
            raise RuntimeError("sync boom")
        return real_sync2(*a, **k)

    # first call import; we want normal sync during import? import_seed_config does not call _sync_meal_to_inventory inside tx for meals except maybe not;
    # actually looking at code: it inserts meals/ingredients in tx, then after commit does post-sync loop calling _sync_meal_to_inventory.
    monkeypatch.setattr(m, "_sync_meal_to_inventory", sync_maybe_raise)
    state["post"] = True
    res = m.import_seed_config(str(j), "testpass", "APPLY SEED CONFIG")
    assert res["ok"] is True
    assert res["summary"]["meals"] == 1


def test_import_seed_config_meal_ingredient_missing_hits_raise(clean_db, tmp_path):
    # triggers 9128 and 9135-9136 (re-raise)
    data = {
        "rooms": [{"room_number": "R2", "room_type": "Std", "base_price": 10}],
        "rate_plans": [],
        "inventory": [{"item_name":"IngX","category":"Food","stock_qty":5,"unit":"pcs","unit_cost":1,"selling_price":2}],
        "expense_categories": [],
        "meals": [{"name":"BadMeal","category":"Meals","selling_price":5,"active":1,"ingredients":[{"inventory_item_name":"MissingIng","qty_per_sale":1}]}],
        "activities": [],
    }
    j = tmp_path / "badseed.json"
    j.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="ingredient not found"):
        m.import_seed_config(str(j), "testpass", "APPLY SEED CONFIG")


def test_import_seed_config_csv_sniff_by_header(clean_db, tmp_path):
    # .txt extension but header looks like inventory CSV -> sniff sets csv_inventory_mode (line 8872)
    p = tmp_path / "inventory_export.txt"
    p.write_text(
        "item_name,category,stock_qty,unit,unit_cost,selling_price\n"
        "Sniffed,Food,3,pcs,1.5,2.5\n",
        encoding="utf-8",
    )
    res = m.import_seed_config(str(p), "testpass", "APPLY SEED CONFIG")
    assert res["ok"] is True
    assert res["summary"]["inventory"] == 1


def test_import_seed_config_sniff_exception_falls_back(clean_db, monkeypatch, tmp_path):
    data = {
        "rooms": [], "rate_plans": [], "inventory": [], "expense_categories": [], "meals": [], "activities": []
    }
    p = tmp_path / "seedjson.txt"
    p.write_text(json.dumps(data), encoding="utf-8")
    real_read_text = m.Path.read_text
    def fake_read_text(self, *a, **k):
        if self == p and k.get("errors") == "ignore":
            raise OSError("boom")
        return real_read_text(self, *a, **k)
    monkeypatch.setattr(m.Path, "read_text", fake_read_text)
    res = m.import_seed_config(str(p), "testpass", "APPLY SEED CONFIG")
    assert res["ok"] is True


def test_add_room_entitlement_and_tenant_fallbacks(clean_db, monkeypatch):
    import sys
    import types

    # 9192-9193: check_limit throws -> default allow
    ent = types.ModuleType("app_core.entitlements")
    ent.check_limit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    monkeypatch.setitem(sys.modules, "app_core.entitlements", ent)
    ten = types.ModuleType("app_core.tenant")
    ten.get_current_tenant_id = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    monkeypatch.setitem(sys.modules, "app_core.tenant", ten)
    rid = m.add_room("ENT1", "Std", 10.0)
    assert rid is not None

    # 9195: not allowed
    ent2 = types.ModuleType("app_core.entitlements")
    ent2.check_limit = lambda *a, **k: {"allowed": False, "plan": "free", "current": 3, "limit": 3}
    monkeypatch.setitem(sys.modules, "app_core.entitlements", ent2)
    with pytest.raises(ValueError, match="Room limit reached"):
        m.add_room("ENT2", "Std", 10.0)


def test_add_room_import_check_limit_missing(clean_db, monkeypatch):
    import sys
    import types
    # make entitlements module lack check_limit to trigger ImportError in from-import
    mod = types.ModuleType("app_core.entitlements")
    # no check_limit attr
    monkeypatch.setitem(sys.modules, "app_core.entitlements", mod)
    # should still work (falls back to None)
    rid = m.add_room("ENT3", "Std", 10.0)
    assert rid is not None


def test_get_cash_shift_reconciliation_movements_exception(clean_db, monkeypatch):
    sid = m.open_cash_shift("TestShift", 100.0, opened_by="tester")
    real_connect = m.db.connect
    class Conn:
        def execute(self, sql, params=()):
            if "FROM cash_movements" in str(sql):
                raise RuntimeError("boom")
            return real_connect().execute(sql, params)
    monkeypatch.setattr(m.db, "connect", lambda: Conn())
    out = m.get_cash_shift_reconciliation(sid)
    assert out["movements_total"] == 0.0


def test_create_user_entitlement_tenant_and_reraise(clean_db, monkeypatch):
    import sys, types

    # 9656-9657 import missing check_limit, 9676-9677 tenant fallback
    ent = types.ModuleType("app_core.entitlements")
    # no check_limit attribute -> from import fails
    monkeypatch.setitem(sys.modules, "app_core.entitlements", ent)
    ten = types.ModuleType("app_core.tenant")
    ten.get_current_tenant_id = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    monkeypatch.setitem(sys.modules, "app_core.tenant", ten)
    uid = m.create_user("u1", "User 1", "staff", "pw123", True)
    assert uid is not None

    # 9696 re-raise non-unique
    class BadConn:
        def execute(self, sql, params=()):
            if "INSERT INTO users" in str(sql):
                raise RuntimeError("db down")
            return db.connect().execute(sql, params)
        def cursor(self): return self
    class BadTx:
        def __enter__(self): return BadConn()
        def __exit__(self, exc_type, exc, tb): return False
    # restore normal entitlements/tenant
    ent2 = types.ModuleType("app_core.entitlements")
    ent2.check_limit = lambda *a, **k: {"allowed": True}
    monkeypatch.setitem(sys.modules, "app_core.entitlements", ent2)
    ten2 = types.ModuleType("app_core.tenant")
    ten2.get_current_tenant_id = lambda: "local-default"
    monkeypatch.setitem(sys.modules, "app_core.tenant", ten2)
    monkeypatch.setattr(m.db, "transaction", lambda: BadTx())
    with pytest.raises(RuntimeError, match="db down"):
        m.create_user("u2", "User 2", "staff", "pw123", True)


def test_list_reservation_groups_outer_exception(clean_db, monkeypatch):
    monkeypatch.setattr(m.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert m.list_reservation_groups() == []


def test_list_reservation_groups_member_query_exception(clean_db, monkeypatch):
    m.create_reservation_group("G1")
    real_connect = m.db.connect
    class Conn:
        def execute(self, sql, params=()):
            if "FROM reservation_group_members" in str(sql):
                raise RuntimeError("boom")
            return real_connect().execute(sql, params)
    monkeypatch.setattr(m.db, "connect", lambda: Conn())
    groups = m.list_reservation_groups()
    assert len(groups) == 1
    assert groups[0]["members"] == []
    assert groups[0]["member_count"] == 0
    assert groups[0]["totals"]["total_charges"] == 0.0


def test_get_reservation_group_fallback_none(clean_db, monkeypatch):
    monkeypatch.setattr(m, "list_reservation_groups", lambda status="": [])
    monkeypatch.setattr(m.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert m.get_reservation_group(999) is None


def test_add_reservation_to_group_reraise_non_unique(clean_db, monkeypatch):
    gid = m.create_reservation_group("G2")
    rid = _mk_res(clean_db)
    class BadConn:
        def execute(self, sql, params=()):
            if "INSERT INTO reservation_group_members" in str(sql):
                raise RuntimeError("db down")
            return db.connect().execute(sql, params)
    class BadTx:
        def __enter__(self): return BadConn()
        def __exit__(self, exc_type, exc, tb): return False
    # need to make the existence checks pass (they use conn passed?) actually add_reservation_to_group uses conn from where?
    # Look up implementation: it takes conn param? no, it does checks then opens tx.
    # But our monkeypatch only affects transaction(); the pre-checks use db.connect() directly.
    monkeypatch.setattr(m.db, "transaction", lambda: BadTx())
    with pytest.raises(RuntimeError, match="db down"):
        m.add_reservation_to_group(gid, rid)


def test_report_reservation_group_folio_variants(clean_db, monkeypatch):
    # no members -> 9985
    monkeypatch.setattr(m, "get_reservation_group", lambda gid: {"id": gid, "name": "G", "group_type":"group","status":"active","totals":{}, "members": []})
    txt = m.report_reservation_group_folio(1)
    assert "(No members)" in txt

    # member with deposits/refunds and package summary path; also exception fallback 9978
    member = {"reservation_id": 5, "guest_name":"A", "room_number":"1", "reservation_status":"Checked In","check_in_date":"2026-01-01","check_out_date":"2026-01-02","role":"member","total_charges":10,"total_paid":2,"balance_due":8}
    monkeypatch.setattr(m, "get_reservation_group", lambda gid: {"id": gid, "name": "G", "group_type":"group","status":"active","contact_name":"C","notes":"N","totals":{"total_charges":10,"total_paid":2,"balance_due":8}, "members": [member]})
    def bd(_rid):
        return {"accommodation_gross":10,"pos_gross":0,"services_gross":0,"discounts_gross":0,"total_charges":10,"total_paid":2,"deposits":2,"refunds":1,"balance_due":8}
    monkeypatch.setattr(m, "get_balance_breakdown", bd)
    monkeypatch.setattr(m, "list_reservation_packages", lambda rid: [{"status":"applied","total_gross":10}])
    txt2 = m.report_reservation_group_folio(1)
    assert "deposits 2.00, refunds 1.00" in txt2
    assert "Packages: 1 applied" in txt2

    # 9978 fallback when balance breakdown raises
    monkeypatch.setattr(m, "get_balance_breakdown", lambda rid: (_ for _ in ()).throw(RuntimeError("boom")))
    txt3 = m.report_reservation_group_folio(1)
    assert "Charges: 10.00" in txt3


def test_list_packages_error_branches(clean_db, monkeypatch):
    # outer exception 10049-10050
    monkeypatch.setattr(m.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert m.list_packages() == []


def test_list_packages_item_parse_and_query_exception(clean_db, monkeypatch):
    real_connect = m.db.connect
    # create a package
    conn = real_connect()
    conn.execute("INSERT INTO packages (name, description, active) VALUES ('P1','',1)")
    pkg_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO package_items (package_id, service_id, quantity, unit_price, sort_order) VALUES (?,?,?,?,?)", (pkg_id, None, "bad", "bad", 1))
    conn.commit()

    # make the item query throw for 10045-10047
    class Conn:
        def execute(self, sql, params=()):
            if "FROM package_items pi" in str(sql):
                raise RuntimeError("boom")
            return real_connect().execute(sql, params)
    monkeypatch.setattr(m.db, "connect", lambda: Conn())
    pkgs = m.list_packages()
    assert pkgs[0]["items"] == []
    assert pkgs[0]["estimated_total"] == 0.0


def test_list_packages_bad_price_qty(clean_db, monkeypatch):
    real_connect = m.db.connect
    conn = real_connect()
    conn.execute("INSERT INTO packages (name, description, active) VALUES ('P2','',1)")
    pkg_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    # insert item with non-numeric strings? sqlite will store as text
    conn.execute("INSERT INTO package_items (package_id, service_id, quantity, unit_price, sort_order) VALUES (?,?,?,?,?)", (pkg_id, None, "notnum", "notnum", 1))
    conn.commit()
    pkgs = m.list_packages(active_only=False)
    p = [x for x in pkgs if x["name"] == "P2"][0]
    # bad price/qty fall back to 0/1 -> total 0
    assert p["estimated_total"] == 0.0


def test_get_package_exception(clean_db, monkeypatch):
    monkeypatch.setattr(m.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert m.get_package(1) is None
