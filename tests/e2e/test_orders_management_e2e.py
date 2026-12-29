"""E2E: orders management (manager side) — status, fulfillment, manual payment."""

import re
from playwright.sync_api import expect


def _seed_order(e2e_server):
    """Seed a web order via service and return order number."""
    import subprocess, os, sys
    from pathlib import Path
    ROOT = Path(__file__).resolve().parents[2]
    SRC = ROOT / "src"
    code = "\n".join([
        "from app_core import db, services",
        "from app_core.services import products",
        "conn = db.connect()",
        "pid = products._insert_product(conn, {'type':'product','name':'Snack','base_price':10.0,'is_public':1,'is_active':1,'track_stock':1,'stock_qty':10,'category':'Snacks'})",
        "conn.commit()",
        "o = services.create_web_order(customer={'name':'Order Mgmt Guest'}, items=[{'product_id':pid,'quantity':1}], fulfillment_type='pickup')",
        "print(o.get('order_number') or o.get('id'))",
    ])
    env = {**os.environ, "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x"*48, "PYTHONPATH": f"{SRC}{os.pathsep}{ROOT}", "PM_DATA_DIR": str(e2e_server.data_dir)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT, env=env)
    return out.stdout.strip().splitlines()[-1]


def test_orders_list_loads(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/orders")
    expect(page.get_by_role("heading", name="Orders", exact=True)).to_be_visible()


def test_orders_detail_status_update(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    order_ref = _seed_order(e2e_server)
    page.goto(base + "/orders")
    page.get_by_role("link", name=order_ref).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    # Update status to confirmed
    page.select_option('select[name="status"]', "paid")
    page.get_by_role("button", name="Apply").click()
    page.wait_for_load_state("networkidle", timeout=15000)
    expect(page.get_by_text("Order status set to paid.")).to_be_visible()


def test_orders_record_payment(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    order_ref = _seed_order(e2e_server)
    page.goto(base + "/orders")
    page.get_by_role("link", name=order_ref).click()
    page.wait_for_load_state("networkidle", timeout=15000)
    pay_form = page.locator('form[action*="/pay"]')
    if pay_form.count() > 0:
        pay_form.locator('select[name="method"]').select_option("Cash")
        pay_form.get_by_role("button", name="Mark paid").click()
        page.wait_for_load_state("networkidle", timeout=15000)
        expect(page.get_by_text(re.compile(r"paid|payment", re.I)).first).to_be_visible()