from __future__ import annotations

import logging

import json
import os
import re
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app_core import assistant, services
from app_core.commands import read_service
from app_core.assistant import training as assistant_training
from app_core.assistant.actions import (
    cancel_pending_action_durable,
    create_proposal,
    execute_pending_action,
    get_pending_action as get_durable_pending_action,
    save_pending_action,
)
from app_core.signature_compat import accepts_keyword, has_keyword_parameter, has_var_keyword
from ui.web import deps
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect, guarded_unlock_redirect, htmx_partial_or_redirect

logger = logging.getLogger(__name__)

# P5-5: fields the server owns. A client-supplied ui_context may never assert
# these - they are always derived from the verified web session (or omitted).
_SERVER_OWNED_UI_CONTEXT_KEYS = frozenset(
    {
        "unlocked",
        "actor",
        "actor_user_id",
        "actor_role",
        "session_id",
        "pending_action",
        "proofs",
        "confirmed",
        "ui_confirmed",
    }
)


def _client_ui_context(raw: Any) -> dict[str, Any]:
    """Sanitize a client-supplied ui_context: keep display hints, drop auth facts."""
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): v for k, v in raw.items() if str(k) not in _SERVER_OWNED_UI_CONTEXT_KEYS}


def _call_assistant_chat(message: str, history: list[dict], ui_context: dict | None) -> Any:
    """Call canonical chat, or adapt explicitly known legacy signatures."""
    chat_fn = assistant.chat
    kwargs: dict[str, Any] = {}
    if accepts_keyword(chat_fn, "history"):
        kwargs["history"] = history
    # Legacy adapter: older assistant.chat(message, history=None) callers do
    # not receive ui_context; we never retry after an internal TypeError.
    if accepts_keyword(chat_fn, "ui_context"):
        kwargs["ui_context"] = ui_context
    return chat_fn(message, **kwargs)


def _call_execute_pending_action(
    pending: dict[str, Any],
    *,
    request: Request,
    proof: Any,
    ui_context: dict[str, Any],
    source: str = "web",
    form_proofs: dict[str, Any] | None = None,
) -> Any:
    """Call canonical executor, filtering kwargs only by explicit signature."""
    execute_fn = execute_pending_action
    kwargs: dict[str, Any] = {}
    if accepts_keyword(execute_fn, "request"):
        kwargs["request"] = request
    if accepts_keyword(execute_fn, "password"):
        kwargs["password"] = proof
    if accepts_keyword(execute_fn, "proof"):
        kwargs["proof"] = proof
    if accepts_keyword(execute_fn, "form_proofs") and isinstance(form_proofs, dict):
        kwargs["form_proofs"] = dict(form_proofs)
    if accepts_keyword(execute_fn, "ui_context"):
        kwargs["ui_context"] = ui_context
    if accepts_keyword(execute_fn, "persist"):
        kwargs["persist"] = True
    if accepts_keyword(execute_fn, "source"):
        kwargs["source"] = source

    # Explicit legacy adapter for callers whose proof input is form_proofs,
    # without applying it to the canonical executor (which would suppress its
    # own password/proof normalization).
    if (
        has_keyword_parameter(execute_fn, "form_proofs")
        and not has_var_keyword(execute_fn)
        and not any(has_keyword_parameter(execute_fn, name) for name in ("password", "proof"))
    ):
        kwargs["form_proofs"] = {"confirmed": True, "password": proof, "proof": proof}

    return execute_fn(pending, **kwargs)


def _json_safe_value(value, _depth=0):
    """Return a JSON-safe sanitized copy (drops exception/trace-like objects)."""
    if _depth > 8:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, BaseException):
        return "internal_error"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            try:
                key = str(k)
            except Exception:
                continue
            # avoid leaking traceback/exception internals by key names
            if key in {"__traceback__", "tb", "traceback", "exception", "exc_info"}:
                continue
            out[key] = _json_safe_value(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_value(v, _depth + 1) for v in list(value)[:200]]
    # fallback: string form, but avoid repr of exception objects
    try:
        if value.__class__.__module__ in ("traceback", "types") and value.__class__.__name__ in (
            "TracebackType",
            "FrameType",
            "CodeType",
        ):
            return "internal_error"
    except Exception:
        pass
    return str(value)


router = APIRouter()

PENDING_ACTION_SESSION_KEY = "assistant_pending_action"
PENDING_WRITE_DRAFT_SESSION_KEY = "assistant_pending_write_draft"
PENDING_ACTION_TTL_SECONDS = 600


def _now_ts() -> int:
    return int(time.time())


def _iso_utc(ts: int | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else _now_ts(), tz=timezone.utc).isoformat()


