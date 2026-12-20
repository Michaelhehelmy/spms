"""P2-8: storefront orders are financially and inventory complete.

Covers payment -> ledger + stock, partial payments, idempotent retries,
currency isolation, and paid-then-cancelled reporting. Uses the isolated
``clean_db`` fixture (tmp_path-backed DB) from tests/conftest.py.
"""

from __future__ import annotations

import pytest

from app_core import db, services
from app_core.domain.money import from_minor_units, to_minor_units
from app_core.services import products, web_orders


def _insert_product(price: float = 10.0, **extra) -> int:
    conn = db.connect()
    product_id = products._insert_product(
        conn,
        {
            "type": "product",
            "name": "P2 Widget",
            "base_price": price,
            "is_public": 1,
            "is_active": 1,
            **extra,
        },
    )
    conn.commit()
    return int(product_id)


def _make_order(product_id: int, qty: int = 1, **kwargs) -> dict:
    return web_orders.create_web_order(
        {"name": "P2 Buyer", "email": "p2@example.com"},
        [{"product_id": product_id, "quantity": qty}],
        **kwargs,
    )


def _count(sql: str, params: tuple = ()) -> int:
    return int(db.connect().execute(sql, params).fetchone()[0])


# ── payment posts ledger + decrements stock ────────────────────────────────


def test_order_payment_posts_ledger_and_decrements_stock(clean_db):
    pid = _insert_product(price=10.0, track_stock=1, stock_qty=5)
    order = _make_order(pid, qty=2)

    paid = web_orders.set_order_payment(order["id"], "Cash", staff="manager")

    assert paid["order_status"] == "paid"
    assert paid["paid_at"]
    assert paid["payment_staff"] == "manager"
    assert paid["payment_amount"] == pytest.approx(paid["total"])

    stock = db.connect().execute("SELECT stock_qty FROM products WHERE id=?", (pid,)).fetchone()["stock_qty"]
    assert stock == pytest.approx(3.0)

    charge = db.connect().execute(
        "SELECT * FROM general_ledger WHERE ref_type='ORDER' AND ref_id=? AND entry_type='CHARGE'",
        (order["id"],),
    ).fetchone()
    assert charge is not None
    assert charge["gross"] == pytest.approx(paid["total"])
    assert charge["at"]

    payment = db.connect().execute(
        "SELECT * FROM payments WHERE reference=? AND reservation_id IS NULL",
        (f"ORDER:{order['id']}",),
    ).fetchone()
    assert payment is not None
    assert payment["amount_cents"] == paid["total_cents"]
    assert payment["currency"] == paid["currency"]

    payment_ledger = db.connect().execute(
        "SELECT * FROM general_ledger WHERE ref_type='WALKIN_PAY' AND ref_id=?",
        (payment["id"],),
    ).fetchone()
    assert payment_ledger["entry_type"] == "PAYMENT"
    assert payment_ledger["gross"] == pytest.approx(paid["total"])


def test_inventory_backed_order_consumes_fefo_batches(clean_db):
    inv_id = services.add_inventory_item("P2 Cola", "F&B", "pcs", 10, 1.0, 5.0, 0, 100, "testpass")
    with db.transaction() as conn:
        products.sync_catalog_from_legacy(conn)
    product = products.find_product_by_legacy(db.connect(), "inventory", inv_id)
    assert product is not None

    order = _make_order(int(product["id"]), qty=2)
    web_orders.set_order_payment(order["id"], "Cash")

    inventory = db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (inv_id,)).fetchone()
    assert inventory["stock_qty"] == pytest.approx(8.0)
    batch = db.connect().execute(
        "SELECT COALESCE(SUM(quantity_remaining), 0) FROM inventory_batches WHERE item_id=? AND status='active'",
        (inv_id,),
    ).fetchone()[0]
    assert batch == pytest.approx(8.0)
    logs = db.connect().execute(
        "SELECT quantity, batch_id FROM inventory_logs WHERE item_id=? AND change_type='OUT_SALE'", (inv_id,)
    ).fetchall()
    assert logs
    assert sum(float(log["quantity"]) for log in logs) == pytest.approx(2.0)
    assert all(log["batch_id"] for log in logs)
    mirrored = db.connect().execute("SELECT stock_qty FROM products WHERE id=?", (product["id"],)).fetchone()
    assert mirrored["stock_qty"] == pytest.approx(8.0)


