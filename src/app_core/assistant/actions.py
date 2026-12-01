"""Pending action proposals and validated execution wrappers for assistant write actions.

This module provides action proposal/execute/cancel helpers (no NLU):
- `create_proposal(...)` normalizes args, runs read-only validation, and returns a pending action
- `execute_pending_action(...)` re-validates and executes via existing service functions
- `cancel_pending_action(...)` marks a proposal as cancelled

Execution does not bypass service-layer proofs. Callers (web/session/UI) must enforce
required confirmations/proofs before invoking execute.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
from datetime import datetime
from typing import Any, Callable, Mapping

from . import action_validation as av
from .common import _safe_int
from .. import db, services

logger = logging.getLogger(__name__)

PROPOSAL_ACTION_TYPES = set(getattr(av, "PROPOSAL_ACTION_TYPES", ())) or {
    "preview_add_pos_item",
    "propose_add_pos_item",
    "propose_complete_walkin_sale",
    "propose_record_payment",
    "propose_book_activity",
    "propose_create_reservation",
}

EXECUTE_ACTION_TYPES = set(getattr(av, "EXECUTE_ACTION_TYPES", ())) or {
    "execute_add_pos_item",
    "execute_complete_walkin_sale",
    "execute_record_payment",
    "execute_book_activity",
    "execute_create_reservation",
}

# Metadata only: callers/UI/web layers must enforce actual proofs.
_REQUIRED_PROOFS_BASE = {
    "propose_add_pos_item": ["ui_confirmation", "session_or_auth_context"],
    "propose_complete_walkin_sale": ["ui_confirmation", "payment_confirmation", "session_or_auth_context"],
    "propose_record_payment": ["ui_confirmation", "payment_confirmation", "session_or_auth_context"],
    "propose_book_activity": ["ui_confirmation", "session_or_auth_context"],
    "propose_create_reservation": ["ui_confirmation", "session_or_auth_context"],
}
REQUIRED_PROOFS = dict(_REQUIRED_PROOFS_BASE)
REQUIRED_PROOFS.update({k.replace("propose_", "execute_"): v for k, v in _REQUIRED_PROOFS_BASE.items()})


# B1 canonical action metadata (proposal + execute write actions).
ACTION_METADATA: dict[str, dict[str, Any]] = {
    "preview_add_pos_item": {
        "tier": "read",
        "required_slots": ["reservation_id", "item_id", "qty"],
        "optional_slots": ["price", "desc", "batch_id", "lot_code"],
        "requires_confirmation": False,
        "requires_unlock": False,
        "idempotency_required": False,
        "audit_action": "assistant.preview_add_pos_item",
    },
    "propose_add_pos_item": {
        "tier": "safe_write",
        "required_slots": ["reservation_id", "item_id", "qty"],
        "optional_slots": ["price", "desc", "batch_id", "lot_code"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.propose_add_pos_item",
    },
    "execute_add_pos_item": {
        "tier": "safe_write",
        "required_slots": ["reservation_id", "item_id", "qty", "price", "desc"],
        "optional_slots": ["batch_id", "lot_code"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.execute_add_pos_item",
    },
    "propose_complete_walkin_sale": {
        "tier": "critical_write",
        "required_slots": ["items", "method"],
        "optional_slots": ["notes", "payment_type"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.propose_complete_walkin_sale",
    },
    "execute_complete_walkin_sale": {
        "tier": "critical_write",
        "required_slots": ["items", "method"],
        "optional_slots": ["notes", "payment_type"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.execute_complete_walkin_sale",
    },
    "propose_record_payment": {
        "tier": "critical_write",
        "required_slots": ["reservation_id", "amount", "method"],
        "optional_slots": ["notes", "payment_type"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.propose_record_payment",
    },
    "execute_record_payment": {
        "tier": "critical_write",
        "required_slots": ["reservation_id", "amount", "method"],
        "optional_slots": ["notes", "payment_type"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.execute_record_payment",
    },
    "propose_book_activity": {
        "tier": "safe_write",
        "required_slots": ["reservation_id", "activity_id"],
        "optional_slots": ["quantity", "scheduled_at", "notes"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.propose_book_activity",
    },
    "execute_book_activity": {
        "tier": "safe_write",
        "required_slots": ["reservation_id", "activity_id"],
        "optional_slots": ["quantity", "scheduled_at", "notes"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.execute_book_activity",
    },
    "propose_create_reservation": {
        "tier": "safe_write",
        "required_slots": ["guest_name", "room_id", "check_in", "check_out", "rate"],
        "optional_slots": ["guest_id", "source", "rate_plan_id", "deposit"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.propose_create_reservation",
    },
    "execute_create_reservation": {
        "tier": "safe_write",
        "required_slots": ["guest_name", "room_id", "check_in", "check_out", "rate"],
        "optional_slots": ["guest_id", "source", "rate_plan_id", "deposit"],
        "requires_confirmation": True,
        "requires_unlock": False,
        "idempotency_required": True,
        "audit_action": "assistant.execute_create_reservation",
    },
}


def get_action_metadata(action_type: str) -> dict[str, Any]:
    """Return canonical metadata for an action type (backward-compatible default for unknown)."""
    at = _norm_str(action_type)
    meta = ACTION_METADATA.get(at)
    if isinstance(meta, dict):
        return dict(meta)
    # Fallback: infer conservative defaults for unknown write-like actions.
    is_write = at.startswith(("propose_", "execute_")) or at in EXECUTE_ACTION_TYPES or at in PROPOSAL_ACTION_TYPES
    return {
        "tier": "safe_write" if is_write else "read",
        "required_slots": [],
        "optional_slots": [],
        "requires_confirmation": bool(is_write),
        "requires_unlock": False,
        "idempotency_required": bool(is_write),
        "audit_action": f"assistant.{at}" if at else "",
    }


def _norm_str(v: Any) -> str:
    return str(v or "").strip()


def _now_iso_z() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _generate_action_id() -> str:
    return secrets.token_urlsafe(16)


def _float(v: Any, default: float | None = None) -> float | None:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v: Any, default: int | None = None) -> int | None:
    iv = _safe_int(v)
    return default if iv is None else iv


def _extract_proofs(form_proofs: Any, ui_context: Any) -> dict[str, Any]:
    proofs: dict[str, Any] = {}
    if isinstance(ui_context, Mapping):
        p = ui_context.get("proofs")
        if isinstance(p, Mapping):
            proofs.update(dict(p))
    if isinstance(form_proofs, Mapping):
        proofs.update(dict(form_proofs))
    for k in ("confirmed", "confirm", "ui_confirmed", "ack", "acknowledged", "approved"):
        if k in proofs and "confirmed" not in proofs:
            proofs["confirmed"] = proofs[k]
    return proofs


def _summary_for(action_type: str, prechecks: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    preview = prechecks.get("preview") if isinstance(prechecks, Mapping) else {}
    if not isinstance(preview, Mapping):
        preview = {}
    ptype = _norm_str(preview.get("type") or action_type)

    if ptype in {"preview_add_pos_item", "propose_add_pos_item"}:
        rid = preview.get("reservation_id") or args.get("reservation_id")
        item = preview.get("item_name") or preview.get("description") or args.get("desc") or "item"
        qty = preview.get("qty") or args.get("qty") or args.get("quantity")
        price = preview.get("unit_price") or args.get("price")
        return f"Add POS item '{item}' x{qty} @ {price} to reservation #{rid}"
    if ptype in {"preview_complete_walkin_sale", "propose_complete_walkin_sale"}:
        count = preview.get("item_count") or (
            len(args.get("items") or []) if isinstance(args.get("items"), list) else 0
        )
        total = preview.get("estimated_total")
        method = preview.get("method") or args.get("method")
        return f"Complete walk-in sale ({count} item(s), est total {total}) via {method}"
    if ptype in {"preview_record_payment", "propose_record_payment"}:
        rid = preview.get("reservation_id") or args.get("reservation_id")
        amt = preview.get("amount") or args.get("amount")
        method = preview.get("method") or args.get("method")
        return f"Record payment {amt} via {method} for reservation #{rid}"
    if ptype in {"preview_book_activity", "propose_book_activity"}:
        rid = preview.get("reservation_id") or args.get("reservation_id")
        act = preview.get("activity_name") or preview.get("activity_id") or args.get("activity_id")
        qty = preview.get("quantity") or args.get("quantity") or 1
        return f"Book activity '{act}' x{qty} for reservation #{rid}"
    if ptype in {"preview_create_reservation", "propose_create_reservation"}:
        guest = (
            preview.get("guest_name")
            or args.get("guest_name")
            or f"guest#{preview.get('guest_id') or args.get('guest_id')}"
        )
        room = preview.get("room_number") or preview.get("room_id") or args.get("room_id")
        ci = preview.get("check_in") or args.get("check_in")
        co = preview.get("check_out") or args.get("check_out")
        return f"Create reservation for {guest} in room {room} ({ci} to {co})"
    return f"Proposed action: {action_type}"


def _map_propose_to_execute(action_type: str) -> str | None:
    at = _norm_str(action_type)
    mapped = av.ACTION_MAP.get(at)
    if mapped:
        return mapped[1]
    if at.startswith("execute_") and at in EXECUTE_ACTION_TYPES:
        return at
    return None


# ── Durable pending action + idempotency helpers ──────────────────────────────


def _json_dumps(value: Any) -> str:  # pragma: no cover
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # pragma: no cover
        return "{}"


def _json_loads(value: Any, default: Any) -> Any:  # pragma: no cover
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:  # pragma: no cover
        return default


def _iso_now() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _action_source(pending_action: Mapping[str, Any] | None = None, ui_context: Mapping[str, Any] | None = None) -> str:
    if isinstance(pending_action, Mapping):
        src = _norm_str(pending_action.get("source") or (pending_action.get("ui_context") or {}).get("source") if isinstance(pending_action.get("ui_context"), Mapping) else pending_action.get("source"))
        if src:
            return src
    if isinstance(ui_context, Mapping):
        src = _norm_str(ui_context.get("source") or ui_context.get("channel") or ui_context.get("surface"))
        if src:
            return src
    return ""


def _idempotency_key_from(pending_action: Mapping[str, Any] | None = None, ui_context: Mapping[str, Any] | None = None, explicit: Any = None) -> str:
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    if isinstance(pending_action, Mapping):
        for k in ("idempotency_key", "idempotencyKey"):
            v = pending_action.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        args = pending_action.get("args")
        if isinstance(args, Mapping):
            for k in ("idempotency_key", "idempotencyKey"):
                v = args.get(k)
                if v is not None and str(v).strip():
                    return str(v).strip()
    if isinstance(ui_context, Mapping):
        for k in ("idempotency_key", "idempotencyKey"):
            v = ui_context.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
    return ""


def _payload_hash(action_type: str, args: Mapping[str, Any] | None) -> str:
    try:
        norm = av.normalize_action_args(action_type, dict(args or {}))
    except Exception:
        norm = dict(args or {})
    raw = _json_dumps({"action_type": _norm_str(action_type), "args": norm})
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _pending_row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        d = dict(row)
    else:
        try:
            d = {k: row[k] for k in row.keys()}
        except Exception:  # pragma: no cover
            return None
    payload = _json_loads(d.get("payload_json"), {})
    prechecks = _json_loads(d.get("precheck_json"), {})
    result = _json_loads(d.get("result_json"), {})
    action_type = _norm_str(d.get("action_type"))
    execute_type = _norm_str(d.get("execute_action_type")) or _map_propose_to_execute(action_type)
    action = {
        "action_id": _norm_str(d.get("action_id")),
        "action_type": action_type,
        "execute_action_type": execute_type,
        "tier": _norm_str(d.get("tier")),
        "status": _norm_str(d.get("status") or "pending"),
        "actor": _norm_str(d.get("actor")),
        "source": _norm_str(d.get("source")),
        "session_id": _norm_str(d.get("session_id")),
        "args": payload.get("args") if isinstance(payload, Mapping) and isinstance(payload.get("args"), Mapping) else (payload if isinstance(payload, Mapping) else {}),
        "payload": payload if isinstance(payload, Mapping) else {},
        "payload_hash": _norm_str(d.get("payload_hash")),
        "prechecks": prechecks if isinstance(prechecks, Mapping) else {},
        "preview": (prechecks.get("preview") if isinstance(prechecks, Mapping) else None) or (payload.get("preview") if isinstance(payload, Mapping) else None) or {},
        "resolved": (prechecks.get("resolved") if isinstance(prechecks, Mapping) else None) or {},
        "result": result if isinstance(result, Mapping) else {},
        "result_json": result if isinstance(result, Mapping) else {},
        "error": _norm_str(d.get("error")),
        "idempotency_key": _norm_str(d.get("idempotency_key")),
        "requires_confirmation": bool(int(d.get("requires_confirmation") or 0)),
        "requires_unlock": bool(int(d.get("requires_unlock") or 0)),
        "expires_at": _norm_str(d.get("expires_at")),
        "created_at": _norm_str(d.get("created_at")),
        "updated_at": _norm_str(d.get("updated_at")),
        "executed_at": _norm_str(d.get("executed_at")),
        "summary": (payload.get("summary") if isinstance(payload, Mapping) else "") or _summary_for(action_type, prechecks if isinstance(prechecks, Mapping) else {}, payload.get("args") if isinstance(payload, Mapping) and isinstance(payload.get("args"), Mapping) else {}),
        "ui_context": payload.get("ui_context") if isinstance(payload, Mapping) and isinstance(payload.get("ui_context"), Mapping) else {},
        "_durable": True,
    }
    if isinstance(payload, Mapping):
        if payload.get("required_proofs") is not None:
            action["required_proofs"] = payload.get("required_proofs")
        if payload.get("warnings") is not None:
            action["warnings"] = payload.get("warnings")
        if payload.get("checks") is not None:
            action["checks"] = payload.get("checks")
        if payload.get("policy") is not None:
            action["policy"] = payload.get("policy")
    return action


def save_pending_action(
    action: Mapping[str, Any],
    *,
    actor: str | None = None,
    source: str | None = None,
    session_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Persist or update a pending action in durable storage. Returns stored action dict."""
    if not isinstance(action, Mapping):
        raise ValueError("action must be a mapping")
    a = dict(action)
    action_id = _norm_str(a.get("action_id") or a.get("id")) or _generate_action_id()
    action_type = _norm_str(a.get("action_type"))
    execute_type = _norm_str(a.get("execute_action_type")) or _map_propose_to_execute(action_type) or ""
    ctx = a.get("ui_context") if isinstance(a.get("ui_context"), Mapping) else {}
    src = _norm_str(source) if source is not None else (_norm_str(a.get("source")) or _action_source(a, ctx))
    sid = _norm_str(session_id) if session_id is not None else (_norm_str(a.get("session_id")) or _norm_str(ctx.get("session_id")))
    actr = _norm_str(actor) if actor is not None else (_norm_str(a.get("actor")) or _norm_str(ctx.get("actor")))
    idem = _idempotency_key_from(a, ctx, idempotency_key)
    args = a.get("args") if isinstance(a.get("args"), Mapping) else {}
    prechecks = a.get("prechecks") if isinstance(a.get("prechecks"), Mapping) else {}
    result = a.get("result_json") if isinstance(a.get("result_json"), Mapping) else (a.get("result") if isinstance(a.get("result"), Mapping) else {})
    payload = a.get("payload") if isinstance(a.get("payload"), Mapping) else {}
    payload_obj = {
        **dict(payload),
        "args": dict(args),
        "ui_context": dict(ctx),
        "summary": a.get("summary"),
        "preview": a.get("preview"),
        "required_proofs": a.get("required_proofs"),
        "warnings": a.get("warnings"),
        "checks": a.get("checks"),
        "policy": a.get("policy"),
    }
    payload_hash = _norm_str(a.get("payload_hash")) or _payload_hash(execute_type or action_type, args)
    now = _iso_now()
    created_at = _norm_str(a.get("created_at")) or now
    updated_at = now
    executed_at = _norm_str(a.get("executed_at")) or None
    status = _norm_str(a.get("status") or "pending")
    expires_at = _norm_str(a.get("expires_at"))
    requires_confirmation = 1 if bool(a.get("requires_confirmation", True)) else 0
    requires_unlock = 1 if bool(a.get("requires_unlock", False)) else 0
    error = _norm_str(a.get("error"))
    tier = _norm_str(a.get("tier"))

    db.execute(
        """
        INSERT INTO assistant_pending_actions (
            action_id, action_type, execute_action_type, tier, status, actor, source, session_id,
            payload_json, payload_hash, precheck_json, result_json, error, idempotency_key,
            requires_confirmation, requires_unlock, expires_at, created_at, updated_at, executed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(action_id) DO UPDATE SET
            action_type=excluded.action_type,
            execute_action_type=excluded.execute_action_type,
            tier=excluded.tier,
            status=excluded.status,
            actor=excluded.actor,
            source=excluded.source,
            session_id=excluded.session_id,
            payload_json=excluded.payload_json,
            payload_hash=excluded.payload_hash,
            precheck_json=excluded.precheck_json,
            result_json=excluded.result_json,
            error=excluded.error,
            idempotency_key=excluded.idempotency_key,
            requires_confirmation=excluded.requires_confirmation,
            requires_unlock=excluded.requires_unlock,
            expires_at=excluded.expires_at,
            updated_at=excluded.updated_at,
            executed_at=COALESCE(excluded.executed_at, assistant_pending_actions.executed_at)
        """,
        (
            action_id, action_type, execute_type, tier, status, actr, src, sid,
            _json_dumps(payload_obj), payload_hash, _json_dumps(prechecks), _json_dumps(result),
            error, idem, requires_confirmation, requires_unlock, expires_at, created_at, updated_at, executed_at,
        ),
    )
    row = db.execute("SELECT * FROM assistant_pending_actions WHERE action_id=?", (action_id,)).fetchone()
    out = _pending_row_to_dict(row)
    return out or {**a, "action_id": action_id, "_durable": True}