def _parse_body_fields(form, payload: dict[str, Any] | None, *keys: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in keys:
        v = None
        if payload and k in payload:
            v = payload.get(k)
        elif form is not None:
            try:
                v = form.get(k)
            except Exception:
                v = None
        if v is not None:
            out[k] = v
    return out


async def _get_request_data(request: Request):
    form = None
    payload = None
    ct = (request.headers.get("content-type") or "").lower()
    try:
        if "application/json" in ct:
            payload = await request.json()
            if not isinstance(payload, dict):
                payload = {}
        else:
            form = await deps.get_form(request)
    except Exception:
        try:
            form = await deps.get_form(request)
        except Exception:
            form = None
            payload = payload if isinstance(payload, dict) else {}
    return form, (payload or {})


def _normalize_pending_action(proposed: dict[str, Any] | None, ui_context: Any = None) -> dict[str, Any] | None:
    if not isinstance(proposed, dict):
        return None
    action = dict(proposed)
    # Never normalize/store denied policy results as pending executable actions.
    policy_value = action.get("policy")
    pol: dict[str, Any] = policy_value if isinstance(policy_value, dict) else {}
    if str(action.get("status") or "").lower() == "denied" or str(pol.get("effect") or "").lower() == "deny":
        return None
    # Ensure proposal shape/id if caller only provided a raw action hint
    if not action.get("id") or not action.get("type"):
        try:
            # If this already looks like a proposal result, don't re-create from it.
            if action.get("action_type") and action.get("prechecks"):
                action = dict(action)
                action.setdefault("type", action.get("action_type"))
                action.setdefault("id", action.get("action_id") or "")
            else:
                action = create_proposal(cast(str, action))
        except Exception:
            # best-effort fallback normalization
            action = dict(action)
    created = _now_ts()
    action.setdefault("created_at", _iso_utc(created))
    try:
        exp = int(action.get("expires_at_ts") or 0)
    except Exception:
        exp = 0
    if exp <= 0:
        exp = created + PENDING_ACTION_TTL_SECONDS
    action["expires_at_ts"] = exp
    action["expires_at"] = _iso_utc(exp)
    action["ui_context"] = ui_context or action.get("ui_context") or {}
    action.setdefault("args", {})
    action.setdefault("resolved", {})
    action.setdefault("preview", {})
    action.setdefault(
        "summary", action.get("title") or action.get("description") or action.get("type") or "Proposed action"
    )
    policy_value2 = action.get("policy")
    pol2: dict[str, Any] = policy_value2 if isinstance(policy_value2, dict) else {}
    action["requires_confirmation"] = bool(pol2.get("requires_confirmation", action.get("requires_confirmation", True)))
    if pol2.get("effect") == "deny":
        # should not happen due to earlier guard, but defense-in-depth
        return None
    return action


def set_pending_action(
    request: Request, proposed: dict[str, Any] | None, ui_context: Any = None
) -> dict[str, Any] | None:
    action = _normalize_pending_action(proposed, ui_context=ui_context)
    sess = deps.get_session(request)
    if action:
        # Normalize id/action_id for web + durable compatibility
        aid = str(action.get("action_id") or action.get("id") or "").strip()
        if aid:
            action["action_id"] = aid
            action.setdefault("id", aid)
        # Persist durably (best-effort) so MCP/web share action IDs.
        try:
            actor = ""
            try:
                actor = str((deps.current_actor(request) or {}).get("actor") or "")
            except Exception:
                actor = ""
            action = save_pending_action(
                action,
                actor=actor,
                source="web",
                session_id=str(sess.get("assistant_session_id") or ""),
            )
            aid = str(action.get("action_id") or action.get("id") or "").strip()
            if aid:
                action["id"] = aid
                action["action_id"] = aid
            # Preserve web-session TTL field for compatibility
            if not action.get("expires_at_ts") and action.get("expires_at"):
                try:
                    dt = datetime.fromisoformat(str(action.get("expires_at")).replace("Z", "+00:00"))
                    action["expires_at_ts"] = int(dt.timestamp())
                except Exception:
                    pass
        except Exception:
            logger.debug("Failed to persist pending action durably; using session only", exc_info=True)
        # Ensure expires_at_ts exists even if durable save changed shape
        if not action.get("expires_at_ts") and action.get("expires_at"):
            try:
                dt = datetime.fromisoformat(str(action.get("expires_at")).replace("Z", "+00:00"))
                action["expires_at_ts"] = int(dt.timestamp())
            except Exception:
                pass
        sess[PENDING_ACTION_SESSION_KEY] = action
    else:
        sess.pop(PENDING_ACTION_SESSION_KEY, None)
    return action


def get_pending_action(request: Request, *, clear_if_expired: bool = True) -> dict[str, Any] | None:
    sess = deps.get_session(request)
    action = sess.get(PENDING_ACTION_SESSION_KEY)
    if not isinstance(action, dict):
        return None

    # Refresh from durable store when available (best-effort).
    aid = str(action.get("action_id") or action.get("id") or "").strip()
    if aid:
        try:
            durable = get_durable_pending_action(aid)
            if isinstance(durable, dict):
                # Keep session-compatible fields
                durable.setdefault("id", durable.get("action_id") or aid)
                durable.setdefault("type", durable.get("action_type"))
                action = durable
                sess[PENDING_ACTION_SESSION_KEY] = action
                if str(durable.get("status") or "").lower() in {"executed", "cancelled", "expired"}:
                    if clear_if_expired:
                        sess.pop(PENDING_ACTION_SESSION_KEY, None)
                    return None
        except Exception:
            logger.debug("Failed to refresh pending action from durable store", exc_info=True)

    try:
        exp = int(action.get("expires_at_ts") or 0)
    except Exception:
        exp = 0
    if not exp:
        # derive from ISO expires_at if present
        exp_iso = str(action.get("expires_at") or "").strip()
        if exp_iso:
            try:
                dt = datetime.fromisoformat(exp_iso.replace("Z", "+00:00"))
                exp = int(dt.timestamp())
                action["expires_at_ts"] = exp
            except Exception:
                exp = 0
    if exp and _now_ts() > exp:
        if clear_if_expired:
            sess.pop(PENDING_ACTION_SESSION_KEY, None)
        return None
    return action


def clear_pending_action(request: Request) -> None:
    deps.get_session(request).pop(PENDING_ACTION_SESSION_KEY, None)


def get_pending_write_draft(request: Request) -> dict[str, Any] | None:
    sess = deps.get_session(request)
    draft = sess.get(PENDING_WRITE_DRAFT_SESSION_KEY)
    return draft if isinstance(draft, dict) else None


def set_pending_write_draft(request: Request, draft: dict[str, Any] | None) -> None:
    sess = deps.get_session(request)
    if isinstance(draft, dict) and draft.get("action_type"):
        sess[PENDING_WRITE_DRAFT_SESSION_KEY] = draft
    else:
        sess.pop(PENDING_WRITE_DRAFT_SESSION_KEY, None)


def clear_pending_write_draft(request: Request) -> None:
    deps.get_session(request).pop(PENDING_WRITE_DRAFT_SESSION_KEY, None)


def _assistant_history_context(hist: list[dict[str, Any]], *, limit: int = 20) -> list[dict[str, Any]]:
    return [h for h in hist[-limit:] if h.get("role") in ("user", "assistant")]


def _assistant_allowed(request: Request) -> bool:
    try:
        req = read_service("get_setting", "assistant_require_unlock", "true") == "true"
    except Exception:
        req = True
    return (not req) or deps.is_unlocked(request)


def _assistant_writes_enabled() -> bool:
    """Assistant write proposals are gated by the in-chat toggle (default off)."""
    try:
        return str(read_service("get_setting", "assistant_writes_enabled", "false")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    except Exception:
        return False


def _show_assistant_debug() -> bool:
    return os.environ.get("SPMS_ASSISTANT_DEBUG", "").lower() in ("1", "true", "yes") or os.environ.get(
        "ASSISTANT_DEBUG_META", ""
    ).lower() in ("1", "true", "yes")


def _messages_ctx(request: Request, **extra: Any) -> dict[str, Any]:
    hist = _history(request)
    shown = hist[-20:]
    ctx = {
        "request": request,
        "history": shown,
        "history_base": max(0, len(hist) - len(shown)),
        "pending_action": get_pending_action(request),
        "assistant_writes_enabled": _assistant_writes_enabled(),
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
    }
    ctx.update(extra)
    return ctx


def _history(request: Request):
    sess = deps.get_session(request)
    hist = sess.get("assistant_history")
    if not isinstance(hist, list):
        hist = []
    return hist


@router.get("/assistant")
def assistant_page(request: Request):
    playbooks_ctx = []
    try:
        from app_core.assistant import playbooks as assistant_playbooks

        playbooks_ctx = assistant_playbooks.list_playbooks()[:20]
    except Exception:
        playbooks_ctx = []
    ctx = {
        "title": "Manager Assistant",
        "assistant_locked": not _assistant_allowed(request),
        "llm": assistant.get_llm_config(),
        "playbooks": playbooks_ctx,
        **_training_context(request),
        **_messages_ctx(request),
    }
    return render(request, "assistant/index.html", ctx)


@router.get("/assistant/state")
def assistant_state(request: Request):
    """JSON state for floating widget - shares same session history as assistant tab."""
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps(
                {
                    "ok": False,
                    "error": "unlock_required",
                    "ui_actions": [{"type": "navigate", "url": "/unlock?next=/assistant"}],
                }
            ),
            media_type="application/json",
            status_code=403,
        )
    full_hist = _history(request)
    window = full_hist[-40:]
    base = len(full_hist) - len(window)
    pending = get_pending_action(request)
    # Sanitize history for widget consumption
    safe_hist = []
    for i, m in enumerate(window):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        entry = {
            "role": role,
            "content": str(m.get("content") or ""),
            "meta": str(m.get("meta") or ""),
            "intent": str(m.get("intent") or ""),
            "source": str(m.get("source") or ""),
            "tools_used": [str(x) for x in (m.get("tools_used") or []) if isinstance(x, (str, int, float, bool))],
            "ui_actions": _json_safe_value(m.get("ui_actions") if isinstance(m.get("ui_actions"), list) else []),
            "msg_index": base + i,
        }
        if m.get("proposed_action") and isinstance(m.get("proposed_action"), dict):
            entry["proposed_action"] = _json_safe_value(m.get("proposed_action"))
        if m.get("feedback") and isinstance(m.get("feedback"), dict):
            entry["feedback"] = _json_safe_value(m.get("feedback"))
        pol = m.get("policy")
        if isinstance(pol, dict):
            entry["policy"] = _json_safe_value(pol)
        ar = m.get("action_result")
        if isinstance(ar, dict):
            entry["action_result"] = _json_safe_value(ar)
        safe_hist.append(entry)
    payload = {
        "ok": True,
        "history": safe_hist,
        "pending_action": _json_safe_value(pending) if isinstance(pending, dict) else None,
        "writes_enabled": _assistant_writes_enabled(),
        "csrf_token": deps.csrf_token(request),
        "intents": list(assistant.INTENT_LABELS) if hasattr(assistant, "INTENT_LABELS") else [],
        "show_assistant_debug": _show_assistant_debug(),
    }
    return Response(content=json.dumps(payload, default=str, separators=(",", ":")), media_type="application/json")


@router.post("/assistant/writes-toggle")
async def assistant_writes_toggle(request: Request):
    """Toggle assistant write proposals for this deployment (unlocked sessions only).

    Enabling only allows the assistant to *propose* writes; execution still
    requires explicit Allow confirmation of the pending-action modal.
    """
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((payload or {}).get("widget") or (form.get("widget") if form is not None else "") or "") == "1")
    )
    if not _assistant_allowed(request):
        if want_json:
            return {
                "ok": False,
                "error": "Unlock required to change assistant writes.",
                "writes_enabled": _assistant_writes_enabled(),
                "ui_actions": [{"type": "navigate", "url": "/unlock?next=/assistant"}],
            }
        return guarded_unlock_redirect(request, "/unlock?next=/assistant", "Unlock required to change assistant writes."
        )
    fields = _parse_body_fields(
        form, payload, "enabled", "writes_enabled", "assistant_writes_enabled", "value", "on"
    )
    truthy = {"1", "true", "yes", "on"}
    enabled = any(
        str(fields.get(k, "")).strip().lower() in truthy
        for k in ("enabled", "writes_enabled", "assistant_writes_enabled", "value", "on")
    )
    services.set_setting("assistant_writes_enabled", "true" if enabled else "false")
    if want_json:
        return {"ok": True, "writes_enabled": enabled}
    return flash_redirect(request, "/assistant",
        (
            "Assistant writes enabled — proposals will ask for your Allow."
            if enabled
            else "Assistant writes disabled — assistant is read-only."
        ),
        "success",
    )