# ── partial payments ──────────────────────────────────────────────────────


def test_partial_payment_stays_pending_then_settles(clean_db):
    pid = _insert_product()
    order = _make_order(pid)
    currency = order["currency"]
    total_cents = int(order["total_cents"])
    half_cents = total_cents // 2
    assert half_cents > 0

    partial = web_orders.set_order_payment(
        order["id"], "Cash", amount=float(from_minor_units(half_cents, currency))
    )
    assert partial["order_status"] == "pending"
    assert partial["paid_at"] is None
    assert partial["payment_amount"] == pytest.approx(float(from_minor_units(half_cents, currency)))
    payment_id = db.connect().execute(
        "SELECT id FROM payments WHERE reference=?", (f"ORDER:{order['id']}",)
    ).fetchone()["id"]
    # Cash collection is posted even for a partial payment...
    assert _count(
        "SELECT COUNT(*) FROM general_ledger WHERE entry_type='PAYMENT' AND ref_type='WALKIN_PAY' AND ref_id=?",
        (payment_id,),
    ) == 1
    # ...but revenue is only recognized once the order is settled.
    assert _count(
        "SELECT COUNT(*) FROM general_ledger WHERE ref_type='ORDER' AND ref_id=? AND entry_type='CHARGE'",
        (order["id"],),
    ) == 0

    settled = web_orders.set_order_payment(order["id"], "Card")
    assert settled["order_status"] == "paid"
    charge_total = db.connect().execute(
        "SELECT COALESCE(SUM(gross), 0) FROM general_ledger "
        "WHERE ref_type='ORDER' AND ref_id=? AND entry_type='CHARGE'",
        (order["id"],),
    ).fetchone()[0]
    assert charge_total == pytest.approx(settled["total"])
    collected = db.connect().execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE reference=? AND voided_at IS NULL",
        (f"ORDER:{order['id']}",),
    ).fetchone()[0]
    assert collected == settled["total_cents"]


def test_overpayment_rejected(clean_db):
    pid = _insert_product()
    order = _make_order(pid)
    too_much = float(from_minor_units(int(order["total_cents"]) + 1, order["currency"]))
    with pytest.raises(ValueError, match="exceeds"):
        web_orders.set_order_payment(order["id"], "Cash", amount=too_much)
    assert web_orders.get_web_order(order["id"])["order_status"] == "pending"
    assert _count("SELECT COUNT(*) FROM payments") == 0


def test_insufficient_stock_rolls_back_payment(clean_db):
    services.set_setting("allow_negative_stock", "false")
    pid = _insert_product(track_stock=1, stock_qty=1)
    order = _make_order(pid, qty=2)

    with pytest.raises(ValueError, match="Insufficient stock"):
        web_orders.set_order_payment(order["id"], "Cash")

    assert web_orders.get_web_order(order["id"])["order_status"] == "pending"
    assert _count("SELECT COUNT(*) FROM payments") == 0
    assert _count(
        "SELECT COUNT(*) FROM general_ledger WHERE ref_type='ORDER' AND ref_id=?",
        (order["id"],),
    ) == 0
    stock = db.connect().execute("SELECT stock_qty FROM products WHERE id=?", (pid,)).fetchone()["stock_qty"]
    assert stock == pytest.approx(1.0)


# ── idempotency ──────────────────────────────────────────────────────────


def test_payment_retry_is_idempotent(clean_db):
    pid = _insert_product(track_stock=1, stock_qty=5)
    order = _make_order(pid, qty=2)
    web_orders.set_order_payment(order["id"], "Cash")

    ledger_count = _count("SELECT COUNT(*) FROM general_ledger")
    payment_count = _count("SELECT COUNT(*) FROM payments")
    stock_before = db.connect().execute("SELECT stock_qty FROM products WHERE id=?", (pid,)).fetchone()[0]

    retried = web_orders.set_order_payment(order["id"], "Cash")

    assert retried["order_status"] == "paid"
    assert _count("SELECT COUNT(*) FROM general_ledger") == ledger_count
    assert _count("SELECT COUNT(*) FROM payments") == payment_count
    stock_after = db.connect().execute("SELECT stock_qty FROM products WHERE id=?", (pid,)).fetchone()[0]
    assert stock_after == pytest.approx(stock_before)