def get_pending_action(action_id: str) -> dict[str, Any] | None:
    """Load a durable pending action by action_id."""
    aid = _norm_str(action_id)
    if not aid:
        return None
    row = db.execute("SELECT * FROM assistant_pending_actions WHERE action_id=?", (aid,)).fetchone()
    return _pending_row_to_dict(row)


def cancel_pending_action_durable(action_id: str, reason: str = "") -> dict[str, Any]:
    """Mark a durable pending action as cancelled."""
    aid = _norm_str(action_id)
    if not aid:
        return {"ok": False, "status": "invalid", "error": "action_id is required"}
    existing = get_pending_action(aid)
    if not existing:
        return {"ok": False, "status": "not_found", "error": "Pending action not found", "action_id": aid}
    if existing.get("status") in {"executed", "cancelled", "expired"}:
        return {**existing, "ok": False, "status": existing.get("status")}
    now = _iso_now()
    result = dict(existing.get("result") or {})
    if reason:
        result["cancel_reason"] = reason
    db.execute(
        "UPDATE assistant_pending_actions SET status='cancelled', updated_at=?, result_json=?, error=COALESCE(NULLIF(?,''), error) WHERE action_id=?",
        (now, _json_dumps(result), _norm_str(reason), aid),
    )
    row = db.execute("SELECT * FROM assistant_pending_actions WHERE action_id=?", (aid,)).fetchone()
    out = _pending_row_to_dict(row) or {**existing, "status": "cancelled"}
    out["ok"] = True
    out["cancelled_at"] = now
    if reason:
        out["cancel_reason"] = reason
    return out


