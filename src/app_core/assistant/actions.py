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
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from . import action_validation as av
from .common import _safe_int
from .. import db, services

logger = logging.getLogger(__name__)

# Generated views over canonical write specs (no independent hardcoded lists).
from .. import action_registry as _action_registry

PROPOSAL_ACTION_TYPES = set(getattr(av, "PROPOSAL_ACTION_TYPES", ()) or _action_registry.action_map().keys())
EXECUTE_ACTION_TYPES = set(getattr(av, "EXECUTE_ACTION_TYPES", ()) or _action_registry.executor_keys())

# Metadata only: callers/UI/web layers must enforce actual proofs.
# REQUIRED_PROOFS is a generated view over canonical write specs.
REQUIRED_PROOFS = _action_registry.required_proofs()


# B1 canonical action metadata (proposal + execute write actions).
# ACTION_METADATA is a generated view over canonical write specs.
ACTION_METADATA: dict[str, dict[str, Any]] = _action_registry.action_metadata()

# Generated canonical schemas for model-facing preview + execution consumers.
GENERATED_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.assistant_schemas()
PREVIEW_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.preview_schemas()
PROPOSAL_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.proposal_schemas()
EXECUTION_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.execution_schemas()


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


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _dict_or_empty(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}


def _now_iso_z() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"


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
    if ptype in {"preview_create_order", "propose_create_order"}:
        name = preview.get("customer_name") or args.get("customer_name") or args.get("name") or "customer"
        count = preview.get("item_count")
        if count is None and isinstance(args.get("items"), list):
            count = len(args.get("items") or [])
        total = preview.get("estimated_total")
        return f"Create order for {name} ({count or 0} item(s), est total {total})"
    if ptype in {"preview_record_order_payment", "propose_record_order_payment"}:
        oid = preview.get("order_id") or args.get("order_id")
        amt = preview.get("amount") or args.get("amount")
        method = preview.get("method") or args.get("method")
        return f"Record payment {amt} via {method} for order #{oid}"
    if ptype in {"preview_update_order_status", "propose_update_order_status"}:
        oid = preview.get("order_id") or args.get("order_id")
        status = preview.get("status") or args.get("status")
        return f"Update order #{oid} status to {status}"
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


def _json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return "{}"


def _json_loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def _action_source(pending_action: Mapping[str, Any] | None = None, ui_context: Mapping[str, Any] | None = None) -> str:
    if isinstance(pending_action, Mapping):
        src = _norm_str(
            pending_action.get("source") or (pending_action.get("ui_context") or {}).get("source")
            if isinstance(pending_action.get("ui_context"), Mapping)
            else pending_action.get("source")
        )
        if src:
            return src
    if isinstance(ui_context, Mapping):
        src = _norm_str(ui_context.get("source") or ui_context.get("channel") or ui_context.get("surface"))
        if src:
            return src
    return ""


def _idempotency_key_from(
    pending_action: Mapping[str, Any] | None = None, ui_context: Mapping[str, Any] | None = None, explicit: Any = None
) -> str:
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


