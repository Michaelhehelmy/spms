from __future__ import annotations
import json
import os
import sqlite3
import pytest
from app_core import db
from app_core.services import _monolith as m


def _mk_res(clean_db):
    conn = db.connect()
    room = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations (guest_name,room_id,check_in_date,check_out_date,status,agreed_nightly_rate) VALUES ('G',?,'2026-01-01','2026-01-03','Confirmed',100)",
        (room,),
    )
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return rid


def _mk_item(name='ItemA', stock=10, unit_cost=5, selling=10, track=1, active=1):
    conn = db.connect()
    conn.execute(
        """INSERT INTO inventory (item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,track_batches)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (name, 'Food', 'pcs', stock, unit_cost, selling, 0, 0, active, track),
    )
    iid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return iid


class _DictRow(dict):
    def __getitem__(self, k):
        if isinstance(k, int):
            return list(self.values())[k]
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

class _CursorWrap:
    def __init__(self, cur):
        self._c = cur
        self.lastrowid = getattr(cur, 'lastrowid', None)
    def execute(self, *a, **k):
        r = self._c.execute(*a, **k)
        self.lastrowid = getattr(self._c, 'lastrowid', None)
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


def test_void_reservation_discount_and_audit(clean_db, monkeypatch):
    rid = _mk_res(clean_db)
    conn = db.connect()
    conn.execute(
        """INSERT INTO reservation_discounts (reservation_id, description, discount_type, value, amount, status, notes, applied_at)
           VALUES (?,?,?,?,?, 'applied', '', datetime('now','localtime'))""",
        (rid, 'D1', 'fixed', 10.0, 10.0),
    )
    did = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    real_conn = db.connect()
    monkeypatch.setattr(m.db, 'transaction', lambda: _Tx(real_conn))
    out = m.void_reservation_discount(did, 'testpass')
    assert out == did
    row = conn.execute("SELECT status, voided_at FROM reservation_discounts WHERE id=?", (did,)).fetchone()
    assert row['status'] == 'voided'
    assert row['voided_at']


def test_void_reservation_discount_with_voucher(clean_db, monkeypatch):
    rid = _mk_res(clean_db)
    conn = db.connect()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(discount_vouchers)").fetchall()]
    row = {
        'code': 'C1', 'name': 'N', 'discount_type': 'fixed', 'value': 5, 'active': 1,
        'used_count': 1, 'max_uses': 10, 'min_nights': 0, 'valid_from': '2026-01-01', 'valid_to': '2099-12-31',
        'notes': '', 'created_at': '2026-01-01 00:00:00', 'created_by': '', 'updated_at': '2026-01-01 00:00:00'
    }
    info = {r[1]: {'notnull': r[3], 'dflt': r[4], 'pk': r[5]} for r in conn.execute("PRAGMA table_info(discount_vouchers)").fetchall()}
    use_cols = [c for c in row.keys() if c in info]
    vals = [row[c] for c in use_cols]
    for c,meta in info.items():
        if c not in use_cols and meta['notnull'] and meta['dflt'] is None and not meta['pk']:
            use_cols.append(c); vals.append('' if c not in ('value','active','used_count','max_uses','min_nights') else 0)
    ph = ','.join(['?']*len(use_cols))
    conn.execute(f"INSERT INTO discount_vouchers ({','.join(use_cols)}) VALUES ({ph})", vals)
    vid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        """INSERT INTO reservation_discounts (reservation_id, voucher_id, description, discount_type, value, amount, status, notes, applied_at)
           VALUES (?,?,?,?,?,?, 'applied', '', datetime('now','localtime'))""",
        (rid, vid, 'D2', 'fixed', 5.0, 5.0),
    )
    did = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    real_conn = db.connect()
    monkeypatch.setattr(m.db, 'transaction', lambda: _Tx(real_conn))
    m.void_reservation_discount(did, 'testpass')
    v = conn.execute("SELECT used_count FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    assert int(v['used_count']) == 0


def test_print_text_label_invalid_filename(clean_db, monkeypatch):
    monkeypatch.setattr(m, '_safe_export_filename', lambda base, suffix='.txt': 'bad name!.txt')
    with pytest.raises(ValueError):
        m._print_text_label('hello', 'x')


def test_print_text_label_success(clean_db, monkeypatch, tmp_path):
    monkeypatch.setattr(m, 'EXPORT_DIR', tmp_path)
    monkeypatch.setattr(m, 'print_to_printer', lambda path, target: (True, 'ok'))
    ok, msg, path = m._print_text_label('hello', 'label1', printer='p1')
    assert ok is True
    assert path.endswith('.txt')
    assert os.path.exists(path)


def test_create_inventory_batch_session_locked_and_bad_password(clean_db):
    iid = _mk_item()
    with pytest.raises(PermissionError):
        m.create_inventory_batch(iid, 1, 1, password='__session__')
    with pytest.raises(PermissionError):
        m.create_inventory_batch(iid, 1, 1, password='wrong')


def test_add_inventory_item_opening_stock_exception_swallowed(clean_db, monkeypatch):
    monkeypatch.setattr(m, '_create_opening_stock_batch', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
    iid = m.add_inventory_item('X1', 'Food', 'pcs', 5, 2, 10, 1, 2, 'testpass')
    assert isinstance(iid, int)
    row = db.connect().execute("SELECT item_name, stock_qty FROM inventory WHERE id=?", (iid,)).fetchone()
    assert row['item_name'] == 'X1'


def test_add_inventory_item_return_none_on_weird_state(clean_db):
    iid = m.add_inventory_item('X2', 'Food', 'pcs', 0, 2, 10, 1, 2, 'testpass')
    assert isinstance(iid, int)


def test_restock_inventory_invalid_qty_and_cost(clean_db):
    iid = _mk_item('R1', stock=0)
    with pytest.raises(PermissionError):
        m.restock_inventory(iid, 0, 1, password='__session__')
    with pytest.raises(PermissionError):
        m.restock_inventory(iid, 1, 1, password='nope')


def test_restock_inventory_success_and_bad_qty(clean_db, unlocked):
    iid = _mk_item('R2', stock=0)
    with pytest.raises(ValueError):
        m.restock_inventory(iid, 'bad', 1, password='__session__')
    with pytest.raises(ValueError):
        m.restock_inventory(iid, -1, 1, password='__session__')
    b = m.restock_inventory(iid, 3, 'badcost', password='__session__')
    assert b is not None


def test_create_meal_validation_and_duplicate(clean_db):
    ing_id = _mk_item('Ing1', stock=5)
    with pytest.raises(ValueError):
        m.create_meal('', 'd', 'p', 10, [], 'testpass')
    with pytest.raises(ValueError):
        m.create_meal('M1', 'd', 'p', 'nope', [], 'testpass')
    with pytest.raises(ValueError):
        m.create_meal('M1', 'd', 'p', -1, [], 'testpass')
    with pytest.raises(ValueError):
        m.create_meal('M1', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 0}], 'testpass')
    res = m.create_meal('MealA', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 2, 'note':'n'}], 'testpass', category='Meals')
    assert res['id']
    with pytest.raises(ValueError):
        m.create_meal('MealA', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')


def test_update_meal_paths(clean_db):
    ing_id = _mk_item('Ing2', stock=5)
    res = m.create_meal('MealB', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    mid = res['id']
    with pytest.raises(ValueError):
        m.update_meal(mid, '', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    with pytest.raises(ValueError):
        m.update_meal(mid, 'MealB2', 'd', 'p', 'x', [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    with pytest.raises(ValueError):
        m.update_meal(99999, 'X', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    out = m.update_meal(mid, 'MealB2', 'd2', 'p2', 12, [{'inventory_item_id': ing_id, 'qty_per_sale': 1.5}], 'testpass', active=0)
    assert out['id'] == mid
    got = m.get_meal(mid)
    assert got['name'] == 'MealB2'
    assert int(got['active']) == 0


def test_update_meal_duplicate_name(clean_db):
    ing_id = _mk_item('Ing3', stock=5)
    m.create_meal('MealC1', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    r2 = m.create_meal('MealC2', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    with pytest.raises(ValueError):
        m.update_meal(r2['id'], 'MealC1', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')


def test_normalize_meal_ingredients_self_ref(clean_db):
    ing_id = _mk_item('Ing4', stock=5)
    res = m.create_meal('MealSelf', 'd', 'p', 10, [{'inventory_item_id': ing_id, 'qty_per_sale': 1}], 'testpass')
    meal = m.get_meal(res['id'])
    linked = meal['linked_inventory_id']
    with pytest.raises(ValueError):
        m.update_meal(res['id'], 'MealSelf', 'd', 'p', 10, [{'inventory_item_id': linked, 'qty_per_sale': 1}], 'testpass')
