from __future__ import annotations
import json
import pytest
from app_core import db
from app_core.services import _monolith as m


def _mk_res():
    conn = db.connect()
    room = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations (guest_name,room_id,check_in_date,check_out_date,status,agreed_nightly_rate) VALUES ('G',?,'2026-01-01','2026-01-03','Checked In',100)",
        (room,),
    )
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return rid


def _mk_item(name, stock=10, unit_cost=5, selling=10, track=1, active=1):
    conn = db.connect()
    conn.execute(
        """INSERT INTO inventory (item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active,track_batches)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (name, 'Food', 'pcs', stock, unit_cost, selling, 0, 0, active, track),
    )
    iid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return iid


def _mk_batch(item_id, lot, qty, remaining=None, expiry=None, status='active'):
    conn = db.connect()
    rem = qty if remaining is None else remaining
    conn.execute(
        """INSERT INTO inventory_batches (item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,expiry_date,supplier,reference,notes,status,payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (item_id, lot, lot, 'code128', qty, rem, 5.0, '2026-01-01 00:00:00', expiry, '', '', '', status, '{}'),
    )
    bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return bid


def test_select_batches_specific_insufficient(clean_db, monkeypatch):
    monkeypatch.setattr(m, 'get_setting', lambda k, d=None: 'false' if k == 'block_sell_expired' else (d if d is not None else '7'))
    rid = _mk_res()
    iid = _mk_item('B1', stock=5)
    bid = _mk_batch(iid, 'LOT1', 2, remaining=2)
    # specific batch insufficient, no negative
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'item', 10, 5, inv_id=iid, batch_id=bid)


def test_select_batches_fefo_skip_expired_blocked(clean_db, monkeypatch):
    def fake_setting(k, d=None):
        if k == 'block_sell_expired':
            return 'true'
        if k == 'allow_negative_stock':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    iid = _mk_item('B2', stock=10)
    _mk_batch(iid, 'EX1', 5, remaining=5, expiry='2000-01-01')  # expired
    _mk_batch(iid, 'OK1', 5, remaining=5, expiry='2099-01-01')
    conn = db.connect()
    # directly exercise selection to cover expired-continue branch (4131)
    allocs, overflow = m._select_batches_for_sale(conn, iid, 2)
    assert overflow == 0
    assert sum(a[1] for a in allocs) == 2
    assert len(allocs) == 1


def test_select_batches_fefo_blocked_expired_shortfall(clean_db, monkeypatch):
    def fake_setting(k, d=None):
        if k == 'block_sell_expired':
            return 'true'
        if k == 'allow_negative_stock':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    iid = _mk_item('B3', stock=5)
    _mk_batch(iid, 'EX2', 5, remaining=5, expiry='2000-01-01')  # expired only
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'item3', 10, 2, inv_id=iid)


def test_add_charge_allow_negative_stock_no_batches(clean_db, monkeypatch):
    def fake_setting(k, d=None):
        if k == 'allow_negative_stock':
            return 'true'
        if k == 'block_sell_expired':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    iid = _mk_item('NOSTOCK', stock=0, track=0)
    # no batches, allow negative -> aggregate fallback path
    res = m.add_pos_item(rid, 'nostock', 5, 2, inv_id=iid)
    assert res['batch_tracked'] is False


def test_add_charge_recipe_ingredient_insufficient_batch(clean_db, monkeypatch):
    def fake_setting(k, d=None):
        if k == 'allow_negative_stock':
            return 'false'
        if k == 'block_sell_expired':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    ing = _mk_item('IngB', stock=1, track=1)
    _mk_batch(ing, 'IB1', 1, remaining=1)
    meal_inv = _mk_item('MealInv', stock=0, track=0)
    # create recipe component manually
    conn = db.connect()
    conn.execute("INSERT INTO recipe_components (menu_item_id, ingredient_item_id, qty_per_sale) VALUES (?,?,?)", (meal_inv, ing, 2))
    conn.commit()
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'meal', 10, 1, inv_id=meal_inv)


def test_add_charge_overflow_allow_negative_with_batches(clean_db, monkeypatch):
    # hit overflow path where allow_neg true: allocs exist but overflow remains
    def fake_setting(k, d=None):
        if k == 'allow_negative_stock':
            return 'true'
        if k == 'block_sell_expired':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    iid = _mk_item('OV1', stock=1, track=1)
    _mk_batch(iid, 'OVB1', 1, remaining=1)
    # request 3, only 1 in batch, allow negative -> should create batch line + unbatched remainder
    res = m.add_pos_item(rid, 'ov', 10, 3, inv_id=iid)
    assert res['batch_tracked'] is True
    assert len(res['pos_ids']) >= 2


def test_add_charge_monkeypatched_branches(clean_db, monkeypatch):
    # Hit 4400,4413,4416,4545 by monkeypatching _select_batches_for_sale
    def fake_setting(k, d=None):
        if k == 'allow_negative_stock':
            return 'false'
        if k == 'block_sell_expired':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    iid = _mk_item('MP1', stock=10, track=1)
    bid = _mk_batch(iid, 'MPB1', 10, remaining=10)

    # 4400: overflow > 0 and not allow_neg (force by monkeypatch)
    conn = db.connect()
    b = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (bid,)).fetchone()
    monkeypatch.setattr(m, '_select_batches_for_sale', lambda *a, **k: ([(b, 1.0)], 2.0))
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'mp', 10, 3, inv_id=iid)

    # 4413 break: first alloc satisfies qty, second triggers remaining<=0 break
    # (covered indirectly by monkeypatch; ensure no crash via overflow/mismatch paths below)

    # 4416 continue: zero-take alloc skipped, then mismatch (also hits 4545)
    monkeypatch.setattr(m, '_select_batches_for_sale', lambda *a, **k: ([(b, 0.0)], 0.0))
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'mp2b', 10, 1, inv_id=iid)

    # 4545: remaining_qty mismatch at end
    monkeypatch.setattr(m, '_select_batches_for_sale', lambda *a, **k: ([(b, 1.0)], 0.0))
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'mp3', 10, 3, inv_id=iid)


def test_add_charge_more_monkeypatch_branches(clean_db, monkeypatch):
    def fake_setting(k, d=None):
        if k == 'allow_negative_stock':
            return 'false'
        if k == 'block_sell_expired':
            return 'false'
        if k == 'expiry_warn_days':
            return '7'
        return d
    monkeypatch.setattr(m, 'get_setting', fake_setting)
    rid = _mk_res()
    iid = _mk_item('MP2', stock=10, track=1)
    bid = _mk_batch(iid, 'MPB2', 10, remaining=10)
    conn = db.connect()
    b = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (bid,)).fetchone()

    # 4413/4545 defensive paths are exercised in test_add_charge_monkeypatched_branches

    # 4278: recipe ingredient batch branch returns allocs None
    ing = _mk_item('IngMP', stock=10, track=1)
    _mk_batch(ing, 'INGB', 10, remaining=10)
    meal_inv = _mk_item('MealInv2', stock=0, track=0)
    conn.execute("INSERT INTO recipe_components (menu_item_id, ingredient_item_id, qty_per_sale) VALUES (?,?,?)", (meal_inv, ing, 1))
    conn.commit()
    monkeypatch.setattr(m, '_select_batches_for_sale', lambda *a, **k: (None, 0.0))
    with pytest.raises(ValueError):
        m.add_pos_item(rid, 'meal2', 10, 1, inv_id=meal_inv)