def _auto_idempotency_key(action_type: str, action_id: str, payload_hash: str) -> str:
    """Server-side idempotency key derived from action identity + payload (P5-2).

    Explicit caller keys always win; this is the default so a double-Allow of
    the same pending action executes exactly once.
    """
    raw = f"{_norm_str(action_type)}|{_norm_str(action_id)}|{_norm_str(payload_hash)}"
    return "auto-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _pending_row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        d = dict(row)
    else:
        try:
            d = {k: row[k] for k in row.keys()}
        except Exception:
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
        "args": payload.get("args")
        if isinstance(payload, Mapping) and isinstance(payload.get("args"), Mapping)
        else (payload if isinstance(payload, Mapping) else {}),
        "payload": payload if isinstance(payload, Mapping) else {},
        "payload_hash": _norm_str(d.get("payload_hash")),
        "prechecks": prechecks if isinstance(prechecks, Mapping) else {},
        "preview": (prechecks.get("preview") if isinstance(prechecks, Mapping) else None)
        or (payload.get("preview") if isinstance(payload, Mapping) else None)
        or {},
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
        "summary": (payload.get("summary") if isinstance(payload, Mapping) else "")
        or _summary_for(
            action_type,
            _mapping_or_empty(prechecks),
            _mapping_or_empty(payload.get("args") if isinstance(payload, Mapping) else None),
        ),
        "ui_context": payload.get("ui_context")
        if isinstance(payload, Mapping) and isinstance(payload.get("ui_context"), Mapping)
        else {},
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
    ctx: Mapping[str, Any] = _mapping_or_empty(a.get("ui_context"))
    src = _norm_str(source) if source is not None else (_norm_str(a.get("source")) or _action_source(a, ctx))
    sid = (
        _norm_str(session_id)
        if session_id is not None
        else (_norm_str(a.get("session_id")) or _norm_str(ctx.get("session_id")))
    )
    actr = _norm_str(actor) if actor is not None else (_norm_str(a.get("actor")) or _norm_str(ctx.get("actor")))
    idem = _idempotency_key_from(a, ctx, idempotency_key)
    args: Mapping[str, Any] = _mapping_or_empty(a.get("args"))
    prechecks: Mapping[str, Any] = _mapping_or_empty(a.get("prechecks"))
    result_json = a.get("result_json")
    result_value = a.get("result")
    result: Mapping[str, Any] = (
        result_json if isinstance(result_json, Mapping) else (result_value if isinstance(result_value, Mapping) else {})
    )
    payload: Mapping[str, Any] = _mapping_or_empty(a.get("payload"))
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
            action_id,
            action_type,
            execute_type,
            tier,
            status,
            actr,
            src,
            sid,
            _json_dumps(payload_obj),
            payload_hash,
            _json_dumps(prechecks),
            _json_dumps(result),
            error,
            idem,
            requires_confirmation,
            requires_unlock,
            expires_at,
            created_at,
            updated_at,
            executed_at,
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
        return {
            "ok": False,
            "reserved": False,
            "existing": None,
            "record": None,
            "error": "idempotency_key is required",
        }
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
                rec["source"],
                rec["action_type"],
                rec["idempotency_key"],
                rec["action_id"],
                rec["payload_hash"],
                rec["status"],
                _json_dumps(rec["result_json"]),
                rec["error"],
                rec["created_at"],
                rec["updated_at"],
            ),
        )
        existing = get_execution_by_idempotency(src, at, key)
        return {"ok": True, "reserved": True, "existing": None, "record": existing}
    except sqlite3.IntegrityError:
        existing = get_execution_by_idempotency(src, at, key)
        return {"ok": True, "reserved": False, "existing": existing, "record": existing}
    except Exception as e:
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
        ex_status = _norm_str(execution_status) or (
            "executed" if status == "executed" else ("failed" if status == "failed" else status)
        )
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
            (
                src,
                at,
                key,
                aid,
                _norm_str(payload_hash),
                ex_status,
                _json_dumps(result_obj),
                _norm_str(error),
                now,
                now,
            ),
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
    action_id = _generate_action_id()
    payload_hash = _payload_hash(_map_propose_to_execute(action_type) or action_type, normalized_args)
    idem = _idempotency_key_from({"args": normalized_args, "ui_context": ui_ctx}, ui_ctx, idempotency_key)
    if not idem:
        # P5-2: every proposal carries a server-side idempotency key by default.
        idem = _auto_idempotency_key(action_type, action_id, payload_hash)
    src = _norm_str(source) if source is not None else _action_source({"ui_context": ui_ctx}, ui_ctx)
    sid = _norm_str(session_id) if session_id is not None else _norm_str(ui_ctx.get("session_id"))
    actr = _norm_str(actor) if actor is not None else _norm_str(ui_ctx.get("actor"))

    prechecks = av.build_prechecks(action_type, normalized_args, ui_context=ui_ctx)
    if not prechecks.get("ok", False):
        pol = (
            ((prechecks.get("resolved") or {}).get("action_policy"))
            if isinstance(prechecks.get("resolved"), dict)
            else None
        )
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
            # Audit policy denials even when prechecks fail first, so the
            # audit trail shows the blocked decision (deny + action_type).
            if str(pol.get("effect") or "").lower() == "deny":
                try:
                    from . import policy as _policy_engine

                    _policy_engine.log_decision(
                        pol,
                        session_id=sid,
                        actor=actr,
                        actor_user_id=ui_ctx.get("actor_user_id"),
                        actor_role=str(ui_ctx.get("actor_role") or ""),
                        message=str(ui_ctx.get("message") or ""),
                        intent=str(ui_ctx.get("intent") or ""),
                        action_type=action_type,
                        args=normalized_args,
                        outcome="blocked",
                    )
                except Exception:
                    logger.debug("policy audit log (precheck deny) failed", exc_info=True)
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
            pol,
            session_id=str(ui_ctx.get("session_id") or sid or ""),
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
            return {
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
    except Exception:
        logger.debug("policy evaluation failed at propose", exc_info=True)
        pol = {"effect": "deny", "reason": "Policy evaluation failed; proposal denied (fail closed).", "matched_rule_id": "", "sensitive": True, "requires_confirmation": True, "requires_unlock": True}

    if pol.get("effect") == "deny":
        return {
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
        "payload_hash": payload_hash,
        # Generated canonical schemas; no per-workflow schema drift.
        "schema": _action_registry.assistant_schema(action_type),
        "preview_schema": _action_registry.preview_schema(action_type),
        "execution_schema": _action_registry.execution_schema(action_type),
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
        except Exception:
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


# ── Execution wrappers (call the canonical command layer) ─────────────────────


def _command_context(resolved: Mapping[str, Any]) -> Any:
    """Build canonical context from assistant re-validation, without trusting model args."""
    from ..commands import ActionContext

    ui = resolved.get("ui_context") if isinstance(resolved.get("ui_context"), Mapping) else {}
    ui = dict(ui or {})
    proofs = ui.get("proofs") if isinstance(ui.get("proofs"), Mapping) else {}
    return ActionContext(
        source=str(ui.get("source") or "assistant"),
        actor=str(ui.get("actor") or "manager"),
        actor_user_id=ui.get("actor_user_id"),
        actor_role=str(ui.get("actor_role") or ""),
        tenant_id=str(ui.get("tenant_id") or "local-default"),
        session_id=str(ui.get("session_id") or ""),
        unlocked=bool(ui.get("unlocked")),
        # P0-4: do NOT hard-code confirmed=True. Derive from the server-verified
        # ui_context proof state; caller-supplied confirmation must not substitute
        # for a durable server-issued unlock/proof.
        confirmed=bool(ui.get("confirmed")),
        proofs=dict(proofs or {}),
        request_id=str(ui.get("request_id") or ""),
        idempotency_key=str(ui.get("idempotency_key") or ""),
    )


def _ar_keys(action_type: str, name: str, exclude: tuple[str, ...] = ()) -> list[str]:
    """Canonical source key list for an input (name + aliases + command key), from generated schema."""
    generated = []
    try:
        for inp in _action_registry.executor_argument_map(action_type):
            if inp.get("name") == name or inp.get("command_key") == name:
                generated = list(inp.get("source_keys") or [])
                break
    except Exception:
        generated = []
    if not generated:
        try:
            generated = list(_action_registry.source_keys(action_type, name))
        except Exception:
            generated = [name]
    keys = [k for k in generated if k not in exclude]
    return keys


def _pick(args: Mapping[str, Any], keys: list[str]) -> Any:
    """First truthy value among keys (matches existing `or`-chain semantics)."""
    for k in keys:
        v = args.get(k)
        if v:
            return v
    return None


def _pick_present(args: Mapping[str, Any], keys: list[str], default: Any = None) -> Any:
    """First key with a non-None value (explicit falsey values win)."""
    for k in keys:
        if k in args and args.get(k) is not None:
            return args[k]
    return default


def _first_present(args: Mapping[str, Any], keys: list[str]) -> Any:
    """First key actually present (key-present-wins; matches `dict.get(k, default)` chains)."""
    for k in keys:
        if k in args:
            return args[k]
    return None


def _resolve_fallback(resolved: Mapping[str, Any], action_type: str, name: str) -> Any:
    """Resolve executor fallback chain from generated `resolved_fallbacks` metadata."""
    generated: list[str] = []
    for inp in _action_registry.executor_argument_map(action_type):
        if inp.get("name") == name or inp.get("command_key") == name:
            generated = list(inp.get("resolved_fallbacks") or [])
            break
    if not generated:
        inp = _action_registry.input_spec(action_type, name)
        generated = list(inp.resolved_fallbacks if inp else ())
    for dotted in generated:
        v = _action_registry.resolve_resolved_path(resolved, dotted)
        if v:
            return v
    return None


def _exec_add_pos_item(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter; canonical execution lives in app_core.commands.

    Argument mapping (canonical key, source aliases, resolved fallbacks,
    defaults) is generated from the canonical registry schema for
    ``execute_add_pos_item``; outputs are unchanged.
    """
    from ..commands import execute_action

    item = _dict_or_empty(resolved.get("item"))
    batch = _dict_or_empty(resolved.get("batch"))
    reservation = _dict_or_empty(resolved.get("reservation"))
    canonical = dict(args)
    # canonical executor argument mapping (source aliases + resolved fallbacks + defaults)
    canonical.setdefault(
        "reservation_id", _pick(args, _ar_keys("execute_add_pos_item", "reservation_id")) or reservation.get("id")
    )
    canonical.setdefault(
        "inventory_item_id",
        _pick(args, _ar_keys("execute_add_pos_item", "item_id", exclude=("inventory_item_id",)))
        or _resolve_fallback(resolved, "execute_add_pos_item", "item_id"),
    )
    canonical.setdefault(
        "desc",
        _pick(args, _ar_keys("execute_add_pos_item", "desc")) or item.get("item_name") or item.get("name"),
    )
    canonical.setdefault(
        "price",
        _pick_present(
            args,
            _ar_keys("execute_add_pos_item", "price"),
            _resolve_fallback(resolved, "execute_add_pos_item", "price"),
        ),
    )
    canonical.setdefault("batch_id", _pick(args, _ar_keys("execute_add_pos_item", "batch_id")) or batch.get("id"))
    canonical.setdefault("lot_code", _pick(args, _ar_keys("execute_add_pos_item", "lot_code")) or batch.get("lot_code"))
    outcome = execute_action("add_pos_item", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    result = outcome.data
    rid = canonical.get("reservation_id") or reservation.get("id")
    return {
        "result": result,
        "affected_ids": outcome.effects,
        "message": f"Added POS item to reservation #{rid}" if rid is not None else "Added POS item",
    }


def _exec_complete_walkin_sale(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical walk-in execution."""
    from ..commands import execute_action

    # Keep legacy assistant contract: inventory name may be inferred, but price is explicit.
    items = args.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, Mapping) and item.get("price") is None and item.get("unit_price") is None:
                raise ValueError("Each walk-in item requires explicit price/unit_price")
    outcome = execute_action("complete_walkin_sale", args, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    method = _norm_str(_pick(args, _ar_keys("execute_complete_walkin_sale", "method")))
    return {
        "result": outcome.data,
        "affected_ids": outcome.effects,
        "message": f"Completed walk-in sale via {method}",
    }


def _exec_record_payment(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical payment execution."""
    from ..commands import execute_action

    canonical = dict(args)
    reservation = _dict_or_empty(resolved.get("reservation"))
    canonical.setdefault(
        "reservation_id", _pick(args, _ar_keys("execute_record_payment", "reservation_id")) or reservation.get("id")
    )
    outcome = execute_action("record_payment", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    rid = canonical.get("reservation_id") or reservation.get("id")
    message = f"Recorded payment for reservation #{rid}" if rid is not None else "Recorded walk-in payment"
    return {"result": outcome.data, "affected_ids": outcome.effects, "message": message}


def _exec_book_activity(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical activity execution."""
    from ..commands import execute_action

    canonical = dict(args)
    reservation = _dict_or_empty(resolved.get("reservation"))
    activity = _dict_or_empty(resolved.get("activity"))
    canonical.setdefault(
        "reservation_id", _pick(args, _ar_keys("execute_book_activity", "reservation_id")) or reservation.get("id")
    )
    canonical.setdefault(
        "activity_id", _pick(args, _ar_keys("execute_book_activity", "activity_id")) or activity.get("id")
    )
    outcome = execute_action("book_activity", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    rid = canonical.get("reservation_id") or reservation.get("id")
    aid = canonical.get("activity_id") or activity.get("id")
    return {
        "result": outcome.data,
        "affected_ids": outcome.effects,
        "message": f"Booked activity #{aid} for reservation #{rid}",
    }


def _exec_create_reservation(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical reservation execution."""
    from ..commands import execute_action

    guest = _dict_or_empty(resolved.get("guest"))
    guest_res = _dict_or_empty(resolved.get("guest_resolution"))
    if not guest and isinstance(guest_res.get("guest"), dict):
        guest = _dict_or_empty(guest_res.get("guest"))
    room = _dict_or_empty(resolved.get("room"))
    canonical = dict(args)
    canonical.setdefault("guest_id", _pick(args, _ar_keys("execute_create_reservation", "guest_id")) or guest.get("id"))
    canonical.setdefault(
        "guest_name",
        _pick(args, _ar_keys("execute_create_reservation", "guest_name"))
        or guest.get("canonical_name")
        or guest.get("name"),
    )
    canonical.setdefault("room_id", _pick(args, _ar_keys("execute_create_reservation", "room_id")) or room.get("id"))
    canonical.setdefault(
        "room_number",
        _pick(args, _ar_keys("execute_create_reservation", "room_number")) or room.get("room_number"),
    )
    canonical.setdefault("rate", _first_present(args, _ar_keys("execute_create_reservation", "rate")))
    outcome = execute_action("create_reservation", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    rid = outcome.data
    return {"result": rid, "affected_ids": outcome.effects, "message": f"Created reservation #{rid}"}


def _exec_create_order(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical order creation."""
    from ..commands import execute_action

    canonical = dict(args)
    outcome = execute_action("create_order", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    result = outcome.data if isinstance(outcome.data, Mapping) else {}
    oid = result.get("id")
    return {
        "result": outcome.data,
        "affected_ids": outcome.effects,
        "message": f"Created order #{oid}" if oid is not None else "Created order",
    }


def _exec_record_order_payment(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical order payment recording."""
    from ..commands import execute_action

    canonical = dict(args)
    order = _dict_or_empty(resolved.get("order"))
    canonical.setdefault(
        "order_id", _pick(args, _ar_keys("execute_record_order_payment", "order_id")) or order.get("id")
    )
    outcome = execute_action("record_order_payment", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    oid = canonical.get("order_id") or order.get("id")
    return {
        "result": outcome.data,
        "affected_ids": outcome.effects,
        "message": f"Recorded payment for order #{oid}" if oid is not None else "Recorded order payment",
    }


def _exec_update_order_status(args: Mapping[str, Any], resolved: Mapping[str, Any]) -> dict[str, Any]:
    """Thin assistant adapter over canonical order status updates."""
    from ..commands import execute_action

    canonical = dict(args)
    order = _dict_or_empty(resolved.get("order"))
    canonical.setdefault(
        "order_id", _pick(args, _ar_keys("execute_update_order_status", "order_id")) or order.get("id")
    )
    outcome = execute_action("update_order_status", canonical, _command_context(resolved))
    if not outcome.ok:
        raise ValueError(str(outcome.error))
    oid = canonical.get("order_id") or order.get("id")
    status = canonical.get("status") or canonical.get("order_status")
    return {
        "result": outcome.data,
        "affected_ids": outcome.effects,
        "message": f"Updated order #{oid} to {status}",
    }


# _EXECUTORS is a generated view over canonical write specs (executor mapping).
# Executor keys come from canonical `execute_*` workflow names; values are the
# thin `_exec_*` adapters over `execute_action`.  The dict stays mutable for
# backward-compatible patching.
def _build_executors() -> dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]]:
    out: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]] = {}
    for _spec in _action_registry.CANONICAL_WRITES.values():
        if not _spec.execute_type or not _spec.executor_ref:
            continue
        _fn = _action_registry.resolve_callable(_spec.executor_ref)
        if _fn is None:
            raise RuntimeError(f"canonical executor for '{_spec.execute_type}' is missing")
        out[_spec.execute_type] = _fn
    return out


_EXECUTORS: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]] = _build_executors()


def _row_to_dict(row: Any) -> dict[str, Any]:
    """Convert sqlite3.Row / mapping / row-like objects to a plain dict."""
    if row is None:
        return {}
    if isinstance(row, Mapping):
        return dict(row)
    if isinstance(row, sqlite3.Row):
        return {k: row[k] for k in row.keys()}
    keys = getattr(row, "keys", None)
    if callable(keys):
        try:
            key_names: Any = keys()
            return {k: row[k] for k in key_names}
        except Exception:
            pass
    as_dict = getattr(row, "_asdict", None)
    if callable(as_dict):
        try:
            as_dict_result: Any = as_dict()
            return dict(as_dict_result)
        except Exception:
            pass
    try:
        return dict(row)
    except Exception:
        return {}


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    data = _row_to_dict(row)
    return data.get(key, default)


def _num_or_none(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _money_eq(a: Any, b: Any, *, tolerance: float = 0.005) -> bool:
    fa = _num_or_none(a)
    fb = _num_or_none(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= tolerance


def _id_list(*values: Any) -> list[int]:
    out: list[int] = []
    for value in values:
        if value is None or value == "":
            continue
        if isinstance(value, (list, tuple, set)):
            for item in value:
                iv = _int(item, default=None)
                if iv:
                    out.append(iv)
        else:
            iv = _int(value, default=None)
            if iv:
                out.append(iv)
    return list(dict.fromkeys(out))


def _ledger_matches(ref_type: str, ref_id: int | None, entry_type: str, *, limit: int = 500) -> list[dict[str, Any]]:
    """Return recent committed ledger rows matching ref/type; read-only."""
    ref_id_int = _safe_int(ref_id)
    if ref_id_int is None:
        return []
    rows = services.get_recent_ledger(limit=limit) or []
    matches: list[dict[str, Any]] = []
    for row in rows:
        data = _row_to_dict(row)
        if _norm_str(data.get("ref_type")).upper() != ref_type.upper():
            continue
        if _safe_int(data.get("ref_id")) != ref_id_int:
            continue
        if _norm_str(data.get("entry_type")).upper() != entry_type.upper():
            continue
        matches.append(data)
    return matches


def _ledger_has(ref_type: str, ref_id: int | None, entry_type: str, *, gross: float | None = None) -> bool:
    matches = _ledger_matches(ref_type, ref_id, entry_type)
    if gross is None:
        return bool(matches)
    return any(_money_eq(row.get("gross"), gross) for row in matches)


def _pos_charge_rows(rid: int | None, pos_ids: list[int], *, walkin: bool) -> list[dict[str, Any]]:
    """Read committed POS rows for the returned ids; no state changes."""
    if not pos_ids:
        return []
    if walkin:
        rows = services.list_walkin_pos(limit=max(50, len(pos_ids))) or []
        rows = [_row_to_dict(r) for r in rows]
        # Walk-in listing includes voided rows for management; verification checks active committed rows.
        rows = [r for r in rows if not r.get("voided_at")]
    elif rid:
        rows = [_row_to_dict(r) for r in (services.get_pos_items(rid) or [])]
    else:
        rows = []
    wanted = set(pos_ids)
    return [r for r in rows if _int(r.get("id"), default=None) in wanted]


def _best_effort_verification(
    execute_type: str, args: Mapping[str, Any], exec_out: Mapping[str, Any]
) -> dict[str, Any]:
    """Best-effort, read-only post-execution verification (V1 safety/UX).

    Never raises; never mutates state. Returns a compact status object.  Checks
    compare independently read committed database state against ids, counts,
    fields, totals, or ledger entries returned/requested for the write; no check
    merely restates a value returned by the same execution.  Conditions that
    cannot be checked safely are reported under ``unverified``.
    """
    out: dict[str, Any] = {"ok": True, "checked": False, "checks": [], "unverified": [], "message": ""}
    try:
        raw_args = dict(args or {})
        affected = exec_out.get("affected_ids") if isinstance(exec_out, Mapping) else {}
        affected = dict(affected or {})
        result = exec_out.get("result") if isinstance(exec_out, Mapping) else None
        result_map: Mapping[str, Any] = result if isinstance(result, Mapping) else {}

        def _check(name: str, ok: bool, detail: str = "") -> None:
            out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
            if not ok:
                out["ok"] = False

        def _unverified(name: str, reason: str = "") -> None:
            out["unverified"].append({"name": name, "detail": reason})

        if execute_type == "execute_add_pos_item":
            raw_rid = affected.get("reservation_id")
            if raw_rid is None:
                raw_rid = raw_args.get("reservation_id")
            rid = _int(raw_rid, default=None)
            walkin = rid in (None, 0)
            pos_ids = _id_list(affected.get("pos_id"), affected.get("pos_ids"))
            out["checked"] = True
            if pos_ids:
                found = _pos_charge_rows(rid, pos_ids, walkin=walkin)
                found_ids = {iv for iv in (_int(r.get("id"), default=None) for r in found) if iv is not None}
                wanted_ids = set(pos_ids)
                checked_qty = sum((_int(r.get("quantity"), default=0) or 0) for r in found)
                _check(
                    "pos_charge_present",
                    wanted_ids.issubset(found_ids),
                    f"pos_ids={sorted(wanted_ids)[:10]} found={sorted(found_ids)[:10]}",
                )
                _check(
                    "pos_ledger_charge",
                    all(_ledger_has("POS", pid, "CHARGE") for pid in pos_ids),
                    f"pos_ids={sorted(wanted_ids)[:10]}",
                )
                requested_qty = _safe_int(
                    raw_args.get("qty") if raw_args.get("qty") is not None else raw_args.get("quantity")
                )
                if requested_qty:
                    _check(
                        "pos_quantity", checked_qty == requested_qty, f"expected={requested_qty} actual={checked_qty}"
                    )
                else:
                    _unverified("pos_quantity", "No quantity argument available for comparison.")
                requested_price_value = raw_args.get("price")
                if requested_price_value is None:
                    requested_price_value = raw_args.get("unit_price")
                requested_price = _num_or_none(requested_price_value)
                if requested_price is not None:
                    _check(
                        "pos_unit_price",
                        bool(found) and all(_money_eq(r.get("unit_price"), requested_price) for r in found),
                        f"expected={requested_price}",
                    )
                else:
                    _unverified("pos_unit_price", "No explicit/inferred unit price available for comparison.")
            else:
                _unverified("pos_charge_present", "No pos_id/pos_ids returned for verification.")
                _unverified("pos_ledger_charge", "No pos_id/pos_ids returned for ledger verification.")
                _unverified("pos_quantity", "No pos_id/pos_ids returned for quantity verification.")
                _unverified("pos_unit_price", "No pos_id/pos_ids returned for unit-price verification.")
                if rid is None:
                    out["message"] = "No reservation_id or pos ids available for verification"
        elif execute_type == "execute_complete_walkin_sale":
            pay_id = _int(affected.get("payment_id"), default=None)
            if pay_id is None:
                pay_id = _int(result_map.get("payment_id"), default=None)
            pos_ids = _id_list(affected.get("pos_ids"), result_map.get("pos_ids"))
            if pay_id or pos_ids:
                out["checked"] = True
                if pay_id:
                    payment = services.get_payment(pay_id)
                    if payment is None:
                        recent = services.get_recent_payments(limit=50) or []
                        for row in recent:
                            if _int(_row_get(row, "id"), default=None) == pay_id:
                                payment = _row_to_dict(row)
                                break
                    payment = _row_to_dict(payment) if payment else None
                    _check("payment_present", payment is not None, f"payment_id={pay_id}")
                    if payment:
                        _check("payment_not_voided", not payment.get("voided_at"), f"payment_id={pay_id}")
                        _check(
                            "payment_walkin",
                            payment.get("reservation_id") in (None, "", 0),
                            f"reservation_id={payment.get('reservation_id')}",
                        )
                        if result_map.get("total_gross") is not None:
                            _check(
                                "payment_amount",
                                _money_eq(payment.get("amount"), result_map.get("total_gross")),
                                f"amount={payment.get('amount')}",
                            )
                        else:
                            _unverified("payment_amount", "No total_gross returned; payment amount cannot be compared.")
                        method = _norm_str(
                            result_map.get("method") or raw_args.get("method") or raw_args.get("payment_method")
                        )
                        if method:
                            _check(
                                "payment_method",
                                _norm_str(payment.get("method")) == method,
                                f"method={payment.get('method')}",
                            )
                        expected_type = _norm_str(raw_args.get("payment_type") or "Payment")
                        _check(
                            "payment_type",
                            _norm_str(payment.get("payment_type")) == expected_type,
                            f"payment_type={payment.get('payment_type')}",
                        )
                        pay_ref_type = "WALKIN_PAY"
                        _check("payment_ledger", _ledger_has(pay_ref_type, pay_id, "PAYMENT"), f"payment_id={pay_id}")
                        _check(
                            "payment_ledger_gross",
                            _ledger_has(pay_ref_type, pay_id, "PAYMENT", gross=_num_or_none(payment.get("amount"))),
                            f"payment_id={pay_id}",
                        )
                    else:
                        _check("payment_not_voided", False, "payment row not found")
                        _check("payment_walkin", False, "payment row not found")
                        _check("payment_ledger", False, "payment row not found")
                        _check("payment_ledger_gross", False, "payment row not found")
                        _unverified("payment_amount", "Payment row not found; total cannot be compared.")
                        _unverified("payment_method", "Payment row not found; method cannot be compared.")
                        _unverified("payment_type", "Payment row not found; payment type cannot be compared.")
                else:
                    _unverified("payment_present", "No payment_id returned for verification.")
                    _unverified("payment_ledger", "No payment_id returned for ledger verification.")
                if pos_ids:
                    found = _pos_charge_rows(None, pos_ids, walkin=True)
                    found_ids = {iv for iv in (_int(r.get("id"), default=None) for r in found) if iv is not None}
                    wanted_ids = set(pos_ids)
                    _check(
                        "walkin_pos_present",
                        wanted_ids.issubset(found_ids),
                        f"pos_ids={sorted(wanted_ids)[:10]} found={sorted(found_ids)[:10]}",
                    )
                    _check(
                        "walkin_pos_ledger",
                        all(_ledger_has("POS", pid, "CHARGE") for pid in pos_ids),
                        f"pos_ids={sorted(wanted_ids)[:10]}",
                    )
                    checked_qty = sum((_int(r.get("quantity"), default=0) or 0) for r in found)
                    raw_items = raw_args.get("items")
                    items = raw_items if isinstance(raw_items, list) else []
                    expected_qty = 0
                    for item in items:
                        if isinstance(item, Mapping):
                            expected_qty += _safe_int(item.get("qty") or item.get("quantity")) or 0
                    if expected_qty:
                        _check(
                            "walkin_pos_quantity",
                            checked_qty == expected_qty,
                            f"expected={expected_qty} actual={checked_qty}",
                        )
                    else:
                        _unverified("walkin_pos_quantity", "No requested item quantities available for comparison.")
                else:
                    _unverified("walkin_pos_present", "No pos_ids returned for verification.")
                    _unverified("walkin_pos_ledger", "No pos_ids returned for ledger verification.")
                # Receipt rendering/saving is outside the DB transaction and not canonical committed-state proof.
                if result_map.get("receipt_path"):
                    _unverified(
                        "receipt_file",
                        "Receipt file saving is best-effort outside DB transaction; not verified as committed DB state.",
                    )
                else:
                    _unverified("receipt_file", "No receipt_path returned; receipt saving cannot be verified.")
            else:
                out["message"] = "No payment/pos IDs returned for verification"
                _unverified("payment_present", "No payment_id returned for verification.")
                _unverified("walkin_pos_present", "No pos_ids returned for verification.")
                _unverified("payment_ledger", "No payment_id returned for ledger verification.")
                _unverified("walkin_pos_ledger", "No pos_ids returned for ledger verification.")
        elif execute_type == "execute_record_payment":
            pay_id = _int(affected.get("payment_id"), default=None)
            if pay_id is None:
                pay_id = _int(result_map.get("payment_id"), default=None)
            raw_rid = affected.get("reservation_id")
            if raw_rid is None:
                raw_rid = raw_args.get("reservation_id")
            rid = _int(raw_rid, default=None)
            if pay_id:
                payment = services.get_payment(pay_id)
                payment = _row_to_dict(payment) if payment else None
                if payment is None and rid:
                    for row in services.get_payments_for_reservation(rid) or []:
                        if _int(_row_get(row, "id"), default=None) == pay_id:
                            payment = _row_to_dict(row)
                            break
                out["checked"] = True
                _check("payment_present", payment is not None, f"payment_id={pay_id}")
                if payment:
                    _check("payment_not_voided", not payment.get("voided_at"), f"payment_id={pay_id}")
                    pay_reservation_id = _safe_int(payment.get("reservation_id"))
                    if rid:
                        _check(
                            "payment_reservation",
                            pay_reservation_id == rid,
                            f"expected={rid} actual={pay_reservation_id}",
                        )
                    else:
                        _check(
                            "payment_walkin",
                            payment.get("reservation_id") in (None, "", 0),
                            f"reservation_id={payment.get('reservation_id')}",
                        )
                    amount = _num_or_none(raw_args.get("amount"))
                    if amount is not None:
                        _check(
                            "payment_amount",
                            _money_eq(payment.get("amount"), amount),
                            f"expected={amount} actual={payment.get('amount')}",
                        )
                    else:
                        _unverified("payment_amount", "No amount argument available for comparison.")
                    method = _norm_str(raw_args.get("method") or raw_args.get("payment_method"))
                    if method:
                        _check(
                            "payment_method",
                            _norm_str(payment.get("method")) == method,
                            f"method={payment.get('method')}",
                        )
                    expected_type = _norm_str(raw_args.get("payment_type") or "Payment")
                    _check(
                        "payment_type",
                        _norm_str(payment.get("payment_type")) == expected_type,
                        f"payment_type={payment.get('payment_type')}",
                    )
                    reference = _norm_str(raw_args.get("reference"))
                    if reference:
                        _check(
                            "payment_reference",
                            _norm_str(payment.get("reference")) == reference,
                            f"reference={payment.get('reference')}",
                        )
                    notes = _norm_str(raw_args.get("notes"))
                    if notes:
                        _check("payment_notes", _norm_str(payment.get("notes")) == notes, "notes match")
                    shift_id = _int(raw_args.get("shift_id"), default=None)
                    if shift_id:
                        _check("payment_shift", _safe_int(payment.get("shift_id")) == shift_id, f"shift_id={shift_id}")
                    idempotency_key = _norm_str(raw_args.get("idempotency_key"))
                    if idempotency_key:
                        _check(
                            "payment_idempotency",
                            _norm_str(payment.get("idempotency_key")) == idempotency_key,
                            "idempotency_key match",
                        )
                    ledger_ref_type = "PAY" if rid else "WALKIN_PAY"
                    _check("payment_ledger", _ledger_has(ledger_ref_type, pay_id, "PAYMENT"), f"payment_id={pay_id}")
                    _check(
                        "payment_ledger_gross",
                        _ledger_has(ledger_ref_type, pay_id, "PAYMENT", gross=_num_or_none(payment.get("amount"))),
                        f"payment_id={pay_id}",
                    )
                else:
                    _check("payment_ledger", False, "payment row not found")
                    _check("payment_ledger_gross", False, "payment row not found")
                    _unverified("payment_details", "Payment row not found; committed fields cannot be compared.")
            else:
                out["message"] = "No payment verification source available"
                _unverified("payment_present", "No payment_id returned for verification.")
                _unverified("payment_ledger", "No payment_id returned for ledger verification.")
        elif execute_type == "execute_book_activity":
            raw_rid = affected.get("reservation_id")
            if raw_rid is None:
                raw_rid = raw_args.get("reservation_id")
            rid = _int(raw_rid, default=None)
            pos_ids = _id_list(affected.get("pos_id"), affected.get("pos_ids"))
            activity_id = _int(affected.get("activity_id"), default=None)
            if activity_id is None:
                activity_id = _int(raw_args.get("activity_id"), default=None)
            if rid:
                charges = [_row_to_dict(r) for r in (services.get_pos_items(rid) or [])]
                out["checked"] = True
                if pos_ids:
                    wanted_ids = set(pos_ids)
                    found = [r for r in charges if _int(r.get("id"), default=None) in wanted_ids]
                    found_ids = {_int(r.get("id"), default=None) for r in found}
                    found_ids.discard(None)
                    _check(
                        "activity_charge_present", wanted_ids.issubset(found_ids), f"pos_ids={sorted(wanted_ids)[:10]}"
                    )
                    _check(
                        "activity_pos_ledger",
                        all(_ledger_has("POS", pid, "CHARGE") for pid in pos_ids),
                        f"pos_ids={sorted(wanted_ids)[:10]}",
                    )
                    if activity_id:
                        _check(
                            "activity_link",
                            bool(found) and all(_int(r.get("activity_id"), default=None) == activity_id for r in found),
                            f"activity_id={activity_id}",
                        )
                        _check(
                            "activity_booking_listed",
                            wanted_ids.issubset(
                                {
                                    _int(_row_get(r, "pos_id"), default=None)
                                    for r in (
                                        services.list_activity_bookings(
                                            activity_id=activity_id, reservation_id=rid, limit=500
                                        )
                                        or []
                                    )
                                }
                            ),
                            f"activity_id={activity_id} reservation_id={rid}",
                        )
                        activity = services.get_activity(activity_id) or {}
                        if activity:
                            _check(
                                "activity_unit_price",
                                bool(found)
                                and all(_money_eq(r.get("unit_price"), activity.get("unit_price")) for r in found),
                                f"expected={activity.get('unit_price')}",
                            )
                        requested_qty = _safe_int(raw_args.get("quantity") or raw_args.get("qty") or 1) or 1
                        checked_qty = sum((_int(r.get("quantity"), default=0) or 0) for r in found)
                        _check(
                            "activity_quantity",
                            checked_qty == requested_qty,
                            f"expected={requested_qty} actual={checked_qty}",
                        )
                        scheduled_at = raw_args.get("scheduled_at")
                        if scheduled_at:
                            scheduled_text = str(scheduled_at)
                            _check(
                                "activity_scheduled_at",
                                any(scheduled_text in str(r.get("item_description") or "") for r in found),
                                "scheduled_at rendered in item_description",
                            )
                        else:
                            _unverified(
                                "activity_scheduled_at", "No scheduled_at supplied; no scheduling time to verify."
                            )
                        _unverified(
                            "activity_scheduled_at_structured",
                            "book_activity renders scheduled_at into item_description; no separate scheduled_at column exists.",
                        )
                        notes = _norm_str(raw_args.get("notes"))
                        if notes:
                            note_prefix = notes.strip()[:80]
                            _check(
                                "activity_notes",
                                any(note_prefix in str(r.get("item_description") or "") for r in found),
                                "notes rendered in item_description",
                            )
                    else:
                        _unverified("activity_link", "No activity_id available for verification.")
                else:
                    _unverified("activity_charge_present", "No pos_id/pos_ids returned for verification.")
                    _unverified("activity_pos_ledger", "No pos_id/pos_ids returned for ledger verification.")
                    _unverified("activity_link", "No pos_id/pos_ids returned for activity-link verification.")
                    _unverified("activity_quantity", "No pos_id/pos_ids returned for quantity verification.")
                    # Readable reservation charges alone cannot prove a new activity was added.
            else:
                out["message"] = "No reservation_id available for verification"
                _unverified("activity_charge_present", "No reservation_id available for verification.")
                _unverified("activity_pos_ledger", "No reservation_id available for ledger verification.")
                _unverified("activity_link", "No reservation_id available for activity-link verification.")
                _unverified("activity_quantity", "No reservation_id available for quantity verification.")
        elif execute_type == "execute_create_reservation":
            rid = _int(affected.get("reservation_id"), default=None)
            if rid is None:
                rid = _int(result, default=None)
            if rid:
                row = services.get_reservation(rid)
                out["checked"] = True
                _check("reservation_exists", bool(row), f"reservation_id={rid}")
                if row:
                    data = _row_to_dict(row)
                    committed_id = _int(data.get("id"), default=None)
                    _check("reservation_id", committed_id == rid, f"expected={rid} actual={committed_id}")
                    st = _norm_str(data.get("status"))
                    _check("reservation_status_present", bool(st), st)
                    _check("reservation_status_reserved", st == "Reserved", st)
                    room_id = _int(raw_args.get("room_id"), default=None)
                    if room_id:
                        _check(
                            "reservation_room", _int(data.get("room_id"), default=None) == room_id, f"room_id={room_id}"
                        )
                    check_in = _norm_str(raw_args.get("check_in") or raw_args.get("check_in_date"))
                    if check_in:
                        _check("reservation_check_in", _norm_str(data.get("check_in_date")) == check_in, check_in)
                    check_out = _norm_str(raw_args.get("check_out") or raw_args.get("check_out_date"))
                    if check_out:
                        _check("reservation_check_out", _norm_str(data.get("check_out_date")) == check_out, check_out)
                    rate_value = raw_args.get("rate")
                    if rate_value is None:
                        rate_value = raw_args.get("agreed_nightly_rate")
                    rate = _num_or_none(rate_value)
                    if rate is not None:
                        _check("reservation_rate", _money_eq(data.get("agreed_nightly_rate"), rate), f"rate={rate}")
                    guest_id = _int(raw_args.get("guest_id"), default=None)
                    if guest_id:
                        _check(
                            "reservation_guest_id",
                            _int(data.get("guest_id"), default=None) == guest_id,
                            f"guest_id={guest_id}",
                        )
                    source = _norm_str(raw_args.get("source"))
                    if source:
                        _check("reservation_source", _norm_str(data.get("source")) == source, source)
                    _check("reservation_ledger_charge", _ledger_has("RES", rid, "CHARGE"), f"reservation_id={rid}")
                    deposit_value = raw_args.get("deposit")
                    if deposit_value is None:
                        deposit_value = raw_args.get("deposit_amount")
                    deposit = _num_or_none(deposit_value) or 0.0
                    if deposit > 0:
                        payments = services.get_payments_for_reservation(rid) or []
                        matching_deposit = [
                            _row_to_dict(p)
                            for p in payments
                            if _norm_str(_row_get(p, "payment_type")).lower() == "deposit"
                            and not _row_get(p, "voided_at")
                            and _money_eq(_row_get(p, "amount"), deposit)
                        ]
                        _check("deposit_payment_present", bool(matching_deposit), f"deposit={deposit}")
                        _check(
                            "deposit_payment_ledger",
                            any(
                                _ledger_has("PAY", _safe_int(p.get("id")), "PAYMENT", gross=deposit)
                                for p in matching_deposit
                            ),
                            f"deposit={deposit}",
                        )
                else:
                    _check("reservation_status_present", False, "reservation row not found")
                    _check("reservation_ledger_charge", False, "reservation row not found")
                    _unverified("reservation_fields", "Reservation row not found; committed fields cannot be compared.")
            else:
                out["message"] = "No reservation_id returned for verification"
                _unverified("reservation_exists", "No reservation_id returned for verification.")
                _unverified("reservation_ledger_charge", "No reservation_id returned for ledger verification.")
        elif execute_type in {
            "execute_create_order",
            "execute_record_order_payment",
            "execute_update_order_status",
        }:
            order_id = _int(affected.get("order_id"), default=None)
            if order_id is None:
                order_id = _int(raw_args.get("order_id") or raw_args.get("order"), default=None)
            if order_id is None and isinstance(result_map, Mapping):
                order_id = _int(result_map.get("id"), default=None)
            if not order_id:
                out["message"] = "No order_id returned for verification"
                _unverified("order_exists", "No order_id returned for verification.")
            else:
                order = _row_to_dict(services.get_web_order(order_id))
                out["checked"] = True
                _check("order_exists", bool(order), f"order_id={order_id}")
                if order:
                    committed_status = _norm_str(order.get("order_status"))
                    if execute_type == "execute_create_order":
                        _check("order_status_pending", committed_status == "pending", committed_status)
                        name = _norm_str(raw_args.get("customer_name") or raw_args.get("name"))
                        if name:
                            _check(
                                "order_customer_name",
                                _norm_str(order.get("customer_name")) == name,
                                f"customer_name={order.get('customer_name')}",
                            )
                        raw_items = raw_args.get("items")
                        requested_items = raw_items if isinstance(raw_items, list) else []
                        requested_qty = 0
                        for item in requested_items:
                            if isinstance(item, Mapping):
                                requested_qty += _safe_int(item.get("quantity") or item.get("qty")) or 0
                        committed_qty = sum(_safe_int(it.get("quantity")) or 0 for it in (order.get("items") or []))
                        _check(
                            "order_items_quantity",
                            committed_qty == requested_qty,
                            f"expected={requested_qty} actual={committed_qty}",
                        )
                        _check(
                            "order_total_consistent",
                            _money_eq(
                                order.get("total"),
                                (_num_or_none(order.get("subtotal")) or 0.0) + (_num_or_none(order.get("tax_total")) or 0.0),
                            ),
                            f"total={order.get('total')}",
                        )
                    elif execute_type == "execute_record_order_payment":
                        _check("order_paid", committed_status == "paid", committed_status)
                        method = _norm_str(raw_args.get("method") or raw_args.get("payment_method"))
                        if method:
                            _check(
                                "order_payment_method",
                                _norm_str(order.get("payment_method")) == method,
                                f"method={order.get('payment_method')}",
                            )
                        amount = _num_or_none(raw_args.get("amount"))
                        if amount is not None:
                            _check(
                                "order_payment_amount",
                                _money_eq(order.get("payment_amount"), amount),
                                f"expected={amount} actual={order.get('payment_amount')}",
                            )
                        else:
                            _unverified(
                                "order_payment_amount",
                                "No amount supplied; the service records the order total.",
                            )
                    else:
                        requested = _norm_str(
                            raw_args.get("status") or raw_args.get("order_status") or raw_args.get("new_status")
                        ).lower()
                        _check(
                            "order_status",
                            committed_status == requested,
                            f"expected={requested} actual={committed_status}",
                        )

        if out["checked"] and not out["message"]:
            if out["ok"] and not out["unverified"]:
                out["message"] = "Verified by read-only check"
            elif out["ok"]:
                out["message"] = "Verified checks; some checks cannot be verified"
            else:
                out["message"] = "Verification found a mismatch"
            if out["unverified"]:
                out["message"] += f"; {len(out['unverified'])} check(s) cannot be verified"
        elif not out["checked"] and not out["message"]:
            out["message"] = "Verification skipped (no suitable read-only check)"
    except Exception as e:
        logger.debug("best-effort verification failed for %s", execute_type, exc_info=True)
        out.update({"ok": False, "checked": False, "message": f"Verification error: {e}"})
        out.setdefault("unverified", []).append({"name": "verification", "detail": str(e)})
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
        form_proofs = kwargs.get("proof")
    # P0-4: do NOT fabricate {"confirmed": True} from a caller-supplied proof value.
    # A non-Mapping proof must not auto-grant confirmation; leave form_proofs None
    # so the service layer enforces its own proof requirements.
    if isinstance(kwargs.get("password"), str) and kwargs.get("password"):
        fp = dict(form_proofs or {})
        fp.setdefault("password", kwargs.get("password"))
        form_proofs = fp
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
        return {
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
    payload_hash = _norm_str(pending_action.get("payload_hash")) or _payload_hash(
        execute_type, pending_action.get("args") or {}
    )
    action_id = _norm_str(pending_action.get("action_id") or pending_action.get("id"))
    should_persist = bool(
        persist
        or pending_action.get("_durable")
        or merged_ctx.get("persist_pending_action")
        or merged_ctx.get("durable_actions")
    )
    idem_key = _idempotency_key_from(pending_action, merged_ctx, explicit_idempotency_key)
    if not idem_key and should_persist:
        # P5-2: durable assistant writes always get a server-side idempotency
        # key, so a double-Allow of the same pending action executes once.
        idem_key = _auto_idempotency_key(execute_type, action_id, payload_hash)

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
        from . import policy as policy_engine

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
            try:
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
                    outcome="blocked",
                )
            except Exception:
                logger.debug("policy log failed on deny", exc_info=True)
            return {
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
    except Exception:
        logger.debug("policy evaluation failed at execute", exc_info=True)
        pol = {"effect": "deny", "reason": "Policy evaluation failed; execution denied (fail closed).", "matched_rule_id": "", "sensitive": True, "requires_confirmation": True, "requires_unlock": True}

    if pol.get("effect") == "deny":
        return {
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

    resolved = prechecks.get("resolved") or {}
    # P0-4: propagate the proofs actually supplied for this execution into the
    # resolved context so the canonical command layer can evaluate them. Proofs
    # are only merged, never fabricated: an empty proof set stays empty.
    if isinstance(resolved, Mapping):
        resolved = dict(resolved)
        _ui_ctx = resolved.get("ui_context")
        _ui_ctx = dict(_ui_ctx) if isinstance(_ui_ctx, Mapping) else {}
        _merged_proofs = dict(_ui_ctx.get("proofs") or {}) if isinstance(_ui_ctx.get("proofs"), Mapping) else {}
        _merged_proofs.update(proofs)
        _ui_ctx["proofs"] = _merged_proofs
        if (_merged_proofs.get("confirmed") or _merged_proofs.get("ui_confirmed")) and not _ui_ctx.get("confirmed"):
            _ui_ctx["confirmed"] = True
        resolved["ui_context"] = _ui_ctx

    # Reserve idempotency before execution to prevent double-execution on replay/race.
    if idem_key:
        try:
            resv = reserve_idempotency(
                source,
                execute_type,
                idem_key,
                action_id=action_id,
                payload_hash=payload_hash,
                status="reserved",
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
                    except Exception:
                        logger.debug("Failed to reset failed idempotency record; continuing", exc_info=True)
        except Exception:
            logger.debug("idempotency reservation failed; continuing without durable reservation", exc_info=True)

    should_persist = bool(
        persist
        or pending_action.get("_durable")
        or merged_ctx.get("persist_pending_action")
        or merged_ctx.get("durable_actions")
    )
    try:
        exec_out = _EXECUTORS[execute_type](normalized_args, resolved)
        verification = _best_effort_verification(execute_type, normalized_args, exec_out)
        # P5-4: verification failure must never be masked as ok:True. A result
        # that still has unverified checks is partial evidence (kept as a
        # warning); a conclusive failed verification is a hard failure. The
        # write already happened, so it stays durable/idempotent either way.
        verification_failed = verification.get("ok", True) is False
        conclusive_failure = verification_failed and not (verification.get("unverified") or [])
        result = {
            "ok": not conclusive_failure,
            "status": "executed_unverified" if conclusive_failure else "executed",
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
        if conclusive_failure:
            result["error"] = "verification_failed"
            result["message"] = (
                "Action executed but post-execution verification failed: "
                + str(verification.get("message") or "committed state does not match the request")
            )
        elif verification_failed:
            result["verification_warning"] = True
            result["message"] = str(result["message"]) + " (post-execution verification incomplete)"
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
        except Exception:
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
            except Exception:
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
        except Exception:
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
            except Exception:
                logger.debug("Failed to persist failed action state", exc_info=True)
        return fail_result