@router.post("/assistant/ask")
async def assistant_ask(request: Request):
    form = await deps.get_form(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str(form.get("widget") or "") == "1")
    )

    if not _assistant_allowed(request):
        if want_json:
            return Response(
                content=json.dumps(
                    {
                        "ok": False,
                        "error": "Unlock required to use Manager Assistant (sensitive data).",
                        "ui_actions": [{"type": "navigate", "url": "/unlock?next=/assistant"}],
                    },
                    separators=(",", ":"),
                ),
                media_type="application/json",
            )
        if request.headers.get("HX-Request"):
            return Response(content="<div class='flash error'>Unlock required to use Manager Assistant.</div>", media_type="text/html", status_code=403)
        return guarded_unlock_redirect(request, "/unlock?next=/assistant", "Unlock required to use Manager Assistant (sensitive data)."
        )

    message_value = form.get("message")
    message = message_value.strip() if isinstance(message_value, str) else ""
    ui_context = None
    raw_ctx = form.get("ui_context")
    if raw_ctx:
        try:
            parsed_ctx = json.loads(raw_ctx) if isinstance(raw_ctx, str) else raw_ctx
        except Exception:
            parsed_ctx = None
        # P5-5: server-owned auth fields are stripped here and re-derived below.
        ui_context = _client_ui_context(parsed_ctx)

    hist = _history(request)
    result = {
        "ok": True,
        "answer": "",
        "intent": "capabilities_help",
        "confidence": 0.0,
        "tools_used": [],
        "source": "none",
        "ui_actions": [],
    }
    pending_action = get_pending_action(request)
    if message:
        hist.append({"role": "user", "content": message, "ui_context": ui_context or {}})
        history_for_chat = _assistant_history_context(hist[:-1])
        chat_ctx: dict[str, Any] = dict(ui_context) if isinstance(ui_context, Mapping) else {}
        if pending_action and "pending_action" not in chat_ctx:
            chat_ctx["pending_action"] = pending_action
        # V1/V2 context for policy/memory: server-derived values always win.
        try:
            sess = deps.get_session(request)
            if sess.get("assistant_session_id"):
                chat_ctx["session_id"] = sess.get("assistant_session_id")
            else:
                import secrets as _sec

                sess["assistant_session_id"] = _sec.token_urlsafe(16)
                chat_ctx["session_id"] = sess.get("assistant_session_id")
            chat_ctx["unlocked"] = bool(deps.is_unlocked(request))
            try:
                actor = deps.current_actor(request)
                chat_ctx["actor"] = actor.get("actor")
                chat_ctx["actor_user_id"] = actor.get("actor_user_id")
                chat_ctx["actor_role"] = actor.get("actor_role")
            except Exception:
                pass
        except Exception:
            pass
        try:
            # Lightweight slot-filling: merge follow-up details into pending write draft.
            draft = get_pending_write_draft(request)
            if draft and not pending_action:
                msg_l = (message or "").strip().lower()
                if msg_l in {"cancel", "never mind", "nevermind", "stop", "reset"}:
                    clear_pending_write_draft(request)
                    result = {
                        "ok": True,
                        "intent": "action_cancel",
                        "confidence": 1.0,
                        "tools_used": [],
                        "source": "assistant_action",
                        "answer": "Cancelled the pending action draft.",
                        "ui_actions": [],
                        "slots": {},
                        "data": {},
                    }
                else:
                    from app_core.assistant.engine import _extract_write_args

                    merged_args = dict(draft.get("args") or {})
                    extracted = _extract_write_args(message, {}, ui_context=chat_ctx) or {}
                    if isinstance(extracted, dict):
                        for k, v in extracted.items():
                            if v not in (None, "", [], {}):
                                merged_args[k] = v
                    for kv in re.finditer(r"\b([a-z_]+)\s*[:=]\s*([^\s,]+)", message or "", re.I):
                        merged_args[kv.group(1).lower()] = kv.group(2)
                    draft["args"] = merged_args
                    if not _assistant_writes_enabled():
                        clear_pending_write_draft(request)
                        result = {
                            "ok": True,
                            "intent": draft.get("action_type"),
                            "confidence": 1.0,
                            "tools_used": [],
                            "data": {"writes_enabled": False, "args": merged_args},
                            "answer": "Assistant writes are currently **disabled**, so I can't propose that action. Enable **Assistant writes** with the toggle at the top of the assistant panel — you'll still confirm every write yourself (Allow/Disallow) before anything runs.",
                            "proposed_action": None,
                            "source": "writes_disabled",
                            "needs_confirmation": False,
                            "slots": merged_args,
                            "ui_actions": [],
                        }
                    else:
                        proposal = create_proposal(cast(str, draft.get("action_type")), merged_args, ui_context=chat_ctx)
                        pre = (proposal.get("prechecks") or {}) if isinstance(proposal, dict) else {}
                        pol = (proposal.get("policy") or {}) if isinstance(proposal, dict) else {}
                        denied = (
                            str((proposal or {}).get("status") or "") == "denied" or str(pol.get("effect") or "") == "deny"
                        )
                        ok_prop = (
                            bool(pre.get("ok")) and not denied if pre else (bool((proposal or {}).get("ok")) and not denied)
                        )
                        if ok_prop:
                            clear_pending_write_draft(request)
                            summary = (proposal or {}).get("summary") or "Proposed action"
                            result = {
                                "ok": True,
                                "intent": draft.get("action_type"),
                                "confidence": 1.0,
                                "tools_used": ["validate_entities"],
                                "data": {"proposal": proposal, "prechecks": pre, "args": merged_args, "policy": pol},
                                "answer": f"**Proposed action (requires your confirmation):** {summary}\n\nReview the details and confirm when ready.",
                                "proposed_action": proposal,
                                "source": "action_proposal",
                                "needs_confirmation": True,
                                "policy": pol,
                                "slots": merged_args,
                                "ui_actions": [],
                            }
                        else:
                            try:
                                from app_core.assistant.actions import get_action_metadata as _gam

                                req = _gam(draft.get("action_type") or "").get("required_slots") or []
                                missing = [s for s in req if s not in merged_args or merged_args.get(s) in (None, "", [])]
                            except Exception:
                                missing = []
                            if missing:
                                set_pending_write_draft(request, draft)
                                result = {
                                    "ok": False,
                                    "intent": draft.get("action_type"),
                                    "confidence": 1.0,
                                    "tools_used": ["validate_entities"],
                                    "data": {
                                        "proposal": proposal,
                                        "prechecks": pre,
                                        "args": merged_args,
                                        "policy": pol,
                                        "missing_slots": missing,
                                        "write_draft": draft,
                                    },
                                    "answer": "I still need: **"
                                    + ", ".join(missing[:8])
                                    + "**. Reply with those details, or say `cancel`.",
                                    "proposed_action": None,
                                    "source": "action_slot_fill",
                                    "needs_clarification": True,
                                    "policy": pol,
                                    "slots": merged_args,
                                    "ui_actions": [],
                                }
                            else:
                                clear_pending_write_draft(request)
                                result = _call_assistant_chat(message, history_for_chat, chat_ctx)
            else:
                result = _call_assistant_chat(message, history_for_chat, chat_ctx)
        except Exception:
            logger.exception("assistant_ask_failed")
            if want_json:
                return Response(
                    content=json.dumps(
                        {
                            "ok": False,
                            "answer": "Sorry, the assistant encountered an error while processing your request. Please try again.",
                            "intent": "error",
                            "confidence": 0.0,
                            "tools_used": [],
                            "source": "error",
                            "slots": {},
                            "ui_actions": [],
                        },
                        separators=(",", ":"),
                    ),
                    media_type="application/json",
                )
            result = {
                "ok": False,
                "answer": "Sorry, the assistant encountered an error while processing your request. Please try again.",
                "intent": "error",
                "confidence": 0.0,
                "tools_used": [],
                "source": "error",
                "ui_actions": [],
            }

        if not isinstance(result, dict):
            result = {
                "ok": True,
                "answer": str(result),
                "intent": "unknown",
                "confidence": 0.0,
                "tools_used": [],
                "source": "unknown",
                "ui_actions": [],
            }
        result.setdefault("ui_actions", [])

        # P5-8: the chat runtime reports when a "cancel" message actually
        # cancelled the pending action server-side; mirror that into the web
        # session (and durable store) instead of only updating UI state.
        if bool(result.get("clear_pending_action")):
            try:
                _cancelled_id = str(
                    (pending_action or {}).get("action_id") or (pending_action or {}).get("id") or ""
                )
                clear_pending_action(request)
                if _cancelled_id:
                    cancel_pending_action_durable(_cancelled_id, reason="cancelled_by_user_chat")
            except Exception:
                logger.debug("assistant chat cancel: failed to clear pending action", exc_info=True)
            pending_action = None

        # Slot-filling draft persistence
        try:
            draft_data = (result.get("data") or {}).get("write_draft") if isinstance(result.get("data"), dict) else None
            if result.get("proposed_action"):
                clear_pending_write_draft(request)
            elif isinstance(draft_data, dict) and draft_data.get("action_type"):
                set_pending_write_draft(request, draft_data)
            elif result.get("source") not in ("action_slot_fill",):
                clear_pending_write_draft(request)
        except Exception:
            pass

        proposed = result.get("proposed_action")
        if proposed:
            pol = proposed.get("policy") if isinstance(proposed, dict) else None
            denied = isinstance(proposed, dict) and (
                str(proposed.get("status") or "").lower() == "denied"
                or (isinstance(pol, dict) and str(pol.get("effect") or "").lower() == "deny")
            )
            if denied:
                # Never persist denied actions as pending confirmable actions.
                result["proposed_action"] = None
                result["policy"] = pol if isinstance(pol, dict) else result.get("policy")
                pending_action = get_pending_action(request)
            else:
                pending_action = set_pending_action(
                    request, proposed if isinstance(proposed, dict) else {"raw": proposed}, ui_context=chat_ctx
                )
                result["proposed_action"] = pending_action
        else:
            # keep any existing pending action unless explicitly replaced; ask flow doesn't clear by itself
            pending_action = get_pending_action(request)

        answer = result.get("answer") or ""
        meta = f"[source={result.get('source')} intent={result.get('intent')} conf={result.get('confidence')} tools={','.join(result.get('tools_used') or []) or '-'}]"
        hist.append(
            {
                "role": "assistant",
                "content": answer,
                "meta": meta,
                "intent": result.get("intent"),
                "confidence": result.get("confidence"),
                "tools_used": result.get("tools_used") or [],
                "slots": result.get("slots") or {},
                "source": result.get("source"),
                "user_message": message,
                "ui_actions": result.get("ui_actions") or [],
                "proposed_action": result.get("proposed_action") or None,
                "policy": result.get("policy"),
                "relevant_playbooks": (result.get("relevant_playbooks") or [])[:3],
                "business_map": (result.get("business_map") or [])[:5],
            }
        )
        deps.get_session(request)["assistant_history"] = hist[-40:]
        try:
            from app_core.assistant import training_data_share as tds

            tds.record_sanitized_interaction(
                message=message,
                answer=str(answer or ""),
                intent=str(result.get("intent") or ""),
                confidence=result.get("confidence"),
                tools_used=list(result.get("tools_used") or []),
                source=str(result.get("source") or ""),
                ok=bool(result.get("ok", True)),
                session_id=str(chat_ctx.get("session_id") or ""),
            )
        except Exception:
            pass
    else:
        pending_action = get_pending_action(request)

    if want_json:
        # Error responses: return fixed safe payload to avoid any exception/trace exposure.
        if not bool(result.get("ok", True)) and str(result.get("source") or "") == "error":
            return Response(
                content=json.dumps(
                    {
                        "ok": False,
                        "answer": "Sorry, the assistant encountered an error while processing your request. Please try again.",
                        "intent": "error",
                        "confidence": 0.0,
                        "tools_used": [],
                        "source": "error",
                        "slots": {},
                        "ui_actions": [],
                    },
                    separators=(",", ":"),
                ),
                media_type="application/json",
            )

        # Return only sanitized, JSON-safe fields (no exception/trace data).
        safe_slots = _json_safe_value(result.get("slots") if isinstance(result.get("slots"), dict) else {})
        safe_ui_actions = _json_safe_value(
            result.get("ui_actions") if isinstance(result.get("ui_actions"), list) else []
        )
        payload = {
            "ok": bool(result.get("ok", True)),
            "answer": str(result.get("answer") or ""),
            "intent": str(result.get("intent") or ""),
            "confidence": _json_safe_value(result.get("confidence")),
            "tools_used": [str(x) for x in (result.get("tools_used") or []) if isinstance(x, (str, int, float, bool))],
            "source": str(result.get("source") or ""),
            "slots": safe_slots,
            "ui_actions": safe_ui_actions,
            "relevant_playbooks": _json_safe_value((result.get("relevant_playbooks") or [])[:3]),
            "business_map": _json_safe_value((result.get("business_map") or [])[:5]),
        }
        pol = result.get("policy")
        if isinstance(pol, dict):
            payload["policy"] = _json_safe_value(pol)
        if "needs_confirmation" in result:
            payload["needs_confirmation"] = bool(result.get("needs_confirmation"))
        pa = result.get("proposed_action") or pending_action
        if isinstance(pa, dict):
            safe_pa = _json_safe_value(pa)
            if isinstance(safe_pa, dict):
                payload["proposed_action"] = safe_pa
                payload["pending_action"] = safe_pa
        else:
            cur = get_pending_action(request)
            if isinstance(cur, dict):
                safe_cur = _json_safe_value(cur)
                if isinstance(safe_cur, dict):
                    payload["pending_action"] = safe_cur
        # Final JSON serialization to ensure a clean, non-tainted response body.
        try:
            clean_body = json.dumps(payload, default=lambda _o: "internal_error", separators=(",", ":"))
            # Validate serialized form is parseable JSON
            json.loads(clean_body)
        except Exception:
            clean_body = json.dumps(
                {
                    "ok": False,
                    "answer": "Sorry, the assistant encountered an error while processing your request. Please try again.",
                    "intent": "error",
                    "confidence": 0.0,
                    "tools_used": [],
                    "source": "error",
                    "slots": {},
                    "ui_actions": [],
                },
                separators=(",", ":"),
            )
        return Response(
            content=clean_body, media_type="application/json"
        )  # codeql[py/stack-trace-exposure] sanitized JSON body

    shown = _history(request)[-20:]
    animate_index = None
    if message and shown:
        for i in range(len(shown) - 1, -1, -1):
            if shown[i].get("role") == "assistant":
                animate_index = i
                break
    ctx = {
        "request": request,
        "history": shown,
        "history_base": max(0, len(_history(request)) - len(shown)),
        "pending_action": get_pending_action(request),
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
        "animate_index": animate_index,
    }
    return htmx_partial_or_redirect(
        request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
    )


