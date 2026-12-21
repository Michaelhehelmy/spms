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

Payment/inventory invariants (P2-8):

- Order amounts are integer minor units of the order currency
  (``total_cents``); conversions go through ``domain/money`` so the currency
  exponent is explicit and never assumed to be 2.
- ``set_order_payment`` settles an order only when collected >= total. Short
  payments are stored as explicit partial payments and leave the order
  ``pending``; overpayments and cross-currency payments are rejected.
- Settling posts the order revenue (CHARGE) and the collected payment
  (payments row + PAYMENT ledger) and consumes tracked stock (FEFO batches for
  inventory-backed products) in one transaction. A retried payment is a no-op
  and a replayed idempotency key never double-posts.
- Reporting never sums money across currencies: ``order_stats`` exposes a
  per-currency breakdown and only provides flat money totals for a single
  currency.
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


def _tenant_visible_clause() -> tuple[str, tuple]:
    """Row filter for tenant-scoped order/product reads and writes.

    Legacy rows stamped before tenancy (NULL/empty ``tenant_id``) belong to
    'local-default', which stays visible alongside the current tenant so
    existing single-tenant data keeps working. Fails closed (matches no rows)
    when no tenant context can be resolved.
    """
    try:
        from ..tenant import get_current_tenant_id

        tenant = str(get_current_tenant_id() or "").strip()
    except Exception:
        return "1=0", ()
    if not tenant:
        return "1=0", ()
    if tenant == "local-default":
        return "COALESCE(NULLIF(tenant_id, ''), 'local-default')='local-default'", ()
    return "COALESCE(NULLIF(tenant_id, ''), 'local-default') IN (?, 'local-default')", (tenant,)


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
            # name/ddl come from the module-constant additions list, not user input.
            conn.execute(alter_sql)  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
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
    clause, params = _tenant_visible_clause()
    return _select_one(
        conn,
        f"SELECT * FROM products WHERE id=? AND {clause}",  # nosec B608 - clause is a constant
        (int(product_id),) + tuple(params),
    )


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
    product_currency = str(product.get("currency") or "").strip().upper()
    order_currency = str(currency or "").strip().upper()
    if product_currency and order_currency and product_currency != order_currency:
        # Never price a line in one currency while recording the order in
        # another: there is no implicit FX conversion in the order path.
        raise ValueError(
            f"items[{idx}]: product currency {product_currency!r} does not match order currency {order_currency!r}."
        )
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
    cur = _normalize_currency(currency)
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
    clause, tenant_params = _tenant_visible_clause()
    order = _select_one(
        conn,
        f"SELECT * FROM orders WHERE id=? AND {clause}",  # nosec B608 - clause is a constant
        (int(order_id),) + tuple(tenant_params),
    )
    if not order:
        return None
    order["items"] = _select_dicts(
        conn, "SELECT * FROM order_items WHERE order_id=? ORDER BY id", (int(order_id),)
    )
    return order


def get_order_by_number(order_number: str) -> dict | None:
    clause, params = _tenant_visible_clause()
    row = _select_one(
        db.connect(),
        f"SELECT id FROM orders WHERE order_number=? AND {clause}",  # nosec B608 - clause is a constant
        (str(order_number),) + tuple(params),
    )
    return get_web_order(int(row["id"])) if row else None


def list_web_orders(
    status: str | None = None, *, limit: int = 100, offset: int = 0, fulfillment_type: str | None = None
) -> list[dict]:
    tenant_clause, tenant_params = _tenant_visible_clause()
    clauses = [tenant_clause]
    params: list[Any] = list(tenant_params)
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
    clause, tenant_params = _tenant_visible_clause()
    with db.transaction() as conn:
        row = _select_one(
            conn,
            f"SELECT * FROM orders WHERE id=? AND {clause}",  # nosec B608 - clause is a constant
            (int(order_id),) + tuple(tenant_params),
        )
        if not row:
            raise ValueError(f"order not found: {order_id}")
        current = str(row.get("order_status") or "pending")
        if new_status == current:
            return row
        if new_status not in _ALLOWED_TRANSITIONS.get(current, set()):
            raise ValueError(f"cannot move order from {current!r} to {new_status!r}")
        conn.execute(
            f"UPDATE orders SET order_status=?, status_note=?, updated_at=datetime('now','localtime') "  # nosec B608 - clause is a constant
            f"WHERE id=? AND {clause}",
            (new_status, str(note or ""), int(order_id)) + tuple(tenant_params),
        )
        if new_status in ("cancelled", "completed"):
            conn.execute("UPDATE order_items SET fulfillment_status=? WHERE order_id=?", (new_status, int(order_id)))
    return get_web_order(int(order_id)) or {}