def test_idempotency_key_replay_does_not_double_post(clean_db):
    pid = _insert_product()
    order = _make_order(pid)
    currency = order["currency"]
    half = float(from_minor_units(int(order["total_cents"]) // 2, currency))

    web_orders.set_order_payment(order["id"], "Cash", amount=half, idempotency_key="p2-order-key")
    payment_count = _count("SELECT COUNT(*) FROM payments")
    ledger_count = _count("SELECT COUNT(*) FROM general_ledger")

    replayed = web_orders.set_order_payment(
        order["id"], "Cash", amount=half, idempotency_key="p2-order-key"
    )

    assert replayed["order_status"] == "pending"
    assert _count("SELECT COUNT(*) FROM payments") == payment_count
    assert _count("SELECT COUNT(*) FROM general_ledger") == ledger_count


# ── currency safety ──────────────────────────────────────────────────────


def test_mixed_currency_totals_are_not_summed(clean_db):
    pid = _insert_product()
    egp_order = _make_order(pid, currency="EGP")
    usd_order = _make_order(pid, currency="USD")
    egp_paid = web_orders.set_order_payment(egp_order["id"], "Cash")
    usd_paid = web_orders.set_order_payment(usd_order["id"], "Cash")

    stats = web_orders.order_stats()

    assert stats["mixed_currency"] is True
    assert stats["currencies"] == ["EGP", "USD"]
    # No single cross-currency number is reported.
    assert stats["payments_collected_cents"] is None
    assert isinstance(stats["payments_collected"], str)
    assert "EGP" in stats["payments_collected"] and "USD" in stats["payments_collected"]
    assert stats["by_currency"]["EGP"]["payments_collected_cents"] == egp_paid["total_cents"]
    assert stats["by_currency"]["USD"]["payments_collected_cents"] == usd_paid["total_cents"]
    # Counts are currency-independent and remain available.
    assert stats["orders_placed"] == 2
    assert stats["by_status"]["paid"]["count"] == 2


def test_cross_currency_payment_rejected(clean_db):
    pid = _insert_product()
    order = _make_order(pid, currency="EGP")
    with pytest.raises(ValueError, match="currency"):
        web_orders.set_order_payment(order["id"], "Cash", currency="USD")
    assert web_orders.get_web_order(order["id"])["order_status"] == "pending"
    assert _count("SELECT COUNT(*) FROM payments") == 0


def test_product_currency_mismatch_rejected_at_order_time(clean_db):
    pid = _insert_product(currency="USD")
    with pytest.raises(ValueError, match="currency"):
        _make_order(pid, currency="EGP")


def test_paid_then_cancelled_remains_in_collected_totals(clean_db):
    pid = _insert_product()
    order = _make_order(pid)
    paid = web_orders.set_order_payment(order["id"], "Cash")
    web_orders.update_order_status(order["id"], "cancelled")

    stats = web_orders.order_stats()

    assert stats["by_status"]["cancelled"]["count"] == 1
    assert stats["by_currency"]["EGP"]["payments_collected_cents"] == paid["total_cents"]
    assert stats["payments_collected_cents"] == paid["total_cents"]


def test_minor_units_use_currency_exponent(clean_db, monkeypatch):
    from app_core.domain import money

    # A zero-decimal currency proves the exponent is looked up, not assumed 2.
    monkeypatch.setitem(money.CURRENCY_MINOR_UNITS, "JPY", 0)
    pid = _insert_product()
    order = _make_order(pid, currency="JPY")
    assert order["total_cents"] == to_minor_units(order["total"], "JPY")
    assert order["total"] == pytest.approx(float(from_minor_units(order["total_cents"], "JPY")))
    paid = web_orders.set_order_payment(order["id"], "Cash")
    assert paid["payment_amount"] == pytest.approx(float(from_minor_units(paid["total_cents"], "JPY")))
    payment = db.connect().execute(
        "SELECT amount_cents FROM payments WHERE reference=?", (f"ORDER:{order['id']}",)
    ).fetchone()
    assert payment["amount_cents"] == paid["total_cents"]
