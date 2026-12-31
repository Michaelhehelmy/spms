"""Payout service built on the Paymob client scaffold."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from .. import db

from app_core import paymob  # type: ignore[reportMissingImports]

logger = logging.getLogger(__name__)

PAYOUT_SETTINGS_TABLE = "tenant_payout_settings"


def _tenant_id(tenant_id: Any = None) -> str:
    if tenant_id is None:
        try:
            from ..tenant import get_current_tenant_id

            tenant_id = get_current_tenant_id()
        except Exception:
            tenant_id = None
    val = str(tenant_id or "").strip()
    return val or "local-default"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _coerce_payload(payload: Any) -> dict:
    if isinstance(payload, (bytes, bytearray)):
        try:
            return json.loads(payload.decode("utf-8"))
        except Exception:
            try:
                return json.loads(bytes(payload).decode("utf-8"))
            except Exception:
                return {}
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except Exception:
            return {}
    if isinstance(payload, dict):
        return dict(payload)
    return {}


def _json_loads(raw: Any, default: Any = None):
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _select_one(conn, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


def _select_dicts(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [{k: row[k] for k in row.keys()} for row in conn.execute(sql, params).fetchall()]


def apply_payouts_schema(conn) -> None:
    """Create the additive tenant payout settings table (idempotent)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_payout_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL UNIQUE,
            destination_type TEXT NOT NULL DEFAULT '',
            details_json TEXT NOT NULL DEFAULT '{{}}',
            currency TEXT NOT NULL DEFAULT 'EGP',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tenant_payout_settings_tenant ON tenant_payout_settings(tenant_id)"
    )


def _ensure_schema() -> None:
    try:
        conn = db.connect()
        apply_payouts_schema(conn)
    except Exception:
        logger.debug("payouts schema ensure failed", exc_info=True)


def _normalize_details(details: Any) -> dict:
    if isinstance(details, str):
        parsed = _json_loads(details, None)
        if isinstance(parsed, dict):
            return parsed
        return {"value": details}
    if isinstance(details, dict):
        return dict(details)
    if details is None:
        return {}
    return {"value": details}


def _settings_row_to_dict(row: dict | None) -> dict | None:
    if not row:
        return None
    details = _json_loads(row.get("details_json"), {})
    if not isinstance(details, dict):
        details = {}
    out = dict(row)
    out["details"] = details
    out["details_json"] = json.dumps(details, sort_keys=True)
    if "destination_type" not in out:
        out["destination_type"] = row.get("destination_type", "")
    return out


def get_tenant_payout_settings(tenant_id: Any = None) -> dict | None:
    """Return payout settings for ``tenant_id`` (or None when unset)."""
    _ensure_schema()
    tid = _tenant_id(tenant_id)
    conn = db.connect()
    row = _select_one(
        conn,
        "SELECT * FROM tenant_payout_settings WHERE tenant_id=?",
        (tid,),
    )
    return _settings_row_to_dict(row)