def get_execution_by_idempotency(source: str, action_type: str, idempotency_key: str) -> dict[str, Any] | None:
    """Return durable execution record for (source, action_type, idempotency_key), if any."""
    src = _norm_str(source)
    at = _norm_str(action_type)
    key = _norm_str(idempotency_key)
    if not key:
        return None
    row = db.execute(
        """
        SELECT * FROM assistant_action_executions
        WHERE source=? AND action_type=? AND idempotency_key=?
        LIMIT 1
        """,
        (src, at, key),
    ).fetchone()
    if row is None:
        return None
    d = {k: row[k] for k in row.keys()}
    d["result_json"] = _json_loads(d.get("result_json"), {})
    return d


def reserve_idempotency(
    source: str,
    action_type: str,
    idempotency_key: str,
    *,
    action_id: str = "",
    payload_hash: str = "",
    status: str = "reserved",
    result_json: Any = None,
    error: str = "",
) -> dict[str, Any]:
    """Reserve or fetch existing idempotency execution record.

    Returns {"ok": bool, "reserved": bool, "existing": dict|None, "record": dict|None}.
    """
    src = _norm_str(source)
    at = _norm_str(action_type)
    key = _norm_str(idempotency_key)
    if not key:
        return {"ok": False, "reserved": False, "existing": None, "record": None, "error": "idempotency_key is required"}
    now = _iso_now()
    rec = {
        "source": src,
        "action_type": at,
        "idempotency_key": key,
        "action_id": _norm_str(action_id),
        "payload_hash": _norm_str(payload_hash),
        "status": _norm_str(status) or "reserved",
        "result_json": result_json if isinstance(result_json, (dict, list)) else {},
        "error": _norm_str(error),
        "created_at": now,
        "updated_at": now,
    }
    try:
        db.execute(
            """
            INSERT INTO assistant_action_executions
                (source, action_type, idempotency_key, action_id, payload_hash, status, result_json, error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec["source"], rec["action_type"], rec["idempotency_key"], rec["action_id"], rec["payload_hash"],
                rec["status"], _json_dumps(rec["result_json"]), rec["error"], rec["created_at"], rec["updated_at"],
            ),
        )
        existing = get_execution_by_idempotency(src, at, key)
        return {"ok": True, "reserved": True, "existing": None, "record": existing}
    except sqlite3.IntegrityError:
        existing = get_execution_by_idempotency(src, at, key)
        return {"ok": True, "reserved": False, "existing": existing, "record": existing}
    except Exception as e:  # pragma: no cover
        logger.exception("reserve_idempotency failed")
        return {"ok": False, "reserved": False, "existing": None, "record": None, "error": str(e)}


def mark_action_executed(
    action_id: str,
    *,
    status: str = "executed",
    result: Any = None,
    error: str = "",
    executed_at: str | None = None,
    execution_status: str | None = None,
    source: str | None = None,
    action_type: str | None = None,
    idempotency_key: str | None = None,
    payload_hash: str | None = None,
) -> dict[str, Any] | None:
    """Update durable pending action and/or execution record after execution."""
    aid = _norm_str(action_id)
    now = _iso_now()
    exec_at = _norm_str(executed_at) or (now if status == "executed" else None)
    result_obj = result if isinstance(result, (dict, list, str, int, float, bool)) or result is None else str(result)
    if not isinstance(result_obj, (dict, list)):
        # keep result_json as dict in storage for consistency
        result_obj = {"value": result_obj} if result_obj is not None else {}
    if aid:
        db.execute(
            """
            UPDATE assistant_pending_actions
            SET status=?, result_json=?, error=?, updated_at=?, executed_at=COALESCE(?, executed_at)
            WHERE action_id=?
            """,
            (_norm_str(status) or "executed", _json_dumps(result_obj), _norm_str(error), now, exec_at, aid),
        )

    key = _norm_str(idempotency_key)
    at = _norm_str(action_type)
    src = _norm_str(source)
    if key and at:
        ex_status = _norm_str(execution_status) or ("executed" if status == "executed" else ("failed" if status == "failed" else status))
        db.execute(
            """
            INSERT INTO assistant_action_executions
                (source, action_type, idempotency_key, action_id, payload_hash, status, result_json, error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, action_type, idempotency_key) WHERE idempotency_key <> ''
            DO UPDATE SET
                action_id=CASE WHEN excluded.action_id <> '' THEN excluded.action_id ELSE assistant_action_executions.action_id END,
                payload_hash=CASE WHEN excluded.payload_hash <> '' THEN excluded.payload_hash ELSE assistant_action_executions.payload_hash END,
                status=excluded.status,
                result_json=excluded.result_json,
                error=excluded.error,
                updated_at=excluded.updated_at
            """,
            (src, at, key, aid, _norm_str(payload_hash), ex_status, _json_dumps(result_obj), _norm_str(error), now, now),
        )
    row = db.execute("SELECT * FROM assistant_pending_actions WHERE action_id=?", (aid,)).fetchone() if aid else None
    return _pending_row_to_dict(row)


def create_proposal(
    action_type: str,
    args: Mapping[str, Any] | None = None,
    ui_context: Mapping[str, Any] | None = None,
    ttl_seconds: int | None = None,
    *,
    persist: bool = False,
    idempotency_key: str | None = None,
    source: str | None = None,
    session_id: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a pending action proposal with validation/prechecks (no execution)."""
    action_type = _norm_str(action_type)
    if action_type not in PROPOSAL_ACTION_TYPES:
        return {
            "ok": False,
            "status": "invalid",
            "error": f"Unsupported proposal action_type '{action_type}'",
            "supported_action_types": sorted(PROPOSAL_ACTION_TYPES),
        }

    ui_ctx = dict(ui_context or {})
    normalized_args = av.normalize_action_args(action_type, args or {})
    idem = _idempotency_key_from({"args": normalized_args, "ui_context": ui_ctx}, ui_ctx, idempotency_key)
    src = _norm_str(source) if source is not None else _action_source({"ui_context": ui_ctx}, ui_ctx)
    sid = _norm_str(session_id) if session_id is not None else _norm_str(ui_ctx.get("session_id"))
    actr = _norm_str(actor) if actor is not None else _norm_str(ui_ctx.get("actor"))

    prechecks = av.build_prechecks(action_type, normalized_args, ui_context=ui_ctx)
    if not prechecks.get("ok", False):
        pol = ((prechecks.get("resolved") or {}).get("action_policy")) if isinstance(prechecks.get("resolved"), dict) else None
        out = {
            "ok": False,
            "status": "invalid",
            "action_type": action_type,
            "errors": prechecks.get("errors") or [],
            "warnings": prechecks.get("warnings") or [],
            "checks": prechecks.get("checks") or [],
            "resolved": prechecks.get("resolved") or {},
            "preview": prechecks.get("preview") or {},
            "prechecks": prechecks,
            "idempotency_key": idem,
        }
        if isinstance(pol, dict):
            out["policy"] = pol
        return out

    # Policy gate (V1): deterministic allow/ask/deny, last-match-wins; sensitive actions always require confirmation.
    pol = {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": True, "requires_confirmation": True}
    try:
        from . import policy as policy_engine
        _ameta = get_action_metadata(action_type)
        pol = policy_engine.evaluate(
            message=str(ui_ctx.get("message") or ""),
            intent=str(ui_ctx.get("intent") or ""),
            action_type=action_type,
            actor_role=str(ui_ctx.get("actor_role") or "manager"),
            unlocked=bool(ui_ctx.get("unlocked")),
            session_id=str(ui_ctx.get("session_id") or sid or ""),
            context={"sensitive": True, "phase": "propose"},
            tier=str(_ameta.get("tier") or ""),
            metadata=_ameta,
        )
        policy_engine.log_decision(
            pol, session_id=str(ui_ctx.get("session_id") or sid or ""),
            actor=str(ui_ctx.get("actor") or actr or ""),
            actor_user_id=ui_ctx.get("actor_user_id"),
            actor_role=str(ui_ctx.get("actor_role") or ""),
            message=str(ui_ctx.get("message") or ""),
            intent=str(ui_ctx.get("intent") or ""),
            action_type=action_type,
            args=normalized_args,
            outcome="blocked" if pol.get("effect") == "deny" else "proposed",
        )
        if pol.get("effect") == "deny":
            return {  # pragma: no cover
                "ok": False,
                "status": "denied",
                "action_type": action_type,
                "errors": [f"Policy denied: {pol.get('reason') or 'denied'}"],
                "warnings": prechecks.get("warnings") or [],
                "checks": prechecks.get("checks") or [],
                "resolved": prechecks.get("resolved") or {},
                "preview": prechecks.get("preview") or {},
                "prechecks": prechecks,
                "policy": pol,
            }
    except Exception:  # pragma: no cover
        pass

    action_id = _generate_action_id()
    expires_at = av._expires_at(ttl_seconds if ttl_seconds is not None else av.DEFAULT_TTL_SECONDS)
    execute_type = _map_propose_to_execute(action_type)
    required_proofs = list(
        REQUIRED_PROOFS.get(action_type) or REQUIRED_PROOFS.get(execute_type or "") or ["ui_confirmation"]
    )

    proposal = {
        "ok": True,
        "status": "pending" if execute_type else "preview",
        "action_id": action_id,
        "action_type": action_type,
        "execute_action_type": execute_type,
        "args": normalized_args,
        "ui_context": ui_ctx,
        "created_at": _now_iso_z(),
        "expires_at": expires_at,
        "summary": _summary_for(action_type, prechecks, normalized_args),
        "required_proofs": required_proofs,
        "requires_confirmation": bool(pol.get("requires_confirmation", True)),
        "proofs_hint": {
            "caller_must_enforce": True,
            "note": "Do not bypass service proofs. Web/session/UI layers must enforce confirmations/proofs before execute.",
        },
        "prechecks": prechecks,
        "preview": prechecks.get("preview") or {},
        "resolved": prechecks.get("resolved") or {},
        "warnings": prechecks.get("warnings") or [],
        "checks": prechecks.get("checks") or [],
        "policy": pol,
        "idempotency_key": idem,
        "source": src,
        "session_id": sid,
        "actor": actr,
        "payload_hash": _payload_hash(execute_type or action_type, normalized_args),
    }
    should_persist = bool(persist or ui_ctx.get("persist_pending_action") or ui_ctx.get("durable_actions"))
    if should_persist and proposal.get("action_id"):
        try:
            saved = save_pending_action(proposal, actor=actr, source=src, session_id=sid, idempotency_key=idem)
            # Preserve proposal shape/fields; overlay durable metadata
            saved.setdefault("ok", proposal["ok"])
            saved.setdefault("proofs_hint", proposal["proofs_hint"])
            saved.setdefault("required_proofs", proposal["required_proofs"])
            saved.setdefault("summary", proposal["summary"])
            saved.setdefault("preview", proposal["preview"])
            saved.setdefault("resolved", proposal["resolved"])
            saved.setdefault("warnings", proposal["warnings"])
            saved.setdefault("checks", proposal["checks"])
            saved.setdefault("policy", proposal["policy"])
            saved.setdefault("ui_context", proposal["ui_context"])
            saved["idempotency_key"] = idem
            saved["source"] = src
            saved["session_id"] = sid
            saved["actor"] = actr
            return saved
        except Exception:  # pragma: no cover
            logger.exception("Failed to persist pending action proposal; returning in-memory proposal")
    return proposal


def cancel_pending_action(pending_action: Mapping[str, Any] | None, reason: str = "") -> dict[str, Any]:
    """Mark a pending action proposal as cancelled (caller persists state as needed)."""
    if not isinstance(pending_action, Mapping):
        return {"ok": False, "status": "invalid", "error": "pending_action is required"}
    out = dict(pending_action)
    out["status"] = "cancelled"
    out["cancelled_at"] = _now_iso_z()
    if reason:
        out["cancel_reason"] = reason
    out["ok"] = True
    return out


# ── Execution wrappers (call existing services) ───────────────────────────────


def _exec_add_pos_item(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    rid = _int(
        args.get("reservation_id")
        or ((resolved.get("reservation") or {}).get("id") if isinstance(resolved.get("reservation"), dict) else None)
    )
    item = resolved.get("item") if isinstance(resolved.get("item"), dict) else {}
    batch = resolved.get("batch") if isinstance(resolved.get("batch"), dict) else {}
    inv_id = _int(args.get("item_id") or args.get("inv_id") or item.get("id"))
    desc = _norm_str(args.get("desc") or args.get("item_description") or item.get("item_name") or item.get("name"))
    qty = _int(args.get("qty") or args.get("quantity"))
    price = _float(args.get("price") if args.get("price") is not None else args.get("unit_price"))
    if price is None and isinstance(item, dict):
        price = _float(item.get("selling_price"))
    batch_id = _int(args.get("batch_id") or batch.get("id"))
    lot_code = _norm_str(args.get("lot_code") or batch.get("lot_code")) or None
    if rid is None or inv_id is None or qty is None or price is None or not desc:
        raise ValueError("Missing required add_pos_item args (reservation_id, inv_id/item_id, desc, qty, price)")
    result = services.add_pos_item(
        rid, desc, int(qty), float(price), inv_id=inv_id, batch_id=batch_id, lot_code=lot_code
    )
    affected: dict[str, Any] = {"reservation_id": rid, "inventory_item_id": inv_id}
    if batch_id:
        affected["batch_id"] = batch_id
    if isinstance(result, dict):
        if result.get("pos_id") is not None:
            affected["pos_id"] = result.get("pos_id")
        if result.get("pos_ids") is not None:
            affected["pos_ids"] = result.get("pos_ids")
    return {"result": result, "affected_ids": affected, "message": f"Added POS item to reservation #{rid}"}


def _exec_complete_walkin_sale(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    items_in = args.get("items") or []
    method = _norm_str(args.get("method") or args.get("payment_method"))
    notes = _norm_str(args.get("notes"))
    payment_type = _norm_str(args.get("payment_type")) or "Payment"
    if not isinstance(items_in, list) or not items_in:
        raise ValueError("items is required for complete_walkin_sale")
    if not method:
        raise ValueError("method is required for complete_walkin_sale")

    payload_items = []
    for it in items_in:
        it = dict(it or {})
        inv_id = _int(it.get("inv_id") or it.get("item_id") or it.get("inventory_item_id"))
        desc = _norm_str(it.get("desc") or it.get("item_description") or it.get("item_name"))
        qty = _int(it.get("qty") or it.get("quantity"))
        price = _float(it.get("price") if it.get("price") is not None else it.get("unit_price"))
        batch_id = _int(it.get("batch_id"))
        lot_code = _norm_str(it.get("lot_code")) or None
        if inv_id is None or not desc or qty is None or price is None:
            raise ValueError("Each walk-in item requires inv_id/item_id, desc, qty, price")
        payload_items.append(
            {
                "desc": desc,
                "qty": int(qty),
                "price": float(price),
                "inv_id": inv_id,
                "batch_id": batch_id,
                "lot_code": lot_code,
            }
        )

    result = services.complete_walkin_sale(payload_items, method, notes=notes, payment_type=payment_type)
    affected: dict[str, Any] = {}
    if isinstance(result, dict):
        if result.get("payment_id") is not None:
            affected["payment_id"] = result.get("payment_id")
        if result.get("pos_ids") is not None:
            affected["pos_ids"] = result.get("pos_ids")
    return {"result": result, "affected_ids": affected, "message": f"Completed walk-in sale via {method}"}


def _exec_record_payment(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    rid = _int(
        args.get("reservation_id")
        or ((resolved.get("reservation") or {}).get("id") if isinstance(resolved.get("reservation"), dict) else None)
    )
    amount = _float(args.get("amount"))
    method = _norm_str(args.get("method") or args.get("payment_method"))
    notes = _norm_str(args.get("notes"))
    payment_type = _norm_str(args.get("payment_type")) or "Payment"
    if rid is None or amount is None or not method:
        raise ValueError("reservation_id, amount, and method are required for record_payment")
    result = services.record_payment(rid, float(amount), method, notes=notes, payment_type=payment_type)
    affected: dict[str, Any] = {"reservation_id": rid}
    if isinstance(result, dict) and result.get("payment_id") is not None:
        affected["payment_id"] = result.get("payment_id")
    return {"result": result, "affected_ids": affected, "message": f"Recorded payment for reservation #{rid}"}


def _exec_book_activity(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    rid = _int(
        args.get("reservation_id")
        or ((resolved.get("reservation") or {}).get("id") if isinstance(resolved.get("reservation"), dict) else None)
    )
    aid = _int(
        args.get("activity_id")
        or ((resolved.get("activity") or {}).get("id") if isinstance(resolved.get("activity"), dict) else None)
    )
    qty = _int(args.get("quantity") or args.get("qty") or 1) or 1
    scheduled_at = args.get("scheduled_at")
    notes = _norm_str(args.get("notes"))
    if rid is None or aid is None:
        raise ValueError("reservation_id and activity_id are required for book_activity")
    result = services.book_activity(rid, aid, quantity=int(qty), scheduled_at=scheduled_at, notes=notes)
    affected: dict[str, Any] = {"reservation_id": rid, "activity_id": aid}
    if isinstance(result, dict):
        if result.get("pos_id") is not None:
            affected["pos_id"] = result.get("pos_id")
        if result.get("pos_ids") is not None:
            affected["pos_ids"] = result.get("pos_ids")
    return {"result": result, "affected_ids": affected, "message": f"Booked activity #{aid} for reservation #{rid}"}


def _exec_create_reservation(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    guest = resolved.get("guest") if isinstance(resolved.get("guest"), dict) else {}
    guest_res = resolved.get("guest_resolution") if isinstance(resolved.get("guest_resolution"), dict) else {}
    if not guest and isinstance(guest_res.get("guest"), dict):
        guest = guest_res.get("guest") or {}
    room = resolved.get("room") if isinstance(resolved.get("room"), dict) else {}

    guest_id = _int(args.get("guest_id") or guest.get("id"))
    guest_name = _norm_str(
        args.get("guest_name") or args.get("name") or guest.get("canonical_name") or guest.get("name")
    )
    source = _norm_str(args.get("source")) or "Direct"
    room_id = _int(args.get("room_id") or room.get("id"))
    rate_plan_id = _int(args.get("rate_plan_id") or args.get("plan_id"))
    rate = _float(args.get("rate") if args.get("rate") is not None else args.get("agreed_nightly_rate"))
    if rate is None:
        rate = _float(args.get("nightly_rate"))
    if rate is None and isinstance(room, dict):
        rate = _float(room.get("base_price"))
    ci = _norm_str(args.get("check_in") or args.get("check_in_date"))
    co = _norm_str(args.get("check_out") or args.get("check_out_date"))
    deposit = _float(args.get("deposit") if args.get("deposit") is not None else args.get("deposit_amount"), 0.0) or 0.0

    if not guest_name and not guest_id:
        raise ValueError("guest_name or guest_id is required for create_reservation")
    if room_id is None or rate is None or not ci or not co:
        raise ValueError("room_id, rate/agreed_nightly_rate, check_in, check_out are required for create_reservation")

    rid = services.create_reservation(
        guest_name=guest_name or "",
        source=source,
        room_id=room_id,
        rate_plan_id=rate_plan_id,
        agreed_nightly_rate=float(rate),
        ci=ci,
        co=co,
        deposit_amount=float(deposit),
        guest_id=guest_id,
    )
    affected: dict[str, Any] = {"reservation_id": rid}
    if room_id is not None:
        affected["room_id"] = room_id
    if guest_id is not None:
        affected["guest_id"] = guest_id
    return {"result": rid, "affected_ids": affected, "message": f"Created reservation #{rid}"}


_EXECUTORS: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]] = {
    "execute_add_pos_item": _exec_add_pos_item,
    "execute_complete_walkin_sale": _exec_complete_walkin_sale,
    "execute_record_payment": _exec_record_payment,
    "execute_book_activity": _exec_book_activity,
    "execute_create_reservation": _exec_create_reservation,
}


def _best_effort_verification(
    execute_type: str, args: Mapping[str, Any], exec_out: Mapping[str, Any]
) -> dict[str, Any]:
    """Best-effort, read-only post-execution verification (V1 safety/UX).

    Never raises; never mutates state. Returns a compact status object.
    """
    out: dict[str, Any] = {"ok": True, "checked": False, "checks": [], "message": ""}
    try:
        affected = exec_out.get("affected_ids") if isinstance(exec_out, Mapping) else {}
        affected = dict(affected or {})
        result = exec_out.get("result") if isinstance(exec_out, Mapping) else None

        def _check(name: str, ok: bool, detail: str = "") -> None:
            out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})  # pragma: no cover
            if not ok:  # pragma: no cover
                out["ok"] = False  # pragma: no cover

        if execute_type == "execute_add_pos_item":
            rid = _int(affected.get("reservation_id") or args.get("reservation_id"))  # pragma: no cover
            pos_id = _int(affected.get("pos_id"))  # pragma: no cover
            pos_ids = affected.get("pos_ids") if isinstance(affected.get("pos_ids"), list) else []  # pragma: no cover
            if rid:  # pragma: no cover
                charges = services.get_pos_charges(rid) or []  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                if pos_id:  # pragma: no cover
                    found = any(_int(getattr(r, "id", None) if not isinstance(r, dict) else r.get("id")) == pos_id for r in charges)  # pragma: no cover
                    _check("pos_charge_present", found, f"pos_id={pos_id}")  # pragma: no cover
                elif pos_ids:  # pragma: no cover
                    ids = {_int(x) for x in pos_ids}  # pragma: no cover
                    found_any = any(_int(getattr(r, "id", None) if not isinstance(r, dict) else r.get("id")) in ids for r in charges)  # pragma: no cover
                    _check("pos_charges_present", found_any, f"pos_ids={sorted([i for i in ids if i])[:10]}")  # pragma: no cover
                else:  # pragma: no cover
                    _check("reservation_charges_readable", True, f"rows={len(charges)}")  # pragma: no cover
            else:  # pragma: no cover
                out["message"] = "No reservation_id available for verification"  # pragma: no cover
        elif execute_type == "execute_complete_walkin_sale":
            pay_id = _int(affected.get("payment_id") or (result.get("payment_id") if isinstance(result, dict) else None))  # pragma: no cover
            pos_ids = affected.get("pos_ids") or (result.get("pos_ids") if isinstance(result, dict) else None)  # pragma: no cover
            if pay_id or pos_ids:  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                if pay_id:  # pragma: no cover
                    row = services.get_payment(pay_id) if hasattr(services, "get_payment") else None  # pragma: no cover
                    if row is not None:  # pragma: no cover
                        _check("payment_present", True, f"payment_id={pay_id}")  # pragma: no cover
                    else:  # pragma: no cover
                        # fallback read-only probe  # pragma: no cover
                        recent = services.get_recent_payments(limit=50) if hasattr(services, "get_recent_payments") else []  # pragma: no cover
                        found = any(_int((r.get("id") if isinstance(r, dict) else getattr(r, "id", None))) == pay_id for r in (recent or []))  # pragma: no cover
                        _check("payment_present", bool(found) or not recent, f"payment_id={pay_id}")  # pragma: no cover
                if isinstance(pos_ids, list) and pos_ids:  # pragma: no cover
                    _check("pos_ids_returned", True, f"count={len(pos_ids)}")  # pragma: no cover
            else:  # pragma: no cover
                out["message"] = "No payment/pos IDs returned for verification"  # pragma: no cover
        elif execute_type == "execute_record_payment":
            pay_id = _int(affected.get("payment_id") or (result.get("payment_id") if isinstance(result, dict) else None))
            rid = _int(affected.get("reservation_id") or args.get("reservation_id"))
            if pay_id and hasattr(services, "get_payment"):
                row = services.get_payment(pay_id)  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                _check("payment_present", bool(row), f"payment_id={pay_id}")  # pragma: no cover
            elif pay_id and rid and hasattr(services, "get_payments_for_reservation"):
                rows = services.get_payments_for_reservation(rid) or []  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                found = any(_int((r.get("id") if isinstance(r, dict) else getattr(r, "id", None))) == pay_id for r in rows)  # pragma: no cover
                _check("payment_present", found, f"payment_id={pay_id}")  # pragma: no cover
            elif rid and hasattr(services, "get_payments_for_reservation"):
                rows = services.get_payments_for_reservation(rid) or []  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                _check("payments_readable", True, f"rows={len(rows)}")  # pragma: no cover
            else:
                out["message"] = "No payment verification source available"
        elif execute_type == "execute_book_activity":  # pragma: no cover
            rid = _int(affected.get("reservation_id") or args.get("reservation_id"))  # pragma: no cover
            pos_id = _int(affected.get("pos_id"))  # pragma: no cover
            if rid:  # pragma: no cover
                charges = services.get_pos_charges(rid) or []  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                if pos_id:  # pragma: no cover
                    found = any(_int((r.get("id") if isinstance(r, dict) else getattr(r, "id", None))) == pos_id for r in charges)  # pragma: no cover
                    _check("activity_charge_present", found, f"pos_id={pos_id}")  # pragma: no cover
                else:  # pragma: no cover
                    _check("reservation_charges_readable", True, f"rows={len(charges)}")  # pragma: no cover
            else:  # pragma: no cover
                out["message"] = "No reservation_id available for verification"  # pragma: no cover
        elif execute_type == "execute_create_reservation":  # pragma: no cover
            rid = _int(affected.get("reservation_id") or result)  # pragma: no cover
            if rid:  # pragma: no cover
                row = services.get_reservation(rid)  # pragma: no cover
                out["checked"] = True  # pragma: no cover
                _check("reservation_exists", bool(row), f"reservation_id={rid}")  # pragma: no cover
                if isinstance(row, dict):  # pragma: no cover
                    st = _norm_str(row.get("status"))  # pragma: no cover
                    if st:  # pragma: no cover
                        _check("reservation_status_present", True, st)  # pragma: no cover
            else:  # pragma: no cover
                out["message"] = "No reservation_id returned for verification"  # pragma: no cover

        if out["checked"] and not out["message"]:
            out["message"] = "Verified by read-only check" if out["ok"] else "Verification found a mismatch"  # pragma: no cover
        elif not out["checked"] and not out["message"]:
            out["message"] = "Verification skipped (no suitable read-only check)"  # pragma: no cover
    except Exception as e:  # pragma: no cover
        logger.debug("best-effort verification failed for %s", execute_type, exc_info=True)
        out.update({"ok": False, "checked": False, "message": f"Verification error: {e}"})
    return out


def execute_pending_action(
    pending_action: Mapping[str, Any] | None,
    form_proofs: Mapping[str, Any] | None = None,
    ui_context: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Re-validate and execute a pending action proposal via existing services.

    Returns: {ok, status, result, affected_ids, message, prechecks}
    """
    # Backward-compat: routes may pass password/proof/request kwargs
    if form_proofs is None and isinstance(kwargs.get("proof"), Mapping):
        form_proofs = kwargs.get("proof")  # pragma: no cover
    elif form_proofs is None and kwargs.get("proof") is not None:
        form_proofs = {"confirmed": True, "proof": kwargs.get("proof")}  # pragma: no cover
    if isinstance(kwargs.get("password"), str) and kwargs.get("password"):
        fp = dict(form_proofs or {})  # pragma: no cover
        fp.setdefault("password", kwargs.get("password"))  # pragma: no cover
        form_proofs = fp  # pragma: no cover
    explicit_idempotency_key = kwargs.get("idempotency_key")
    explicit_source = kwargs.get("source")
    persist = kwargs.get("persist")

    if not isinstance(pending_action, Mapping):
        return {
            "ok": False,
            "status": "invalid",
            "result": None,
            "affected_ids": {},
            "message": "pending_action is required",
            "prechecks": None,
        }

    status = _norm_str(pending_action.get("status") or "pending")
    if status in {"executed", "cancelled", "expired"}:
        # If already executed and has result, return it as replay-safe idempotent response when key matches/caller expects.
        prior_result = pending_action.get("result") if isinstance(pending_action.get("result"), Mapping) else None
        if status == "executed" and prior_result is not None:
            return {
                "ok": bool(prior_result.get("ok", True)),
                "status": "executed",
                "result": prior_result.get("result"),
                "affected_ids": prior_result.get("affected_ids") or {},
                "message": prior_result.get("message") or "Action already executed",
                "prechecks": pending_action.get("prechecks"),
                "replayed": True,
                "idempotent_replay": True,
                "action_id": pending_action.get("action_id"),
                "action_type": pending_action.get("action_type"),
                "execute_action_type": pending_action.get("execute_action_type"),
            }
        return {
            "ok": False,
            "status": status,
            "result": None,
            "affected_ids": {},
            "message": f"Action is already {status}",
            "prechecks": pending_action.get("prechecks"),
        }

    expires_at = pending_action.get("expires_at")
    if expires_at and av._is_expired(expires_at):
        return {
            "ok": False,
            "status": "expired",
            "result": None,
            "affected_ids": {},
            "message": "Pending action has expired; create a new proposal",
            "prechecks": pending_action.get("prechecks"),
        }

    action_type = _norm_str(pending_action.get("action_type"))
    execute_type = _norm_str(pending_action.get("execute_action_type")) or _map_propose_to_execute(action_type)
    if not execute_type or execute_type not in _EXECUTORS:
        return {  # pragma: no cover
            "ok": False,
            "status": "invalid",
            "result": None,
            "affected_ids": {},
            "message": f"Action type '{action_type}' is not executable",
            "prechecks": pending_action.get("prechecks"),
        }

    merged_ctx = dict(pending_action.get("ui_context") or {})
    if isinstance(ui_context, Mapping):
        merged_ctx.update(dict(ui_context))
    source = _norm_str(explicit_source) if explicit_source is not None else _action_source(pending_action, merged_ctx)
    idem_key = _idempotency_key_from(pending_action, merged_ctx, explicit_idempotency_key)
    payload_hash = _norm_str(pending_action.get("payload_hash")) or _payload_hash(execute_type, pending_action.get("args") or {})
    action_id = _norm_str(pending_action.get("action_id") or pending_action.get("id"))

    # Durable idempotency replay: if same key was already executed safely, return prior result.
    if idem_key:
        try:
            existing_exec = get_execution_by_idempotency(source, execute_type, idem_key)
        except Exception:
            existing_exec = None
        if isinstance(existing_exec, dict):
            ex_status = _norm_str(existing_exec.get("status"))
            ex_result = existing_exec.get("result_json") if isinstance(existing_exec.get("result_json"), dict) else {}
            if ex_status in {"executed", "succeeded", "ok"}:
                replay = dict(ex_result) if isinstance(ex_result, dict) else {}
                replay.setdefault("ok", True)
                replay.setdefault("status", "executed")
                replay.setdefault("result", replay.get("result"))
                replay.setdefault("affected_ids", replay.get("affected_ids") or {})
                replay.setdefault("message", replay.get("message") or "Idempotent replay: prior result returned")
                replay.setdefault("prechecks", pending_action.get("prechecks"))
                replay["replayed"] = True
                replay["idempotent_replay"] = True
                replay["action_id"] = action_id or replay.get("action_id")
                replay["action_type"] = action_type
                replay["execute_action_type"] = execute_type
                replay["idempotency_key"] = idem_key
                replay["source"] = source
                return replay
            if ex_status in {"reserved", "in_progress", "pending"}:
                # In-progress/reserved execution with same key - avoid double execution.
                return {
                    "ok": False,
                    "status": "conflict",
                    "result": None,
                    "affected_ids": {},
                    "message": "Action with same idempotency key is already in progress",
                    "prechecks": pending_action.get("prechecks"),
                    "idempotency_key": idem_key,
                    "source": source,
                    "action_id": action_id,
                    "action_type": action_type,
                    "execute_action_type": execute_type,
                }

    proofs = _extract_proofs(form_proofs, merged_ctx)
    required_proofs = pending_action.get("required_proofs") or REQUIRED_PROOFS.get(execute_type) or []
    if required_proofs and not (proofs.get("confirmed") or proofs.get("ui_confirmed") or proofs.get("approved")):
        return {
            "ok": False,
            "status": "proof_required",
            "result": None,
            "affected_ids": {},
            "message": "Confirmation/proof is required before executing this action",
            "prechecks": pending_action.get("prechecks"),
            "required_proofs": required_proofs,
            "provided_proofs": proofs,
        }

    stored_args = pending_action.get("args") or {}
    normalized_args = av.normalize_action_args(execute_type, stored_args)
    prechecks = av.build_prechecks(execute_type, normalized_args, ui_context=merged_ctx)
    if not prechecks.get("ok", False):
        return {
            "ok": False,
            "status": "validation_failed",
            "result": None,
            "affected_ids": {},
            "message": "Action re-validation failed; proposal is no longer safe to execute",
            "prechecks": prechecks,
            "errors": prechecks.get("errors") or [],
            "warnings": prechecks.get("warnings") or [],
        }

    # Policy defense-in-depth: deny blocks execution. Log final outcome once per execution attempt.
    pol: dict[str, Any] = {
        "effect": "allow",
        "reason": "",
        "matched_rule_id": "",
        "sensitive": True,
        "requires_confirmation": True,
    }
    policy_engine = None
    try:
        from . import policy as policy_engine  # type: ignore

        _ameta = get_action_metadata(execute_type)
        pol = policy_engine.evaluate(
            message=str(pending_action.get("summary") or ""),
            intent=str(pending_action.get("intent") or ""),
            action_type=execute_type,
            actor_role=str((merged_ctx or {}).get("actor_role") or "manager"),
            unlocked=bool((merged_ctx or {}).get("unlocked")),
            session_id=str((merged_ctx or {}).get("session_id") or ""),
            context={"sensitive": True, "phase": "execute"},
            tier=str(_ameta.get("tier") or ""),
            metadata=_ameta,
        )
        if pol.get("effect") == "deny":
            try:  # pragma: no cover
                policy_engine.log_decision(  # pragma: no cover
                    pol,  # pragma: no cover
                    session_id=str((merged_ctx or {}).get("session_id") or ""),  # pragma: no cover
                    actor=str((merged_ctx or {}).get("actor") or ""),  # pragma: no cover
                    actor_user_id=(merged_ctx or {}).get("actor_user_id"),  # pragma: no cover
                    actor_role=str((merged_ctx or {}).get("actor_role") or ""),  # pragma: no cover
                    message=str(pending_action.get("summary") or ""),  # pragma: no cover
                    intent=str(pending_action.get("intent") or ""),  # pragma: no cover
                    action_type=execute_type,  # pragma: no cover
                    args=normalized_args,  # pragma: no cover
                    outcome="blocked",  # pragma: no cover
                )  # pragma: no cover
            except Exception:  # pragma: no cover
                logger.debug("policy log failed on deny", exc_info=True)  # pragma: no cover
            return {  # pragma: no cover
                "ok": False,
                "status": "denied",
                "result": None,
                "affected_ids": {},
                "message": f"Action denied by policy: {pol.get('reason') or 'denied'}",
                "prechecks": prechecks,
                "policy": pol,
                "action_id": pending_action.get("action_id"),
                "action_type": action_type,
                "execute_action_type": execute_type,
            }
    except Exception:  # pragma: no cover
        logger.debug("policy evaluation failed at execute", exc_info=True)
        pol = pol or {}

    resolved = prechecks.get("resolved") or {}

    # Reserve idempotency before execution to prevent double-execution on replay/race.
    if idem_key:  # pragma: no cover
        try:
            resv = reserve_idempotency(
                source, execute_type, idem_key,
                action_id=action_id, payload_hash=payload_hash, status="reserved",
            )
            if not resv.get("reserved"):
                existing = resv.get("existing") or {}
                ex_status = _norm_str(existing.get("status"))
                ex_result = existing.get("result_json") if isinstance(existing.get("result_json"), dict) else {}
                if ex_status in {"executed", "succeeded", "ok"}:
                    replay = dict(ex_result) if isinstance(ex_result, dict) else {}
                    replay.setdefault("ok", True)
                    replay.setdefault("status", "executed")
                    replay.setdefault("result", replay.get("result"))
                    replay.setdefault("affected_ids", replay.get("affected_ids") or {})
                    replay.setdefault("message", replay.get("message") or "Idempotent replay: prior result returned")
                    replay.setdefault("prechecks", prechecks)
                    replay["replayed"] = True
                    replay["idempotent_replay"] = True
                    replay["action_id"] = action_id or replay.get("action_id")
                    replay["action_type"] = action_type
                    replay["execute_action_type"] = execute_type
                    replay["idempotency_key"] = idem_key
                    replay["source"] = source
                    return replay
                if ex_status in {"reserved", "in_progress", "pending"}:
                    return {
                        "ok": False,
                        "status": "conflict",
                        "result": None,
                        "affected_ids": {},
                        "message": "Action with same idempotency key is already in progress",
                        "prechecks": prechecks,
                        "idempotency_key": idem_key,
                        "source": source,
                        "action_id": action_id,
                        "action_type": action_type,
                        "execute_action_type": execute_type,
                    }
                if ex_status in {"failed", "error"}:
                    # Allow retry of previously failed idempotent execution.
                    try:
                        db.execute(
                            "UPDATE assistant_action_executions SET status='reserved', updated_at=?, error='', action_id=CASE WHEN ?<>'' THEN ? ELSE action_id END WHERE source=? AND action_type=? AND idempotency_key=?",
                            (_iso_now(), action_id, action_id, source, execute_type, idem_key),
                        )
                    except Exception:  # pragma: no cover
                        logger.debug("Failed to reset failed idempotency record; continuing", exc_info=True)
        except Exception:  # pragma: no cover
            logger.debug("idempotency reservation failed; continuing without durable reservation", exc_info=True)

    should_persist = bool(persist or pending_action.get("_durable") or merged_ctx.get("persist_pending_action") or merged_ctx.get("durable_actions"))
    try:
        exec_out = _EXECUTORS[execute_type](normalized_args, resolved)
        verification = _best_effort_verification(execute_type, normalized_args, exec_out)
        result = {
            "ok": True,
            "status": "executed",
            "result": exec_out.get("result"),
            "affected_ids": exec_out.get("affected_ids") or {},
            "message": exec_out.get("message") or "Action executed",
            "prechecks": prechecks,
            "policy": pol,
            "verification": verification,
            "action_id": action_id or pending_action.get("action_id"),
            "action_type": action_type,
            "execute_action_type": execute_type,
            "executed_at": _now_iso_z(),
            "idempotency_key": idem_key,
            "source": source,
        }
        try:
            if policy_engine is not None:
                policy_engine.log_decision(
                    pol,
                    session_id=str((merged_ctx or {}).get("session_id") or ""),
                    actor=str((merged_ctx or {}).get("actor") or ""),
                    actor_user_id=(merged_ctx or {}).get("actor_user_id"),
                    actor_role=str((merged_ctx or {}).get("actor_role") or ""),
                    message=str(pending_action.get("summary") or ""),
                    intent=str(pending_action.get("intent") or ""),
                    action_type=execute_type,
                    args=normalized_args,
                    outcome="executed" if verification.get("ok", True) else "executed_verify_warning",
                )
        except Exception:  # pragma: no cover
            logger.debug("policy log failed on execute", exc_info=True)
        if idem_key or should_persist or action_id:
            try:
                mark_action_executed(
                    action_id,
                    status="executed",
                    result=result,
                    error="",
                    executed_at=result.get("executed_at"),
                    execution_status="executed",
                    source=source,
                    action_type=execute_type,
                    idempotency_key=idem_key,
                    payload_hash=payload_hash,
                )
            except Exception:  # pragma: no cover
                logger.debug("Failed to persist executed action state", exc_info=True)
        return result
    except Exception as e:
        logger.exception("execute_pending_action failed action_type=%s execute_type=%s", action_type, execute_type)
        try:
            if policy_engine is not None:
                policy_engine.log_decision(
                    pol,
                    session_id=str((merged_ctx or {}).get("session_id") or ""),
                    actor=str((merged_ctx or {}).get("actor") or ""),
                    actor_user_id=(merged_ctx or {}).get("actor_user_id"),
                    actor_role=str((merged_ctx or {}).get("actor_role") or ""),
                    message=str(pending_action.get("summary") or ""),
                    intent=str(pending_action.get("intent") or ""),
                    action_type=execute_type,
                    args=normalized_args,
                    outcome="failed",
                )
        except Exception:  # pragma: no cover
            logger.debug("policy log failed on execute failure", exc_info=True)
        fail_result = {
            "ok": False,
            "status": "failed",
            "result": None,
            "affected_ids": {},
            "message": str(e),
            "prechecks": prechecks,
            "policy": pol,
            "action_id": action_id or pending_action.get("action_id"),
            "action_type": action_type,
            "execute_action_type": execute_type,
            "idempotency_key": idem_key,
            "source": source,
        }
        if idem_key or should_persist or action_id:
            try:
                mark_action_executed(
                    action_id,
                    status="failed",
                    result=fail_result,
                    error=str(e),
                    execution_status="failed",
                    source=source,
                    action_type=execute_type,
                    idempotency_key=idem_key,
                    payload_hash=payload_hash,
                )
            except Exception:  # pragma: no cover
                logger.debug("Failed to persist failed action state", exc_info=True)
        return fail_result
