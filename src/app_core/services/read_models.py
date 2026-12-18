"""Shared, read-only application queries used by web and assistant adapters."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .. import db


def _rows(rows: Any) -> list[dict[str, Any]]:
    return [dict(row) for row in (rows or [])]


def _iso_today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _status_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.split(",")
    else:
        try:
            parts = list(value)
        except TypeError:
            parts = [value]
    return [str(p).strip() for p in parts if str(p).strip()]


def search_reservations(
    query: str = "",
    *,
    reservation_id: int | None = None,
    status: str = "",
    statuses: Any = None,
    exclude_statuses: Any = None,
    source: str = "",
    market_segment: str = "",
    start: str = "",
    end: str = "",
    limit: int = 30,
    offset: int = 0,
    include_deleted: bool = False,
    order: str = "id_desc",
) -> dict[str, Any]:
    """Shared reservation search; presentation/ordering choices are explicit."""
    q = (query or "").strip()
    source = (source or "").strip()
    market_segment = (market_segment or "").strip()
    status = (status or "").strip()
    statuses = _status_list(statuses)
    exclude_statuses = _status_list(exclude_statuses)
    limit = max(1, min(int(limit or 30), 200))
    offset = max(0, int(offset or 0))
    where = ["1=1"]
    params: list[Any] = []
    if not include_deleted:
        where.append("r.status NOT IN ('Deleted')")
    if reservation_id is not None:
        where.append("r.id = ?")
        params.append(int(reservation_id))
    if statuses:
        where.append(f"r.status IN ({','.join('?' * len(statuses))})")
        params.extend(statuses)
    if exclude_statuses:
        where.append(f"r.status NOT IN ({','.join('?' * len(exclude_statuses))})")
        params.extend(exclude_statuses)
    if q:
        like = f"%{q}%"
        where.append(
            "(r.guest_name LIKE ? OR CAST(r.id AS TEXT) LIKE ? OR COALESCE(r.source,'') LIKE ? "
            "OR COALESCE(r.source_detail,'') LIKE ? OR COALESCE(r.market_segment,'') LIKE ? OR COALESCE(rm.room_number,'') LIKE ?)"
        )
        params.extend([like] * 6)
    if status:
        where.append("r.status = ?")
        params.append(status)
    if source:
        where.append("COALESCE(r.source,'') LIKE ?")
        params.append(f"%{source}%")
    if market_segment:
        where.append("COALESCE(r.market_segment,'') LIKE ?")
        params.append(f"%{market_segment}%")
    if start:
        where.append("date(r.check_in_date) >= date(?)")
        params.append(start)
    if end:
        where.append("date(r.check_out_date) <= date(?)")
        params.append(end)
    orders = {
        "id_desc": "r.id DESC",
        "id_asc": "r.id ASC",
        "check_in_desc": "r.check_in_date DESC, r.id DESC",
        "check_in_asc": "r.check_in_date ASC, r.id ASC",
    }
    order_sql = orders.get(order, orders["id_desc"])
    sql = f"""
        SELECT r.id, r.guest_name, r.status, r.check_in_date, r.check_out_date, r.agreed_nightly_rate,
               r.source, COALESCE(r.source_detail,'') AS source_detail,
               COALESCE(r.market_segment,'') AS market_segment, r.created_at,
               rm.room_number, rm.room_type, rp.name AS rate_plan_name, r.*
        FROM reservations r
        LEFT JOIN rooms rm ON r.room_id = rm.id
        LEFT JOIN rate_plans rp ON r.rate_plan_id = rp.id
        WHERE {" AND ".join(where)}
        ORDER BY {order_sql}
        LIMIT ? OFFSET ?
    """
    params.extend([limit, offset])
    rows = _rows(db.connect().execute(sql, tuple(params)).fetchall())
    return {
        "reservations": rows,
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "filters": {
            "query": q,
            "status": status,
            "statuses": statuses,
            "exclude_statuses": exclude_statuses,
            "source": source,
            "market_segment": market_segment,
            "start": start,
            "end": end,
            "reservation_id": reservation_id,
            "include_deleted": include_deleted,
            "order": order,
        },
    }


def get_pos_items_for_reservation(reservation_id: int) -> list[dict[str, Any]]:
    """POS folio rows (incl. voided) for a reservation detail view, newest first.

    Joined with inventory/activity display names; presentation read used by the
    reservations web route instead of route-local SQL.
    """
    rows = db.connect().execute(
        """SELECT p.*, i.item_name AS inventory_item_name, i.track_batches, a.name AS activity_name
           FROM pos_tabs p
           LEFT JOIN inventory i ON i.id = p.inventory_item_id
           LEFT JOIN activities a ON a.id = p.activity_id
           WHERE p.reservation_id=? ORDER BY p.id DESC""",
        (int(reservation_id),),
    ).fetchall()
    return _rows(rows)


_BUSINESS_TYPE_LABELS = {
    "hotel": "hotel / lodging",
    "camp": "camp / outdoor stays",
    "retail": "retail shop",
    "fnb": "food & beverage",
    "services": "professional services",
    "rental": "equipment / space rental",
    "experiences": "tours & experiences",
    "mixed": "mixed business",
}


def _derive_business_type(type_counts: dict[str, int]) -> str:
    present = {t for t, n in (type_counts or {}).items() if n}
    has_lodging = bool(present & {"room", "reservable"})
    has_goods = "product" in present
    has_services = "service" in present
    has_experiences = "activity" in present
    has_packages = bool(present & {"package", "bundle"})
    kinds = sum([has_lodging, has_goods, has_services, has_experiences, has_packages])
    if kinds > 1:
        return "mixed"
    if has_lodging:
        return "hotel"
    if has_goods:
        return "retail"
    if has_services:
        return "services"
    if has_experiences:
        return "experiences"
    return "mixed"


def get_business_profile() -> dict[str, Any]:
    """Allowlisted business profile for the assistant/storefront (never secrets).

    Combines the explicit ``business_type`` setting (``auto`` = infer from the
    unified product catalog) with property identity, currency, contact and
    operational hours. Deliberately built from an allowlist: settings like API
    keys are never included.
    """
    from app_core import services
    from app_core.services import products as _products

    def _s(key: str, default: str = "") -> str:
        try:
            return str(services.get_setting(key, default) or default)
        except Exception:
            return default

    try:
        type_counts = _products.product_type_counts()
    except Exception:
        type_counts = {}
    derived = _derive_business_type(type_counts)
    explicit = _s("business_type", "auto").strip().lower()
    business_type = explicit if explicit not in ("", "auto") else derived
    try:
        display_name = services.get_app_display_name()
    except Exception:
        display_name = _s("property_name", "My Property")
    return {
        "business_type": business_type,
        "business_type_label": _BUSINESS_TYPE_LABELS.get(business_type, business_type),
        "business_type_source": "setting" if explicit not in ("", "auto") else "derived_from_catalog",
        "name": _s("property_name") or display_name,
        "display_name": display_name,
        "tagline": _s("app_tagline"),
        "currency": _s("currency", "EGP") or "EGP",
        "contact": {
            "address": _s("property_address"),
            "phone": _s("property_phone"),
            "email": _s("property_email"),
            "whatsapp": _s("whatsapp_number"),
        },
        "operations": {
            "check_in": _s("checkin_time", "14:00") or "14:00",
            "check_out": _s("checkout_time", "12:00") or "12:00",
        },
        "product_types": type_counts,
    }


def get_property_stats() -> dict[str, Any]:
    conn = db.connect()
    guests_total = conn.execute("SELECT COUNT(*) AS n FROM guests").fetchone()["n"]
    rooms_total = conn.execute("SELECT COUNT(*) AS n FROM rooms").fetchone()["n"]
    reservation_rows = conn.execute("SELECT status, COUNT(*) AS n FROM reservations GROUP BY status").fetchall()
    reservations_by_status = {row["status"]: row["n"] for row in reservation_rows}
    today = _iso_today()
    arrivals_today = conn.execute(
        "SELECT COUNT(*) AS n FROM reservations WHERE check_in_date=? AND status IN ('Reserved','Checked In')", (today,)
    ).fetchone()["n"]
    departures_today = conn.execute(
        "SELECT COUNT(*) AS n FROM reservations WHERE check_out_date=? AND status IN ('Reserved','Checked In')",
        (today,),
    ).fetchone()["n"]
    return {
        "stats": {
            "guests_total": guests_total,
            "rooms_total": rooms_total,
            "reservations_by_status": reservations_by_status,
            "reservations_total": sum(reservations_by_status.values()),
            "in_house": reservations_by_status.get("Checked In", 0),
            "arrivals_today": arrivals_today,
            "departures_today": departures_today,
        },
        "as_of": today,
    }


def get_housekeeping_summary() -> dict[str, Any]:
    rows = (
        db.connect()
        .execute("SELECT housekeeping_status, COUNT(*) AS n FROM rooms GROUP BY housekeeping_status")
        .fetchall()
    )
    by_status = {row["housekeeping_status"]: row["n"] for row in rows}
    return {"summary": {"by_status": by_status, "total_rooms": sum(by_status.values())}}


def get_today_ops(day: str | None = None) -> dict[str, Any]:
    from app_core import services

    day = day or _iso_today()
    try:
        ops = services.get_front_desk_ops(day)
    except Exception:
        ops = None
    daily_ops = None
    try:
        daily_ops = services.report_daily_ops(day)
    except Exception:
        daily_ops = None
    fd = (ops or {}).get("summary")
    if fd is None:
        try:
            fd = services.get_front_desk_summary()
        except Exception:
            fd = None
    try:
        hk = get_housekeeping_summary().get("summary")
    except Exception:
        hk = None
    return {"date": day, "daily_ops": daily_ops, "ops": ops, "front_desk": fd, "housekeeping": hk}


def get_outstanding_balances(limit: int = 50) -> dict[str, Any]:
    """Canonical outstanding-balance query shared by app and assistant."""
    from app_core import services

    conn = db.connect()
    rows = conn.execute(
        """SELECT r.id, r.guest_name, r.status, r.check_in_date, r.check_out_date, r.room_id, rm.room_number
           FROM reservations r LEFT JOIN rooms rm ON r.room_id=rm.id
           WHERE r.status IN ('Reserved','Checked In','Checked Out') ORDER BY r.check_out_date DESC, r.id DESC"""
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        try:
            balance = float(services.calculate_guest_balance(row["id"]) or 0)
        except Exception:
            # Do not silently turn a balance calculation failure into zero; skip it.
            continue
        if balance > 0.009:
            due = round(balance, 2)
            items.append(
                {
                    "reservation_id": row["id"],
                    "guest_name": row["guest_name"],
                    "room": row["room_number"],
                    "status": row["status"],
                    "check_in": row["check_in_date"],
                    "check_out": row["check_out_date"],
                    "balance_due": due,
                    "outstanding": due,
                }
            )
    items.sort(key=lambda item: item["balance_due"], reverse=True)
    total = round(sum(item["balance_due"] for item in items), 2)
    count = len(items)
    returned = items[: max(1, int(limit or 50))]
    return {
        "outstanding": returned,
        "count": count,
        "returned_count": len(returned),
        "total_due": total,
        "total_outstanding": total,
    }


def get_payments_summary(start: str, end: str) -> dict[str, Any]:
    conn = db.connect()
    rows = conn.execute(
        """SELECT method, COUNT(*) AS n, SUM(amount) AS total FROM payments
           WHERE voided_at IS NULL AND date(at) >= ? AND date(at) <= ?
           GROUP BY method ORDER BY total DESC""",
        (start, end),
    ).fetchall()
    by_method = [
        {"method": row["method"] or "Unknown", "count": row["n"], "total": round(float(row["total"] or 0), 2)}
        for row in rows
    ]
    walkin_row = conn.execute(
        """SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS total FROM payments
           WHERE voided_at IS NULL AND reservation_id IS NULL AND date(at) >= ? AND date(at) <= ?""",
        (start, end),
    ).fetchone()
    walkin = (
        {"count": int(walkin_row["n"] or 0), "total": round(float(walkin_row["total"] or 0), 2)}
        if walkin_row
        else {"count": 0, "total": 0.0}
    )
    return {
        "start": start,
        "end": end,
        "by_method": by_method,
        "total": round(sum(item["total"] for item in by_method), 2),
        "walkin_payments": walkin,
    }


def get_top_selling_items(start: str, end: str, limit: int = 10) -> dict[str, Any]:
    limit = max(1, int(limit or 10))
    rows = (
        db.connect()
        .execute(
            """SELECT item_description, SUM(quantity) AS qty_sold,
                  SUM((unit_price * quantity) + COALESCE(tax_amount,0)) AS gross, COUNT(*) AS lines
           FROM pos_tabs
           WHERE voided_at IS NULL AND date(created_at) >= ? AND date(created_at) <= ?
           GROUP BY item_description ORDER BY qty_sold DESC, gross DESC LIMIT ?""",
            (start, end, limit),
        )
        .fetchall()
    )
    items = [
        {
            "item": row["item_description"],
            "qty_sold": row["qty_sold"],
            "gross": round(row["gross"] or 0, 2),
            "lines": row["lines"],
        }
        for row in rows
    ]
    return {"start": start, "end": end, "top_items": items}


def get_expenses_summary(start: str, end: str) -> dict[str, Any]:
    rows = (
        db.connect()
        .execute(
            """SELECT c.category_name, COUNT(*) AS n, SUM(e.net_amount) AS net, SUM(e.vat_amount) AS vat,
                  SUM(e.net_amount + e.vat_amount) AS total
           FROM operational_expenses e JOIN expense_categories c ON e.category_id=c.id
           WHERE e.voided_at IS NULL AND date(e.at) >= ? AND date(e.at) <= ?
           GROUP BY c.category_name ORDER BY total DESC""",
            (start, end),
        )
        .fetchall()
    )
    categories = [
        {
            "category": row["category_name"],
            "count": row["n"],
            "net": round(row["net"] or 0, 2),
            "vat": round(row["vat"] or 0, 2),
            "total": round(row["total"] or 0, 2),
        }
        for row in rows
    ]
    return {
        "start": start,
        "end": end,
        "by_category": categories,
        "total": round(sum(x["total"] for x in categories), 2),
    }


def get_sales_breakdown(start: str, end: str) -> dict[str, Any]:
    conn = db.connect()
    by_item = conn.execute(
        """SELECT item_description, SUM(quantity) AS qty, SUM((unit_price*quantity)+COALESCE(tax_amount,0)) AS gross
           FROM pos_tabs WHERE voided_at IS NULL AND date(created_at)>=? AND date(created_at)<=?
           GROUP BY item_description ORDER BY gross DESC LIMIT 20""",
        (start, end),
    ).fetchall()
    payments = conn.execute(
        """SELECT method, COUNT(*) AS n, SUM(amount) AS total FROM payments
           WHERE voided_at IS NULL AND date(at)>=? AND date(at)<=? GROUP BY method ORDER BY total DESC""",
        (start, end),
    ).fetchall()
    sources = conn.execute(
        """SELECT source, COUNT(*) AS n FROM reservations
           WHERE status NOT IN ('Deleted') AND date(created_at)>=? AND date(created_at)<=?
           GROUP BY source ORDER BY n DESC""",
        (start, end),
    ).fetchall()
    return {
        "start": start,
        "end": end,
        "pos_by_item": [
            {"item": r["item_description"], "qty": r["qty"], "gross": round(r["gross"] or 0, 2)} for r in by_item
        ],
        "payments_by_method": [
            {"method": r["method"], "count": r["n"], "total": round(r["total"] or 0, 2)} for r in payments
        ],
        "reservations_by_source": [{"source": r["source"], "count": r["n"]} for r in sources],
    }


def get_reservation_pipeline() -> dict[str, Any]:
    conn = db.connect()
    rows = conn.execute("SELECT status, COUNT(*) AS n FROM reservations GROUP BY status").fetchall()
    by_status = {row["status"]: row["n"] for row in rows}
    today = _iso_today()
    soon = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
    upcoming = conn.execute(
        """SELECT r.id, r.guest_name, rm.room_number, r.check_in_date, r.check_out_date, r.status
           FROM reservations r LEFT JOIN rooms rm ON r.room_id=rm.id
           WHERE r.status='Reserved' AND r.check_in_date>=? AND r.check_in_date<=?
           ORDER BY r.check_in_date LIMIT 20""",
        (today, soon),
    ).fetchall()
    return {"by_status": by_status, "upcoming_arrivals_7d": _rows(upcoming)}


def get_walkin_sales_summary(limit_pos: int = 30, limit_payments: int = 20) -> dict[str, Any]:
    from app_core import services

    limit_pos = max(1, min(int(limit_pos or 30), 100))
    limit_payments = max(1, min(int(limit_payments or 20), 100))
    pos_rows = services.list_walkin_pos(limit=limit_pos) or []
    payment_rows = services.list_walkin_payments(limit=limit_payments) or []
    pos_items: list[dict[str, Any]] = []
    gross_total = 0.0
    qty_total = 0.0
    for row in pos_rows:
        data = dict(row) if hasattr(row, "keys") else row
        qty = float(data.get("quantity") or 0)
        unit = float(data.get("unit_price") or 0)
        tax = float(data.get("tax_amount") or 0)
        gross = unit * qty + tax
        gross_total += gross
        qty_total += qty
        pos_items.append(
            {
                "id": data.get("id"),
                "created_at": data.get("created_at"),
                "item_description": data.get("item_description"),
                "quantity": qty,
                "unit_price": unit,
                "gross": round(gross, 2),
                "lot_code": data.get("lot_code"),
            }
        )
    payments: list[dict[str, Any]] = []
    paid_total = 0.0
    for row in payment_rows:
        data = dict(row) if hasattr(row, "keys") else row
        amount = float(data.get("amount") or 0)
        if not data.get("voided_at"):
            paid_total += amount
        payments.append(
            {
                "id": data.get("id"),
                "at": data.get("at"),
                "amount": round(amount, 2),
                "method": data.get("method"),
                "payment_type": data.get("payment_type"),
                "notes": data.get("notes"),
                "voided_at": data.get("voided_at"),
            }
        )
    return {
        "walkin_pos": pos_items,
        "walkin_pos_count": len(pos_items),
        "walkin_pos_gross_total": round(gross_total, 2),
        "walkin_pos_qty_total": round(qty_total, 2),
        "walkin_payments": payments,
        "walkin_payments_count": len(payments),
        "walkin_payments_total": round(paid_total, 2),
        "note": "Walk-in POS/sales are not linked to room reservations and work for product/meal sales.",
    }


def trace_barcode(code: str, *, include_movements: bool = True, movement_limit: int = 20) -> dict[str, Any]:
    from app_core import services

    code = (code or "").strip()
    if not code:
        raise ValueError("Provide a barcode/SKU/lot code to trace.")
    result = dict(services.resolve_barcode(code))
    if include_movements and result.get("type") == "batch" and result.get("batch"):
        batch_id = (result.get("batch") or {}).get("id")
        if batch_id:
            try:
                rows = (
                    db.connect()
                    .execute(
                        "SELECT at, change_type, quantity, reference, unit_cost, balance_after FROM inventory_logs WHERE batch_id=? ORDER BY id DESC LIMIT ?",
                        (batch_id, max(1, int(movement_limit))),
                    )
                    .fetchall()
                )
                result["batch_movements"] = _rows(rows)
            except Exception:
                # Movement enrichment is best-effort; barcode resolution remains valid.
                pass
    return result


def list_rate_plans(include_usage: bool = False) -> dict[str, Any]:
    from app_core import services

    plans: list[dict[str, Any]] = []
    for plan in services.get_all_rate_plans() or []:
        data = {key: plan[key] for key in plan.keys()}
        if include_usage:
            try:
                data["reservations_using_plan"] = services.count_reservations_using_plan(plan["id"])
            except Exception:
                data["reservations_using_plan"] = None
        plans.append(data)
    return {"rate_plans": plans, "count": len(plans)}
