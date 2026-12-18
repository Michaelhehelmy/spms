"""Barcode/label helpers: lot codes, payloads, resolution, and simple label rendering.

Local-first, no external dependencies (Tier 0). Designed to be portable and to
integrate with existing printer/raw-socket output paths.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

DATE_FMT = "%Y-%m-%d"
ALLOWED_BARCODE_TYPES = {"code128", "qr", "zpl", "escpos", "text", "tspl", "epl", "datamatrix"}


def _now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def normalize_code(code, max_len: int = 256):
    if code is None:
        return ""
    try:
        max_len = max(1, min(int(max_len or 256), 4096))
    except Exception:
        max_len = 256
    s = str(code)
    # strip common control chars from scanners and embedded NULs
    s = s.replace("\x00", "")
    s = re.sub(r"[\r\n\t]+", "", s)
    # remove other non-printable/control chars defensively BEFORE trimming:
    # dropping e.g. a trailing ESC can expose trailing whitespace, which made
    # a second normalize() differ from the first.
    s = "".join(ch for ch in s if ch.isprintable())
    s = s.strip()
    if max_len and len(s) > max_len:
        s = s[:max_len].strip()
    return s


def normalize_barcode_type(value, default: str = "code128") -> str:
    t = normalize_code(value, max_len=32).lower()
    return t if t in ALLOWED_BARCODE_TYPES else default


def validate_barcode_value(code, *, allow_empty: bool = False, max_len: int = 256) -> str:
    s = normalize_code(code, max_len=max_len)
    if not s and not allow_empty:
        raise ValueError("Barcode/lot code is required")
    # conservative charset to avoid label/transport injection while supporting common symbologies
    if s and not re.fullmatch(r"[A-Za-z0-9._:/#()+\-=@ ]+", s):
        raise ValueError("Barcode/lot code contains unsupported characters")
    return s


def sanitize_label_text(value, max_len: int = 120) -> str:
    """Sanitize text embedded into printer command templates (ZPL/ESC-POS/TSPL/EPL-ish)."""
    s = normalize_code(value, max_len=max_len)
    # remove characters commonly significant in label languages and template delimiters
    s = re.sub(r"[\^~\\\[\]`{}<>]+", " ", s)
    # avoid command/control-like sequences and excessive punctuation runs
    s = re.sub(r"[^\w\s\-\.:/#()+=,]", " ", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip()
    return s[: max(1, min(int(max_len or 120), 512))]


def make_lot_code(item_id: int, received_at: str | None = None, seq: int | None = None) -> str:
    dt = None
    if received_at:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", DATE_FMT):
            try:
                dt = datetime.strptime(str(received_at)[:19], fmt)
                break
            except Exception:
                pass
    dt = dt or datetime.now()
    stamp = dt.strftime("%y%m%d")
    if seq is not None:
        try:
            suffix = f"{max(0, int(seq)):04d}"
        except Exception:
            suffix = datetime.now().strftime("%H%M%S")
    else:
        suffix = datetime.now().strftime("%H%M%S%f")[:10]
    return f"L{int(item_id)}-{stamp}-{suffix}"


def make_lot_payload(item, batch) -> dict:
    """Versioned, compact payload intended for QR/DataMatrix labels."""

    def _get(o, k, d=None):
        try:
            return o[k]
        except Exception:
            return getattr(o, k, d)

    return {
        "v": 1,
        "t": "lot",
        "item": _get(item, "id"),
        "sku": _get(item, "sku") or "",
        "name": _get(item, "item_name") or "",
        "lot": _get(batch, "lot_code") or "",
        "recv": _get(batch, "received_at") or "",
        "exp": _get(batch, "expiry_date") or "",
        "qty": float(_get(batch, "quantity_received") or 0),
        "rem": float(_get(batch, "quantity_remaining") or 0),
        "cost": float(_get(batch, "unit_cost") or 0),
        "sup": _get(batch, "supplier") or "",
    }


def encode_payload(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def try_decode_payload(code: str):
    s = normalize_code(code)
    if not s or not (s.startswith("{") and s.endswith("}")):
        return None
    try:
        obj = json.loads(s)
    except Exception:
        return None
    if isinstance(obj, dict) and obj.get("v") and obj.get("t") == "lot":
        return obj
    return None


def suggest_expiry(received_at: str | None, shelf_life_days) -> str | None:
    if shelf_life_days in (None, "", 0, "0"):
        return None
    try:
        days = int(shelf_life_days)
    except Exception:
        return None
    if days <= 0:
        return None
    dt = None
    if received_at:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", DATE_FMT):
            try:
                dt = datetime.strptime(str(received_at)[:19], fmt)
                break
            except Exception:
                pass
    dt = dt or datetime.now()
    return (dt + timedelta(days=days)).strftime(DATE_FMT)


def expiry_status(expiry_date: str | None, warn_days: int = 7):
    """Return ('ok'|'expiring'|'expired'|'none', days_left or None)."""
    if not expiry_date:
        return "none", None
    try:
        exp = datetime.strptime(str(expiry_date)[:10], DATE_FMT).date()
    except Exception:
        return "none", None
    today = datetime.now().date()
    days = (exp - today).days
    if days < 0:
        return "expired", days
    if days <= int(warn_days or 0):
        return "expiring", days
    return "ok", days


def _escpos_text_barcode(code: str, human: str = "") -> bytes:
    # Simple ESC/POS: center, text, Code128 barcode if supported, fallback to text.
    # GS k m d... (Code128 = 73) varies; to be broadly safe emit readable label text.
    lines = []
    if human:
        lines.append(human)
    lines.append(code)
    txt = "\n".join(lines) + "\n\n\n"
    # initialize + text
    return b"\x1b@" + txt.encode("utf-8", errors="replace") + b"\x1dV\x00"


def _get_field(o, k, d=""):
    try:
        v = o[k]
        return d if v is None else v
    except Exception:
        v = getattr(o, k, d)
        return d if v is None else v


def render_item_label_text(item) -> str:
    name = _get_field(item, "item_name")
    sku = _get_field(item, "sku") or ""
    code = _get_field(item, "barcode") or sku or f"ITEM-{_get_field(item, 'id', '')}"
    cat = _get_field(item, "category") or ""
    price = _get_field(item, "selling_price") or 0
    lines = [
        "=== ITEM LABEL ===",
        f"Name: {name}",
        f"SKU: {sku}" if sku else None,
        f"Category: {cat}",
        f"Code: {code}",
        f"Type: {_get_field(item, 'barcode_type', 'code128')}",
        f"Price: {price}",
        "==================",
        "",
    ]
    return "\n".join(l for l in lines if l is not None)


def render_batch_label_text(item, batch, include_payload: bool = True) -> str:
    payload = make_lot_payload(item, batch) if include_payload else None
    lines = [
        "=== BATCH / LOT LABEL ===",
        f"Item: {_get_field(item, 'item_name')}",
        f"SKU: {_get_field(item, 'sku')}",
        f"LOT: {_get_field(batch, 'lot_code')}",
        f"Received: {_get_field(batch, 'received_at')}",
        f"Expiry: {_get_field(batch, 'expiry_date') or 'N/A'}",
        f"Qty: {_get_field(batch, 'quantity_received')} (rem {_get_field(batch, 'quantity_remaining')})",
        f"Unit cost: {_get_field(batch, 'unit_cost')}",
        f"Supplier: {_get_field(batch, 'supplier')}",
        f"Ref: {_get_field(batch, 'reference')}",
        f"Code: {_get_field(batch, 'barcode_value') or _get_field(batch, 'lot_code')}",
    ]
    if payload:
        lines.append("QR-PAYLOAD:")
        lines.append(encode_payload(payload))
    lines.append("========================")
    lines.append("")
    return "\n".join(lines)


def render_label_for_print(fmt: str, item, batch=None, include_payload: bool = True):
    """Return (content, is_binary). Tier 0: text/command strings safe for file/raw print."""
    fmt = normalize_barcode_type(fmt or "code128", default="code128")
    if batch is not None:
        text_label = render_batch_label_text(item, batch, include_payload=include_payload)
        raw_code = _get_field(batch, "lot_code") or _get_field(batch, "barcode_value") or "CODE"
    else:
        text_label = render_item_label_text(item)
        raw_code = _get_field(item, "barcode") or _get_field(item, "sku") or f"ITEM-{_get_field(item, 'id', '')}"
    code = sanitize_label_text(raw_code, max_len=80) or "CODE"
    if fmt == "zpl":
        zpl = f"^XA^FO30,30^A0N,30,30^FD{code}^FS^FO30,70^BY2^BCN,80,Y,N,N^FD{code}^FS^XZ\n"
        return zpl, False
    # escpos/text/qr/code128/tspl/epl/datamatrix: readable label content (safe for file/raw text output)
    return text_label, False