def _normalize_currency(value: Any) -> str:
    """Upper-case currency code, defaulting to the configured currency."""
    text = str(value or "").strip().upper()
    if text:
        return text
    try:
        return str(_services().get_setting("currency", "EGP") or "EGP").strip().upper() or "EGP"
    except Exception:
        return "EGP"


def _row_currency(row: dict) -> str:
    return _normalize_currency((row or {}).get("currency"))


def _allow_negative_stock() -> bool:
    try:
        raw = _services().get_setting("allow_negative_stock", "false")
    except Exception:
        return False
    return str(raw or "").strip().lower() == "true"


def _service_helper(name: str):
    helper = getattr(_services(), name, None)
    if helper is None:
        raise RuntimeError(f"services facade is missing required helper {name!r}")
    return helper


def _order_payment_reference(order_id: int) -> str:
    """Reference written on payment rows so they stay linked to their order."""
    return f"ORDER:{int(order_id)}"


def _order_total_cents(row: dict) -> int:
    from ..domain.money import to_minor_units

    total_cents = int(row.get("total_cents") or 0)
    if total_cents <= 0:
        total_cents = to_minor_units(row.get("total"), _row_currency(row))
    return total_cents


def _order_collected_cents(conn, row: dict, linked_by_reference: dict | None = None) -> int:
    """Collected amount for an order: linked payments first, legacy field second."""
    from ..domain.money import to_minor_units

    currency = _row_currency(row)
    reference = _order_payment_reference(int(row["id"]))
    if linked_by_reference is not None:
        linked = linked_by_reference.get(reference)
    else:
        linked = conn.execute(
            """SELECT COUNT(*) AS n,
                      COALESCE(SUM(amount_cents), 0) AS cents,
                      COALESCE(SUM(CASE WHEN amount_cents = 0 THEN amount ELSE 0 END), 0) AS legacy_amount
               FROM payments
               WHERE reference=? AND reservation_id IS NULL AND voided_at IS NULL""",
            (reference,),
        ).fetchone()
    if linked and int(linked["n"] or 0) > 0:
        return int(linked["cents"] or 0) + to_minor_units(linked["legacy_amount"] or 0, currency)
    return to_minor_units(row.get("payment_amount") or 0, currency)


def _linked_order_payments(conn) -> dict[str, Any]:
    """Aggregate active payment rows per order reference (one scan)."""
    rows = conn.execute(
        """SELECT reference, COUNT(*) AS n,
                  COALESCE(SUM(amount_cents), 0) AS cents,
                  COALESCE(SUM(CASE WHEN amount_cents = 0 THEN amount ELSE 0 END), 0) AS legacy_amount
           FROM payments
           WHERE reservation_id IS NULL AND voided_at IS NULL AND reference LIKE 'ORDER:%'
           GROUP BY reference"""
    ).fetchall()
    return {str(r["reference"]): r for r in rows}