@router.post("/assistant/feedback")
async def assistant_feedback(request: Request):
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((payload or {}).get("widget") or (form.get("widget") if form is not None else "") or "") == "1")
    )
    if not _assistant_allowed(request):
        if want_json:
            return Response(
                content=json.dumps({"ok": False, "error": "unlock_required"}),
                media_type="application/json",
                status_code=403,
            )
        return guarded_unlock_redirect(request, "/unlock?next=/assistant", "Unlock required.")
    fields = _parse_body_fields(
        form, payload, "msg_index", "rating", "corrected_intent", "user_note", "corrected_slots_json"
    )
    idx = fields.get("msg_index", form.get("msg_index") if form is not None else None)
    rating = int(fields.get("rating") or 0)
    corrected_intent = str(fields.get("corrected_intent") or "").strip()
    user_note = str(fields.get("user_note") or "").strip()
    corrected_slots_raw = str(fields.get("corrected_slots_json") or "").strip()
    hist = _history(request)
    msg = None
    try:
        i = int(idx) if idx is not None else -1
        # Support absolute index (preferred) and relative-to-last-20 window (legacy template)
        if 0 <= i < len(hist):
            msg = hist[i]
        if msg is None or msg.get("role") != "assistant":
            shown = hist[-20:]
            if 0 <= i < len(shown):
                msg = shown[i]
    except Exception:
        msg = None
    # fallback: last assistant
    if msg is None or msg.get("role") != "assistant":
        for m in reversed(hist):
            if m.get("role") == "assistant":
                msg = m
                break
    if msg and msg.get("role") == "assistant":
        try:
            corrected_slots = json.loads(corrected_slots_raw) if corrected_slots_raw else {}
            if not isinstance(corrected_slots, dict):
                corrected_slots = {}
        except Exception:
            corrected_slots = {}
        assistant.record_feedback(
            message=msg.get("user_message") or "",
            predicted_intent=msg.get("intent") or "",
            corrected_intent=corrected_intent,
            rating=rating,
            confidence=msg.get("confidence"),
            slots=msg.get("slots") or {},
            corrected_slots=corrected_slots,
            tools_used=msg.get("tools_used") or [],
            answer=msg.get("content") or "",
            user_note=user_note,
            source=msg.get("source") or "",
            status="new" if (corrected_intent or rating != 0) else "new",
        )
        msg["feedback"] = {"rating": rating, "corrected_intent": corrected_intent, "note": user_note}
        deps.get_session(request)["assistant_history"] = hist[-40:]
        if want_json:
            return Response(
                content=json.dumps({"ok": True, "feedback": msg["feedback"]}, separators=(",", ":")),
                media_type="application/json",
            )
        deps.add_flash(
            request,
            "Feedback saved. Corrections are used to improve routing over time (instant exemplar memory + retraining dataset).",
            "success",
        )
    else:
        if want_json:
            return Response(
                content=json.dumps({"ok": False, "error": "message_not_found"}, separators=(",", ":")),
                media_type="application/json",
                status_code=404,
            )
        deps.add_flash(request, "Could not find assistant message to rate.", "error")

    ctx = {
        "request": request,
        "history": _history(request)[-20:],
        "history_base": max(0, len(_history(request)) - 20),
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
    }
    return htmx_partial_or_redirect(
        request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
    )