def set_tenant_payout_settings(
    tenant_id: Any,
    destination_type: Any = "",
    details: Any = None,
    *,
    currency: str | None = None,
    active: bool | None = None,
) -> dict:
    """Create or update payout settings for ``tenant_id``."""
    _ensure_schema()
    tid = _tenant_id(tenant_id)
    dtype = str(destination_type or "").strip()
    details_dict = _normalize_details(details)
    details_json = json.dumps(details_dict, sort_keys=True)
    cur_currency = currency
    if cur_currency is None:
        existing = get_tenant_payout_settings(tid)
        cur_currency = (existing or {}).get("currency") or "EGP"
    cur_active = 1 if active is None else (1 if active else 0)

    with db.transaction() as conn:
        existing = _select_one(
            conn,
            "SELECT id FROM tenant_payout_settings WHERE tenant_id=?",
            (tid,),
        )
        if existing:
            conn.execute(
                """UPDATE tenant_payout_settings
                    SET destination_type=?, details_json=?, currency=?, active=?, updated_at=?
                    WHERE tenant_id=?""",
                (dtype, details_json, str(cur_currency or "EGP"), cur_active, _now(), tid),
            )
        else:
            conn.execute(
                """INSERT INTO tenant_payout_settings
                    (tenant_id, destination_type, details_json, currency, active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (tid, dtype, details_json, str(cur_currency or "EGP"), cur_active, _now(), _now()),
            )
    return get_tenant_payout_settings(tid) or {}


def create_payout_ledger_entry(
    tenant_id: Any,
    amount_cents: Any,
    source: Any = "",
    *,
    currency: str | None = None,
    status: str = "pending",
    notes: str = "",
) -> int:
    """Insert a pending payout ledger row and return its id."""
    _ensure_schema()
    tid = _tenant_id(tenant_id)
    amt = int(amount_cents or 0)
    cur = currency
    if cur is None:
        settings = get_tenant_payout_settings(tid)
        cur = (settings or {}).get("currency") or "EGP"
    src = str(source or "").strip()
    payout_type = src or "payout"
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO payouts
               (tenant_id, payout_type, amount, amount_cents, currency, status, method, reference, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tid,
                payout_type,
                amt / 100.0,
                amt,
                str(cur or "EGP"),
                str(status or "pending"),
                "paymob",
                src,
                notes or (f"source={src}" if src else ""),
            ),
        )
        pid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    return pid


def _extract_provider_id(response: Any) -> str:
    if response is None:
        return ""
    if isinstance(response, str):
        return response.strip()
    if isinstance(response, dict):
        for key in ("provider_payout_id", "payout_id", "transaction_id", "transfer_id", "id", "reference"):
            if response.get(key) not in (None, ""):
                return str(response.get(key))
        obj = response.get("obj")
        if isinstance(obj, dict):
            for key in ("id", "provider_payout_id", "payout_id", "transaction_id"):
                if obj.get(key) not in (None, ""):
                    return str(obj.get(key))
    return ""


def _build_payload(tenant_id: str, amount_cents: int, settings: dict | None) -> dict:
    settings = settings or {}
    details = settings.get("details")
    if not isinstance(details, dict):
        details = _normalize_details(details)
    currency = settings.get("currency") or "EGP"
    return {
        "tenant_id": tenant_id,
        "amount_cents": int(amount_cents),
        "amount": int(amount_cents) / 100.0,
        "currency": currency,
        "destination_type": settings.get("destination_type", ""),
        "destination": details,
        "details": details,
        "payout_settings": settings,
    }


def disburse_tenant(tenant_id: Any, amount_cents: Any, payout_id: Any = None) -> Any:
    """Disburse an amount for a tenant via Paymob.

    Without ``payout_id`` a new ``processing`` disbursement row is inserted
    (direct/one-off disbursements). With ``payout_id`` the existing pending
    ledger row is transitioned in place (scheduler path), preserving its
    type/reference/notes history.
    """
    _ensure_schema()
    tid = _tenant_id(tenant_id)
    amt = int(amount_cents or 0)
    settings = get_tenant_payout_settings(tid)
    payload = _build_payload(tid, amt, settings)
    response = paymob.create_payout(payload)

    provider_id = _extract_provider_id(response)
    with db.transaction() as conn:
        if payout_id not in (None, ""):
            conn.execute(
                """UPDATE payouts
                   SET status='processing', provider_payout_id=?, processed_at=?, updated_at=?,
                       notes=notes || ' | disbursed'
                   WHERE id=?""",
                (provider_id, _now(), _now(), int(payout_id)),
            )
        else:
            conn.execute(
                """INSERT INTO payouts
                   (tenant_id, payout_type, amount, amount_cents, currency, status, method,
                    reference, provider_payout_id, processed_at, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    tid,
                    "disbursement",
                    amt / 100.0,
                    amt,
                    payload["currency"],
                    "processing",
                    "paymob",
                    str(amount_cents),
                    provider_id,
                    _now(),
                    f"disbursement amount_cents={amt}",
                ),
            )
    return response