def _post_order_charge_tx(conn, order: dict, total_cents: int, currency: str, method: str) -> None:
    """Post the order's revenue (CHARGE) exactly once. Caller owns the transaction."""
    from ..domain.money import from_minor_units

    order_id = int(order["id"])
    existing = conn.execute(
        "SELECT id FROM general_ledger WHERE ref_type='ORDER' AND ref_id=? "
        "AND entry_type='CHARGE' AND reverses_id IS NULL LIMIT 1",
        (order_id,),
    ).fetchone()
    if existing or total_cents <= 0:
        return
    subtotal_cents = int(order.get("subtotal_cents") or 0)
    tax_cents = int(order.get("tax_total_cents") or 0)
    if subtotal_cents + tax_cents != total_cents:
        # Legacy/inconsistent rows: attribute the stored total, never drop money.
        subtotal_cents = max(0, total_cents - tax_cents)
        if subtotal_cents + tax_cents != total_cents:
            subtotal_cents, tax_cents = total_cents, 0
    net = from_minor_units(subtotal_cents, currency)
    vat = from_minor_units(tax_cents, currency)
    gross = from_minor_units(total_cents, currency)
    _service_helper("_post")(
        conn.cursor(),
        "ORDER",
        order_id,
        "CHARGE",
        "Storefront",
        float(net),
        0.0,
        float(vat),
        0.0,
        str(method or ""),
        f"Web order {order.get('order_number') or order_id}",
        gross_override=float(gross),
    )


