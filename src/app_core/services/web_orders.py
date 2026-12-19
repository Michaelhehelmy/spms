"""Unified web/storefront orders (issue #150 phases 1.2, 4.3, 4.4).

Additive ``orders``/``order_items`` tables record customer orders placed from
the public storefront (or created by staff) without touching the legacy
reservation/POS tables, which remain authoritative for in-house operations.
Order lines reference the unified ``products`` catalog and snapshot the name,
unit price, and tax at order time.

Status lifecycle (forward-only, explicit):

    pending -> paid -> fulfilled -> shipped | delivered -> completed
    any non-terminal -> cancelled

Fulfillment types: ``pickup``, ``delivery``, ``on_site``, ``service``.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any

from .. import db

ORDER_STATUSES = ("pending", "paid", "fulfilled", "shipped", "delivered", "completed", "cancelled")
FULFILLMENT_TYPES = ("pickup", "delivery", "on_site", "service")

_TERMINAL = {"completed", "cancelled"}
_ALLOWED_TRANSITIONS = {
    "pending": {"paid", "cancelled"},
    "paid": {"fulfilled", "cancelled"},
    "fulfilled": {"shipped", "delivered", "completed", "cancelled"},
    "shipped": {"delivered", "completed"},
    "delivered": {"completed"},
    "completed": set(),
    "cancelled": set(),
}


def _tenant_id() -> str:
    try:
        from ..tenant import get_current_tenant_id

        return get_current_tenant_id() or "local-default"
    except Exception:
        return "local-default"


def _select_dicts(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [{k: row[k] for k in row.keys()} for row in conn.execute(sql, params).fetchall()]


def _select_one(conn, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def _table_exists(conn, name: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def apply_orders_schema(conn) -> None:
    """Create the additive orders/order_items tables (idempotent)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT UNIQUE,
            tenant_id TEXT NOT NULL DEFAULT 'local-default',
            customer_id INTEGER,
            customer_name TEXT NOT NULL DEFAULT '',
            customer_email TEXT NOT NULL DEFAULT '',
            customer_phone TEXT NOT NULL DEFAULT '',
            order_status TEXT NOT NULL DEFAULT 'pending',
            fulfillment_type TEXT NOT NULL DEFAULT 'pickup',
            shipping_address TEXT NOT NULL DEFAULT '',
            billing_address TEXT NOT NULL DEFAULT '',
            scheduled_at TEXT,
            check_in_date TEXT,
            check_out_date TEXT,
            currency TEXT NOT NULL DEFAULT 'EGP',
            subtotal REAL NOT NULL DEFAULT 0,
            tax_total REAL NOT NULL DEFAULT 0,
            total REAL NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'web',
            status_note TEXT NOT NULL DEFAULT '',
            notified_abandoned_at TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            product_id INTEGER,
            item_name TEXT NOT NULL DEFAULT '',
            item_type TEXT NOT NULL DEFAULT 'product',
            quantity INTEGER NOT NULL DEFAULT 1,
            unit_price REAL NOT NULL DEFAULT 0,
            tax REAL NOT NULL DEFAULT 0,
            line_total REAL NOT NULL DEFAULT 0,
            dynamic_parameters_json TEXT NOT NULL DEFAULT '{}',
            fulfillment_status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(order_status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id)")


def apply_orders_payment_fields(conn) -> None:
    """v37: payment breakdown + integer minor-unit totals on orders (idempotent).

    Adds the columns when missing and backfills the cents columns from the
    legacy REAL totals exactly once per upgrade.
    """
    if not _table_exists(conn, "orders"):
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
    additions = (
        ("payment_amount", "REAL NOT NULL DEFAULT 0"),
        ("payment_currency", "TEXT NOT NULL DEFAULT ''"),
        ("payment_staff", "TEXT NOT NULL DEFAULT ''"),
        ("paid_at", "TEXT"),
        ("subtotal_cents", "INTEGER NOT NULL DEFAULT 0"),
        ("tax_total_cents", "INTEGER NOT NULL DEFAULT 0"),
        ("total_cents", "INTEGER NOT NULL DEFAULT 0"),
    )
    added: list[str] = []
    for name, ddl in additions:
        if name in columns:
            continue
        try:
            alter_sql = f"ALTER TABLE orders ADD COLUMN {name} {ddl}"
            conn.execute(alter_sql)
            added.append(name)
        except Exception:
            continue
    if "total_cents" in added:
        from ..domain.money import to_minor_units

        rows = conn.execute("SELECT id, currency, subtotal, tax_total, total FROM orders").fetchall()
        for row in rows:
            currency = str(row["currency"] or "")
            conn.execute(
                "UPDATE orders SET subtotal_cents=?, tax_total_cents=?, total_cents=? WHERE id=?",
                (
                    to_minor_units(row["subtotal"], currency),
                    to_minor_units(row["tax_total"], currency),
                    to_minor_units(row["total"], currency),
                    int(row["id"]),
                ),
            )


