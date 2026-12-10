from __future__ import annotations
import json
import pytest
from app_core import db
from app_core.services import _monolith as m


def _mk_res(status='Checked In'):
    conn = db.connect()
    room = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations (guest_name,room_id,check_in_date,check_out_date,status,agreed_nightly_rate) VALUES ('G',?,'2026-01-01','2026-01-03',?,100)",
        (room, status),
    )
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    return rid


def test_integrity_inventory_batches_issues(clean_db):
    conn = db.connect()
    # orphan batch item (item_id not in inventory)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("""INSERT INTO inventory_batches (id,item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,status,payload_json)
                 VALUES (9001,999999,'L1','L1','code128',1,1,1,'2026-01-01','active','{}')""")
    # negative remaining
    conn.execute("""INSERT INTO inventory (id,item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active)
                 VALUES (9002,'X','Food','pcs',5,1,1,0,0,1)""")
    conn.execute("""INSERT INTO inventory_batches (id,item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,status,payload_json)
                 VALUES (9003,9002,'L2','L2','code128',1,-2,1,'2026-01-01','active','{}')""")
    # orphan pos batch and mismatch
    conn.execute("""INSERT INTO inventory (id,item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active)
                 VALUES (9004,'Y','Food','pcs',5,1,1,0,0,1)""")
    conn.execute("""INSERT INTO inventory_batches (id,item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,status,payload_json)
                 VALUES (9005,9004,'L3','L3','code128',1,1,1,'2026-01-01','active','{}')""")
    # pos_tabs row referencing missing batch
    conn.execute("""INSERT INTO pos_tabs (id,reservation_id,inventory_item_id,item_description,quantity,unit_price,tax_amount,cost_at_sale,created_at,batch_id,lot_code)
                 VALUES (9100,NULL,9004,'x',1,1,0,0,'2026-01-01',999998,'Z')""")
    # pos_tabs row referencing batch but wrong item
    conn.execute("""INSERT INTO pos_tabs (id,reservation_id,inventory_item_id,item_description,quantity,unit_price,tax_amount,cost_at_sale,created_at,batch_id,lot_code)
                 VALUES (9101,NULL,9002,'x',1,1,0,0,'2026-01-01',9005,'L3')""")
    # stock without batches (item has stock but no batches)
    conn.execute("""INSERT INTO inventory (id,item_name,category,unit,stock_qty,unit_cost,selling_price,low_stock_threshold,overstock_threshold,active)
                 VALUES (9006,'NoBatch','Food','pcs',7,1,1,0,0,1)""")
    conn.commit()

    issues = []
    warnings = []
    m._integrity_check_inventory_batches(conn, issues, warnings)
    kinds = []
    for it in issues:
        if isinstance(it, dict):
            kinds.append(it.get('type'))
        else:
            kinds.append(str(it))
    assert 'orphan_batch_item' in kinds
    assert 'orphan_pos_batch' in kinds
    assert 'pos_batch_item_mismatch' in kinds
    # warning for stock_without_batches
    assert any((isinstance(w, dict) and w.get('type') == 'stock_without_batches') for w in warnings)


def test_verify_reservation_financials_branches(clean_db, monkeypatch):
    rid = _mk_res('Checked In')

    # force balance mismatch / component mismatch / payments mismatch
    monkeypatch.setattr(m, 'get_balance_breakdown', lambda _rid: {
        'accommodation_gross': 10.0, 'pos_gross': 5.0, 'services_gross': 2.0, 'discounts_gross': -1.0,
        'total_charges': 999.0, 'total_paid': 50.0, 'balance_due': 100.0
    })
    monkeypatch.setattr(m, 'calculate_guest_balance', lambda _rid: 33.0)
    # insert an active payment to trigger payments_total_mismatch
    conn = db.connect()
    pay_cols = [r[1] for r in conn.execute("PRAGMA table_info(payments)").fetchall()]
    def ins_pay(amount, alloc):
        cols = ['reservation_id','amount','method','reference','allocation_json']
        vals = [rid, amount, 'Cash', '', alloc]
        if 'voided_at' in pay_cols:
            cols.append('voided_at'); vals.append(None)
        if 'created_at' in pay_cols:
            cols.append('created_at'); vals.append('2026-01-01 00:00:00')
        # filter to existing cols
        cols2=[]; vals2=[]
        for c,v in zip(cols,vals):
            if c in pay_cols:
                cols2.append(c); vals2.append(v)
        ph=','.join(['?']*len(cols2))
        conn.execute(f"INSERT INTO payments ({','.join(cols2)}) VALUES ({ph})", vals2)
    ins_pay(10.0, '{}')
    ins_pay(10.0, '{"lines":{"a":999}}')
    ins_pay(10.0, '{bad')
    conn.commit()
    out = m.verify_reservation_financials(rid)
    assert out['ok'] is False
    # should include string issues
    assert 'balance_due_mismatch' in out['issues']
    assert 'component_total_mismatch' in out['issues']
    assert 'payments_total_mismatch' in out['issues']
    assert any(isinstance(i, dict) and i.get('type') == 'allocation_invalid_or_exceeds_amount' for i in out['issues'])


def test_verify_reservation_financials_package_link_and_nonactive(clean_db, monkeypatch):
    rid = _mk_res('Cancelled')
    # make balance nonzero to trigger warning
    monkeypatch.setattr(m, 'get_balance_breakdown', lambda _rid: {
        'accommodation_gross': 0.0, 'pos_gross': 0.0, 'services_gross': 0.0, 'discounts_gross': 0.0,
        'total_charges': 0.0, 'total_paid': 0.0, 'balance_due': 5.0
    })
    monkeypatch.setattr(m, 'calculate_guest_balance', lambda _rid: 5.0)

    conn = db.connect()
    # package + service linkage mismatch: package active but service voided
    rp_cols = [r[1] for r in conn.execute("PRAGMA table_info(reservation_packages)").fetchall()]
    rs_cols = [r[1] for r in conn.execute("PRAGMA table_info(reservation_services)").fetchall()]
    rpl_cols = [r[1] for r in conn.execute("PRAGMA table_info(reservation_package_lines)").fetchall()]
    if rp_cols and rs_cols and rpl_cols:
        # insert package
        pkg_cols=[]; pkg_vals=[]
        def add(cols,vals,c,v):
            if c in rp_cols: cols.append(c); vals.append(v)
        add(pkg_cols,pkg_vals,'id',9501); add(pkg_cols,pkg_vals,'reservation_id',rid)
        if 'name' in rp_cols: pkg_cols.append('name'); pkg_vals.append('Pkg')
        if 'package_name' in rp_cols: pkg_cols.append('package_name'); pkg_vals.append('Pkg')
        add(pkg_cols,pkg_vals,'status','active')
        if 'voided_at' in rp_cols: pkg_cols.append('voided_at'); pkg_vals.append(None)
        if 'created_at' in rp_cols: pkg_cols.append('created_at'); pkg_vals.append('2026-01-01 00:00:00')
        ph=','.join(['?']*len(pkg_cols))
        conn.execute(f"INSERT INTO reservation_packages ({','.join(pkg_cols)}) VALUES ({ph})", pkg_vals)
        # insert service
        svc_info = {r[1]: {'notnull': r[3], 'dflt': r[4], 'pk': r[5]} for r in conn.execute("PRAGMA table_info(reservation_services)").fetchall()}
        svc_cols=[]; svc_vals=[]
        def add2(c,v):
            if c in svc_info and c not in svc_cols: svc_cols.append(c); svc_vals.append(v)
        add2('id',9502); add2('reservation_id',rid)
        if 'service_name' in svc_info: add2('service_name','Svc')
        if 'name' in svc_info: add2('name','Svc')
        if 'description' in svc_info: add2('description','Svc')
        add2('amount',10.0); add2('status','voided')
        if 'voided_at' in svc_info: add2('voided_at','2026-01-01 00:00:00')
        if 'created_at' in svc_info: add2('created_at','2026-01-01 00:00:00')
        # fill required cols with safe defaults
        for c,meta in svc_info.items():
            if c in svc_cols:
                continue
            if meta['notnull'] and meta['dflt'] is None and not meta['pk']:
                # guess default
                if c in ('qty','quantity'): svc_cols.append(c); svc_vals.append(1)
                elif c in ('unit_price','price','total','amount'): svc_cols.append(c); svc_vals.append(0)
                else: svc_cols.append(c); svc_vals.append('')
        ph=','.join(['?']*len(svc_cols))
        conn.execute(f"INSERT INTO reservation_services ({','.join(svc_cols)}) VALUES ({ph})", svc_vals)
        # link
        line_cols=[]; line_vals=[]
        if 'reservation_package_id' in rpl_cols: line_cols.append('reservation_package_id'); line_vals.append(9501)
        if 'reservation_service_id' in rpl_cols: line_cols.append('reservation_service_id'); line_vals.append(9502)
        if line_cols:
            ph=','.join(['?']*len(line_cols))
            conn.execute(f"INSERT INTO reservation_package_lines ({','.join(line_cols)}) VALUES ({ph})", line_vals)
        conn.commit()
    out = m.verify_reservation_financials(rid)
    # if we inserted the linkage, expect the issue
    if rp_cols and rs_cols and rpl_cols:
        assert any(isinstance(i, dict) and i.get('type') == 'package_linked_service_void_mismatch' for i in out['issues'])
    assert 'non_active_reservation_nonzero_balance' in out['warnings']


def test_verify_ledger_integrity_samples(clean_db, monkeypatch):
    # make a reservation that will be sampled and produce financial issues
    rid = _mk_res('Checked In')
    monkeypatch.setattr(m, 'verify_reservation_financials', lambda sid: {'ok': False, 'issues': ['x'], 'warnings': []})
    # also force exception path once? not easy. but this should hit 7831-7842
    res = m.verify_ledger_integrity()
    assert isinstance(res, dict)
    assert 'issues' in res
    # should have reservation_financial_invariant_sample
    assert any((isinstance(i, dict) and i.get('type') == 'reservation_financial_invariant_sample') for i in res['issues'])
