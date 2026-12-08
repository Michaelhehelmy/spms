from __future__ import annotations
import pytest
from app_core import db, services
from app_core.services import _monolith as m


def test_add_pos_item_tx_validation(clean_db):
    conn=db.connect()
    for kwargs in [{"qty":0,"price":1,"desc":"x"},{"qty":1,"price":-1,"desc":"x"},{"qty":1,"price":1,"desc":" "}]:
        with pytest.raises(ValueError): m._add_pos_item_tx(conn,None,kwargs.pop("desc"),kwargs["qty"],kwargs["price"])
    with pytest.raises(ValueError): m._add_pos_item_tx(conn,"x","x",1,1)  # type: ignore
    with pytest.raises(ValueError): m._add_pos_item_tx(conn,999,"x",1,1)
    with pytest.raises(ValueError): m._add_pos_item_tx(conn,None,"x",1.2,1)  # type: ignore


def test_add_pos_item_tx_custom_and_inventory(clean_db):
    conn=db.connect()
    # custom item
    pids=m._add_pos_item_tx(conn,None,"custom",2,10); print(pids)
    assert conn.execute("SELECT COUNT(*) FROM pos_tabs").fetchone()[0]==1
    # inventory item
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active,track_batches) VALUES ('Widget','x',10,'ea',1,5,1,0)"); iid=conn.execute("SELECT id FROM inventory WHERE item_name='Widget'").fetchone()[0]; conn.commit()
    pids=m._add_pos_item_tx(conn,None,"widget",1,5,inv_id=iid); print(pids)
    stock=conn.execute("SELECT stock_qty FROM inventory WHERE id=?",(iid,)).fetchone()[0]; assert float(stock)==9
    with pytest.raises(ValueError): m._add_pos_item_tx(conn,None,"bad",1,5,inv_id=99999)


def test_add_pos_item_tx_activity_batch_lot_and_recipe(clean_db):
    conn=db.connect()
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active,track_batches) VALUES ('BatchItem','x',10,'ea',1,5,1,1)"); iid=conn.execute("SELECT id FROM inventory WHERE item_name='BatchItem'").fetchone()[0]
    conn.execute("INSERT INTO inventory_batches (item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,status) VALUES (?,?,?,?,?,?,?,datetime('now','localtime'),'active')",(iid,"LOT1","","code128",1,1,1))
    bid=conn.execute("SELECT id FROM inventory_batches WHERE lot_code='LOT1'").fetchone()[0]; conn.commit()
    m._add_pos_item_tx(conn,None,"x",1,5,inv_id=None,activity_id="bad",batch_id=bid)
    row=conn.execute("SELECT * FROM pos_tabs ORDER BY id DESC LIMIT 1").fetchone(); assert row["batch_id"]==bid or row["batch_id"] is not None
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('LotItem','x',1,'ea',1,5,1)"); iid2=conn.execute("SELECT id FROM inventory WHERE item_name='LotItem'").fetchone()[0]; conn.commit()
    # lot-only path
    conn.execute("INSERT INTO inventory_batches (item_id,lot_code,barcode_value,barcode_type,quantity_received,quantity_remaining,unit_cost,received_at,status) VALUES (?,?,?,?,?,?,?,datetime('now','localtime'),'active')",(iid2,"LOT2","","code128",1,1,1)); conn.commit()
    m._add_pos_item_tx(conn,None,"x",1,5,lot_code="LOT2")
    # recipe insufficient
    m.set_setting("allow_negative_stock", "false")
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('Ing','x',0,'ea',1,1,1)"); ing=conn.execute("SELECT id FROM inventory WHERE item_name='Ing'").fetchone()[0]
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('Meal','x',1,'ea',1,5,1)"); meal=conn.execute("SELECT id FROM inventory WHERE item_name='Meal'").fetchone()[0]
    conn.execute("INSERT INTO recipe_components (menu_item_id,ingredient_item_id,qty_per_sale) VALUES (?,?,1)",(meal,ing)); conn.commit()
    with pytest.raises(ValueError): m._add_pos_item_tx(conn,None,"meal",1,5,inv_id=meal)