def _order_number() -> str:
    return f"WEB-{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def _services():
    from app_core import services

    return services


def _product(conn, product_id: int) -> dict | None:
    return _select_one(conn, "SELECT * FROM products WHERE id=?", (int(product_id),))


def _price_line(conn, item: dict, idx: int, currency: str = "") -> dict:
    from ..domain.money import ZERO, quantize_money, to_decimal, to_minor_units
    from . import pricing

    raw_pid = item.get("product_id")
    if raw_pid in (None, ""):
        raise ValueError(f"items[{idx}]: product_id is required.")
    try:
        product_id = int(raw_pid)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: product_id is required.")
    try:
        raw_qty = item.get("quantity", item.get("qty", 1))
        qty = int(1 if raw_qty in (None, "") else raw_qty)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: quantity must be a positive integer.")
    if qty <= 0:
        raise ValueError(f"items[{idx}]: quantity must be a positive integer.")
    product = _product(conn, product_id)
    if not product:
        raise ValueError(f"items[{idx}]: unknown product {product_id!r}.")
    context = item.get("context") if isinstance(item.get("context"), dict) else {}
    if context:
        # Per-type parameter validation at order time (phase 1.3); unknown
        # keys raise instead of silently leaking across product types.
        from . import products

        context = products.validate_parameters(str(product.get("type") or "product"), context)
    quote = pricing.resolve_price(product, qty=qty, context=context)
    nights = 0
    if str(product.get("type") or "") in ("room", "reservable"):
        raw_nights = context.get("nights") if isinstance(context, dict) else 0
        try:
            nights = int(raw_nights or 0)
        except (TypeError, ValueError):
            nights = 0
    # Currency-aware Decimal policy: the unit price is quantized once, line
    # totals are unit*qty quantized, and finalized amounts are stored as
    # integer minor units so orders, taxes and payments reconcile exactly.
    unit_price_dec = quantize_money(quote["unit_price"])
    line_total_dec = quantize_money(unit_price_dec * qty)
    tax = _services().calculate_tax(float(line_total_dec), nights)
    tax_dec = quantize_money(
        (to_decimal(tax.get("service"), ZERO) or ZERO)
        + (to_decimal(tax.get("vat"), ZERO) or ZERO)
        + (to_decimal(tax.get("city_tax"), ZERO) or ZERO)
    )
    gross_dec = quantize_money(line_total_dec + tax_dec)
    return {
        "product_id": product_id,
        "item_name": str(product.get("name") or ""),
        "item_type": str(product.get("type") or "product"),
        "quantity": qty,
        "unit_price": float(unit_price_dec),
        "tax": float(tax_dec),
        "line_total": float(line_total_dec),
        "gross": float(gross_dec),
        "line_total_cents": to_minor_units(line_total_dec, currency),
        "tax_cents": to_minor_units(tax_dec, currency),
        "gross_cents": to_minor_units(gross_dec, currency),
        "dynamic_parameters_json": json.dumps(item.get("dynamic_parameters") or context, sort_keys=True),
        "pricing": quote,
    }


