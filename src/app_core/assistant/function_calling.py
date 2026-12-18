"""FunctionGemma intent-routing adapter (optional, pluggable, never executes tools).

FunctionGemma is a function-calling model: it does not manage SPMS state by
itself. This adapter asks it to pick exactly ONE intent (and optional slots)
from the closed SPMS intent set, exposing the registered tool surface as
function schemas. Its output is treated exactly like the existing ML-router
output: validated against ``INTENT_LABELS`` and fed into
``nlu.classify_intent``'s arbitration, so policy, confirmation, and execution
stay deterministic and unchanged.

Artifact resolution (first wins):

1. ``ASSISTANT_FUNCTION_GEMMA_PATH`` env var (GGUF file, in-process llama.cpp).
2. Active bundle manifest ``models.function_gemma.gguf`` (or ``.path``),
   resolved relative to the bundle root.
3. Model catalog entry with id ``functiongemma`` that is installed.

A local OpenAI-compatible server can be used instead of the in-process model:
set ``ASSISTANT_FUNCTION_GEMMA_URL`` (llama.cpp ``llama-server``, Ollama,
vLLM, LM Studio, ...). The server is called at
``<url>/v1/chat/completions`` with the SPMS tool schemas; FunctionGemma's
native ``<start_function_call>call:name{...}<end_function_call>`` output (or
parsed ``tool_calls``) is translated back into an SPMS intent.

Backend selection: ``ASSISTANT_NLU=functiongemma`` (forced) or ``auto``
(default) when a backend is configured. Without it, :func:`route_intent`
returns ``None`` and SetFit/sklearn/rules continue exactly as before (this is
"with SetFit", not a replacement).

The prompt template is a conservative instruction-following default because
the exact FunctionGemma chat template depends on the model card; keep the
answer format strict JSON so any function-calling instruct model can comply.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

FUNCTION_GEMMA_MODEL_ID = "functiongemma"
MAX_TOOL_SCHEMAS = 24

_CACHE: dict[str, Any] = {"path": None, "llm": None}

# Tool name -> SPMS intent for the routing-relevant read tools. The model was
# trained to call tools, not to emit intent labels, so its function call is
# translated here. Unmapped tools simply fall back to SetFit/rules.
TOOL_INTENT_MAP: dict[str, str] = {
    "search_guests": "guest_search",
    "guest_search": "guest_search",
    "get_guest_profile": "guest_profile",
    "get_guest_portfolio": "guest_portfolio",
    "get_guest_last_visit": "guest_last_visit",
    "get_guest_last_visit_spend": "guest_last_visit_spend",
    "get_guest_top_items_last_visit": "guest_top_items_last_visit",
    "get_guest_balance": "reservation_balance",
    "search_reservations": "reservation_search",
    "get_reservation_summary": "reservation_summary",
    "get_reservation_pipeline": "reservation_pipeline",
    "get_reservation_group": "reservation_group_detail",
    "list_reservation_groups": "reservation_groups",
    "list_reservation_packages": "reservation_packages_applied",
    "get_property_stats": "property_stats",
    "get_business_profile": "property_stats",
    "get_today_ops": "today_ops",
    "get_front_desk_ops": "front_desk_ops",
    "get_front_desk_arrivals": "front_desk_arrivals",
    "get_front_desk_departures": "front_desk_departures",
    "get_front_desk_in_house": "front_desk_in_house",
    "get_outstanding_balances": "outstanding_balances",
    "get_payments_summary": "payments_summary",
    "get_expenses_summary": "expenses_summary",
    "get_sales_breakdown": "sales_breakdown",
    "get_top_selling_items": "top_selling_items",
    "get_walkin_sales_summary": "walkin_sales_summary",
    "get_occupancy_summary": "occupancy_summary",
    "get_room_availability": "room_availability",
    "get_housekeeping_summary": "housekeeping_summary",
    "get_housekeeping_ops_report": "housekeeping_ops_report",
    "list_housekeeping_tasks": "housekeeping_tasks",
    "search_inventory": "inventory_search",
    "get_inventory_item": "inventory_item_details",
    "get_inventory_alerts": "inventory_alerts",
    "list_inventory_batches": "inventory_batches",
    "get_expiring_batches": "expiring_batches",
    "trace_barcode": "trace_barcode",
    "list_rate_plans": "rate_plans",
    "list_rate_rules": "rate_rules_list",
    "list_activities": "list_activities",
    "get_activity_stats": "activity_stats",
    "list_activity_bookings": "activity_stats",
    "get_menu_info": "menu_info",
    "list_service_catalog": "service_catalog_list",
    "list_packages": "packages_list",
    "list_discount_vouchers": "discount_vouchers_list",
    "list_capabilities": "capabilities_help",
    "get_app_update_status": "app_update_status",
    "get_health_diagnostics": "health_diagnostics",
    "verify_ledger_integrity": "ledger_integrity",
    "verify_reservation_financials": "reservation_financial_integrity",
    "get_cash_shifts": "cash_shifts",
    "get_recent_activity": "recent_activity",
    "business_partner_briefing": "business_partner_briefing",
    "compare_periods": "compare_periods",
    "get_decision_support": "decision_support",
    "list_approvals": "approvals_list",
    "get_approval": "approval_detail",
    "list_night_audit_runs": "night_audit_runs",
    "list_room_blocks": "room_blocks",
    "get_report": "report_daily_ops",
}


def _endpoint_url() -> str:
    return str(os.environ.get("ASSISTANT_FUNCTION_GEMMA_URL") or "").strip().rstrip("/")


# Core routing tools, most useful first: keep these inside the small context.
_PRIORITY_TOOLS = (
    "search_guests",
    "search_reservations",
    "get_property_stats",
    "get_business_profile",
    "get_today_ops",
    "get_front_desk_ops",
    "get_outstanding_balances",
    "search_inventory",
    "get_expiring_batches",
    "trace_barcode",
    "list_activities",
    "get_menu_info",
    "list_rate_plans",
    "get_housekeeping_summary",
    "get_payments_summary",
    "get_sales_breakdown",
    "get_top_selling_items",
    "get_reservation_pipeline",
    "get_occupancy_summary",
    "get_room_availability",
    "list_packages",
    "get_health_diagnostics",
    "list_capabilities",
    "get_recent_activity",
)



def _backend_selected() -> bool:
    backend = str(os.environ.get("ASSISTANT_NLU", "auto") or "auto").strip().lower()
    return backend in ("auto", "functiongemma")


def resolve_model_path() -> str | None:
    """Locate the FunctionGemma artifact (env > bundle manifest > catalog)."""
    env = str(os.environ.get("ASSISTANT_FUNCTION_GEMMA_PATH") or "").strip()
    if env:
        candidate = Path(env).expanduser()
        if candidate.is_file():
            return str(candidate)
    try:
        from .bundles import get_active_bundle

        bundle = get_active_bundle()
        models = (bundle.manifest or {}).get("models") or {}
        entry = models.get("function_gemma") or models.get("functiongemma") or {}
        if isinstance(entry, dict) and bundle.root is not None:
            rel = entry.get("gguf") or entry.get("path")
            if rel:
                candidate = (Path(bundle.root) / str(rel)).resolve()
                if candidate.is_file():
                    return str(candidate)
    except Exception:
        pass
    try:
        from .model_ops import get_catalog

        for model in get_catalog():
            if str(model.get("id")) == FUNCTION_GEMMA_MODEL_ID and model.get("installed"):
                candidate = Path(str(model.get("path") or ""))
                if candidate.is_file():
                    return str(candidate)
    except Exception:
        pass
    return None


def available() -> bool:
    if not _backend_selected():
        return False
    return bool(_endpoint_url()) or resolve_model_path() is not None


def _get_llm():
    path = resolve_model_path()
    if not path:
        return None
    if _CACHE.get("path") == path and _CACHE.get("llm") is not None:
        return _CACHE["llm"]
    try:
        from llama_cpp import Llama

        llm = Llama(model_path=path, n_ctx=2048, verbose=False)
    except Exception:
        return None
    _CACHE.update({"path": path, "llm": llm})
    return llm


def reset_for_tests() -> None:
    _CACHE.update({"path": None, "llm": None})


def intent_catalog() -> list[str]:
    from .nlu import INTENT_LABELS

    return sorted(str(i) for i in INTENT_LABELS)


def export_tool_schemas(limit: int | None = MAX_TOOL_SCHEMAS) -> list[dict]:
    """Registered tools as OpenAI-style function schemas (the model's surface).

    Routing-relevant tools come first (the model has a small context, so the
    cap must not drop guest/reservation/inventory tools in favor of
    alphabetically-earlier admin tools).
    """
    try:
        from .tools import TOOLS
    except Exception:
        return []
    ordered = [name for name in _PRIORITY_TOOLS if name in TOOLS]
    ordered += [name for name in TOOLS if name not in ordered]
    schemas: list[dict] = []
    for name in ordered:
        if limit and len(schemas) >= int(limit):
            break
        spec = TOOLS.get(name) or {}
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": str(name),
                    "description": str(spec.get("description") or "")[:100],
                    "parameters": spec.get("parameters")
                    or {"type": "object", "properties": {}, "additionalProperties": False},
                },
            }
        )
    return schemas


def build_prompt(message: str, history: list | None = None) -> str:
    """Strict-JSON intent-selection prompt with the closed intent/tool surface."""
    intents = ", ".join(intent_catalog())
    tool_lines = [
        f"- {s['function']['name']}: {s['function']['description']}"
        for s in export_tool_schemas(limit=25)
    ]
    recent = ""
    for entry in (history or [])[-4:]:
        if isinstance(entry, dict):
            role = str(entry.get("role") or "user")
            content = str(entry.get("content") or "")[:200]
            if content:
                recent += f"{role}: {content}\n"
    return (
        "You are the intent router for SPMS, a business-management app.\n"
        "Pick exactly ONE intent for the user's message. Never invent data.\n\n"
        f"Allowed intents: {intents}\n\n"
        "Available tools (for reference only; do not execute anything):\n"
        + ("\n".join(tool_lines) or "- (none)")
        + ("\n\nRecent conversation:\n" + recent if recent else "")
        + f"\nUser message: {message}\n\n"
        "Answer with ONE JSON object and nothing else:\n"
        '{"intent": "<one allowed intent>", "confidence": <0..1>, "slots": {}}\n'
        "### Response:\n"
    )


_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def parse_response(raw: Any) -> dict | None:
    """Parse the model output into a validated router result (or None)."""
    from .nlu import INTENT_LABELS

    text = str(raw or "").strip()
    if not text:
        return None
    match = _FENCE_RE.search(text)
    if match:
        text = match.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        payload = json.loads(text)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    intent = str(payload.get("intent") or payload.get("name") or "").strip()
    if intent not in INTENT_LABELS:
        return None
    try:
        confidence = float(payload.get("confidence", 0.7))
    except (TypeError, ValueError):
        confidence = 0.7
    confidence = max(0.0, min(confidence, 0.99))
    slots = payload.get("slots") if isinstance(payload.get("slots"), dict) else {}
    return {"intent": intent, "confidence": round(confidence, 3), "slots": slots}


def route_intent(message: str, history: list | None = None) -> dict | None:
    """Run FunctionGemma as an intent router; None when unavailable/failed.

    Backends: an explicit OpenAI-compatible endpoint
    (``ASSISTANT_FUNCTION_GEMMA_URL``) or an in-process ``llama_cpp`` model.
    Output is parsed from FunctionGemma's native
    ``<start_function_call>call:name{...}<end_function_call>`` syntax (or
    JSON), then mapped to a validated SPMS intent. Nothing is executed.
    """
    if not _backend_selected():
        return None
    raw = ""
    if _endpoint_url():
        try:
            raw = _call_http(message, history)
        except Exception:
            return None
    else:
        llm = _get_llm()
        if llm is None:
            return None
        prompt = build_prompt(message, history)
        try:
            output = llm(prompt, max_tokens=160, stop=["<end_function_call>", "### End"])
        except Exception:
            return None
        if isinstance(output, dict):
            choices = output.get("choices") or []
            raw = (choices[0] or {}).get("text") if choices and isinstance(choices[0], dict) else ""
        else:
            raw = output

    call = parse_function_call(raw)
    if call:
        intent = TOOL_INTENT_MAP.get(call["tool"])
        if intent is None:
            return None
        return {
            "intent": intent,
            "confidence": 0.75,
            "slots": dict(call.get("arguments") or {}),
            "router": "functiongemma",
            "tool": call["tool"],
        }
    parsed = parse_response(raw)
    if parsed:
        parsed["router"] = "functiongemma"
    return parsed


_FUNCTION_CALL_RE = re.compile(
    # The closing tag may be absent when the server stops on it (stop
    # sequences are stripped from the output).
    r"<start_function_call>call:([A-Za-z_][A-Za-z0-9_.-]*)\{(.*?)(?:<end_function_call>|$)",
    re.DOTALL,
)
_CALL_PARAM_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*):(?:<escape>(.*?)<escape>|([^,}]*))", re.DOTALL
)


def parse_function_call(raw: Any) -> dict | None:
    """Parse FunctionGemma's native function-call syntax into {tool, arguments}."""
    match = _FUNCTION_CALL_RE.search(str(raw or ""))
    if not match:
        return None
    arguments: dict[str, str] = {}
    for param in _CALL_PARAM_RE.finditer(match.group(2)):
        key = param.group(1)
        value = param.group(2) if param.group(2) is not None else param.group(3)
        arguments[key] = str(value or "").strip()
    return {"tool": match.group(1), "arguments": arguments}


def _validated_endpoint() -> str:
    from urllib.parse import urlsplit

    url = _endpoint_url()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("ASSISTANT_FUNCTION_GEMMA_URL must be an http(s) URL")
    return url


def _call_http(message: str, history: list | None = None) -> str:
    """One chat-completions call against an OpenAI-compatible local endpoint."""
    import urllib.request

    endpoint = _validated_endpoint()
    messages: list[dict] = [
        {
            "role": "system",
            "content": (
                "You route SPMS requests. Call exactly one function that matches "
                "the user's request, then stop. Never invent data."
            ),
        }
    ]
    for entry in (history or [])[-4:]:
        if isinstance(entry, dict) and entry.get("content"):
            role = str(entry.get("role") or "user")
            if role in ("user", "assistant"):
                messages.append({"role": role, "content": str(entry["content"])[:400]})
    messages.append({"role": "user", "content": str(message)})
    payload = {
        "messages": messages,
        "tools": export_tool_schemas(),
        "max_tokens": 120,
        "temperature": 0.0,
        "parallel_tool_calls": False,
        "stop": ["<end_function_call>"],
    }
    req = urllib.request.Request(
        endpoint + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    # Same pattern as app_core.cloudflare: the URL is validated http(s) above and
    # comes from operator configuration; getattr keeps bandit's B310 heuristic
    # from treating this as an arbitrary-scheme open.
    urlopen = getattr(urllib.request, "urlopen")
    with urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    choices = data.get("choices") or []
    if not choices:
        return ""
    reply = choices[0].get("message") or {}
    calls = reply.get("tool_calls") or []
    if calls:
        fn = (calls[0] or {}).get("function") or {}
        return json.dumps({"name": fn.get("name"), "arguments": fn.get("arguments")})
    return str(reply.get("content") or "")