@router.post("/assistant/action/confirm")
async def assistant_action_confirm(request: Request):
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((payload or {}).get("widget") or (form.get("widget") if form is not None else "") or "") == "1")
    )

    if not _assistant_allowed(request):
        if want_json:
            return {
                "ok": False,
                "error": "Unlock required to confirm assistant actions.",
                "ui_actions": [{"type": "navigate", "url": "/unlock?next=/assistant"}],
            }
        return guarded_unlock_redirect(request, "/unlock?next=/assistant", "Unlock required to confirm assistant actions."
        )

    fields = _parse_body_fields(form, payload, "action_id", "password", "proof", "proof_password")
    action_id = str(fields.get("action_id") or "").strip()
    pending = get_pending_action(request)
    if not pending:
        if want_json:
            return {"ok": False, "error": "No pending assistant action (it may have expired).", "pending_action": None}
        deps.add_flash(request, "No pending assistant action (it may have expired).", "error")
        ctx = {
            "request": request,
            "history": _history(request)[-20:],
            "history_base": max(0, len(_history(request)) - 20),
            "pending_action": None,
            "csrf_token": deps.csrf_token(request),
            "intents": assistant.INTENT_LABELS,
            "show_assistant_debug": _show_assistant_debug(),
        }
        return htmx_partial_or_redirect(
            request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
        )

    pending_id = str(pending.get("action_id") or pending.get("id") or "")
    if not action_id or pending_id != action_id:
        if want_json:
            return {
                "ok": False,
                "error": "Pending action does not match (stale or replaced). Please review and try again.",
                "pending_action": pending,
            }
        deps.add_flash(
            request, "Pending action does not match (stale or replaced). Please review and try again.", "error"
        )
        ctx = {
            "request": request,
            "history": _history(request)[-20:],
            "history_base": max(0, len(_history(request)) - 20),
            "pending_action": pending,
            "csrf_token": deps.csrf_token(request),
            "intents": assistant.INTENT_LABELS,
            "show_assistant_debug": _show_assistant_debug(),
        }
        return htmx_partial_or_redirect(
            request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
        )

    policy_value = pending.get("policy")
    pol: dict[str, Any] = policy_value if isinstance(policy_value, dict) else {}
    if str(pol.get("effect") or "").lower() == "deny":
        msg = f"Action denied by policy: {pol.get('reason') or 'denied'}"
        try:
            from app_core.assistant import policy as policy_engine

            sess = deps.get_session(request)
            actor = {}
            try:
                actor = deps.current_actor(request)
            except Exception:
                actor = {}
            policy_engine.log_decision(
                pol,
                session_id=str(sess.get("assistant_session_id") or ""),
                actor=str(actor.get("actor") or ""),
                actor_user_id=actor.get("actor_user_id"),
                actor_role=str(actor.get("actor_role") or "manager"),
                message=str(pending.get("summary") or ""),
                intent=str(pending.get("intent") or ""),
                action_type=str(pending.get("type") or pending.get("action_type") or ""),
                args=pending.get("args") if isinstance(pending.get("args"), dict) else {},
                outcome="blocked_confirm",
            )
        except Exception:
            logger.debug("assistant confirm deny policy log failed", exc_info=True)
        if want_json:
            return {
                "ok": False,
                "error": msg,
                "answer": msg,
                "policy": pol,
                "pending_action": pending,
                "ui_actions": [],
            }
        deps.add_flash(request, msg, "error")
        ctx = {
            "request": request,
            "history": _history(request)[-20:],
            "history_base": max(0, len(_history(request)) - 20),
            "pending_action": pending,
            "csrf_token": deps.csrf_token(request),
            "intents": assistant.INTENT_LABELS,
            "show_assistant_debug": _show_assistant_debug(),
        }
        return htmx_partial_or_redirect(
            request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
        )

    # Best-effort proof resolution: prefer explicit password, else None when locked.
    # P0-4: never pass service_password="" (empty) as a substitute proof — pass None
    # so the service layer enforces its own password requirements.
    proof = fields.get("proof") or fields.get("proof_password") or None
    if proof is None and form is not None:
        try:
            pw = deps.service_password(request, form, allow_session_sentinel=False)
            proof = pw or None
        except Exception:
            proof = fields.get("password") or None
    if proof is None:
        proof = fields.get("password") or None

    hist = _history(request)
    exec_result = None
    # P5-5: a pending action created before the ui_context sanitization landed
    # may still carry client-supplied auth claims. Strip them before the
    # executor merges the stored context with the server-derived one.
    if isinstance(pending.get("ui_context"), Mapping):
        pending = dict(pending)
        pending["ui_context"] = _client_ui_context(pending["ui_context"])
    try:
        sess = deps.get_session(request)
        actor = {}
        try:
            actor = deps.current_actor(request) or {}
        except Exception:
            actor = {}
        # Server-derived proofs for this explicit, CSRF-protected Allow click:
        # the click itself is the confirmation, and session unlock is only
        # forwarded when the browser session is actually unlocked.
        form_proofs: dict[str, Any] = {"confirmed": True, "ui_confirmed": True}
        if deps.is_unlocked(request):
            form_proofs["unlock"] = True
        if proof:
            form_proofs["password"] = proof
        exec_result = _call_execute_pending_action(
            pending,
            request=request,
            proof=proof,
            form_proofs=form_proofs,
            ui_context={
                "session_id": str(sess.get("assistant_session_id") or ""),
                "actor": str(actor.get("actor") or ""),
                "actor_user_id": actor.get("actor_user_id"),
                "actor_role": str(actor.get("actor_role") or "manager"),
                "unlocked": bool(deps.is_unlocked(request)),
                "source": "web",
                "persist_pending_action": True,
            },
        )
        if not isinstance(exec_result, dict):
            exec_result = {"ok": True, "answer": str(exec_result), "ui_actions": []}
    except Exception:
        logger.exception("assistant_action_confirm_failed")
        exec_result = {
            "ok": False,
            "answer": "Failed to execute action due to an internal error. Please try again or check logs.",
            "error": "internal_error",
            "ui_actions": [],
            # P5-3: not terminal - the pending action stays so the user can retry.
            "terminal": False,
        }

    ok = bool(exec_result.get("ok", False))
    # P5-3: a failed execution is retryable by default, so keep the pending
    # action. Only success or an explicitly terminal outcome clears it; explicit
    # user cancellation is handled by /assistant/action/cancel.
    terminal_failure = bool(exec_result.get("terminal"))
    if ok or terminal_failure:
        clear_pending_action(request)
    pending_after = get_pending_action(request)

    answer = exec_result.get("answer") or ("Action completed." if ok else "Action failed.")
    meta = f"[action={pending.get('type')} status={'ok' if ok else 'failed'}]"
    hist.append(
        {
            "role": "assistant",
            "content": answer,
            "meta": meta,
            "intent": "action_confirm",
            "confidence": 1.0,
            "tools_used": exec_result.get("tools_used") or ["assistant_action_confirm"],
            "slots": {"action_id": action_id, "action_type": pending.get("type")},
            "source": "assistant_action",
            "user_message": f"[confirm action] {pending.get('summary') or pending.get('type') or action_id}",
            "ui_actions": exec_result.get("ui_actions") or [],
            "action_result": exec_result,
            "policy": (exec_result.get("policy") if isinstance(exec_result, dict) else None) or pending.get("policy"),
            "proposed_action": None,
        }
    )
    deps.get_session(request)["assistant_history"] = hist[-40:]

    if want_json:
        exec_policy = (exec_result or {}).get("policy") if isinstance((exec_result or {}).get("policy"), dict) else None
        safe_exec = {
            "ok": bool((exec_result or {}).get("ok", False)),
            "answer": str((exec_result or {}).get("answer") or answer),
            "status": str((exec_result or {}).get("status") or ("ok" if ok else "failed")),
            "tools_used": [
                str(x) for x in ((exec_result or {}).get("tools_used") or []) if isinstance(x, (str, int, float))
            ],
            "ui_actions": (exec_result or {}).get("ui_actions")
            if isinstance((exec_result or {}).get("ui_actions"), list)
            else [],
        }
        if isinstance((exec_result or {}).get("verification"), dict):
            safe_exec["verification"] = _json_safe_value((exec_result or {}).get("verification"))
        if exec_policy:
            safe_exec["policy"] = _json_safe_value(exec_policy)
        if not ok and (exec_result or {}).get("error"):
            safe_exec["error"] = "internal_error"
        resp = {
            "ok": ok,
            "answer": str(answer),
            "result": safe_exec,
            "ui_actions": safe_exec["ui_actions"],
            "pending_action": pending_after if isinstance(pending_after, dict) else None,
            "proposed_action": None,
        }
        if exec_policy:
            resp["policy"] = _json_safe_value(exec_policy)
        return resp

    shown = _history(request)[-20:]
    animate_index = len(shown) - 1 if shown else None
    ctx = {
        "request": request,
        "history": shown,
        "history_base": max(0, len(_history(request)) - len(shown)),
        "pending_action": pending_after,
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
        "animate_index": animate_index,
    }
    if ok:
        deps.add_flash(request, answer if len(answer) < 180 else "Action completed.", "success")
    else:
        deps.add_flash(request, answer if len(answer) < 180 else "Action failed.", "error")
    return htmx_partial_or_redirect(
        request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
    )


