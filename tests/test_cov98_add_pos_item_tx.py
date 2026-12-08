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