def process_pending_payouts() -> list[dict]:
    """Scheduler entry: process all pending payouts."""
    _ensure_schema()
    conn = db.connect()
    rows = _select_dicts(conn, "SELECT * FROM payouts WHERE status='pending'")
    results: list[dict] = []
    for row in rows:
        tid = _tenant_id(row.get("tenant_id"))
        amt = int(row.get("amount_cents") or 0)
        if not amt:
            try:
                amt = int(round(float(row.get("amount") or 0) * 100))
            except Exception:
                amt = 0
        try:
            response = disburse_tenant(tid, amt, payout_id=row.get("id"))
            provider_id = _extract_provider_id(response) or row.get("provider_payout_id", "")
            results.append(
                {
                    "id": row.get("id"),
                    "tenant_id": tid,
                    "amount_cents": amt,
                    "status": "processing",
                    "provider_payout_id": provider_id,
                    "response": response,
                }
            )
        except Exception as exc:
            logger.exception("payout processing failed for payout %s", row.get("id"))
            with db.transaction() as c:
                c.execute(
                    """UPDATE payouts
                       SET status=?, updated_at=?, notes=?
                       WHERE id=?""",
                    ("failed", _now(), f"{row.get('notes') or ''} | error={exc}", row.get("id")),
                )
            results.append(
                {
                    "id": row.get("id"),
                    "tenant_id": tid,
                    "amount_cents": amt,
                    "status": "failed",
                    "error": str(exc),
                }
            )
    return results

def list_payouts(tenant_id=None, status=None):
    """Return payout rows, optionally filtered by tenant/status (newest first)."""
    _ensure_schema()
    conn = db.connect()
    sql = "SELECT * FROM payouts"
    params = []
    clauses = []
    if tenant_id is not None:
        clauses.append("tenant_id=?")
        params.append(_tenant_id(tenant_id))
    if status:
        clauses.append("status=?")
        params.append(str(status))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    except Exception:
        return []
    return [{k: r[k] for k in r.keys()} for r in rows]



def _derive_status(payload: dict) -> str:
    if isinstance(payload, dict):
        if payload.get("status") not in (None, ""):
            return str(payload.get("status"))
        if payload.get("success") is True:
            return "paid"
        if payload.get("success") is False:
            return "failed"
        obj = payload.get("obj")
        if isinstance(obj, dict):
            if obj.get("status") not in (None, ""):
                return str(obj.get("status"))
            if obj.get("success") is True:
                return "paid"
            if obj.get("success") is False:
                return "failed"
            if obj.get("pending") is True:
                return "processing"
            if obj.get("error_occured") is True:
                return "failed"
    return "processing"


def handle_payout_callback(payload: Any) -> dict:
    """Handle a Paymob payout callback/webhook payload."""
    _ensure_schema()
    data = _coerce_payload(payload)
    provider_id = ""
    internal_id = None
    for key in ("provider_payout_id", "payout_id", "transaction_id", "transfer_id"):
        if data.get(key) not in (None, ""):
            provider_id = str(data.get(key))
            break
    if not provider_id:
        obj = data.get("obj")
        if isinstance(obj, dict):
            for key in ("id", "provider_payout_id", "payout_id", "transaction_id"):
                if obj.get(key) not in (None, ""):
                    provider_id = str(obj.get(key))
                    break
    if data.get("id") not in (None, "") and not provider_id:
        try:
            internal_id = int(data.get("id"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            internal_id = None

    status = _derive_status(data)
    updated_id = None
    with db.transaction() as conn:
        if provider_id:
            cur = conn.execute(
                """UPDATE payouts
                   SET status=?, provider_payout_id=?, processed_at=?, updated_at=?
                   WHERE provider_payout_id=?""",
                (status, provider_id, _now(), _now(), provider_id),
            )
            if (cur.rowcount or 0) == 0:
                try:
                    iid = int(provider_id)
                    cur2 = conn.execute(
                        """UPDATE payouts
                           SET status=?, processed_at=?, updated_at=?
                           WHERE id=?""",
                        (status, _now(), _now(), iid),
                    )
                    if (cur2.rowcount or 0) > 0:
                        updated_id = iid
                except (TypeError, ValueError):
                    pass
            else:
                row = _select_one(conn, "SELECT id FROM payouts WHERE provider_payout_id=?", (provider_id,))
                updated_id = row.get("id") if row else None
        if updated_id is None and internal_id is not None:
            cur = conn.execute(
                """UPDATE payouts
                   SET status=?, processed_at=?, updated_at=?
                   WHERE id=?""",
                (status, _now(), _now(), internal_id),
            )
            if (cur.rowcount or 0) > 0:
                updated_id = internal_id
    return {"id": updated_id, "status": status, "provider_payout_id": provider_id}