@router.post("/assistant/action/cancel")
async def assistant_action_cancel(request: Request):
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((payload or {}).get("widget") or (form.get("widget") if form is not None else "") or "") == "1")
    )

    if not _assistant_allowed(request):
        if want_json:
            return {
                "ok": False,
                "error": "Unlock required to manage assistant actions.",
                "ui_actions": [{"type": "navigate", "url": "/unlock?next=/assistant"}],
            }
        return guarded_unlock_redirect(request, "/unlock?next=/assistant", "Unlock required to manage assistant actions."
        )

    fields = _parse_body_fields(form, payload, "action_id")
    action_id = str(fields.get("action_id") or "").strip()
    pending = get_pending_action(request)
    pending_id = str((pending or {}).get("action_id") or (pending or {}).get("id") or "")
    if pending and action_id and pending_id != action_id:
        # stale id: don't clear current pending, report mismatch
        if want_json:
            return {
                "ok": False,
                "error": "Pending action does not match; nothing cancelled.",
                "pending_action": pending,
            }
        deps.add_flash(request, "Pending action does not match; nothing cancelled.", "error")
        ctx = {
            "request": request,
            "history": _history(request)[-20:],
            "history_base": max(0, len(_history(request)) - 20),
            "pending_action": pending,
            "csrf_token": deps.csrf_token(request),
            "intents": assistant.INTENT_LABELS,
            "show_assistant_debug": _show_assistant_debug(),
        }
        return htmx_partial_or_redirect(
            request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
        )

    cancelled_policy = (
        pending.get("policy") if isinstance(pending, dict) and isinstance(pending.get("policy"), dict) else None
    )
    if pending:
        try:
            from app_core.assistant import policy as policy_engine

            sess = deps.get_session(request)
            actor = {}
            try:
                actor = deps.current_actor(request)
            except Exception:
                actor = {}
            pol_for_log = cancelled_policy or {"effect": "ask", "reason": "Action cancelled by user"}
            policy_engine.log_decision(
                pol_for_log,
                session_id=str(sess.get("assistant_session_id") or ""),
                actor=str(actor.get("actor") or ""),
                actor_user_id=actor.get("actor_user_id"),
                actor_role=str(actor.get("actor_role") or "manager"),
                message=str(pending.get("summary") or ""),
                intent=str(pending.get("intent") or ""),
                action_type=str(pending.get("type") or pending.get("action_type") or ""),
                args=pending.get("args") if isinstance(pending.get("args"), dict) else {},
                outcome="cancelled",
            )
        except Exception:
            logger.debug("assistant cancel policy log failed", exc_info=True)
        clear_pending_action(request)
        try:
            if pending_id:
                cancel_pending_action_durable(pending_id, reason="cancelled_by_user_web")
        except Exception:
            logger.debug("durable cancel failed for web pending action", exc_info=True)
        hist = _history(request)
        hist.append(
            {
                "role": "assistant",
                "content": f"Cancelled proposed action: {pending.get('summary') or pending.get('type') or 'action'}.",
                "meta": "[action=cancelled]",
                "intent": "action_cancel",
                "confidence": 1.0,
                "tools_used": ["assistant_action_cancel"],
                "slots": {"action_id": str(pending.get("id") or action_id)},
                "source": "assistant_action",
                "user_message": f"[cancel action] {pending.get('summary') or pending.get('type') or ''}",
                "ui_actions": [],
                "proposed_action": None,
                "policy": cancelled_policy,
            }
        )
        deps.get_session(request)["assistant_history"] = hist[-40:]
        msg = "Proposed action cancelled."
    else:
        msg = "No pending action to cancel."

    if want_json:
        resp = {"ok": True, "answer": msg, "pending_action": None, "proposed_action": None, "ui_actions": []}
        if cancelled_policy:
            resp["policy"] = _json_safe_value(cancelled_policy)
        return resp

    deps.add_flash(request, msg, "info" if pending else "warning")
    shown = _history(request)[-20:]
    animate_index = len(shown) - 1 if shown and pending else None
    ctx = {
        "request": request,
        "history": shown,
        "history_base": max(0, len(_history(request)) - len(shown)),
        "pending_action": None,
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
        "animate_index": animate_index,
    }
    return htmx_partial_or_redirect(
        request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
    )


@router.post("/assistant/clear")
async def assistant_clear(request: Request):
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((payload or {}).get("widget") or (form.get("widget") if form is not None else "") or "") == "1")
    )
    sess = deps.get_session(request)
    sess["assistant_history"] = []
    clear_pending_action(request)
    try:
        from app_core.assistant import memory as assistant_memory

        sid = str(sess.get("assistant_session_id") or "").strip()
        if sid:
            assistant_memory.clear_session(sid)
    except Exception:
        logger.debug("assistant_clear: failed to clear session memory", exc_info=True)
    if want_json:
        return Response(
            content=json.dumps({"ok": True, "history": [], "pending_action": None}, separators=(",", ":")),
            media_type="application/json",
        )
    ctx = {
        "request": request,
        "history": [],
        "history_base": 0,
        "pending_action": None,
        "csrf_token": deps.csrf_token(request),
        "intents": assistant.INTENT_LABELS,
        "show_assistant_debug": _show_assistant_debug(),
    }
    return htmx_partial_or_redirect(
        request, partial_template="assistant/_messages.html", partial_context=ctx, redirect_url="/assistant"
    )


# ── Training / dataset selection ────────────────────────────────────────────