def create_web_order(
    customer: dict,
    items: list[dict],
    *,
    fulfillment_type: str = "pickup",
    shipping_address: str = "",
    billing_address: str = "",
    scheduled_at: str | None = None,
    check_in_date: str | None = None,
    check_out_date: str | None = None,
    notes: str = "",
    currency: str = "",
    source: str = "web",
    payment_method: str = "",
) -> dict[str, Any]:
    """Validate + persist one order with its lines atomically (status pending)."""
    name = str((customer or {}).get("name") or "").strip()
    if not name:
        raise ValueError("Customer name is required.")
    email = str((customer or {}).get("email") or "").strip()
    phone = str((customer or {}).get("phone") or "").strip()
    fulfillment = str(fulfillment_type or "pickup").strip().lower()
    if fulfillment not in FULFILLMENT_TYPES:
        raise ValueError(f"unknown fulfillment type: {fulfillment!r} (expected one of {FULFILLMENT_TYPES})")
    if not items:
        raise ValueError("Order needs at least one item.")
    if fulfillment == "delivery" and not str(shipping_address or "").strip():
        raise ValueError("Shipping address is required for delivery orders.")
    cur = currency or _services().get_setting("currency", "EGP") or "EGP"
    order_number = _order_number()
    with db.transaction() as conn:
        lines = [_price_line(conn, item, idx, currency=cur) for idx, item in enumerate(items)]
        # Finalized amounts in integer minor units; the REAL columns are the
        # exact display values of those cents (never independently rounded).
        subtotal_cents = sum(int(line["line_total_cents"]) for line in lines)
        tax_total_cents = sum(int(line["tax_cents"]) for line in lines)
        total_cents = subtotal_cents + tax_total_cents
        from ..domain.money import from_minor_units

        subtotal = float(from_minor_units(subtotal_cents, cur))
        tax_total = float(from_minor_units(tax_total_cents, cur))
        total = float(from_minor_units(total_cents, cur))
        cur_row = conn.execute(
            """INSERT INTO orders
               (order_number, tenant_id, customer_id, customer_name, customer_email, customer_phone,
                order_status, fulfillment_type, shipping_address, billing_address, scheduled_at,
                check_in_date, check_out_date, currency, subtotal, tax_total, total, payment_method,
                notes, source, subtotal_cents, tax_total_cents, total_cents)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                order_number,
                _tenant_id(),
                customer.get("id") if customer else None,
                name,
                email,
                phone,
                fulfillment,
                str(shipping_address or "").strip(),
                str(billing_address or "").strip() or str(shipping_address or "").strip(),
                scheduled_at or None,
                check_in_date or None,
                check_out_date or None,
                str(cur),
                subtotal,
                tax_total,
                total,
                str(payment_method or ""),
                str(notes or ""),
                str(source or "web"),
                subtotal_cents,
                tax_total_cents,
                total_cents,
            ),
        )
        order_id = int(cur_row.lastrowid or 0)
        for line in lines:
            conn.execute(
                """INSERT INTO order_items
                   (order_id, product_id, item_name, item_type, quantity, unit_price, tax,
                    line_total, dynamic_parameters_json, fulfillment_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
                (
                    order_id,
                    line["product_id"],
                    line["item_name"],
                    line["item_type"],
                    line["quantity"],
                    line["unit_price"],
                    line["tax"],
                    line["line_total"],
                    line["dynamic_parameters_json"],
                ),
            )
    return get_web_order(order_id) or {}


def get_web_order(order_id: int) -> dict | None:
    conn = db.connect()
    order = _select_one(conn, "SELECT * FROM orders WHERE id=?", (int(order_id),))
    if not order:
        return None
    order["items"] = _select_dicts(
        conn, "SELECT * FROM order_items WHERE order_id=? ORDER BY id", (int(order_id),)
    )
    return order


def get_order_by_number(order_number: str) -> dict | None:
    row = _select_one(db.connect(), "SELECT id FROM orders WHERE order_number=?", (str(order_number),))
    return get_web_order(int(row["id"])) if row else None


def list_web_orders(
    status: str | None = None, *, limit: int = 100, offset: int = 0, fulfillment_type: str | None = None
) -> list[dict]:
    clauses = []
    params: list[Any] = []
    if status:
        clauses.append("order_status=?")
        params.append(str(status))
    if fulfillment_type:
        clauses.append("fulfillment_type=?")
        params.append(str(fulfillment_type))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([max(1, min(int(limit or 100), 500)), max(0, int(offset or 0))])
    return _select_dicts(
        db.connect(),
        f"SELECT * FROM orders {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params),
    )


def update_order_status(order_id: int, new_status: str, note: str = "") -> dict:
    """Advance an order along the lifecycle; rejects unknown/backwards states."""
    new_status = str(new_status or "").strip().lower()
    if new_status not in ORDER_STATUSES:
        raise ValueError(f"unknown order status: {new_status!r} (expected one of {ORDER_STATUSES})")
    with db.transaction() as conn:
        row = _select_one(conn, "SELECT * FROM orders WHERE id=?", (int(order_id),))
        if not row:
            raise ValueError(f"order not found: {order_id}")
        current = str(row.get("order_status") or "pending")
        if new_status == current:
            return row
        if new_status not in _ALLOWED_TRANSITIONS.get(current, set()):
            raise ValueError(f"cannot move order from {current!r} to {new_status!r}")
        conn.execute(
            "UPDATE orders SET order_status=?, status_note=?, updated_at=datetime('now','localtime') WHERE id=?",
            (new_status, str(note or ""), int(order_id)),
        )
        if new_status in ("cancelled", "completed"):
            conn.execute("UPDATE order_items SET fulfillment_status=? WHERE order_id=?", (new_status, int(order_id)))
    return get_web_order(int(order_id)) or {}


_COLLECTED_STATUSES = ("paid", "fulfilled", "shipped", "delivered", "completed")


def set_order_payment(
    order_id: int,
    method: str,
    amount: float | None = None,
    *,
    staff: str = "",
    currency: str = "",
) -> dict:
    """Record a payment and move pending -> paid (manual/manager flow).

    Enforces the lifecycle (only ``pending`` orders can be paid; completed,
    cancelled, etc. raise), stores amount/currency/method/staff in one
    transaction, and is safe to retry: paying an already-paid order is a
    no-op that returns the current order.
    """
    from ..domain.money import from_minor_units, to_minor_units

    with db.transaction() as conn:
        row = _select_one(conn, "SELECT * FROM orders WHERE id=?", (int(order_id),))
        if not row:
            raise ValueError(f"order not found: {order_id}")
        status = str(row.get("order_status") or "pending")
        if status == "paid":
            return get_web_order(int(order_id)) or {}  # idempotent retry
        if status != "pending":
            raise ValueError(f"cannot record payment for an order in state {status!r}")
        order_currency = currency or str(row.get("currency") or "")
        total_cents = int(row.get("total_cents") or 0)
        if total_cents <= 0:
            total_cents = to_minor_units(row.get("total"), order_currency)
        amount_cents = total_cents if amount is None else to_minor_units(amount, order_currency)
        if amount_cents < 0:
            raise ValueError("Payment amount cannot be negative.")
        cur = conn.execute(
            """UPDATE orders
               SET order_status='paid', payment_method=?, payment_amount=?,
                   payment_currency=?, payment_staff=?, paid_at=datetime('now','localtime'),
                   updated_at=datetime('now','localtime')
               WHERE id=? AND order_status='pending'""",
            (
                str(method or "Cash"),
                float(from_minor_units(amount_cents, order_currency)),
                order_currency,
                str(staff or ""),
                int(order_id),
            ),
        )
        if cur.rowcount != 1:
            raise ValueError("order changed while recording payment; retry")
    return get_web_order(int(order_id)) or {}


def order_stats() -> dict[str, Any]:
    """Order/payment reporting: placed orders and collected payments separately.

    Pending (unpaid) orders are never counted as revenue.
    """
    conn = db.connect()
    rows = conn.execute(
        "SELECT order_status, COUNT(*) AS n, COALESCE(SUM(total),0) AS total, "
        "COALESCE(SUM(total_cents),0) AS total_cents FROM orders GROUP BY order_status"
    ).fetchall()
    by_status = {
        str(r["order_status"]): {
            "count": int(r["n"]),
            "total": float(r["total"] or 0),
            "total_cents": int(r["total_cents"] or 0),
        }
        for r in rows
    }
    collected_cents = sum(
        int(info["total_cents"]) for status, info in by_status.items() if status in _COLLECTED_STATUSES
    )
    placed = sum(info["count"] for info in by_status.values())
    return {
        "by_status": by_status,
        "order_count": placed,
        "orders_placed": placed,
        "payments_collected_cents": collected_cents,
        "payments_collected": round(collected_cents / 100.0, 2),
        "revenue": round(collected_cents / 100.0, 2),
        "pending_count": int((by_status.get("pending") or {}).get("count", 0)),
    }


def list_abandoned_orders(older_than_hours: int = 24, limit: int = 50) -> list[dict]:
    """Pending orders with a customer email that have not been reminded yet."""
    rows = _select_dicts(
        db.connect(),
        """SELECT * FROM orders
           WHERE order_status='pending' AND customer_email != ''
             AND notified_abandoned_at IS NULL
             AND created_at <= datetime('now','localtime', ?)
           ORDER BY id ASC LIMIT ?""",
        (f"-{max(1, int(older_than_hours))} hours", max(1, int(limit))),
    )
    out = []
    for row in rows:
        order = get_web_order(int(row["id"]))
        if order:
            out.append(order)
    return out


def mark_order_notified(order_id: int, kind: str = "abandoned") -> bool:
    if kind != "abandoned":
        raise ValueError(f"unknown notification kind: {kind!r}")
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE orders SET notified_abandoned_at=datetime('now','localtime') WHERE id=?",
            (int(order_id),),
        )
        return cur.rowcount > 0
