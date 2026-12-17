"""Shared POS-row enrichment helpers for web routes.

Single implementation used by both the POS/inventory page and the
reservation detail page (previously duplicated route-local copies).
Enrichment is presentation-only: batch trace fields are copied onto
plain dicts derived from the input rows (sqlite rows or dicts), and the
original row order/fields are preserved.
"""

from __future__ import annotations

import logging
from typing import Any

from app_core import barcodes
from app_core.commands import read_service

logger = logging.getLogger(__name__)


def expiry_warn_days() -> int:
    """Expiry warning window in days; falls back to 7 when unreadable."""
    try:
        return int(read_service("get_setting", "expiry_warn_days", "7") or 7)
    except Exception:
        logger.debug("pos_enrich: failed to read expiry_warn_days, using default", exc_info=True)
        return 7


def enrich_pos_rows(rows):
    """Attach batch trace fields (received/expiry/state) to POS rows when missing.

    Preserves the previous route-local behaviour exactly: rows are copied
    via ``dict(row)`` (sqlite3.Row and dict inputs both work), rows whose
    ``batch_id`` has no matching batch are returned unchanged (apart from
    the dict copy), and an existing ``lot_code`` key is never overwritten
    (``setdefault``) while the ``batch_*`` copies are always set.
    """
    rows = list(rows)
    out = []
    warn = expiry_warn_days()
    batch_ids = {r["batch_id"] for r in rows if r["batch_id"]}
    batch_map: dict[Any, dict[str, Any]] = {}
    for batch_id in batch_ids:
        try:
            b = read_service("get_inventory_batch", batch_id)
        except Exception:
            logger.debug("pos_enrich: failed to load batch %r, skipping enrichment", batch_id, exc_info=True)
            continue
        if not b:
            continue
        bd = dict(b)
        st, days = barcodes.expiry_status(bd.get("expiry_date"), warn)
        bd["expiry_state"] = st
        bd["days_to_expiry"] = days
        batch_map[bd["id"]] = bd
    for r in rows:
        d = dict(r)
        b = batch_map.get(d.get("batch_id"))
        if b:
            d.setdefault("lot_code", b.get("lot_code"))
            d["batch_lot_code"] = b.get("lot_code")
            d["batch_received_at"] = b.get("received_at")
            d["batch_expiry_date"] = b.get("expiry_date")
            d["batch_expiry_state"] = b.get("expiry_state")
            d["batch_days_to_expiry"] = b.get("days_to_expiry")
            d["batch_supplier"] = b.get("supplier")
        out.append(d)
    return out


def batch_trace(batch_id=None, lot_code=None):
    """Trace fields for one batch, by id (preferred) or by lot code.

    Delegates to the shared services (``get_inventory_batch`` /
    ``trace_barcode`` via ``read_service``) instead of route-local SQL.
    Return shape is unchanged from the previous ``_batch_trace`` helper:
    ``{}`` when neither identifier is given, ``{"lot_code": ...}`` when
    no batch is found, otherwise the ``batch_*`` trace dict.
    """
    if not batch_id and not lot_code:
        return {}
    d = None
    try:
        if batch_id:
            d = read_service("get_inventory_batch", int(batch_id))
        elif lot_code:
            code = str(lot_code).strip()
            result = read_service("trace_barcode", code, include_movements=False)
            if isinstance(result, dict) and result.get("type") == "batch":
                batch = result.get("batch")
                # trace_barcode also matches barcode_value/payloads; only a
                # lot_code match is a hit for this lot-code lookup (as before).
                try:
                    batch_dict = dict(batch) if batch else None
                except Exception:
                    batch_dict = None
                if batch_dict and str(batch_dict.get("lot_code") or "") == code:
                    d = batch_dict
    except Exception:
        d = None
    if not d:
        return {"lot_code": str(lot_code or "").strip()}
    d = dict(d)
    st, days = barcodes.expiry_status(d.get("expiry_date"), expiry_warn_days())
    return {
        "batch_id": d.get("id"),
        "lot_code": d.get("lot_code"),
        "batch_received_at": d.get("received_at"),
        "batch_expiry_date": d.get("expiry_date"),
        "batch_expiry_state": st,
        "batch_days_to_expiry": days,
        "batch_supplier": d.get("supplier"),
    }
