"""Unified order facade (issue #150, phases 1.2/2.1/2.2).

``create_order`` composes one order out of existing ``app_core.services``
delegates; it adds no schema and re-implements no business logic:

- ``reservation`` item -> ``services.create_reservation(...)``
- ``product`` item on a reservation -> ``services.add_pos_item(...)``
- ``product`` item with no reservation -> collected and committed as ONE
  atomic ``services.complete_walkin_sale(lines, method)`` at the end
- ``service`` item -> ``services.add_reservation_service(...)``
- ``activity`` item -> ``services.book_activity(...)``
- ``package`` item -> ``services.apply_package_to_reservation(...)``

Ordering rules:

- At most one ``reservation`` item per order, and it must be the FIRST item.
  It creates the reservation that subsequent items attach to (products after
  it become folio POS lines on the new reservation, never walk-in lines).
- ``service``/``activity``/``package`` items require a reservation target:
  either the ``reservation_id`` argument or a leading ``reservation`` item.
- ``product`` items attach to the reservation when one exists (argument or
  leading reservation item), otherwise they are walk-in lines.

Atomicity: all item kinds/refs are validated (read-only resolution) before
anything is written, but each delegate commits in its own transaction, so a
delegate failing mid-order may leave earlier lines committed. The walk-in
batch itself is atomic (single ``complete_walkin_sale`` transaction).

Password: only ``add_reservation_service`` accepts a ``password`` argument
among the delegates used here; ``create_order(password=...)`` is passed
through to it unchanged. The other delegates have no password parameter.

``total_estimate`` semantics (gross, i.e. tax-inclusive where known):

- ``reservation``: ``calculate_charge_tax("accommodation", rate * nights)``
  gross -- the same formula ``create_reservation`` posts. ``guests`` on the
  item is accepted/echoed but not persisted (``create_reservation`` has no
  such parameter).
- folio ``product``: the ``gross`` returned by ``add_pos_item``.
- walk-in ``product``: the ``total_gross`` of the single walk-in sale.
- ``service``: ``gross_amount`` of the created reservation-service row
  (read back via ``list_reservation_services``); falls back to qty * price.
- ``activity``: gross of the created POS row (qty * unit_price + tax_amount,
  read back via ``get_pos_items``); falls back to the ``"pos"`` tax calc.
- ``package``: ``total_gross`` of the applied reservation-package row (read
  back via ``list_reservation_packages``).

The total mixes amounts actually PAID (the walk-in sale, see ``payment_id``)
with amounts CHARGED to the reservation folio/balance (everything else);
it is the gross value of the whole order, not an amount due.

Canonical import: ``from app_core.services import orders`` (exported by the
services facade). This module is the order-composition facade for callers
that need to build one order out of several heterogeneous item kinds; the
existing single-purpose commands (``create_reservation``, ``add_pos_item``,
``book_activity``, ...) remain the primitives it delegates to.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

_ORDER_ITEM_KINDS = ("product", "service", "activity", "package", "reservation")
_DATE_FMT = "%Y-%m-%d"


def order_item_kinds() -> list[str]:
    """Return the item kinds accepted by :func:`create_order` (a fresh list)."""
    return list(_ORDER_ITEM_KINDS)


def _services():
    """Lazy facade import, mirroring sibling submodules (avoids init cycles)."""
    from app_core import services

    return services


def _row_to_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    try:
        return {k: row[k] for k in row.keys()}
    except Exception:
        return {}


def _first(item: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if item.get(key) is not None:
            return item[key]
    return default


def _is_missing(value: Any) -> bool:
    return value is None or value == "" or value == 0 or value == "0"


def _quantity(item: dict[str, Any], idx: int) -> int:
    raw = _first(item, "qty", "quantity", default=None)
    if raw is None or raw == "":
        return 1
    if isinstance(raw, float) and raw != int(raw):
        raise ValueError(f"items[{idx}]: qty must be a positive integer.")
    try:
        qty = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: qty must be a positive integer.")
    if qty <= 0:
        raise ValueError(f"items[{idx}]: qty must be a positive integer.")
    return qty


def _service_quantity(item: dict[str, Any], idx: int) -> float:
    raw = _first(item, "qty", "quantity", default=None)
    try:
        qty = float(raw or 1)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: qty must be a number greater than 0.")
    if qty <= 0:
        raise ValueError(f"items[{idx}]: qty must be a number greater than 0.")
    return qty


def _optional_price(item: dict[str, Any], idx: int, field: str = "price") -> float | None:
    raw = _first(item, "price", "unit_price", default=None)
    if raw is None or raw == "":
        return None
    try:
        price = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: {field} must be a number.")
    if price < 0:
        raise ValueError(f"items[{idx}]: {field} cannot be negative.")
    return round(price, 2)


def _resolve_product(svc: Any, item: dict[str, Any], idx: int) -> dict[str, Any]:
    inv: dict[str, Any] = {}
    inv_id: int | None = None
    batch_id = item.get("batch_id")
    lot_code = item.get("lot_code") or None
    inv_raw = _first(item, "inventory_item_id", "inv_id", "item_id", default=None)
    if not _is_missing(inv_raw):
        try:
            inv_id = int(inv_raw)
        except (TypeError, ValueError):
            raise ValueError(f"items[{idx}]: inventory_item_id must be a positive integer.")
        inv = _row_to_dict(svc.get_inventory_item(inv_id))
        if not inv:
            raise ValueError(f"items[{idx}]: inventory item #{inv_id} not found.")
    else:
        code = str(_first(item, "sku", "barcode", "code", default="") or "").strip()
        if code:
            resolved = svc.resolve_barcode(code)
            found = resolved.get("item") if isinstance(resolved, dict) else None
            if isinstance(found, dict) and found:
                inv = found
                raw_id = found.get("id") or found.get("item_id") or found.get("inventory_item_id")
                try:
                    inv_id = int(raw_id) if raw_id else None
                except (TypeError, ValueError):
                    inv_id = None
                if resolved.get("type") == "batch":
                    raw_batch = resolved.get("batch")
                    batch = raw_batch if isinstance(raw_batch, dict) else {}
                    if batch_id is None:
                        batch_id = batch.get("id")
                    lot_code = lot_code or batch.get("lot_code")
    desc = str(
        _first(item, "desc", "description", "item_name", "name", default="")
        or inv.get("item_name")
        or inv.get("name")
        or ""
    ).strip()
    if not desc:
        raise ValueError(
            f"items[{idx}]: product description is required (provide desc or an inventory_item_id/sku/barcode)."
        )
    price = _optional_price(item, idx)
    if price is None:
        if inv.get("selling_price") is None:
            raise ValueError(f"items[{idx}]: price is required when inventory selling_price cannot be inferred.")
        price = round(float(inv["selling_price"]), 2)
    return {
        "desc": desc,
        "qty": _quantity(item, idx),
        "price": price,
        "inv_id": inv_id,
        "batch_id": batch_id,
        "lot_code": lot_code,
    }


def _resolve_service(svc: Any, item: dict[str, Any], idx: int) -> dict[str, Any]:
    service_id: int | None = None
    catalog: dict[str, Any] = {}
    sid_raw = _first(item, "service_catalog_id", "service_id", default=None)
    name = str(_first(item, "name", "service_name", default="") or "").strip()
    description = str(item.get("description") or "").strip() or None
    price = _optional_price(item, idx)
    if not _is_missing(sid_raw):
        try:
            service_id = int(sid_raw)
        except (TypeError, ValueError):
            raise ValueError(f"items[{idx}]: service_catalog_id must be a positive integer.")
        catalog = _row_to_dict(svc.get_service_catalog_item(service_id))
        if not catalog:
            raise ValueError(f"items[{idx}]: service catalog item #{service_id} not found.")
    elif name:
        for row in svc.list_service_catalog(active_only=True) or []:
            candidate = _row_to_dict(row)
            if str(candidate.get("name") or "").strip().lower() == name.lower():
                catalog = candidate
                service_id = int(candidate["id"])
                break
    if service_id is None and not name and not description:
        raise ValueError(f"items[{idx}]: service item requires service_catalog_id or name.")
    if service_id is None and price is None:
        raise ValueError(f"items[{idx}]: price is required for custom service '{name or description}'.")
    catalog_price = round(float(catalog["unit_price"] or 0), 2) if catalog.get("unit_price") is not None else None
    return {
        "service_id": service_id,
        "description": description or name or None,
        "unit_price": price,
        "catalog_price": catalog_price,
        "quantity": _service_quantity(item, idx),
    }


def _validate_reservation_item(svc: Any, item: dict[str, Any], idx: int) -> dict[str, Any]:
    room_raw = _first(item, "room_id", default=None)
    if _is_missing(room_raw):
        raise ValueError(f"items[{idx}]: reservation item requires room_id.")
    try:
        room_id = int(room_raw)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: room_id must be a positive integer.")
    check_in = str(_first(item, "check_in", "check_in_date", default="") or "").strip()
    check_out = str(_first(item, "check_out", "check_out_date", default="") or "").strip()
    if not check_in or not check_out:
        raise ValueError(f"items[{idx}]: reservation item requires check_in and check_out (YYYY-MM-DD).")
    rate_raw = _first(item, "rate", "agreed_nightly_rate", "nightly_rate", default=None)
    if rate_raw is None or rate_raw == "":
        room = {}
        try:
            room = _row_to_dict(svc.get_room(room_id))
        except Exception:
            room = {}
        rate_raw = room.get("base_price")
    if rate_raw is None or rate_raw == "":
        raise ValueError(f"items[{idx}]: reservation item requires rate (or a room with base_price).")
    try:
        rate = float(rate_raw)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: rate must be a number.")
    if rate < 0:
        raise ValueError(f"items[{idx}]: rate cannot be negative.")
    deposit_raw = _first(item, "deposit", "deposit_amount", default=0)
    try:
        deposit = float(deposit_raw or 0)
    except (TypeError, ValueError):
        raise ValueError(f"items[{idx}]: deposit must be a number.")
    if deposit < 0:
        raise ValueError(f"items[{idx}]: deposit cannot be negative.")
    plan_raw = _first(item, "rate_plan_id", "plan_id", default=None)
    try:
        rate_plan_id = int(plan_raw) if not _is_missing(plan_raw) else None
    except (TypeError, ValueError):
        rate_plan_id = None
    return {
        "room_id": room_id,
        "check_in": check_in,
        "check_out": check_out,
        "rate": round(rate, 2),
        "deposit": round(deposit, 2),
        "rate_plan_id": rate_plan_id,
        "source": str(item.get("source") or "Direct"),
        "source_detail": str(item.get("source_detail") or ""),
        "market_segment": str(item.get("market_segment") or ""),
        "booking_notes": str(item.get("booking_notes") or ""),
        "notes": str(item.get("notes") or ""),
        "guest_name": str(_first(item, "guest_name", "name", default="") or "").strip(),
        "guests": item.get("guests"),
    }


def _prepare(svc: Any, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[int]]:
    prepared: list[dict[str, Any]] = []
    reservation_positions: list[int] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{idx}] must be an object/dict.")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in order_item_kinds():
            raise ValueError(
                f"Unknown order item kind: {item.get('kind')!r} (items[{idx}]). "
                f"Expected one of: {', '.join(order_item_kinds())}."
            )
        if kind == "reservation":
            reservation_positions.append(idx)
            prepared.append({"kind": kind, "reservation": _validate_reservation_item(svc, item, idx)})
        elif kind == "product":
            prepared.append({"kind": kind, "product": _resolve_product(svc, item, idx)})
        elif kind == "service":
            prepared.append(
                {"kind": kind, "service": _resolve_service(svc, item, idx), "notes": str(item.get("notes") or "")}
            )
        elif kind == "activity":
            aid_raw = _first(item, "activity_id", default=None)
            if _is_missing(aid_raw):
                raise ValueError(f"items[{idx}]: activity item requires activity_id.")
            try:
                activity_id = int(aid_raw)
            except (TypeError, ValueError):
                raise ValueError(f"items[{idx}]: activity_id must be a positive integer.")
            prepared.append(
                {
                    "kind": kind,
                    "activity_id": activity_id,
                    "quantity": _quantity(item, idx),
                    "scheduled_at": item.get("scheduled_at"),
                    "notes": str(item.get("notes") or ""),
                }
            )
        elif kind == "package":
            pid_raw = _first(item, "package_id", default=None)
            if _is_missing(pid_raw):
                raise ValueError(f"items[{idx}]: package item requires package_id.")
            try:
                package_id = int(pid_raw)
            except (TypeError, ValueError):
                raise ValueError(f"items[{idx}]: package_id must be a positive integer.")
            prepared.append({"kind": kind, "package_id": package_id, "notes": str(item.get("notes") or "")})
    return prepared, reservation_positions


def _pos_ids_from(result: Any) -> list[int]:
    if isinstance(result, dict):
        ids = result.get("pos_ids") or ([result["pos_id"]] if result.get("pos_id") else [])
        return [int(p) for p in ids if p]
    if isinstance(result, (int, float)) and result:
        return [int(result)]
    return []


def _pos_gross_from(result: Any, spec: dict[str, Any]) -> float:
    if isinstance(result, dict) and result.get("gross") is not None:
        return round(float(result["gross"]), 2)
    return round(float(spec["qty"]) * float(spec["price"]), 2)


def _service_gross(svc: Any, reservation_id: int, rsid: int, fallback: float) -> float:
    try:
        for row in svc.list_reservation_services(reservation_id) or []:
            entry = _row_to_dict(row)
            if int(entry.get("id") or 0) == int(rsid):
                return round(float(entry.get("gross_amount") or 0), 2)
    except Exception:
        pass
    return round(float(fallback or 0), 2)


def _activity_gross(svc: Any, reservation_id: int, pos_ids: list[int], unit_price: float, qty: int) -> float:
    try:
        wanted = {int(p) for p in pos_ids if p}
        for row in svc.get_pos_items(reservation_id) or []:
            entry = _row_to_dict(row)
            if int(entry.get("id") or 0) in wanted:
                return round(
                    float(entry.get("quantity") or qty) * float(entry.get("unit_price") or unit_price or 0)
                    + float(entry.get("tax_amount") or 0),
                    2,
                )
    except Exception:
        pass
    try:
        tax = svc.calculate_charge_tax("pos", round(float(unit_price or 0) * qty, 2), nights=0)
        return round(float(tax.get("gross") or 0), 2)
    except Exception:
        return round(float(unit_price or 0) * qty, 2)


def _package_gross(svc: Any, reservation_id: int, rpid: int) -> float:
    try:
        for row in svc.list_reservation_packages(reservation_id) or []:
            entry = _row_to_dict(row)
            if int(entry.get("id") or 0) == int(rpid):
                if entry.get("total_gross") is not None:
                    return round(float(entry["total_gross"]), 2)
                return round(
                    sum(float(line.get("gross_amount") or 0) for line in entry.get("lines") or []),
                    2,
                )
    except Exception:
        pass
    return 0.0


def _reservation_gross(svc: Any, rate: float, check_in: str, check_out: str) -> float:
    try:
        nights = max(1, (datetime.strptime(check_out, _DATE_FMT) - datetime.strptime(check_in, _DATE_FMT)).days)
    except Exception:
        nights = 1
    net = round(float(rate) * nights, 2)
    try:
        tax = svc.calculate_charge_tax("accommodation", net, nights)
        return round(float(tax.get("gross") or net), 2)
    except Exception:
        return net


def _assign_walkin_receipts(lines: list[dict[str, Any]], receipt_items: list[dict[str, Any]]) -> None:
    """Best-effort per-line attribution from the walk-in receipt rows (in order)."""
    remaining = list(receipt_items)
    for line in lines:
        if not line.get("walkin"):
            continue
        for pos, receipt in enumerate(remaining):
            if (
                str(receipt.get("desc") or "") == str(line.get("desc") or "")
                and float(receipt.get("qty") or 0) == float(line.get("qty") or 0)
                and round(float(receipt.get("price") or 0), 2) == round(float(line.get("price") or 0), 2)
            ):
                line["pos_ids"] = [receipt["pos_id"]] if receipt.get("pos_id") else []
                line["ref_id"] = receipt.get("pos_id")
                line["gross"] = round(float(receipt.get("gross") or 0), 2)
                del remaining[pos]
                break


def create_order(
    *,
    customer_name: str = "",
    customer_id: int | None = None,
    items: list[dict[str, Any]],
    reservation_id: int | None = None,
    method: str = "Cash",
    password: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Create one order by delegating each item to the existing services.

    Item shapes (``kind`` is required on every item):

    - ``product``: ``inventory_item_id`` (alias ``inv_id``/``item_id``) or
      ``sku``/``barcode``/``code``, optional ``qty`` (default 1) and
      ``price`` (defaults to the inventory ``selling_price``), optional
      ``desc``/``batch_id``/``lot_code``.
    - ``service``: ``service_catalog_id`` (alias ``service_id``) or ``name``,
      optional ``qty``/``quantity``, ``price``/``unit_price`` (defaults to the
      catalog price; required for name-only custom services), ``description``.
    - ``activity``: ``activity_id``, optional ``qty``, ``scheduled_at``, ``notes``.
    - ``package``: ``package_id``, optional ``notes``.
    - ``reservation``: ``room_id``, ``check_in``, ``check_out``, ``rate``
      (defaults to the room ``base_price``), optional ``guests`` (echoed, not
      persisted), ``guest_name``/``name``, ``source``, ``deposit``,
      ``rate_plan_id``. Must be the only reservation item and the first item.

    Returns ``{"ok", "reservation_id", "pos_ids", "payment_id", "lines",
    "total_estimate"}`` (plus ``receipt_items``/``receipt_path`` for walk-in
    orders). ``payment_id`` is ``None`` unless a walk-in sale was committed.
    Each entry in ``lines`` is ``{"kind", "ok": True, "ref_id", ...}`` with
    kind-specific ids (``pos_ids``, ``reservation_service_id``,
    ``reservation_package_id``) and its ``gross`` contribution when known.
    """
    svc = _services()
    if _is_missing(customer_id):
        customer_id = None
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list.")

    rid: int | None = None
    if not _is_missing(reservation_id):
        try:
            rid = int(reservation_id)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ValueError("reservation_id must be a positive integer.")
        if rid <= 0:
            raise ValueError("reservation_id must be a positive integer.")

    prepared, reservation_positions = _prepare(svc, items)
    if len(reservation_positions) > 1:
        raise ValueError("An order may contain at most one reservation item.")
    if reservation_positions and reservation_positions[0] != 0:
        raise ValueError(
            "The reservation item must be the first item in the order; subsequent items attach to the new reservation."
        )
    if reservation_positions and rid is not None:
        raise ValueError("Provide either reservation_id or a reservation item, not both.")
    if not reservation_positions:
        for entry in prepared:
            if entry["kind"] in ("service", "activity", "package") and rid is None:
                raise ValueError(
                    f"A '{entry['kind']}' item requires a reservation: "
                    "pass reservation_id or place a reservation item first."
                )

    lines: list[dict[str, Any]] = []
    pos_ids: list[int] = []
    payment_id: int | None = None
    total = 0.0
    walkin_lines: list[dict[str, Any]] = []
    walkin_result: dict[str, Any] | None = None

    for entry in prepared:
        kind = entry["kind"]
        if kind == "reservation":
            spec = entry["reservation"]
            guest_name = (spec["guest_name"] or str(customer_name or "")).strip()
            if not guest_name and customer_id is not None:
                try:
                    guest = _row_to_dict(svc.get_guest_by_id(customer_id))
                except Exception:
                    guest = {}
                guest_name = str(guest.get("name") or guest.get("canonical_name") or "").strip()
            if not guest_name:
                raise ValueError("customer_name is required to create a reservation.")
            booking_notes = spec["booking_notes"] or str(notes or "")
            rid = svc.create_reservation(
                guest_name=guest_name,
                source=spec["source"],
                room_id=spec["room_id"],
                rate_plan_id=spec["rate_plan_id"],
                agreed_nightly_rate=spec["rate"],
                ci=spec["check_in"],
                co=spec["check_out"],
                deposit_amount=spec["deposit"],
                guest_id=customer_id,
                source_detail=spec["source_detail"],
                market_segment=spec["market_segment"],
                booking_notes=booking_notes,
                notes=spec["notes"] or booking_notes or None,
            )
            gross = _reservation_gross(svc, spec["rate"], spec["check_in"], spec["check_out"])
            total += gross
            line: dict[str, Any] = {
                "kind": "reservation",
                "ok": True,
                "ref_id": rid,
                "reservation_id": rid,
                "room_id": spec["room_id"],
                "gross": gross,
            }
            if spec.get("guests") is not None:
                line["guests"] = spec["guests"]
            lines.append(line)
        elif kind == "product":
            spec = entry["product"]
            if rid is not None:
                result = svc.add_pos_item(
                    rid,
                    spec["desc"],
                    spec["qty"],
                    spec["price"],
                    inv_id=spec["inv_id"],
                    batch_id=spec["batch_id"],
                    lot_code=spec["lot_code"],
                )
                ids = _pos_ids_from(result)
                gross = _pos_gross_from(result, spec)
                pos_ids.extend(ids)
                total += gross
                lines.append(
                    {
                        "kind": "product",
                        "ok": True,
                        "ref_id": ids[0] if ids else None,
                        "pos_ids": ids,
                        "inventory_item_id": spec["inv_id"],
                        "desc": spec["desc"],
                        "qty": spec["qty"],
                        "price": spec["price"],
                        "gross": gross,
                    }
                )
            else:
                walkin_lines.append(
                    {
                        "desc": spec["desc"],
                        "qty": spec["qty"],
                        "price": spec["price"],
                        "inv_id": spec["inv_id"],
                        "batch_id": spec["batch_id"],
                        "lot_code": spec["lot_code"],
                    }
                )
                lines.append(
                    {
                        "kind": "product",
                        "ok": True,
                        "ref_id": None,
                        "pos_ids": [],
                        "inventory_item_id": spec["inv_id"],
                        "desc": spec["desc"],
                        "qty": spec["qty"],
                        "price": spec["price"],
                        "gross": None,
                        "walkin": True,
                    }
                )
        elif kind == "service":
            spec = entry["service"]
            rsid = svc.add_reservation_service(
                rid,
                service_id=spec["service_id"],
                description=spec["description"],
                quantity=spec["quantity"],
                unit_price=spec["unit_price"],
                notes=entry["notes"],
                password=password,
            )
            charged_price = spec["unit_price"] if spec["unit_price"] is not None else (spec["catalog_price"] or 0.0)
            assert rid is not None and rsid is not None
            gross = _service_gross(svc, int(rid), int(rsid), float(spec["quantity"]) * float(charged_price))
            total += gross
            lines.append(
                {
                    "kind": "service",
                    "ok": True,
                    "ref_id": rsid,
                    "reservation_service_id": rsid,
                    "service_id": spec["service_id"],
                    "quantity": spec["quantity"],
                    "unit_price": round(float(charged_price), 2),
                    "gross": gross,
                }
            )
        elif kind == "activity":
            assert rid is not None
            result = svc.book_activity(
                rid,
                entry["activity_id"],
                quantity=entry["quantity"],
                scheduled_at=entry["scheduled_at"],
                notes=entry["notes"],
            )
            ids = _pos_ids_from(result)
            unit_price = float(result.get("unit_price") or 0) if isinstance(result, dict) else 0.0
            gross = _activity_gross(svc, rid, ids, unit_price, entry["quantity"])
            pos_ids.extend(ids)
            total += gross
            lines.append(
                {
                    "kind": "activity",
                    "ok": True,
                    "ref_id": ids[0] if ids else None,
                    "pos_ids": ids,
                    "activity_id": entry["activity_id"],
                    "quantity": entry["quantity"],
                    "unit_price": round(unit_price, 2),
                    "gross": gross,
                }
            )
        elif kind == "package":
            assert rid is not None
            rpid = svc.apply_package_to_reservation(rid, entry["package_id"], notes=entry["notes"])
            if rpid is None:
                raise ValueError("package application returned no reservation-package id")
            gross = _package_gross(svc, rid, int(rpid))
            total += gross
            lines.append(
                {
                    "kind": "package",
                    "ok": True,
                    "ref_id": rpid,
                    "reservation_package_id": rpid,
                    "package_id": entry["package_id"],
                    "gross": gross,
                }
            )

    if walkin_lines:
        if not str(method or "").strip():
            raise ValueError("method is required for walk-in product items.")
        walkin_result = svc.complete_walkin_sale(walkin_lines, method, notes=str(notes or "")) or {}
        payment_id = walkin_result.get("payment_id")
        walkin_pos_ids = _pos_ids_from(walkin_result)
        pos_ids.extend(walkin_pos_ids)
        total += round(float(walkin_result.get("total_gross") or 0), 2)
        for line in lines:
            if line.get("walkin"):
                line["payment_id"] = payment_id
        _assign_walkin_receipts(lines, walkin_result.get("receipt_items") or [])

    result_out: dict[str, Any] = {
        "ok": True,
        "reservation_id": rid,
        "pos_ids": pos_ids,
        "payment_id": payment_id,
        "lines": lines,
        "total_estimate": round(total, 2),
    }
    if walkin_result is not None:
        result_out["receipt_items"] = walkin_result.get("receipt_items") or []
        result_out["receipt_path"] = walkin_result.get("receipt_path") or ""
        result_out["method"] = method
    return result_out