def _training_context(request: Request) -> dict[str, Any]:
    sources = assistant_training.list_sources()
    runs = assistant_training.training_runs()[-10:]
    runs.reverse()
    training_share = {}
    try:
        from app_core.assistant import training_data_share as tds

        pkg_size = tds.package_size_bytes()
        min_bytes = int(read_service("get_setting", "assistant_training_share_min_bytes", "1048576") or "1048576")
        enabled = read_service("get_setting", "assistant_training_share_enabled", "false") == "true"
        ok, reason = tds.should_upload_now()
        training_share = {
            "enabled": enabled,
            "package_size_bytes": pkg_size,
            "package_size_mb": round(pkg_size / (1024 * 1024), 2),
            "min_bytes": min_bytes,
            "ready": pkg_size >= min_bytes,
            "should_upload_now": ok,
            "reason": reason,
            "last_upload_at": read_service("get_setting", "assistant_training_share_last_upload_at", ""),
            "last_status": read_service("get_setting", "assistant_training_share_last_status", ""),
        }
    except Exception:
        training_share = {}
    training_datasets = []
    try:
        training_datasets = assistant_training.list_sanitized_datasets(limit=10)
    except Exception:
        training_datasets = []
    return {
        "training_sources": sources,
        "training_runs": runs,
        "training_datasets": training_datasets,
        "training_backends": [
            {"id": "sklearn", "label": "Intent classifier (sklearn, fast, on-device)"},
            {"id": "setfit", "label": "Intent classifier (SetFit, heavier)"},
            {"id": "llm_lora", "label": "SmolLM2-360M LoRA fine-tune (GPU recommended, prepares dataset)"},
        ],
        "default_model": "SmolLM2-360M-Instruct",
        "training_share": training_share,
    }


