from __future__ import annotations
from app_core import db
from app_core.services import _monolith as m


def test_void_pos_item_recipe_and_inventory(clean_db):
    conn=db.connect(); m.set_setting("allow_negative_stock","true")
    # recipe
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('Ing','x',1,'ea',1,1,1)"); ing=conn.execute("SELECT id FROM inventory WHERE item_name='Ing'").fetchone()[0]
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('Meal','x',1,'ea',1,5,1)"); meal=conn.execute("SELECT id FROM inventory WHERE item_name='Meal'").fetchone()[0]
    conn.execute("INSERT INTO recipe_components (menu_item_id,ingredient_item_id,qty_per_sale) VALUES (?,?,1)",(meal,ing)); conn.commit()
    m._add_pos_item_tx(conn,None,"meal",1,5,inv_id=meal); pos=conn.execute("SELECT * FROM pos_tabs ORDER BY id DESC LIMIT 1").fetchone(); conn.commit()
    m._void_pos_item_inner(conn.cursor(),pos); conn.commit(); print(conn.execute("SELECT stock_qty FROM inventory WHERE id=?",(ing,)).fetchone()[0])
    # simple inventory + batch + lot
    conn.execute("INSERT INTO inventory (item_name,category,stock_qty,unit,unit_cost,selling_price,active) VALUES ('Simple','x',0,'ea',1,1,1)"); iid=conn.execute("SELECT id FROM inventory WHERE item_name='Simple'").fetchone()[0]; conn.commit()
    cur=conn.cursor(); cur.execute("INSERT INTO pos_tabs (reservation_id,inventory_item_id,item_description,quantity,unit_price,tax_amount,cost_at_sale,batch_id,lot_code) VALUES (NULL,?,?,1,1,0,0,1,'LOT')",(iid,"simple")); pid=cur.lastrowid; conn.commit()
    row=conn.execute("SELECT * FROM pos_tabs WHERE id=?",(pid,)).fetchone(); m._void_pos_item_inner(conn,row); conn.commit()
