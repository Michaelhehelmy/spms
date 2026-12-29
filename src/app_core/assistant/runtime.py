"""Local runtime config, rephrasing, and chat entrypoints."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

from .. import services
from ..paths import PROJECT_ROOT
from .common import extract_slots
from .engine import _execute_compound, _execute_single
from .formatting import _local_talking_rephrase
from .nlu import classify_intent, rule_classify
from .brain import load_brain
from .executor import search_knowledge

logger = logging.getLogger(__name__)

_LOCAL_LLM_CACHE = None
_LOCAL_LLM_CACHE_CFG: tuple[str, int] | None = None
_LOCAL_LLM_FAILED_AT: float | None = None
_LOCAL_LLM_FAILURES = 0
_LOCAL_LLM_BACKOFF_BASE = 30.0
_LOCAL_LLM_BACKOFF_MAX = 600.0


def _pkg():
    from app_core import assistant as _a

    return _a


# ── Local-only LLM config & runtime (no external/OpenAI calls) ──────────────




def _assistant_grounding_context(message: str, intent: str = "", core_result: dict | None = None, max_chars: int = 4500) -> str:
    """Build compact grounded context from the assistant brain/knowledge for GGUF.

    The assistant is the knowledge base: even a generic GGUF should answer using
    this context only, never inventing app facts.
    """
    try:
        b = load_brain()
    except Exception:
        return ""
    parts: list[str] = []
    agent = b.agent or {}
    name = str(agent.get("name") or "Manager Assistant")
    character = str(agent.get("character") or "").strip()
    boundaries = b.boundaries[:6]
    parts.append(f"Assistant: {name}")
    if character:
        parts.append(f"Character: {character}")
    if boundaries:
        parts.append("Boundaries: " + " | ".join(str(x) for x in boundaries))

    # Business profile: type + identity + catalog mix so vocabulary adapts to
    # the actual business (retail, F&B, hospitality, services, rental, mixed).
    try:
        from .. import services as _services

        profile = _services.get_business_profile()
        parts.append("Business profile: " + json.dumps(profile, ensure_ascii=False, default=str)[:700])
    except Exception:
        pass

    # Tool catalog (compact)
    try:
        tools = b.tools(enabled_only=True)
        tool_lines = []
        for t in tools[:40]:
            tid = str(t.get("id") or "")
            desc = str(t.get("description") or "").strip()
            if tid:
                tool_lines.append(f"- {tid}: {desc[:120]}")
        if tool_lines:
            parts.append("Available grounded tools:\n" + "\n".join(tool_lines))
    except Exception:
        pass

    # Relevant knowledge
    try:
        q = (message or "").strip()
        if intent:
            q = f"{q} {intent.replace('_', ' ')}"
        kres = search_knowledge(q, top_k=4, brain=b)
        hits = []
        for item in (kres.get("results") or []):
            e = item.get("entry") or {}
            title = str(e.get("title") or e.get("id") or "")
            section = str(e.get("section") or "")
            body = str(e.get("content") or e.get("body") or "").strip()
            src = str(e.get("source_path") or "")
            if body:
                body = body[:450]
                hits.append(f"- {title}" + (f" ({section})" if section else "") + (f" [{src}]" if src else "") + f": {body}")
        if hits:
            parts.append("Relevant assistant knowledge:\n" + "\n".join(hits))
    except Exception:
        pass

    # Relevant playbooks
    try:
        playbooks = [p for p in (b.data.get("playbooks") or []) if isinstance(p, dict)]
        qn = (message or " ").lower()
        scored = []
        for pb in playbooks:
            text = " ".join([
                str(pb.get("id") or ""), str(pb.get("title") or ""), str(pb.get("description") or ""),
                " ".join(str(x) for x in (pb.get("tags") or [])),
                " ".join(str(x) for x in (pb.get("steps") or [])),
            ]).lower()
            score = sum(1 for tok in set(qn.replace("_"," ").split()) if len(tok) > 3 and tok in text)
            if intent and intent.replace('_',' ') in text:
                score += 2
            if score > 0:
                scored.append((score, pb))
        scored.sort(key=lambda x: x[0], reverse=True)
        pb_lines = []
        for _, pb in scored[:2]:
            title = str(pb.get("title") or pb.get("id") or "")
            steps = pb.get("steps") or []
            step_txt = "; ".join(str(s)[:120] for s in steps[:4])
            if title:
                pb_lines.append(f"- {title}: {step_txt}")
        if pb_lines:
            parts.append("Relevant playbooks:\n" + "\n".join(pb_lines))
    except Exception:
        pass

    ctx = "\n\n".join(parts).strip()
    if len(ctx) > max_chars:
        ctx = ctx[:max_chars] + "\n...[context trimmed]"
    return ctx
def _llm_config():
    """Local-only config. No external endpoints or OpenAI API calls."""
    smart_enabled = False
    bundle_id = "spms_default"
    bundle_name = "SPMS OS Default"
    try:
        from .bundles import get_active_bundle

        b = get_active_bundle()
        bundle_id = b.id
        bundle_name = b.name
    except Exception:
        b = None
    try:
        smart_enabled = str(services.get_setting("assistant_smart_enabled", "false")).lower() == "true"
        provider = (services.get_setting("assistant_provider", "auto") or "auto").strip().lower()
        response_mode = (services.get_setting("assistant_response_mode", "talking") or "talking").strip().lower()
        if not smart_enabled:
            # Smart OFF: deterministic/template behavior only (no LLM model calls)
            provider = "deterministic_only"
            if response_mode == "full_llm":
                response_mode = "talking"
        model_path = (
            services.get_setting("assistant_local_model_path", "")
            or os.environ.get("ASSISTANT_LOCAL_MODEL_PATH", "")
            or ""
        ).strip()
        if not model_path and b is not None and b.gguf_path and Path(b.gguf_path).exists():
            model_path = str(b.gguf_path)
        if not model_path:
            for candidate in [
                PROJECT_ROOT / "models" / "assistant-smollm2-135m-q4_k_m.gguf",
                PROJECT_ROOT / "models" / "smollm2-135m-instruct-q4_k_m.gguf",
                PROJECT_ROOT / "assistant_bundles" / "spms_default" / "model" / "SmolLM2-135M-Instruct-Q4_K_M.gguf",
                PROJECT_ROOT / "data" / "assistant_models" / "model" / "SmolLM2-135M-Instruct-IQ3_M.gguf",
            ]:
                if candidate.exists():
                    model_path = str(candidate)
                    break
        n_ctx = int(services.get_setting("assistant_local_n_ctx", "2048") or 2048)
    except Exception:
        smart_enabled = False
        provider, response_mode, model_path, n_ctx = "auto", "talking", "", 2048
    # normalize: anything "openai"/external -> treated as local/auto (no external)
    if provider in ("openai", "openai_compatible", "external"):
        provider = "auto"
    local_available = False
    try:
        import llama_cpp  # type: ignore  # noqa: F401

        if model_path and Path(model_path).expanduser().exists():
            local_available = True
    except Exception:
        local_available = False
    # 'enabled' means local model runtime available; deterministic talking is always available separately
    enabled = provider != "deterministic_only" and local_available
    return {
        "provider": provider,
        "response_mode": response_mode,
        "model_path": model_path,
        "n_ctx": n_ctx,
        "local_available": local_available,
        "enabled": enabled and smart_enabled,
        "smart_enabled": smart_enabled,
        "external": False,
        "bundle_id": bundle_id,
        "bundle_name": bundle_name,
    }


def get_llm_config() -> dict:
    """Public assistant LLM/runtime configuration/status (no external endpoints)."""
    return _llm_config()


def _get_local_llm():
    """Load the local GGUF model, invalidating the cache when path/config changes.

    P5-10: a failed load is not cached forever - it is retried after an
    exponential backoff, and immediately when the model path or n_ctx changes.
    """
    global _LOCAL_LLM_CACHE, _LOCAL_LLM_CACHE_CFG, _LOCAL_LLM_FAILED_AT, _LOCAL_LLM_FAILURES
    cfg = _llm_config()
    if not cfg.get("local_available"):
        return None
    model_path = str(Path(cfg["model_path"]).expanduser())
    cache_cfg = (model_path, int(cfg.get("n_ctx") or 2048))
    cached = _LOCAL_LLM_CACHE
    if cached is not None:
        if cached is not False:
            if _LOCAL_LLM_CACHE_CFG == cache_cfg:
                return cached
            logger.info("assistant: local LLM config changed; reloading model %s", model_path)
            _LOCAL_LLM_CACHE = None
        else:
            changed = _LOCAL_LLM_CACHE_CFG != cache_cfg
            backoff = min(
                _LOCAL_LLM_BACKOFF_MAX, _LOCAL_LLM_BACKOFF_BASE * (2 ** max(0, _LOCAL_LLM_FAILURES - 1))
            )
            elapsed = None if _LOCAL_LLM_FAILED_AT is None else (time.monotonic() - _LOCAL_LLM_FAILED_AT)
            if not changed and (elapsed is None or elapsed < backoff):
                return None
            logger.info("assistant: retrying local LLM load from %s", model_path)
            _LOCAL_LLM_CACHE = None
    try:
        from llama_cpp import Llama  # type: ignore

        _LOCAL_LLM_CACHE = Llama(model_path=model_path, n_ctx=cache_cfg[1], verbose=False)
        _LOCAL_LLM_CACHE_CFG = cache_cfg
        _LOCAL_LLM_FAILED_AT = None
        _LOCAL_LLM_FAILURES = 0
        return _LOCAL_LLM_CACHE
    except Exception:
        logger.warning("assistant: local LLM model failed to load from %s; will retry with backoff", model_path, exc_info=True)
        _LOCAL_LLM_CACHE = False
        _LOCAL_LLM_CACHE_CFG = cache_cfg
        _LOCAL_LLM_FAILED_AT = time.monotonic()
        _LOCAL_LLM_FAILURES += 1
        return None


_NUMBER_TOKEN_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w])")

_DECISION_MARKER_GROUPS = {
    "deny": (
        "denied",
        "deny",
        "blocked",
        "cannot",
        "can't",
        "not allowed",
        "disabled",
        "forbidden",
        "refused",
        "rejected",
    ),
    "confirm": ("confirm", "proposed", "pending", "requires", "review", "allow"),
    "success": ("executed", "completed", "done", "succeeded", "saved", "created", "recorded", "updated", "deleted"),
}


def _normalized_numbers(text: str) -> set[int | float]:
    out: set[int | float] = set()
    for raw in _NUMBER_TOKEN_RE.findall(text or ""):
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            continue
        out.add(int(val) if val.is_integer() else round(val, 6))
    return out


def _decision_markers(text: str) -> set[str]:
    low = (text or "").lower()
    return {name for name, markers in _DECISION_MARKER_GROUPS.items() if any(m in low for m in markers)}


def _validate_rephrase(grounded: str, candidate: str) -> tuple[bool, str]:
    """P5-7: cheap check that a rephrase preserves grounded facts and decisions.

    Numbers/IDs/amounts from the grounded answer must all survive, no
    significant new number may appear, and a deny/confirmation decision may
    not be upgraded to success. Prompt-injection output that changes facts is
    rejected and the grounded answer stays authoritative.
    """
    grounded = grounded or ""
    candidate = (candidate or "").strip()
    if not candidate:
        return False, "empty rephrase"
    if not grounded.strip():
        return True, ""
    grounded_numbers = _normalized_numbers(grounded)
    candidate_numbers = _normalized_numbers(candidate)
    missing = grounded_numbers - candidate_numbers
    if missing:
        return False, f"dropped grounded number(s): {sorted(missing)[:5]}"
    invented = candidate_numbers - grounded_numbers
    # Small list counts ("1 tip", "2 next steps") are harmless; amounts/IDs are not.
    significant = {n for n in invented if not (isinstance(n, int) and 0 <= n <= 3)}
    if significant:
        return False, f"invented number(s): {sorted(significant)[:5]}"
    grounded_decisions = _decision_markers(grounded)
    candidate_decisions = _decision_markers(candidate)
    if "deny" in grounded_decisions and "deny" not in candidate_decisions:
        return False, "dropped a deny/blocked decision"
    if "success" not in grounded_decisions and "success" in candidate_decisions:
        return False, "claimed success the grounded answer did not"
    return True, ""


def _local_llm_generate(prompt: str, max_tokens: int = 512, temperature: float = 0.2) -> str | None:
    llm = _get_local_llm()
    if llm is None:
        return None
    try:
        out = llm(prompt, max_tokens=max_tokens, temperature=temperature, stop=["</s>", "User:", "Manager question:"])
        if isinstance(out, dict):
            txt = ((out.get("choices") or [{}])[0].get("text") or "").strip()
            return txt or None
        return str(out).strip() or None
    except Exception:
        return None




def _knowledge_grounded_llm_answer(message: str, core_result: dict, config: dict | None = None, intent: str = "") -> str | None:
    """Use GGUF + assistant knowledge base when tool results are weak but knowledge is strong.

    Strictly grounded: only assistant context/knowledge/core data. No invention.
    """
    config = config or _pkg()._llm_config()
    if not config.get("enabled"):
        return None
    try:
        b = load_brain()
        q = (message or "").strip()
        if intent:
            q = f"{q} {intent.replace('_', ' ')}"
        kres = search_knowledge(q, top_k=4, brain=b)
        hits = [h for h in (kres.get("results") or []) if float(h.get("score") or 0) >= 0.22]
        if not hits:
            return None
        # Only use when core result is weak/generic or explicitly knowledge/help oriented
        core_answer = str((core_result or {}).get("answer") or "")
        weak = (not (core_result or {}).get("ok")) or (core_result or {}).get("needs_clarification") or intent in {"capabilities_help", "greeting_smalltalk"} or len(core_answer.strip()) < 40
        has_tool_data = bool((core_result or {}).get("tools_used")) and isinstance((core_result or {}).get("data"), dict) and len(str((core_result or {}).get("data"))) > 80
        if has_tool_data and not weak and intent not in {"capabilities_help"}:
            return None
        grounding = _assistant_grounding_context(message, intent=intent, core_result=core_result)
        knowledge_lines = []
        for item in hits[:4]:
            e = item.get("entry") or {}
            title = str(e.get("title") or e.get("id") or "")
            section = str(e.get("section") or "")
            src = str(e.get("source_path") or "")
            body = str(e.get("content") or e.get("body") or "").strip()[:700]
            knowledge_lines.append(f"- {title}" + (f" ({section})" if section else "") + (f" [{src}]" if src else "") + f": {body}")
        try:
            data_str = json.dumps((core_result or {}).get("data"), ensure_ascii=False, default=str)[:1800]
        except Exception:
            data_str = str((core_result or {}).get("data"))[:1800]
        prompt = (
            "You are the SPMS Manager Assistant. Use the assistant knowledge base below as your source of truth. "
            "A generic local model may be running, but you MUST NOT invent app facts.\\n"
            "RULES: Answer only from provided assistant context/knowledge and grounded data. "
            "If the answer is not supported by provided context, say what is missing and suggest a grounded next step. "
            "Do not invent IDs, amounts, dates, guest names, bookings, policies, or actions. "
            "Be concise, answer-first, and cite knowledge titles/sources in text when used.\\n\\n"
            f"Assistant context:\\n{grounding}\\n\\n"
            f"Relevant knowledge entries:\\n" + "\n".join(knowledge_lines) + "\\n\\n"
            f"Manager question: {message}\\n\\n"
            f"Current grounded result (may be partial):\\n{core_answer}\\n\\n"
            f"Grounded data (JSON):\\n{data_str}\\n\\n"
            "Grounded reply:"
        )
        gen = getattr(_pkg(), "_local_llm_generate", _local_llm_generate)
        txt = gen(prompt, max_tokens=450, temperature=0.1)
        if txt:
            return txt.strip()
    except Exception:
        return None
    return None
def talking_rephrase(message: str, core_result: dict, config: dict | None = None) -> str | None:
    """Local-only friendly rephrase. Uses local GGUF model if available, else deterministic formatter."""
    config = config or _pkg()._llm_config()
    core_answer = (core_result or {}).get("answer") or ""
    data = (core_result or {}).get("data")
    # Try local model first (if enabled)
    if config.get("enabled"):
        try:
            data_str = json.dumps(data, ensure_ascii=False, default=str)[:3000]
        except Exception:
            data_str = str(data)[:3000]
        grounding = _assistant_grounding_context(message, intent=str((core_result or {}).get("intent") or ""), core_result=core_result)
        prompt = (
            "You are the SPMS Manager Assistant. The assistant brain/knowledge below is your source of truth for app behavior and domain knowledge. "
            "A generic local model may be running, but you MUST stay grounded in the provided assistant context, grounded answer, and grounded data.\n"
            "RULES: Use ONLY provided context/grounded data/answer. Do NOT invent facts, numbers, names, dates, IDs, items, policies, or actions. "
            "If information is missing, say what is missing. Keep IDs/dates/amounts accurate. Be concise, answer-first, use short bullets when helpful, and include 1 helpful grounded follow-up suggestion if relevant.\n\n"
            f"Assistant context:\n{grounding}\n\n"
            f"Manager question: {message}\n\nGrounded answer:\n{core_answer}\n\nGrounded data (JSON):\n{data_str}\n\nFriendly reply:"
        )
        gen = getattr(_pkg(), "_local_llm_generate", _local_llm_generate)
        txt = gen(prompt, max_tokens=500, temperature=0.2)
        if txt:
            # P5-7: the grounded answer stays authoritative; a rephrase that
            # changes numbers/IDs/amounts or the deny/allow decision is dropped.
            valid, reason = _validate_rephrase(core_answer, txt)
            if valid:
                return txt.strip()
            logger.warning("assistant: rejected ungrounded rephrase (%s); using grounded answer", reason)
    # Deterministic local fallback (always available)
    return _local_talking_rephrase(message, core_result)


def deterministic_route(message: str) -> dict | None:
    text = (message or "").strip()
    if not text:
        return None
    slots = extract_slots(text)
    cls = rule_classify(text, slots)
    intent = cls.get("intent", "capabilities_help")
    conf = cls.get("confidence", 0.0)
    if cls.get("low_confidence") and conf < 0.4 and not (slots.get("reservation_id") or slots.get("guest_id")):
        return None
    if intent == "compound_multi_intent":
        res = _execute_compound(text, slots, ui_context=None)
    else:
        res = _execute_single(intent, text, slots, ui_context=None)
    res.setdefault("source", "core_deterministic")
    res.setdefault("ok", True)
    res.setdefault("tools_used", [])
    res["intent"] = res.get("intent") or intent
    res["confidence"] = conf
    res["slots"] = slots
    res["router"] = cls.get("router", "rules")
    return res


def llm_route(message: str, history: list[dict] | None = None, config: dict | None = None) -> dict | None:
    """Local-only 'full' route: uses local GGUF if available for phrasing, else deterministic tool routing. No external calls."""
    config = config or _pkg()._llm_config()
    # Always produce a grounded deterministic/tool result
    slots = extract_slots(message, history)
    cls = classify_intent(message, history)
    intent = cls.get("intent") or "capabilities_help"
    slots = {**slots, **(cls.get("slots") or {})}
    if intent == "compound_multi_intent":
        core = _execute_compound(message, slots, ui_context=None)
    else:
        core = _execute_single(intent, message, slots, ui_context=None)
    core.setdefault("source", "local_grounded")
    core["intent"] = core.get("intent") or intent
    core["confidence"] = cls.get("confidence", 0.0)
    core["slots"] = slots
    core["router"] = cls.get("router", "rules")
    # knowledge-grounded answer when tool result is weak but knowledge is strong
    if config.get("enabled"):
        kg = _knowledge_grounded_llm_answer(message, core, config, intent=intent)
        if kg:
            core["answer"] = kg
            core["source"] = "local_llm+knowledge+" + core.get("core_source", core.get("source", "core"))
            core["talking_model"] = "local_gguf"
            core["knowledge_grounded"] = True
            return core
    # optionally polish with local model
    if config.get("enabled") and core.get("ok") and not core.get("needs_clarification"):
        polished = _pkg().talking_rephrase(message, {**core, "core_answer": core.get("answer")}, config)
        if polished:
            core["answer"] = polished
            core["source"] = "local_llm+" + core.get("source", "core")
            core["talking_model"] = "local_gguf"
    else:
        core["source"] = "local_grounded_core"
    return core


UI_FIELD_GUIDE = {
    "/reservations": {
        "create": [
            ("guest_name", "Guest name", "Full name of the guest/contact for this reservation."),
            ("source", "Source", "Booking source/channel (e.g. Direct, Booking.com, Walk-in)."),
            ("room_id", "Room", "Select the room to assign for this stay."),
            ("rate_plan_id", "Rate plan", "Optional pricing plan/package to apply."),
            ("rate", "Rate (agreed nightly)", "Nightly rate agreed for the reservation."),
            ("check_in", "Check-in date", "Arrival/check-in date."),
            ("check_out", "Check-out date", "Departure/check-out date (must be after check-in)."),
            ("deposit", "Deposit", "Optional deposit amount collected/recorded."),
        ],
    },
    "/pos": {
        "sell": [
            ("scan/barcode", "Scan/lookup", "Scan or enter barcode/SKU/lot to find item/batch quickly."),
            (
                "reservation_id",
                "Reservation (charge to folio)",
                "Select a reservation to post POS charges to its folio.",
            ),
            (
                "desc/qty/price",
                "Item, quantity, price",
                "Item description, quantity, and unit/line price for the charge.",
            ),
            (
                "walk-in cart",
                "Walk-in cart",
                "Add items to cart and complete a walk-in sale without a room reservation.",
            ),
        ],
        "inventory": [
            ("item_name/category/unit", "Item details", "Name, category, and unit of measure for the product."),
            ("stock_qty/unit_cost/selling_price", "Stock & pricing", "Current/opening stock, cost, and selling price."),
            ("sku/barcode", "SKU/Barcode", "Identifiers for lookup, labels, and traceability."),
            (
                "batch/expiry settings",
                "Batch/expiry tracking",
                "Enable lot tracking and shelf-life defaults when needed.",
            ),
        ],
    },
    "/guests": {
        "directory": [
            ("search (q)", "Search guests", "Find guests by name/phone/email or ID fragment."),
        ],
    },
    "/settings": {
        "general": [("business settings", "General settings", "Core app/business configuration options.")],
        "branding": [("display name/tagline/logo", "Branding", "Property display name, tagline, and branding assets.")],
        "rooms": [("room_number/type/price", "Rooms", "Room inventory, type, and base pricing.")],
        "rate_plans": [("plan name/modifier", "Rate plans", "Pricing plans/packages and modifiers.")],
    },
}


def _ui_where(ui_context):
    ctx = ui_context or {}
    path = (ctx.get("path") or "/").rstrip("/") or "/"
    tab = (ctx.get("tab") or "").strip()
    title = ctx.get("title") or ""
    recent = ctx.get("recent_actions") or []
    return path, tab, title, recent


def _get_pending_from_ui(ui_context):
    ctx = ui_context or {}
    p = ctx.get("pending_action")
    if isinstance(p, dict):
        return p
    sess = ctx.get("session")
    if isinstance(sess, dict) and isinstance(sess.get("pending_action"), dict):
        return sess.get("pending_action")
    return None


def _ui_guidance(message: str, ui_context=None):
    """Detect navigation/help requests and return (handled_result_or_None)."""
    t = (message or "").strip()
    tl = t.lower()
    path, tab, title, recent = _ui_where(ui_context)
    actions = []

    def nav(url, label=None):
        actions.append({"type": "navigate", "url": url})

    # confirm/cancel pending action in chat (UI buttons call endpoints; this is text fallback)
    pending = _get_pending_from_ui(ui_context)
    if pending and isinstance(pending, dict):
        pid = str(pending.get("id") or pending.get("action_id") or "")
        if tl in {"confirm", "confirm action", "yes confirm", "proceed", "approve"} or tl.startswith("confirm "):
            return {
                "ok": True,
                "intent": "action_confirm_request",
                "confidence": 0.99,
                "tools_used": [],
                "data": {"pending_action": pending},
                "answer": "Please use the **Confirm** button on the proposed action to execute it safely (with required checks/proofs). I can’t auto-execute writes from a plain text confirmation.",
                "source": "action_guard",
                "ui_actions": actions,
                "slots": {"pending_action_id": pid},
            }
        if tl in {"cancel", "cancel action", "abort", "never mind", "nevermind"} or tl.startswith("cancel "):
            try:
                from .actions import cancel_pending_action

                cancelled = cancel_pending_action(pending, reason="user_cancel_text")
            except Exception:
                cancelled = {"ok": True, "status": "cancelled", "action_id": pid}
            return {
                "ok": True,
                "intent": "action_cancel",
                "confidence": 0.99,
                "tools_used": [],
                "data": {"pending_action": cancelled},
                "answer": "Pending action cancelled (if it was still active). You can ask me to prepare a different action.",
                "source": "action_guard",
                "ui_actions": actions,
                "slots": {"pending_action_id": pid},
                "pending_action": None,
                "clear_pending_action": True,
            }

    # where am I / context
    if any(k in tl for k in ["where am i", "where am i?", "which page", "what page", "current page", "what tab"]):
        loc = f"You are on **{path}**" + (f" (tab: **{tab}**)" if tab else "") + (f" — {title}" if title else "") + "."
        if recent:
            last = recent[-3:]
            ra = "; ".join(
                [
                    f"{a.get('type', 'action')}{(': ' + a.get('text', '')) if a.get('text') else ''}{(' ' + a.get('href', '')) if a.get('href') else ''}"
                    for a in last
                ]
            )
            loc += f"\nRecent actions: {ra}"
        return {
            "ok": True,
            "intent": "ui_context",
            "confidence": 0.99,
            "tools_used": [],
            "data": {"ui_context": ui_context or {}},
            "answer": loc,
            "source": "ui_context",
            "ui_actions": actions,
            "slots": {},
        }

    # navigation/help intents
    wants_how = any(
        k in tl
        for k in ["how to", "how do i", "how can i", "guide me", "show me how", "help me", "steps to", "explain how"]
    )
    wants_open = any(k in tl for k in ["open ", "go to", "take me", "navigate to", "show ", "switch to"])
    wants_explain_fields = any(
        k in tl
        for k in [
            "explain fields",
            "explain all fields",
            "what do the fields mean",
            "field meanings",
            "what does each field",
            "explain this form",
            "explain form",
        ]
    )

    # reservation create
    if ("reservation" in tl or "booking" in tl) and (
        ("add" in tl) or ("create" in tl) or ("new" in tl) or ("make" in tl)
    ):
        nav("/reservations?tab=create")
        guide = UI_FIELD_GUIDE.get("/reservations", {}).get("create", [])
        lines = ["I can take you to **Reservations → Create** to add a new reservation."]
        if wants_how or wants_explain_fields or "how" in tl or "explain" in tl or True:
            lines.append(
                "\n**Steps:** open Reservations → Create tab, fill guest and stay details, choose room/rate, then submit to create the reservation."
            )
            if guide:
                lines.append("\n**Fields explained:**")
                for _, label, desc in guide:
                    lines.append(f"- **{label}:** {desc}")
        lines.append(
            "\nI’ve opened the Create Reservation tab for you. If you want, ask me to explain any specific field while you fill it in."
        )
        return {
            "ok": True,
            "intent": "ui_navigate_help",
            "confidence": 0.98,
            "tools_used": [],
            "data": {"target": "/reservations?tab=create", "ui_context": ui_context or {}},
            "answer": "\n".join(lines),
            "source": "ui_guide",
            "ui_actions": actions,
            "slots": {},
        }

    # explain fields on current screen
    if wants_explain_fields or (
        ("explain" in tl or "what does" in tl) and ("field" in tl or "form" in tl or "input" in tl)
    ):
        guide = (
            UI_FIELD_GUIDE.get(path, {}).get(tab)
            or UI_FIELD_GUIDE.get(path, {}).get("sell")
            or UI_FIELD_GUIDE.get(path, {}).get("directory")
            or []
        )
        # also include visible fields from context as fallback
        visible = (ui_context or {}).get("fields") or []
        lines = [f"Here’s guidance for the current screen (**{path}**{(' / ' + tab) if tab else ''}):"]
        if guide:
            lines.append("\n**Known fields:**")
            for _, label, desc in guide:
                lines.append(f"- **{label}:** {desc}")
        if visible:
            labels = []
            for f in visible:
                if f.get("kind") == "label":
                    labels.append(f.get("text"))
                elif f.get("label"):
                    labels.append(f.get("label"))
            labels = [x for x in labels if x]
            if labels:
                uniq = []
                seen = set()
                for x in labels:
                    k = x.lower()
                    if k in seen:
                        continue
                    seen.add(k)
                    uniq.append(x)
                if uniq:
                    lines.append("\n**Visible labels/fields detected on this page:** " + ", ".join(uniq[:20]))
        if not guide and not visible:
            lines.append(
                "I don’t have a detailed field map for this specific view yet, but tell me the field name and I’ll explain what it’s for."
            )
        return {
            "ok": True,
            "intent": "ui_explain_fields",
            "confidence": 0.95,
            "tools_used": [],
            "data": {"ui_context": ui_context or {}},
            "answer": "\n".join(lines),
            "source": "ui_guide",
            "ui_actions": actions,
            "slots": {},
        }

    # generic navigation shortcuts
    nav_map = [
        ("/", ["dashboard", "home", "overview"]),
        ("/reservations?tab=list", ["reservation list", "reservations list", "bookings", "all reservations"]),
        ("/reservations?tab=create", ["new reservation", "create reservation", "add reservation", "book a room"]),
        ("/guests", ["guests", "guest directory", "guest list"]),
        ("/pos?tab=sell", ["pos", "sell", "point of sale", "walk-in sale", "sell product", "sell meal"]),
        ("/pos?tab=inventory", ["inventory", "products", "stock"]),
        ("/pos?tab=meals", ["meals", "recipes"]),
        ("/pos?tab=activities", ["activities", "trips"]),
        ("/accounting", ["accounting", "expenses", "ledger"]),
        ("/reports", ["reports", "analytics"]),
        ("/settings", ["settings", "branding", "rooms setup", "rate plans"]),
    ]
    if wants_open or ("open" in tl) or ("go to" in tl) or ("take me" in tl):
        for url, keys in nav_map:
            if any(k in tl for k in keys):
                nav(url)
                return {
                    "ok": True,
                    "intent": "ui_navigate",
                    "confidence": 0.97,
                    "tools_used": [],
                    "data": {"target": url, "ui_context": ui_context or {}},
                    "answer": f"Opening **{url}** for you now.",
                    "source": "ui_guide",
                    "ui_actions": actions,
                    "slots": {},
                }

    # how-to for POS/products/meals without reservation
    if wants_how and any(
        k in tl
        for k in ["sell", "pos", "product", "meal", "without reservation", "no reservation", "walk-in", "walk in"]
    ):
        nav("/pos?tab=sell")
        lines = [
            "To sell products/meals **without a room reservation** (walk-in): go to **POS / Inventory → Sell**, add items to the **walk-in cart**, then complete the walk-in sale/payment."
        ]
        lines.append("- You can scan barcodes/SKUs/lots, search products, and sell meals/recipes from inventory.")
        lines.append("- Reservation/folio charging is optional — only use it when you want to post to a guest stay.")
        return {
            "ok": True,
            "intent": "ui_navigate_help",
            "confidence": 0.96,
            "tools_used": [],
            "data": {"target": "/pos?tab=sell", "ui_context": ui_context or {}},
            "answer": "\n".join(lines),
            "source": "ui_guide",
            "ui_actions": actions,
            "slots": {},
        }

    return None


def chat(message: str, history: list[dict] | None = None, ui_context: dict | None = None) -> dict:
    message = (message or "").strip()
    if not message:
        return {
            "ok": False,
            "source": "none",
            "tools_used": [],
            "data": None,
            "ui_actions": [],
            "answer": "Hi! How can I help? Ask me about reports, guests, reservations, operations, a business briefing — or ask me to open a page/tab and explain fields. I’ll answer from real app data.",
        }
    # Assistant request metering + entitlement check (additive; local mode allows/no-op).
    try:
        from .. import entitlements as _entitlements, mode as _mode
        if not _mode.is_local():
            _ent = _entitlements.check_limit("assistant_requests", requested=1)
            if not _ent.get("allowed", True):
                return {
                    "ok": False,
                    "intent": "assistant_limit",
                    "confidence": 1.0,
                    "tools_used": [],
                    "data": {"entitlement": _ent},
                    "answer": (
                        f"Assistant request limit reached for the current plan "
                        f"({_ent.get('current')}/{_ent.get('limit')}). "
                        "Please upgrade your plan or try again later."
                    ),
                    "source": "entitlements",
                    "ui_actions": [],
                    "slots": {},
                    "response_mode": "core",
                    "ui_context": ui_context or {},
                }
    except Exception:
        pass
    try:
        from .. import db
        try:
            from ..tenant import get_current_tenant_id

            _tenant_key = get_current_tenant_id() or "local"
        except Exception:
            _tenant_key = "local"
        with db.transaction() as conn:
            conn.execute(
                """INSERT INTO saas_usage_counters (tenant_key, resource, count_value, period_key, updated_at)
                   VALUES (?, 'assistant_requests', 1, '', datetime('now','localtime'))
                   ON CONFLICT(tenant_key, resource, period_key) DO UPDATE SET
                     count_value = count_value + 1,
                     updated_at = datetime('now','localtime')""",
                (_tenant_key,),
            )
    except Exception:
        pass
    try:
        services.touch_session()
    except Exception:
        logger.debug("assistant.chat: failed to touch session", exc_info=True)

    # UI navigation/help and action confirm/cancel guards
    try:
        ui_res = _ui_guidance(message, ui_context=ui_context)
        if ui_res:
            ui_res.setdefault("ui_actions", [])
            ui_res.setdefault("response_mode", "core")
            ui_res["ui_context"] = ui_context or {}
            # preserve pending action context for clients when present
            if (
                "proposed_action" not in ui_res
                and _get_pending_from_ui(ui_context)
                and not ui_res.get("clear_pending_action")
            ):
                ui_res.setdefault("pending_action", _get_pending_from_ui(ui_context))
            return ui_res
    except Exception:
        logger.debug("assistant.chat: ui guidance failed", exc_info=True)

    config = _pkg()._llm_config()
    mode = config.get("response_mode") or "talking"

    if mode == "full_llm":
        res = llm_route(message, history=history, config=config)
        if res:
            res["response_mode"] = "full_llm_local"
            res.setdefault("ui_actions", [])
            res["ui_context"] = ui_context or {}
            return res

    slots = extract_slots(message, history)
    cls = classify_intent(message, history)
    intent = cls.get("intent") or "capabilities_help"
    confidence = float(cls.get("confidence") or 0.0)
    slots = {**slots, **(cls.get("slots") or {})}
    strong = bool(slots.get("reservation_id") or slots.get("guest_id") or confidence >= 0.85)

    # Structured session memory (V2) - best effort
    mem_ctx = {}
    try:
        from . import memory as _mem
        mem_ctx = _mem.load_for_chat(ui_context=ui_context, history=history)
        if mem_ctx.get("slots"):
            for k, v in mem_ctx["slots"].items():
                slots.setdefault(k, v)
    except Exception:
        mem_ctx = {}

    # Policy gate (V1) - deterministic allow/ask/deny
    policy_decision = {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False}
    try:
        from . import policy as policy_engine
        policy_decision = policy_engine.evaluate(
            message=message, intent=intent, action_type=str((ui_context or {}).get("action_type") or ""),
            actor_role=str((ui_context or {}).get("actor_role") or "manager"),
            unlocked=bool((ui_context or {}).get("unlocked")),
            session_id=str((ui_context or {}).get("session_id") or ""),
            context={"source": "chat"},
        )
        policy_engine.log_decision(
            policy_decision, session_id=str((ui_context or {}).get("session_id") or ""),
            actor=str((ui_context or {}).get("actor") or ""), actor_user_id=(ui_context or {}).get("actor_user_id"),
            actor_role=str((ui_context or {}).get("actor_role") or ""), message=message, intent=intent,
            action_type=str((ui_context or {}).get("action_type") or ""), args=slots, outcome="evaluated",
        )
    except Exception:
        policy_decision = {"effect": "deny", "reason": "Policy evaluation failed; request denied (fail closed).", "matched_rule_id": "", "sensitive": True, "requires_confirmation": True, "requires_unlock": True}

    if policy_decision.get("effect") == "deny":
        core = {
            "ok": False,
            "intent": intent,
            "answer": f"I can’t help with that request. {policy_decision.get('reason') or 'Denied by assistant policy.'}",
            "data": {"policy": policy_decision},
            "tools_used": [],
            "source": "policy_deny",
            "needs_clarification": False,
        }
    else:
        # Write-action proposals BEFORE the compound/confidence gates: the proposal
        # factory has its own imperative detection (add/charge/record/book +
        # slots), and imperatives often classify at low confidence. The web
        # route persists proposed_action/write_draft and gates execution
        # behind Allow/Disallow confirmation; nothing executes here. When
        # writes are OFF only the factory's writes_disabled outcome for a
        # complete imperative surfaces; needs-info/read fall-through stays
        # intact (the engine itself re-checks the toggle before proposing).
        _proposal_core = None
        _writes_on = False
        try:
            from .. import services as _svc

            _writes_on = str(_svc.get_setting("assistant_writes_enabled", "false")).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        except Exception:
            _writes_on = False
        try:
            from .engine import _maybe_propose_action

            _proposal_core = _maybe_propose_action(intent, message, slots, ui_context=ui_context)
        except Exception:
            logger.debug("assistant proposal wiring failed", exc_info=True)
            _proposal_core = None
        if _proposal_core is not None and not (
            not _writes_on and str(_proposal_core.get("source") or "") != "writes_disabled"
        ):
            core = _proposal_core
        elif intent == "compound_multi_intent":
            core = _execute_compound(message, slots, ui_context=ui_context)
        elif (
            confidence < 0.45
            and not strong
            and intent not in ("capabilities_help", "unsupported_or_unsafe", "greeting_smalltalk")
        ):
            # stay local: clarify rather than calling external llm
            core = _execute_single("ambiguous_needs_clarification", message, slots, ui_context=ui_context)
            core["intent"] = intent
        elif intent == "capabilities_help" and confidence < 0.5 and cls.get("low_confidence"):
            core = _execute_single("ambiguous_needs_clarification", message, slots, ui_context=ui_context)
            core["intent"] = "ambiguous_needs_clarification"
        else:
            core = _execute_single(intent, message, slots, ui_context=ui_context)

    core.setdefault("source", "core_deterministic")
    core["intent"] = core.get("intent") or intent
    core["confidence"] = confidence
    core["slots"] = slots
    core["router"] = cls.get("router", "rules")
    core["response_mode"] = mode
    core["core_answer"] = core.get("answer")
    core["core_source"] = core.get("source")
    core.setdefault("ui_actions", [])
    core["ui_context"] = ui_context or {}
    # carry pending action through if not replaced
    if not core.get("proposed_action") and not core.get("clear_pending_action") and _get_pending_from_ui(ui_context):
        core.setdefault("pending_action", _get_pending_from_ui(ui_context))
    core.setdefault("proposed_action", None)
    core["policy"] = policy_decision
    core["smart_enabled"] = bool(config.get("smart_enabled"))
    try:
        from . import memory as _mem
        _mem.update_after_chat(message=message, result=core, ui_context=ui_context, history=history)
    except Exception:
        pass

    # Knowledge-grounded GGUF answer when tool result is weak but assistant knowledge is strong
    if config.get("enabled") and mode in ("talking", "auto", "local", "full_llm"):
        kg = _knowledge_grounded_llm_answer(message, core, config, intent=intent)
        if kg:
            core["answer"] = kg
            core["source"] = f"knowledge_local+{core.get('core_source', core.get('source', 'core'))}"
            core["talking_model"] = "local_gguf"
            core["knowledge_grounded"] = True
        else:
            # Local "talking" polish (deterministic always, optional local GGUF) — no external calls
            if (
                mode in ("talking", "auto", "local")
                and core.get("ok")
                and not core.get("needs_clarification")
                and intent not in ("greeting_smalltalk",)
            ):
                polished = _pkg().talking_rephrase(message, core, config)
                if polished and polished.strip():
                    # ensure grounded: if model somehow drops key, prefer core; here we trust but keep core data
                    core["answer"] = polished
                    core["source"] = f"talking_local+{core.get('core_source', 'core')}"
                    core["talking_model"] = "local_gguf"
                else:
                    core["source"] = core.get("core_source") or core.get("source")
            elif mode == "core":
                core["source"] = core.get("core_source") or core.get("source")
    else:
        # Local "talking" polish (deterministic always, optional local GGUF) — no external calls
        if (
            mode in ("talking", "auto", "local")
            and core.get("ok")
            and not core.get("needs_clarification")
            and intent not in ("greeting_smalltalk",)
        ):
            polished = _pkg().talking_rephrase(message, core, config)
            if polished and polished.strip():
                core["answer"] = polished
                core["source"] = f"talking_local+{core.get('core_source', 'core')}"
                core["talking_model"] = "deterministic"
            else:
                core["source"] = core.get("core_source") or core.get("source")
        elif mode == "core":
            core["source"] = core.get("core_source") or core.get("source")

    # propagate resolved guest for context
    if core.get("resolved_guest_id"):
        try:
            core.setdefault("slots", {})["guest_id"] = core["resolved_guest_id"]
        except Exception:
            logger.debug("assistant.chat: failed to propagate resolved_guest_id", exc_info=True)

    # V2: on-demand playbooks + ranked business map (deterministic, grounded)
    try:
        if core.get("relevant_playbooks") is None:
            from . import playbooks as _pbs
            core["relevant_playbooks"] = _pbs.find_relevant(message=message, intent=str(core.get("intent") or ""), limit=3)
    except Exception:
        core.setdefault("relevant_playbooks", [])
    try:
        if core.get("business_map") is None:
            from . import business_map as _bmap
            core["business_map"] = _bmap.rank(message=message, intent=str(core.get("intent") or ""), limit=5)
    except Exception:
        core.setdefault("business_map", [])
    return core
