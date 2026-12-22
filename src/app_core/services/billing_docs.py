"""Billing/document helpers extracted from services monolith (invoice/receipt text & files)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .. import paths


def _invoice_dir():
    """Tenant-scoped invoice directory.

    Delegates to the services monolith's ``_invoices_dir`` so invoice files
    written here always land next to where
    ``_list_invoice_files_for_reservation`` reads them:
    ``<DATA_DIR>/tenants/<slug>/invoices`` whenever a tenant context is active,
    and the global ``paths.INVOICE_DIR`` only for the default (single-tenant)
    context. Falling back keeps standalone imports of this module working if
    the monolith is unavailable.
    """
    try:
        from ._monolith import _invoices_dir

        return _invoices_dir()
    except Exception:
        return paths.INVOICE_DIR


def _default_traceability_text(**_kw):
    return ""


def _money_fmt(value, currency, usd_to_egp=1.0):
    factor = 1.0 if currency == "EGP" else (1.0 / float(usd_to_egp or 1.0))
    try:
        v = round(float(value or 0) + 0.0, 2) * factor
    except Exception:
        v = 0.0
    return f"{v:,.2f} {currency}"


def _write_confined_invoice_file(filename: str, text):
    import re

    invoice_dir = _invoice_dir()
    invoice_dir.mkdir(parents=True, exist_ok=True)
    raw_name = str(filename or "")
    safe_name = Path(raw_name).name
    if (
        not raw_name
        or raw_name != safe_name
        or safe_name in {".", ".."}
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", safe_name)
    ):
        raise ValueError("Invalid invoice filename.")
    import os as _os

    base = invoice_dir.resolve()
    # Write using dir_fd + validated basename to confine operation to invoice directory.
    dir_fd = None
    try:
        dir_fd = _os.open(str(base), _os.O_RDONLY)
        flags = _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC
        nofollow = getattr(_os, "O_NOFOLLOW", 0)
        fd = _os.open(safe_name, flags | nofollow, 0o600, dir_fd=dir_fd)
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(text or ""))
        except Exception:
            try:
                _os.close(fd)
            except Exception:
                pass
            raise
    except Exception:
        raise ValueError("Refusing to write file outside invoice directory.")
    finally:
        if dir_fd is not None:
            try:
                _os.close(dir_fd)
            except Exception:
                pass
    out_path = str((base / safe_name).resolve())
    try:
        from app_core import storage as _storage
        _storage.mirror_local_file_to_storage(out_path, tenant_prefix=True)
    except Exception:
        pass
    return out_path


def build_invoice_text(
    reservation,
    nights,
    accom,
    pos_items,
    payments,
    *,
    currency="EGP",
    usd_to_egp=1.0,
    display_name="SPMS",
    address="",
    phone="",
    footer_text="",
    traceability_text_fn=None,
    services=None,
    discounts=None,
):
    traceability_text_fn = traceability_text_fn or _default_traceability_text
    W = 72
    m = lambda v: _money_fmt(v, currency, usd_to_egp)
    services = services or []
    discounts = discounts or []
    accom_net = round(float(accom.get("net") or 0), 2)
    accom_service = round(float(accom.get("service") or 0), 2)
    accom_vat = round(float(accom.get("vat") or 0), 2)
    accom_city = round(float(accom.get("city_tax") or 0), 2)
    accom_gross = round(float(accom.get("gross") or 0), 2)
    pos_gross = round(sum(float(p.get("gross") or 0) for p in pos_items), 2)
    services_gross = round(sum(float(s.get("gross_amount") or s.get("gross") or 0) for s in services), 2)
    discounts_gross = round(sum(float(d.get("amount") or d.get("gross") or 0) for d in discounts), 2)
    total_paid = round(sum(float(p.get("amount") or 0) for p in payments), 2)
    total_charges = round(accom_gross + pos_gross + services_gross - discounts_gross, 2)
    balance = round(total_charges - total_paid, 2)

    lines = ["=" * W, str(display_name).center(W), "INVOICE / RECEIPT".center(W), "=" * W]
    if address:
        for ln in str(address).split("\n"):
            if ln.strip():
                lines.append(ln.strip().center(W))
    if phone:
        lines.append(str(phone).strip().center(W))
    if currency != "EGP":
        lines.append(f"(USD view at 1 USD = {float(usd_to_egp or 1.0):.2f} EGP)")

    lines += [
        f"Invoice #:    INV-{int(reservation['id']):05d}",
        f"Generated:    {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Status:       {reservation['status']}",
        "-" * W,
        f"Guest:        {reservation['guest_name']}",
        f"Source:       {reservation['source']}",
        f"Room:         {reservation['room_number']} ({reservation['room_type']})",
        f"Check-In:     {reservation['check_in_date']}",
        f"Check-Out:    {reservation['check_out_date']}",
        f"Nights:       {nights}",
        f"Nightly Rate: {m(reservation['agreed_nightly_rate'])}",
        "-" * W,
        "ACCOMMODATION",
        f"  Net: {m(accom_net)}",
        f"  Service: {m(accom_service)}",
        f"  VAT: {m(accom_vat)}",
        f"  City tax: {m(accom_city)}",
        f"  Accommodation total: {m(accom_gross)}",
        "-" * W,
        "POS / EXTRA (traceable)",
    ]

    if pos_items:
        for p in pos_items:
            trace = traceability_text_fn(
                lot_code=p.get("lot_code"),
                batch_id=p.get("batch_id"),
                expiry_date=p.get("batch_expiry_date"),
                received_at=p.get("batch_received_at"),
            )
            trace_s = f" [{trace}]" if trace else ""
            desc = p.get("item_description") or "Item"
            lot_code = p.get("lot_code")
            if lot_code and f"[lot {lot_code}]" in desc and trace:
                desc_trace = trace.replace(f"lot {lot_code}", "").strip(", ").strip()
                trace_s = f" [{desc_trace}]" if desc_trace else ""
            lines.append(
                f"  {desc}{trace_s} x{p.get('quantity')} @ {m(p.get('unit_price'))} = {m(p.get('gross') or 0)}"
            )
    else:
        lines.append("  (none)")

    lines += ["-" * W, "EXTRA SERVICES / PACKAGES"]
    if services:
        for s in services:
            desc = s.get("description") or "Service"
            qty = float(s.get("quantity") or 1)
            gross = float(s.get("gross_amount") or s.get("gross") or 0)
            net = float(s.get("net_amount") or (float(s.get("unit_price") or 0) * qty))
            tax = float(s.get("tax_amount") or max(0.0, gross - net))
            lines.append(f"  {desc} x{qty:g} @ {m(s.get('unit_price') or 0)} = {m(gross)} (tax {m(tax)})")
    else:
        lines.append("  (none)")

    lines += ["-" * W, "DISCOUNTS / ADJUSTMENTS"]
    if discounts:
        for d in discounts:
            desc = d.get("description") or "Discount"
            amt = float(d.get("amount") or d.get("gross") or 0)
            lines.append(f"  {desc}: -{m(abs(amt))}")
    else:
        lines.append("  (none)")

    lines += ["-" * W, "PAYMENTS"]
    if payments:
        for p in payments:
            amount = float(p.get("amount") or 0)
            sign = "-" if amount < 0 else ""
            at = p.get("at") or ""
            at_s = f" @ {str(at)[:16]}" if at else ""
            ptype = p.get("payment_type") or ""
            method = p.get("method") or ""
            lines.append(f"  [{ptype}] {method}: {sign}{m(abs(amount))}{at_s}")
    else:
        lines.append("  (none)")

    lines += [
        f"  Total Paid: {m(total_paid)}",
        "=" * W,
        f"  Accommodation: {m(accom_gross)}",
        f"  POS / Extra:   {m(pos_gross)}",
        f"  Services:      {m(services_gross)}",
        f"  Discounts:    -{m(discounts_gross)}",
        f"  Total Charges: {m(total_charges)}",
        f"  Balance Due:   {m(balance)}",
        "=" * W,
        "",
        footer_text or "Thank you for staying with us!",
        "=" * W,
    ]
    return "\n".join(lines)


def save_invoice_file(text, reservation_id, currency):
    suffix = "" if currency == "EGP" else f"_{str(currency).lower()}"
    rid = int(reservation_id)
    filename = f"invoice_Res{rid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{suffix}.txt"
    return _write_confined_invoice_file(filename, text)


def build_walkin_receipt_text(
    receipt_items,
    total_gross,
    method,
    payment_id=None,
    when=None,
    display_name="PROPERTY MANAGER",
    traceability_text_fn=None,
):
    traceability_text_fn = traceability_text_fn or _default_traceability_text
    W = 60
    when = when or datetime.now()
    ref = f"Payment #{payment_id}" if payment_id else "Walk-in"
    lines = [
        "=" * W,
        f"{str(display_name).upper()} — WALK-IN RECEIPT".center(W),
        "=" * W,
        when.strftime("%Y-%m-%d %H:%M"),
        f"Ref: {ref}",
        "-" * W,
        "ITEMS (traceable when batched)",
    ]
    for it in receipt_items or []:
        desc = it.get("desc") or it.get("item_description") or "Item"
        qty = it.get("qty", it.get("quantity", 1))
        try:
            price = round(float(it.get("price", it.get("unit_price", 0)) or 0) + 0.0, 2)
        except Exception:
            price = 0.0
        try:
            gross = round(float(it.get("gross", 0) or 0) + 0.0, 2)
        except Exception:
            gross = 0.0
        if gross == 0 and price:
            try:
                gross = round(float(qty) * price, 2)
            except Exception:
                gross = 0.0
        trace = traceability_text_fn(
            lot_code=it.get("lot_code"),
            batch_id=it.get("batch_id"),
            expiry_date=it.get("expiry_date") or it.get("batch_expiry_date"),
            received_at=it.get("received_at") or it.get("batch_received_at"),
        )
        trace_s = f" [{trace}]" if trace else ""
        lot_code = it.get("lot_code")
        if lot_code and f"[lot {lot_code}]" in str(desc) and trace:
            trace2 = trace.replace(f"lot {lot_code}", "").strip(", ").strip()
            trace_s = f" [{trace2}]" if trace2 else ""
        lines.append(f"  {desc}{trace_s}")
        lines.append(f"    x{qty} @ {price:.2f} = {gross:.2f} EGP")
    try:
        total = round(float(total_gross or 0) + 0.0, 2)
    except Exception:
        total = 0.0
    lines += ["-" * W, f"  TOTAL: {total:.2f} EGP", f"  Paid by: {method}", "=" * W, "", "Thank you!", "=" * W]
    return "\n".join(lines)


def save_walkin_receipt_file(text, payment_id):
    safe_id = int(payment_id) if payment_id else 0
    filename = f"walkin_receipt_Pay{safe_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    return _write_confined_invoice_file(filename, text)
