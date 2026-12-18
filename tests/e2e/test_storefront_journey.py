"""Storefront E2E journey: catalog -> product -> cart -> checkout -> order -> /orders.

Seeds a public product straight into the running server's DB (same
subprocess-against-``PM_DATA_DIR`` pattern as test_public_booking_flow.py),
then drives the whole public shopping flow in the browser and finally checks
the manager orders dashboard lists the order after unlock.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
_PW = "e2e-pass-123"  # same deterministic password conftest seeds
_PRODUCT = "E2E Trail Snack"


def _run_seed(data_dir: Path, code: str) -> str:
    env = {
        **os.environ,
        "PM_DATA_DIR": str(data_dir),
        "PM_WEB_SECRET_KEY": "e2e-test-secret-" + "x" * 48,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    env.pop("SPMS_TENANT_ID", None)
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(f"seed subprocess failed:\n{out.stdout[-1000:]}\n{out.stderr[-2000:]}")
    return out.stdout.strip()


def _seed_public_product(
    data_dir: Path, *, name: str = _PRODUCT, price: float = 12.5, stock: int = 10
) -> int:
    """Enable the public page and insert one active+public product; return its id."""
    code = "\n".join(
        [
            "from app_core import db, services",
            "from app_core.services import products",
            "services.set_setting('public_page_enabled', 'true')",
            "conn = db.connect()",
            "pid = products._insert_product(conn, {",
            "    'type': 'product',",
            f"    'name': {name!r},",
            "    'description': 'Tasty snack for the trail',",
            f"    'base_price': {float(price)!r},",
            "    'is_public': 1,",
            "    'is_active': 1,",
            "    'track_stock': 1,",
            f"    'stock_qty': {int(stock)!r},",
            "    'category': 'Snacks',",
            "})",
            "conn.commit()",
            "print(pid)",
        ]
    )
    return int(_run_seed(data_dir, code).splitlines()[-1])


def test_storefront_journey(e2e_server, page, setup_app, unlock):
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    pid = _seed_public_product(e2e_server.data_dir)

    # ── Catalog -> product detail ─────────────────────────────────────────
    page.goto(base + "/public/catalog")
    card = page.locator(f'a.room-link[href="/public/catalog/{pid}"]')
    expect(card).to_be_visible()
    expect(card).to_contain_text(_PRODUCT)
    card.click()
    page.wait_for_url(f"**/public/catalog/{pid}")
    expect(page.locator("h1")).to_contain_text(_PRODUCT)
    expect(page.locator("body")).to_contain_text("Tasty snack for the trail")

    # ── Add to cart ──────────────────────────────────────────────────────
    add_form = page.locator('form[action="/public/cart/add"]')
    add_form.locator('input[name="qty"]').fill("1")
    add_form.get_by_role("button", name="Add to cart").click()
    page.wait_for_url("**/public/cart")
    expect(page.locator("body")).to_contain_text(_PRODUCT)

    # ── Update quantity ─────────────────────────────────────────────────
    update_form = page.locator('form[action="/public/cart/update"]')
    update_form.locator('input[name="qty"]').fill("3")
    update_form.get_by_role("button", name="Update").click()
    page.wait_for_url("**/public/cart")
    expect(page.locator(".flash")).to_contain_text("Cart updated.")
    expect(page.locator('form[action="/public/cart/update"] input[name="qty"]')).to_have_value("3")

    # ── Checkout ────────────────────────────────────────────────────────
    page.get_by_role("link", name="Continue to checkout").click()
    page.wait_for_url("**/public/checkout")
    page.fill('input[name="customer_name"]', "Journey Guest")
    page.fill('input[name="customer_email"]', "journey@example.com")
    page.fill('input[name="customer_phone"]', "555-0100")
    page.fill('textarea[name="notes"]', "E2E storefront order")
    page.get_by_role("button", name="Place order").click()
    page.wait_for_url("**/public/order/**")

    match = re.search(r"/public/order/(WEB-[0-9]{8}-[0-9A-F]{6})", page.url)
    assert match, f"no order number in URL: {page.url}"
    order_number = match.group(1)

    # ── Order confirmation page ────────────────────────────────────────
    expect(page.locator("h1")).to_contain_text(order_number)
    expect(page.locator("body")).to_contain_text("Journey Guest")
    expect(page.locator("body")).to_contain_text("pending")

    # ── Manager /orders dashboard (session is unlocked) ────────────────
    page.goto(base + "/orders")
    expect(page.locator("body")).to_contain_text(order_number)
    expect(page.locator(f'a[href^="/orders/"]', has_text=order_number)).to_be_visible()