@router.get("/assistant/training/sources")
def assistant_training_sources(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    return {"ok": True, **_training_context(request)}


@router.post("/assistant/training/estimate")
async def assistant_training_estimate(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form, payload = await _get_request_data(request)
    fields = _parse_body_fields(form, payload, "backend", "model", "sources")
    backend = str(fields.get("backend") or "sklearn")
    model = str(fields.get("model") or "SmolLM2-360M-Instruct")
    raw_sources = fields.get("sources")
    if isinstance(raw_sources, str):
        try:
            source_ids = json.loads(raw_sources)
        except Exception:
            source_ids = [s.strip() for s in raw_sources.split(",") if s.strip()]
    elif isinstance(raw_sources, list):
        source_ids = [str(s) for s in raw_sources]
    else:
        # also accept repeated form fields
        try:
            if form is not None and hasattr(form, "getlist"):
                source_ids = [str(s) for s in form.getlist("sources")]
            else:
                source_ids = []
        except Exception:
            source_ids = []
    est = assistant_training.estimate_training(source_ids, backend=backend, model=model)
    return est


@router.post("/assistant/training/start")
async def assistant_training_start(request: Request):
    form, payload = await _get_request_data(request)
    want_json = (
        (request.headers.get("accept", "").find("application/json") >= 0)
        or (request.headers.get("x-requested-with") == "assistant-widget")
        or (str((form.get("format") if form else "") or "") == "json")
    )
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    fields = _parse_body_fields(form, payload, "backend", "model", "sources", "csrf")
    csrf = str(fields.get("csrf") or (form.get("csrf") if form else "") or request.headers.get("X-CSRF-Token") or "")
    try:
        deps.verify_csrf(request, csrf)
    except Exception:
        if want_json:
            return Response(
                content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
            )
        return flash_redirect(request, "/assistant")
    backend = str(fields.get("backend") or "sklearn")
    model = str(fields.get("model") or "SmolLM2-360M-Instruct")
    raw_sources = fields.get("sources")
    if isinstance(raw_sources, str):
        try:
            source_ids = json.loads(raw_sources)
        except Exception:
            source_ids = [s.strip() for s in raw_sources.split(",") if s.strip()]
    elif isinstance(raw_sources, list):
        source_ids = [str(s) for s in raw_sources]
    else:
        try:
            source_ids = (
                [str(s) for s in form.getlist("sources")] if form is not None and hasattr(form, "getlist") else []
            )
        except Exception:
            source_ids = []
    res = assistant_training.start_training(source_ids, backend=backend, model=model)
    if want_json:
        return res
    if res.get("ok"):
        deps.add_flash(request, f"Training {res.get('run', {}).get('status')}: {backend}", "success")
    else:
        deps.add_flash(request, res.get("message") or res.get("error") or "Training failed", "error")
    return flash_redirect(request, "/assistant")


# ---- Smart Agent V1/V2/V3 endpoints (issue #77) ----


@router.get("/assistant/smart/status")
async def assistant_smart_status(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import model_ops, policy, business_map, playbooks

        cat = model_ops.get_catalog()
        return _json_safe_value(
            {
                "ok": True,
                "smart_enabled": str(read_service("get_setting", "assistant_smart_enabled", "false")).lower() == "true",
                "active_model": str(read_service("get_setting", "assistant_smart_model", "") or ""),
                "catalog": cat,
                "policy_audit_enabled": str(
                    read_service("get_setting", "assistant_policy_audit_enabled", "true")
                ).lower()
                == "true",
                "memory_enabled": str(read_service("get_setting", "assistant_session_memory_enabled", "true")).lower()
                == "true",
                "playbooks_enabled": str(read_service("get_setting", "assistant_playbooks_enabled", "true")).lower()
                == "true",
                "eval_gate_enabled": str(read_service("get_setting", "assistant_eval_gate_enabled", "true")).lower()
                == "true",
                "business_map": business_map.get_map(),
                "playbooks": playbooks.list_playbooks(),
            }
        )
    except Exception as e:
        logger.exception("assistant_smart_status_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "status_failed"}), media_type="application/json", status_code=500
        )


@router.get("/assistant/playbooks")
async def assistant_playbooks(request: Request, q: str = "", intent: str = "", relevant: bool = False, limit: int = 10):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import playbooks

        lim = max(1, min(int(limit or 10), 50))
        if relevant or (q or intent):
            items = playbooks.find_relevant(message=q, intent=intent, limit=lim)
        else:
            items = playbooks.list_playbooks()[:lim]
        return _json_safe_value({"ok": True, "playbooks": items, "count": len(items)})
    except Exception:
        logger.exception("assistant_playbooks_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "playbooks_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/playbooks/{playbook_id}")
async def assistant_playbook_detail(request: Request, playbook_id: str):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import playbooks

        item = playbooks.get_playbook(playbook_id)
        if item is None:
            from app_core.assistant.brain import get_brain

            skill = get_brain().get_skill(playbook_id)
            if skill is not None:
                item = skill
        if item is None:
            return Response(
                content=json.dumps({"ok": False, "error": "not_found"}),
                media_type="application/json",
                status_code=404,
            )
        return _json_safe_value({"ok": True, "playbook": item})
    except Exception:
        logger.exception("assistant_playbook_detail_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "playbook_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/policy/audit")
async def assistant_policy_audit(request: Request, limit: int = 100):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import policy

        return _json_safe_value({"ok": True, "items": policy.list_policy_audit(limit=limit)})
    except Exception:
        logger.exception("assistant_policy_audit_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "audit_failed"}), media_type="application/json", status_code=500
        )


@router.get("/assistant/models/catalog")
async def assistant_models_catalog(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import model_ops

        return _json_safe_value({"ok": True, "catalog": model_ops.get_catalog(), "jobs": model_ops.list_jobs(limit=20)})
    except Exception:
        logger.exception("assistant_models_catalog_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "catalog_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/select")
async def assistant_models_select(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        res = model_ops.select_model(str(form.get("model_id") or ""), actor=str(actor or "manager"))
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_models_select_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "select_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/eval")
async def assistant_models_eval(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        res = model_ops.run_eval(
            str(form.get("model_id") or ""),
            dataset_ref=str(form.get("dataset_ref") or ""),
            actor=str(actor or "manager"),
        )
        return _json_safe_value({"ok": True, "eval": res})
    except Exception:
        logger.exception("assistant_models_eval_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "eval_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/rollback")
async def assistant_models_rollback(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        return _json_safe_value(model_ops.rollback_model(actor=str(actor or "manager")))
    except Exception:
        logger.exception("assistant_models_rollback_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "rollback_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/policy/effective")
async def assistant_policy_effective(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import policy

        return _json_safe_value(policy.effective_policy_summary())
    except Exception:
        logger.exception("assistant_policy_effective_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "policy_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/policy/validate")
async def assistant_policy_validate(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import policy

        res = policy.validate_policy_config(
            action_policy_json=str(
                form.get("assistant_action_policy_json")
                if form.get("assistant_action_policy_json") is not None
                else read_service("get_setting", "assistant_action_policy_json", "[]")
            ),
            property_rules=str(
                form.get("assistant_property_rules")
                if form.get("assistant_property_rules") is not None
                else read_service("get_setting", "assistant_property_rules", "")
            ),
        )
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_policy_validate_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "validate_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.post("/assistant/models/upsert")
async def assistant_models_upsert(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        model = {
            "id": str(form.get("id") or form.get("model_id") or "").strip(),
            "name": str(form.get("name") or form.get("id") or "").strip(),
            "provider": str(form.get("provider") or "local_gguf").strip(),
            "size": str(form.get("size") or "").strip(),
            "method": str(form.get("method") or "").strip(),
            "path": str(form.get("path") or "").strip(),
            "checksum": str(form.get("checksum") or "").strip(),
            "enabled": str(form.get("enabled") or "true").lower() == "true",
        }
        return _json_safe_value(model_ops.upsert_catalog_model(model, actor=str(actor or "manager")))
    except Exception:
        logger.exception("assistant_models_upsert_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "upsert_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/delete")
async def assistant_models_delete(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        return _json_safe_value(
            model_ops.delete_catalog_model(
                str(form.get("model_id") or ""),
                actor=str(actor or "manager"),
                delete_file=str(form.get("delete_file") or "false").lower() == "true",
            )
        )
    except Exception:
        logger.exception("assistant_models_delete_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "delete_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/verify")
async def assistant_models_verify(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        return _json_safe_value(
            model_ops.verify_catalog_model(str(form.get("model_id") or ""), actor=str(actor or "manager"))
        )
    except Exception:
        logger.exception("assistant_models_verify_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "verify_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/install")
async def assistant_models_install(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        model_id = str(form.get("id") or form.get("model_id") or "").strip()
        url = str(form.get("url") or form.get("source_url") or "").strip()
        checksum = str(form.get("checksum") or "").strip()
        path = str(form.get("path") or "").strip()
        name = str(form.get("name") or model_id).strip()
        provider = str(form.get("provider") or "local_gguf").strip()
        method = str(form.get("method") or "gguf/local").strip()
        size = str(form.get("size") or "").strip()
        filename = str(form.get("filename") or "").strip()
        if url:
            res = model_ops.start_model_download_job(
                model_id=model_id,
                url=url,
                checksum=checksum,
                actor=str(actor or "manager"),
                filename=filename,
                name=name,
                provider=provider,
                method=method,
                size=size,
            )
            return _json_safe_value(res)
        # register by local/approved path
        res = model_ops.upsert_catalog_model(
            {
                "id": model_id,
                "name": name,
                "provider": provider,
                "method": method,
                "size": size,
                "path": path,
                "checksum": checksum,
                "source_url": "",
                "enabled": str(form.get("enabled") or "true").lower() == "true",
            },
            actor=str(actor or "manager"),
        )
        if res.get("ok") and path:
            # best-effort verification for explicit operator action
            try:
                v = model_ops.verify_catalog_model(model_id, actor=str(actor or "manager"))
                res["verification"] = v
            except Exception:
                pass
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_models_install_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "install_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/pull-bundle")
async def assistant_models_pull_bundle(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_pull, bundles

        bid = bundles.get_active_bundle_id()
        res = model_pull.pull_bundle_on_startup(bundle_id=bid)
        try:
            import os as _os

            if str(_os.environ.get("SPMS_ASSISTANT_BRAIN_SYNC", "")).strip().lower() in ("1", "true", "yes", "on"):
                from app_core.assistant.brain import sync_tools_into_brain

                sync_tools_into_brain()
        except Exception:
            logger.debug("assistant brain sync after pull-bundle failed", exc_info=True)
        return _json_safe_value({"ok": True, "bundle_id": bid, "result": res})
    except Exception:
        logger.exception("assistant_models_pull_bundle_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "pull_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/training/build-dataset")
async def assistant_training_build_dataset(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import training as at

        actor = "assistant_training"
        try:
            actor = (
                str((deps.current_actor(request) or {}).get("actor") or actor)
                if hasattr(deps, "current_actor")
                else actor
            )
        except Exception:
            pass
        res = at.build_sanitized_dataset(actor=actor)
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_training_build_dataset_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "dataset_build_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/training/datasets")
async def assistant_training_datasets(request: Request, limit: int = 50):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import training as at

        items = at.list_sanitized_datasets(limit=limit)
        return _json_safe_value({"ok": True, "datasets": items, "count": len(items)})
    except Exception:
        logger.exception("assistant_training_datasets_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "datasets_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/training/datasets/{dataset_id}")
async def assistant_training_dataset_get(request: Request, dataset_id: str):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import training as at

        ds = at.get_sanitized_dataset(dataset_id)
        if not ds:
            return Response(
                content=json.dumps({"ok": False, "error": "not_found"}), media_type="application/json", status_code=404
            )
        return _json_safe_value({"ok": True, "dataset": ds})
    except Exception:
        logger.exception("assistant_training_dataset_get_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "dataset_get_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.get("/assistant/models/jobs")
async def assistant_models_jobs(request: Request, limit: int = 50):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import model_ops

        return _json_safe_value({"ok": True, "jobs": model_ops.list_jobs(limit=limit)})
    except Exception:
        logger.exception("assistant_models_jobs_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "jobs_failed"}), media_type="application/json", status_code=500
        )


@router.get("/assistant/models/jobs/{job_id}")
async def assistant_models_job_get(request: Request, job_id: int):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    try:
        from app_core.assistant import model_ops

        job = model_ops.get_job(int(job_id))
        if not job:
            return Response(
                content=json.dumps({"ok": False, "error": "not_found"}), media_type="application/json", status_code=404
            )
        return _json_safe_value({"ok": True, "job": job})
    except Exception:
        logger.exception("assistant_models_job_get_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "job_get_failed"}), media_type="application/json", status_code=500
        )


@router.post("/assistant/models/jobs/{job_id}/cancel")
async def assistant_models_job_cancel(request: Request, job_id: int):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = "manager"
        try:
            actor = (
                str((deps.current_actor(request) or {}).get("actor") or actor)
                if hasattr(deps, "current_actor")
                else actor
            )
        except Exception:
            pass
        res = model_ops.cancel_job(int(job_id), actor=actor, reason=str(form.get("reason") or ""))
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_models_job_cancel_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "job_cancel_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.post("/assistant/models/jobs/{job_id}/fail")
async def assistant_models_job_fail(request: Request, job_id: int):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = "manager"
        try:
            actor = (
                str((deps.current_actor(request) or {}).get("actor") or actor)
                if hasattr(deps, "current_actor")
                else actor
            )
        except Exception:
            pass
        res = model_ops.mark_job_failed(int(job_id), actor=actor, reason=str(form.get("reason") or ""))
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_models_job_fail_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "job_fail_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.post("/assistant/models/finetune")
async def assistant_models_finetune(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import training as at

        actor = "manager"
        try:
            actor = (
                str((deps.current_actor(request) or {}).get("actor") or actor)
                if hasattr(deps, "current_actor")
                else actor
            )
        except Exception:
            pass
        res = at.start_finetune_job(
            model_id=str(form.get("model_id") or form.get("id") or ""),
            dataset_id=str(form.get("dataset_id") or ""),
            backend=str(form.get("backend") or ""),
            actor=actor,
        )
        return _json_safe_value(res)
    except Exception:
        logger.exception("assistant_models_finetune_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "finetune_failed"}),
            media_type="application/json",
            status_code=500,
        )


@router.post("/assistant/models/pull-bundle-job")
async def assistant_models_pull_bundle_job(request: Request):
    if not _assistant_allowed(request):
        return Response(
            content=json.dumps({"ok": False, "error": "unlock_required"}),
            media_type="application/json",
            status_code=403,
        )
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, str(form.get("csrf") or request.headers.get("X-CSRF-Token") or ""))
    except Exception:
        return Response(
            content=json.dumps({"ok": False, "error": "csrf"}), media_type="application/json", status_code=403
        )
    try:
        from app_core.assistant import model_ops

        actor = deps.current_actor(request).get("actor") if hasattr(deps, "current_actor") else "manager"
        return _json_safe_value(model_ops.start_bundle_pull_job(actor=str(actor or "manager")))
    except Exception:
        logger.exception("assistant_models_pull_bundle_job_failed")
        return Response(
            content=json.dumps({"ok": False, "error": "pull_job_failed"}),
            media_type="application/json",
            status_code=500,
        )
