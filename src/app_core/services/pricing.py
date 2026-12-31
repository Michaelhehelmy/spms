"""Generic pricing rules (issue #150 phase 1.4).

Replaces nightly-only rate plans with a provider-neutral rule engine stored in
``pricing_rules``. Legacy rate plans remain authoritative for reservations;
this engine prices catalog products (retail, services, activities, packages,
rooms) through the same rule types:

- ``fixed``: one price regardless of quantity/duration.
- ``per_unit``: quantity tiers (``{"tiers": [{"min_qty": 1, "price": 10}, ...]}``).
- ``time_based``: hourly/daily/nightly price × duration
  (``{"unit": "nightly", "price_per_unit": 50}``).
- ``dynamic``: parameter-driven multipliers
  (``{"multiplier": 1.2, "peak_dates": ["2026-12-25"], "peak_multiplier": 1.5}``).

Rules are additive; the first matching active, time-valid rule (priority ASC,
id ASC) wins, else the product ``base_price`` applies. All writes are
transactional and tenant-stamped like every other service.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from .. import db

PRICING_RULE_TYPES = ("fixed", "per_unit", "time_based", "dynamic")


def _tenant_id() -> str:
    try:
        from ..tenant import get_current_tenant_id

        return get_current_tenant_id() or "local-default"
    except Exception:
        return "local-default"


def _tenant_scope() -> str | None:
    """Tenant for pricing-rule reads/writes, or ``None`` when unresolved.

    Fails closed: callers must return no rows / do nothing when this is
    ``None`` instead of querying every tenant's rules. Rows stamped before
    tenancy (NULL/empty ``tenant_id``) are treated as 'local-default'.
    """
    try:
        from ..tenant import get_current_tenant_id

        tenant = str(get_current_tenant_id() or "").strip()
    except Exception:
        return None
    return tenant or None


_TENANT_ROW = "COALESCE(NULLIF(tenant_id, ''), 'local-default')=?"


def _select_dicts(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [{k: row[k] for k in row.keys()} for row in conn.execute(sql, params).fetchall()]


def _select_one(conn, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def apply_pricing_schema(conn) -> None:
    """Create the additive pricing rules table (idempotent)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pricing_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL DEFAULT 'local-default',
            name TEXT NOT NULL DEFAULT '',
            product_id INTEGER,
            product_type TEXT,
            rule_type TEXT NOT NULL DEFAULT 'fixed',
            price REAL,
            params_json TEXT NOT NULL DEFAULT '{}',
            priority INTEGER NOT NULL DEFAULT 100,
            active INTEGER NOT NULL DEFAULT 1,
            starts_at TEXT,
            ends_at TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pricing_rules_product ON pricing_rules(product_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pricing_rules_type ON pricing_rules(product_type)")


def _parse_params(raw: Any) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def add_pricing_rule(
    name: str,
    rule_type: str,
    *,
    product_id: int | None = None,
    product_type: str | None = None,
    price: float | None = None,
    params: dict | None = None,
    priority: int = 100,
    starts_at: str | None = None,
    ends_at: str | None = None,
) -> int:
    rule_type = str(rule_type or "").strip().lower()
    if rule_type not in PRICING_RULE_TYPES:
        raise ValueError(f"unknown pricing rule type: {rule_type!r} (expected one of {PRICING_RULE_TYPES})")
    if product_id is None and not product_type:
        raise ValueError("pricing rule needs a product_id or product_type target")
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO pricing_rules
               (tenant_id, name, product_id, product_type, rule_type, price, params_json,
                priority, active, starts_at, ends_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                _tenant_id(),
                str(name or "").strip(),
                int(product_id) if product_id is not None else None,
                str(product_type).strip() if product_type else None,
                rule_type,
                float(price) if price is not None else None,
                json.dumps(params or {}, sort_keys=True),
                int(priority),
                starts_at or None,
                ends_at or None,
            ),
        )
        return int(cur.lastrowid or 0)


def list_pricing_rules(product_id: int | None = None, *, active_only: bool = True) -> list[dict]:
    tenant = _tenant_scope()
    if tenant is None:
        return []
    conn = db.connect()
    clauses = [_TENANT_ROW]
    params: list[Any] = [tenant]
    if product_id is not None:
        clauses.append("(product_id=? OR product_id IS NULL)")
        params.append(int(product_id))
    if active_only:
        clauses.append("active=1")
    where = f"WHERE {' AND '.join(clauses)}"
    rows = _select_dicts(conn, f"SELECT * FROM pricing_rules {where} ORDER BY priority ASC, id ASC", tuple(params))
    for row in rows:
        row["params"] = _parse_params(row.get("params_json"))
    return rows


def get_pricing_rule(rule_id: int) -> dict | None:
    tenant = _tenant_scope()
    if tenant is None:
        return None
    row = _select_one(
        db.connect(),
        f"SELECT * FROM pricing_rules WHERE id=? AND {_TENANT_ROW}",
        (int(rule_id), tenant),
    )
    if row:
        row["params"] = _parse_params(row.get("params_json"))
    return row


