"""Structured, bounded, sanitized assistant session memory (V2).

Stores small continuity state per session/user: resolved entities, last intent,
pending task hints. No secrets/PII beyond policy; values are sanitized and capped.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from .. import db, services

_SENSITIVE_RE = re.compile(r"(?i)(password|secret|token|csrf|api[_-]?key|authorization|cookie|session)")
# Light PII redaction for session memory previews/values. Keep conservative/bounded.
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{7,}\d)(?!\d)")
_LONG_DIGIT_RE = re.compile(r"(?<!\d)\d{13,19}(?!\d)")  # card-like/account-like sequences


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _enabled() -> bool:
    try:
        return str(services.get_setting("assistant_session_memory_enabled", "true")).lower() == "true"
    except Exception:  # pragma: no cover
        return True


def _ttl_minutes() -> int:
    try:
        return max(5, min(int(services.get_setting("assistant_session_memory_ttl_minutes", "120") or 120), 24 * 60))
    except Exception:  # pragma: no cover
        return 120


def _redact_pii(text: str) -> str:
    if not text:
        return text  # pragma: no cover
    v = _EMAIL_RE.sub("<redacted-email>", text)
    v = _PHONE_RE.sub("<redacted-phone>", v)
    v = _LONG_DIGIT_RE.sub("<redacted-number>", v)
    return v


def _sanitize(value: Any, key: str = "", depth: int = 0) -> Any:
    if depth > 4:
        return "<max_depth>"  # pragma: no cover
    if _SENSITIVE_RE.search(str(key or "")):
        return "<redacted>"  # pragma: no cover
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:40]:
            out[str(k)[:80]] = _sanitize(v, str(k), depth + 1)
        return out
    if isinstance(value, list):
        return [_sanitize(v, key, depth + 1) for v in value[:30]]  # pragma: no cover
    if isinstance(value, str):
        v = value.strip()
        if len(v) > 300:
            v = v[:297] + "..."  # pragma: no cover
        if _SENSITIVE_RE.search(v):
            return "<redacted>"  # pragma: no cover
        v = _redact_pii(v)
        return v
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _sanitize(str(value)[:300], key, depth + 1)  # pragma: no cover


def _session_id(ui_context: Mapping[str, Any] | None) -> str:
    ctx = dict(ui_context or {})
    sid = str(ctx.get("session_id") or ctx.get("conversation_id") or ctx.get("sid") or "").strip()
    return sid[:120]


def load_for_chat(ui_context: Mapping[str, Any] | None = None, history: list[dict] | None = None) -> dict[str, Any]:
    if not _enabled():
        return {}
    sid = _session_id(ui_context)
    if not sid:
        return {}
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT memory_json, expires_at FROM assistant_session_memory WHERE session_id=?",
                (sid,),
            ).fetchone()
        if not row:
            return {}
        exp = str(row["expires_at"] or "")
        if exp:
            try:
                exp_dt = datetime.fromisoformat(exp.replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)  # pragma: no cover
                if exp_dt < _now():
                    clear_session(sid)
                    return {}
            except Exception:  # pragma: no cover
                # corrupt/unknown expiry: fail closed by ignoring stale memory
                clear_session(sid)
                return {}
        mem = json.loads(row["memory_json"] or "{}")
        if not isinstance(mem, dict):
            return {}  # pragma: no cover
        mem = _sanitize(mem)
        # return small context for slot hydration (only safe continuity keys)
        slots: dict[str, Any] = {}
        for k in ("reservation_id", "guest_id", "room_id", "activity_id", "date_start", "date_end"):
            v = mem.get("last_" + k)
            if v is not None and v != "":
                slots[k] = v
        return {
            "memory": {
                "last_intent": mem.get("last_intent", ""),
                "last_updated_at": mem.get("last_updated_at", ""),
                "slots": dict(slots),
            },
            "slots": slots,
        }
    except Exception:  # pragma: no cover
        return {}


def update_after_chat(message: str, result: Mapping[str, Any] | None, ui_context: Mapping[str, Any] | None = None, history: list[dict] | None = None) -> None:
    if not _enabled():
        return  # pragma: no cover
    sid = _session_id(ui_context)
    if not sid:
        return
    res = dict(result or {})
    slots = dict(res.get("slots") or {})
    try:
        existing = {}
        with db.connect() as conn:
            row = conn.execute("SELECT memory_json FROM assistant_session_memory WHERE session_id=?", (sid,)).fetchone()
            if row:
                existing = json.loads(row["memory_json"] or "{}")  # pragma: no cover
                if not isinstance(existing, dict):  # pragma: no cover
                    existing = {}
        mem = dict(existing)
        mem["last_intent"] = str(res.get("intent") or mem.get("last_intent") or "")[:120]
        mem["last_message_preview"] = _sanitize(message, "message") if isinstance(message, str) else ""
        mem["last_updated_at"] = _iso(_now())
        for k in ("reservation_id", "guest_id", "room_id", "activity_id", "date_start", "date_end"):
            v = slots.get(k)
            if v is not None and v != "":
                mem["last_" + k] = _sanitize(v, k)
        if res.get("resolved_guest_id") is not None and res.get("resolved_guest_id") != "":
            mem["last_guest_id"] = _sanitize(res.get("resolved_guest_id"), "guest_id")  # pragma: no cover
        if isinstance(res.get("proposed_action"), dict):
            pa = res["proposed_action"]
            mem["last_proposed_action"] = {
                "action_type": _sanitize(pa.get("action_type"), "action_type"),
                "status": _sanitize(pa.get("status"), "status"),
                "summary": _sanitize(pa.get("summary"), "summary"),
            }
        # cap memory size
        mem = _sanitize(mem)
        raw = json.dumps(mem, ensure_ascii=False, default=str)
        if len(raw) > 12000:
            # trim heavy keys
            for k in ["last_message_preview", "last_proposed_action"]:  # pragma: no cover
                mem.pop(k, None)  # pragma: no cover
            raw = json.dumps(mem, ensure_ascii=False, default=str)[:12000]  # pragma: no cover
            mem = json.loads(raw) if raw.startswith("{") else {"trimmed": True}  # pragma: no cover
        expires = _iso(_now() + timedelta(minutes=_ttl_minutes()))
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO assistant_session_memory(session_id, actor_user_id, memory_json, updated_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    actor_user_id=excluded.actor_user_id,
                    memory_json=excluded.memory_json,
                    updated_at=excluded.updated_at,
                    expires_at=excluded.expires_at
                """,
                (
                    sid,
                    (ui_context or {}).get("actor_user_id"),
                    json.dumps(mem, ensure_ascii=False, default=str),
                    _iso(_now()),
                    expires,
                ),
            )
            conn.commit()
    except Exception:  # pragma: no cover
        return


def clear_session(session_id: str) -> None:
    sid = str(session_id or "").strip()[:120]
    if not sid:
        return  # pragma: no cover
    try:
        with db.connect() as conn:
            conn.execute("DELETE FROM assistant_session_memory WHERE session_id=?", (sid,))
            conn.commit()
    except Exception:  # pragma: no cover
        pass