def _consume_inventory_line_tx(conn, item_id: int, qty: float, change_type: str, reason: str) -> None:
    """Deduct one inventory item (FEFO batches when present) and log the movement."""
    allow_negative = _allow_negative_stock()
    item = conn.execute("SELECT * FROM inventory WHERE id=?", (int(item_id),)).fetchone()
    if not item:
        raise ValueError(f"Inventory item {item_id} not found.")
    has_batches = (
        conn.execute(
            "SELECT 1 FROM inventory_batches WHERE item_id=? AND status='active' AND quantity_remaining>0 LIMIT 1",
            (int(item_id),),
        ).fetchone()
        is not None
    )
    if has_batches:
        allocs, overflow = _service_helper("_select_batches_for_sale")(
            conn, int(item_id), qty, allow_negative=allow_negative
        )
        for batch, take in allocs:
            take = float(take)
            if take <= 1e-9:
                continue
            conn.execute(
                "UPDATE inventory_batches SET quantity_remaining = quantity_remaining - ?, "
                "status = CASE WHEN quantity_remaining - ? <= 0 THEN 'depleted' ELSE status END WHERE id=?",
                (take, take, batch["id"]),
            )
            conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (take, int(item_id)))
            conn.execute(
                """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (int(item_id), change_type, take, reason, batch["id"], float(batch["unit_cost"] or 0)),
            )
        overflow = float(overflow or 0)
        if overflow > 1e-9:
            if not allow_negative:
                raise ValueError("Insufficient batch stock available for the requested quantity.")
            conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (overflow, int(item_id)))
            conn.execute(
                "INSERT INTO inventory_logs (item_id, change_type, quantity, reference) VALUES (?, ?, ?, ?)",
                (int(item_id), change_type, overflow, f"{reason} [unbatched]"),
            )
        return
    available = float(item["stock_qty"] or 0)
    if not allow_negative and available + 1e-9 < qty:
        raise ValueError(f"Insufficient stock for '{item['item_name']}': {available:g} available, {qty:g} requested.")
    conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (qty, int(item_id)))
    conn.execute(
        "INSERT INTO inventory_logs (item_id, change_type, quantity, reference) VALUES (?, ?, ?, ?)",
        (int(item_id), change_type, qty, reason),
    )


def _consume_inventory_tx(conn, item_id: int, qty: float, reason: str) -> None:
    """Deduct inventory stock (recipe-aware, batch-aware) inside the caller's transaction.

    Reuses the same FEFO allocation helper as POS sales but writes only stock
    movements (no POS line and no charge): recipe items consume their
    ingredients, everything else consumes the item itself.
    """
    recipe = _service_helper("_recipe_components")(conn, int(item_id))
    if recipe:
        for component in recipe:
            need = float(component["qty_per_sale"] or 0) * qty
            if need <= 0:
                raise ValueError(f"Invalid recipe quantity for ingredient '{component['item_name']}'.")
            if not component["active"]:
                raise ValueError(f"Recipe ingredient '{component['item_name']}' is inactive.")
            _consume_inventory_line_tx(
                conn,
                int(component["ingredient_item_id"]),
                need,
                "OUT_RECIPE",
                f"{reason} recipe: {component['item_name']}",
            )
        return
    _consume_inventory_line_tx(conn, int(item_id), qty, "OUT_SALE", reason)


def _consume_product_stock_tx(conn, product: dict, qty: float, reason: str) -> None:
    if not int(product.get("track_stock") or 0) or qty <= 0:
        return
    legacy_id = product.get("legacy_id")
    if str(product.get("legacy_source") or "") == "inventory" and legacy_id is not None:
        inventory_id = int(legacy_id)
        exists = conn.execute("SELECT 1 FROM inventory WHERE id=?", (inventory_id,)).fetchone()
        if not exists:
            raise ValueError(f"Inventory item {inventory_id} for product {product.get('id')} no longer exists.")
        _consume_inventory_tx(conn, inventory_id, qty, reason)
        remaining = conn.execute("SELECT stock_qty FROM inventory WHERE id=?", (inventory_id,)).fetchone()["stock_qty"]
        conn.execute(
            "UPDATE products SET stock_qty=?, updated_at=datetime('now','localtime') WHERE id=?",
            (float(remaining or 0), int(product["id"])),
        )
        return
    available = float(product.get("stock_qty") or 0)
    if not _allow_negative_stock() and available + 1e-9 < qty:
        raise ValueError(
            f"Insufficient stock for product '{product.get('name')}': {available:g} available, {qty:g} requested."
        )
    conn.execute(
        "UPDATE products SET stock_qty=stock_qty-?, updated_at=datetime('now','localtime') WHERE id=?",
        (qty, int(product["id"])),
    )


def _deduct_order_stock_tx(conn, order: dict) -> None:
    """Consume tracked stock for every order line exactly once (on settlement)."""
    order_id = int(order["id"])
    reason = f"WEB-ORDER #{order_id} {order.get('order_number') or ''}".strip()
    items = _select_dicts(conn, "SELECT product_id, quantity FROM order_items WHERE order_id=? ORDER BY id", (order_id,))
    for item in items:
        if item.get("product_id") in (None, ""):
            continue
        product = _product(conn, int(item["product_id"]))
        if not product:
            continue
        _consume_product_stock_tx(conn, product, float(item.get("quantity") or 0), reason)


def set_order_payment(
    order_id: int,
    method: str,
    amount: float | None = None,
    *,
    staff: str = "",
    currency: str = "",
    idempotency_key: str = "",
) -> dict:
    """Record an order payment, settling the order only when fully collected.

    Amounts are integer minor units in the order currency (``total_cents``);
    ``amount=None`` collects the outstanding balance. A payment that does not
    cover the order is stored as an explicit partial payment and leaves the
    order ``pending``; overpayment and cross-currency payment raise. Settling
    posts the order revenue (CHARGE), writes a payment row + PAYMENT ledger
    entry, and consumes tracked stock (FEFO batches for inventory-backed
    products) in one transaction. Retrying a settled order is a no-op, and a
    replayed idempotency key never double-posts.
    """
    from ..domain.money import from_minor_units, to_decimal, to_minor_units

    oid = int(order_id)
    clause, tenant_params = _tenant_visible_clause()
    with db.transaction() as conn:
        row = _select_one(
            conn,
            f"SELECT * FROM orders WHERE id=? AND {clause}",  # nosec B608 - clause is a constant
            (oid,) + tuple(tenant_params),
        )
        if not row:
            raise ValueError(f"order not found: {order_id}")
        status = str(row.get("order_status") or "pending")
        if status == "paid":
            return get_web_order(oid) or {}  # idempotent retry
        if status != "pending":
            raise ValueError(f"cannot record payment for an order in state {status!r}")
        order_currency = _row_currency(row)
        if currency:
            requested_currency = _normalize_currency(currency)
            if requested_currency != order_currency:
                raise ValueError(
                    f"payment currency {requested_currency!r} does not match order currency {order_currency!r}; "
                    "no implicit conversion is performed."
                )
        total_cents = _order_total_cents(row)
        collected_cents = _order_collected_cents(conn, row)
        remaining_cents = max(0, total_cents - collected_cents)
        if amount is None:
            amount_cents = remaining_cents
        else:
            amount_dec = to_decimal(amount, None)
            if amount_dec is None:
                raise ValueError("Invalid payment amount.")
            amount_cents = to_minor_units(amount_dec, order_currency)
        if amount_cents < 0:
            raise ValueError("Payment amount cannot be negative.")
        if amount_cents == 0:
            if remaining_cents > 0:
                raise ValueError("Payment amount must be positive.")
            # Zero-total order: nothing to collect, finalize without a payment row.
            conn.execute(
                f"UPDATE orders SET order_status='paid', paid_at=datetime('now','localtime'), "  # nosec B608 - clause is a constant
                f"updated_at=datetime('now','localtime') WHERE id=? AND order_status='pending' AND {clause}",
                (oid,) + tuple(tenant_params),
            )
            _post_order_charge_tx(conn, row, total_cents, order_currency, method)
            return get_web_order(oid) or {}
        if amount_cents > remaining_cents:
            raise ValueError(
                f"Payment of {from_minor_units(amount_cents, order_currency)} {order_currency} exceeds "
                f"the outstanding balance of {from_minor_units(remaining_cents, order_currency)} {order_currency}."
            )
        key = (idempotency_key or "").strip()
        if not key and amount_cents == remaining_cents:
            # Settle attempts are retry-safe by default; partial instalments
            # should pass an explicit idempotency_key when they may be retried.
            key = f"web-order-{oid}-settle"
        _payment_id, created = _service_helper("_record_payment_tx")(
            conn,
            None,
            from_minor_units(amount_cents, order_currency),
            str(method or "Cash"),
            notes=f"Web order {row.get('order_number') or oid} payment",
            payment_type="Order Payment",
            idempotency_key=key,
            reference=_order_payment_reference(oid),
            check_reservation=False,
            currency=order_currency,
            staff_name=str(staff or ""),
        )
        if not created:
            return get_web_order(oid) or {}
        new_collected_cents = collected_cents + amount_cents
        settles = new_collected_cents >= total_cents
        cur = conn.execute(
            f"""UPDATE orders
               SET payment_method=?, payment_amount=?, payment_currency=?, payment_staff=?,
                   order_status=CASE WHEN ? THEN 'paid' ELSE order_status END,
                   paid_at=CASE WHEN ? THEN datetime('now','localtime') ELSE paid_at END,
                   updated_at=datetime('now','localtime')
               WHERE id=? AND order_status='pending' AND {clause}""",  # nosec B608 - clause is a constant
            (
                str(method or "Cash"),
                float(from_minor_units(new_collected_cents, order_currency)),
                order_currency,
                str(staff or ""),
                1 if settles else 0,
                1 if settles else 0,
                oid,
            )
            + tuple(tenant_params),
        )
        if cur.rowcount != 1:
            raise ValueError("order changed while recording payment; retry")
        if settles:
            _post_order_charge_tx(conn, row, total_cents, order_currency, method)
            _deduct_order_stock_tx(conn, row)
    return get_web_order(oid) or {}


def order_stats() -> dict[str, Any]:
    """Order/payment reporting, kept per currency (never summed across them).

    Collected amounts come from recorded payments (including orders that were
    later cancelled), not from the current status, so paid-then-cancelled money
    is never silently dropped. Flat money fields are only provided when a
    single currency is in play; multi-currency installs read ``by_currency``.
    """
    from ..domain.money import format_money, from_minor_units, minor_unit_places

    conn = db.connect()
    clause, tenant_params = _tenant_visible_clause()
    rows = _select_dicts(
        conn,
        f"SELECT * FROM orders WHERE {clause} ORDER BY id",  # nosec B608 - clause is a constant
        tuple(tenant_params),
    )
    linked_by_reference = _linked_order_payments(conn)
    by_currency: dict[str, dict] = {}
    for row in rows:
        currency = _row_currency(row)
        status = str(row.get("order_status") or "pending")
        bucket = by_currency.setdefault(
            currency,
            {
                "currency": currency,
                "by_status": {},
                "order_count": 0,
                "orders_placed": 0,
                "pending_count": 0,
                "payments_collected_cents": 0,
            },
        )
        info = bucket["by_status"].setdefault(status, {"count": 0, "total_cents": 0})
        info["count"] += 1
        info["total_cents"] += _order_total_cents(row)
        bucket["order_count"] += 1
        bucket["orders_placed"] += 1
        if status == "pending":
            bucket["pending_count"] += 1
        bucket["payments_collected_cents"] += _order_collected_cents(conn, row, linked_by_reference)
    for bucket in by_currency.values():
        for info in bucket["by_status"].values():
            info["total"] = float(from_minor_units(info["total_cents"], bucket["currency"]))
        bucket["payments_collected"] = float(
            from_minor_units(bucket["payments_collected_cents"], bucket["currency"])
        )
        bucket["revenue"] = bucket["payments_collected"]

    currencies = sorted(by_currency)
    orders_placed = sum(bucket["orders_placed"] for bucket in by_currency.values())
    pending_count = sum(bucket["pending_count"] for bucket in by_currency.values())
    if len(currencies) == 1:
        bucket = by_currency[currencies[0]]
        by_status = bucket["by_status"]
        payments_collected_cents: int | None = bucket["payments_collected_cents"]
        payments_collected: Any = bucket["payments_collected"]
        revenue: Any = bucket["revenue"]
        mixed_currency = False
    elif not currencies:
        by_status = {}
        payments_collected_cents = 0
        payments_collected = 0.0
        revenue = 0.0
        mixed_currency = False
    else:
        # Counts are currency-independent; money stays in ``by_currency`` only.
        by_status = {}
        for bucket in by_currency.values():
            for status, info in bucket["by_status"].items():
                by_status.setdefault(status, {"count": 0})["count"] += info["count"]
        payments_collected_cents = None
        payments_collected = ", ".join(
            format_money(
                bucket["payments_collected"],
                currency,
                decimals=minor_unit_places(currency),
            )
            for currency, bucket in sorted(by_currency.items())
        )
        revenue = payments_collected
        mixed_currency = True
    return {
        "by_status": by_status,
        "by_currency": by_currency,
        "mixed_currency": mixed_currency,
        "currencies": currencies,
        "order_count": orders_placed,
        "orders_placed": orders_placed,
        "payments_collected_cents": payments_collected_cents,
        "payments_collected": payments_collected,
        "revenue": revenue,
        "pending_count": pending_count,
    }


def list_abandoned_orders(older_than_hours: int = 24, limit: int = 50) -> list[dict]:
    """Pending orders with a customer email that have not been reminded yet."""
    clause, tenant_params = _tenant_visible_clause()
    sql = (  # nosec B608 - clause is a constant
        "SELECT * FROM orders "
        "WHERE order_status='pending' AND customer_email != '' "
        "AND notified_abandoned_at IS NULL "
        "AND created_at <= datetime('now','localtime', ?) "
        f"AND {clause} "
        "ORDER BY id ASC LIMIT ?"
    )
    rows = _select_dicts(
        db.connect(),
        sql,
        tuple(tenant_params) + (f"-{max(1, int(older_than_hours))} hours", max(1, int(limit))),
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
    clause, tenant_params = _tenant_visible_clause()
    with db.transaction() as conn:
        cur = conn.execute(
            f"UPDATE orders SET notified_abandoned_at=datetime('now','localtime') "  # nosec B608 - clause is a constant
            f"WHERE id=? AND {clause}",
            (int(order_id),) + tuple(tenant_params),
        )
        return cur.rowcount > 0