def set_pricing_rule_active(rule_id: int, active: bool) -> bool:
    tenant = _tenant_scope()
    if tenant is None:
        return False
    with db.transaction() as conn:
        sql = f"UPDATE pricing_rules SET active=? WHERE id=? AND {_TENANT_ROW}"
        cur = conn.execute(sql, (1 if active else 0, int(rule_id), tenant))
        return cur.rowcount > 0


def delete_pricing_rule(rule_id: int) -> bool:
    tenant = _tenant_scope()
    if tenant is None:
        return False
    with db.transaction() as conn:
        sql = f"DELETE FROM pricing_rules WHERE id=? AND {_TENANT_ROW}"
        cur = conn.execute(sql, (int(rule_id), tenant))
        return cur.rowcount > 0


def _rule_matches(rule: dict, product: dict, at: datetime) -> bool:
    if rule.get("product_id") is not None and int(rule["product_id"]) != int(product.get("id") or 0):
        return False
    if rule.get("product_type") and str(rule["product_type"]) != str(product.get("type") or ""):
        return False
    day = at.date()
    for bound, is_end in ((rule.get("starts_at"), False), (rule.get("ends_at"), True)):
        if not bound:
            continue
        try:
            bound_day = date.fromisoformat(str(bound)[:10])
        except ValueError:
            continue
        if is_end and day > bound_day:
            return False
        if not is_end and day < bound_day:
            return False
    return True


def _apply_rule(rule: dict, product: dict, qty: int, at: datetime, context: dict) -> float:
    kind = str(rule.get("rule_type") or "").lower()
    params = rule.get("params") or {}
    base = float(product.get("base_price") or 0)
    if kind == "fixed":
        rule_price = rule.get("price")
        return float(rule_price if rule_price is not None else base)
    if kind == "per_unit":
        tiers = params.get("tiers") or []
        best: float | None = None
        best_min = -1
        for tier in tiers if isinstance(tiers, list) else []:
            try:
                min_qty = int(tier.get("min_qty") or 0)
                price = float(tier.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if qty >= min_qty and min_qty >= best_min:
                best, best_min = price, min_qty
        if best is not None:
            return best
        tier_fallback = rule.get("price")
        return float(tier_fallback if tier_fallback is not None else base)
    if kind == "time_based":
        try:
            per_unit = float(params.get("price_per_unit", rule.get("price") or base))
        except (TypeError, ValueError):
            per_unit = base
        try:
            duration = float(context.get("duration") or 1)
        except (TypeError, ValueError):
            duration = 1
        return per_unit * max(duration, 0)
    if kind == "dynamic":
        try:
            multiplier = float(params.get("multiplier", 1.0))
        except (TypeError, ValueError):
            multiplier = 1.0
        peak_dates = params.get("peak_dates") or []
        today = at.date().isoformat()
        if today in {str(d)[:10] for d in peak_dates}:
            try:
                multiplier = float(params.get("peak_multiplier", multiplier))
            except (TypeError, ValueError):
                pass
        return base * multiplier
    return base


def resolve_price(
    product: dict, qty: int = 1, at: datetime | None = None, context: dict | None = None
) -> dict:
    """Resolve the unit price for one product via pricing rules.

    Returns ``{"unit_price", "quantity", "subtotal", "rule_id", "rule_type",
    "currency"}``; the product ``base_price`` is the fallback.
    """
    moment = at or datetime.now()
    quantity = max(1, int(qty or 1))
    ctx = dict(context or {})
    base = float(product.get("base_price") or 0)
    chosen: dict | None = None
    for rule in list_pricing_rules(product.get("id")):
        if _rule_matches(rule, product, moment):
            chosen = rule
            break
    unit = _apply_rule(chosen, product, quantity, moment, ctx) if chosen else base
    from ..domain.money import quantize_money
    from ..domain.tax import line_totals

    unit_price = quantize_money(unit)
    subtotal = line_totals(quantity, unit_price)["subtotal"]
    return {
        "unit_price": float(unit_price),
        "quantity": quantity,
        "subtotal": float(subtotal),
        "rule_id": chosen.get("id") if chosen else None,
        "rule_type": chosen.get("rule_type") if chosen else "base_price",
        "currency": product.get("currency") or "",
        "context": ctx,
    }


def quote_product_price(product_id: int, qty: int = 1, at: datetime | None = None, context: dict | None = None) -> dict:
    """Resolve a price for a catalog product id (raises for unknown products)."""
    row = _select_one(db.connect(), "SELECT * FROM products WHERE id=?", (int(product_id),))
    if not row:
        raise ValueError(f"unknown product: {product_id!r}")
    out = resolve_price(row, qty=qty, at=at, context=context)
    out["product_id"] = int(product_id)
    out["product_name"] = row.get("name")
    return out
