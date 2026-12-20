"""Dynamic tool executor for SPMS assistant.

Dispatches manifest-declared tools by type:
- knowledge: search curated knowledge entries in agent_brain.json
- composite: run declared steps across available tools
- native: resolve allowlisted registered handler
"""

from __future__ import annotations

import logging
import re
from typing import Any

from .brain import load_brain
from .common import _norm_text, _token_set
from .tool_registry import REGISTRY, register_tools_dict

logger = logging.getLogger(__name__)

# P5-9: hard bound on composite step nesting (composites may reference composites).
_MAX_COMPOSITE_DEPTH = 8
_COMPOSITE_DEPTH_KEY = "_composite_depth"

# P5-6: proof keys that count as an explicit confirmation for a write tool.
_CONFIRMATION_PROOF_KEYS = ("confirmed", "ui_confirmed", "approved", "ack", "acknowledged")


def _ensure_registry() -> None:
    # Lazy auto-registration; `REGISTRY` is a generated view over the one
    # unified action registry, falling back to the generated TOOLS view.
    if REGISTRY.handler_ids():
        return
    try:
        from . import tool_registry

        if tool_registry.sync_from_unified():
            return
    except Exception:
        logger.debug("executor: failed to sync unified registry", exc_info=True)
    try:
        from .tools import TOOLS

        register_tools_dict(TOOLS, source="tools.TOOLS")
    except Exception:
        logger.debug("executor: failed to auto-register TOOLS", exc_info=True)


def _score_text(query: str, *fields: str) -> float:
    qn = _norm_text(query)
    if not qn:
        return 0.0
    qset = _token_set(qn)
    best = 0.0
    for field in fields:
        tn = _norm_text(field or "")
        if not tn:
            continue
        score = 0.0
        if qn == tn:
            score = 1.0
        elif qn in tn:
            score = 0.85
        else:
            tset = _token_set(tn)
            inter = len(qset & tset)
            union = len(qset | tset) or 1
            score = inter / union
            if inter:
                score = max(score, 0.35 + 0.65 * (inter / max(len(qset), 1)))
        best = max(best, score)
    return best


def search_knowledge(query: str, *, top_k: int = 5, brain=None) -> dict[str, Any]:
    b = brain or load_brain()
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query is required", "results": []}
    k = max(1, min(int(top_k or 5), 20))
    scored: list[dict[str, Any]] = []
    for entry in b.knowledge():
        title = str(entry.get("title") or entry.get("section") or entry.get("id") or "")
        content = str(entry.get("content") or "")
        tags = " ".join([str(x) for x in (entry.get("tags") or []) if str(x).strip()])
        keywords = " ".join([str(x) for x in (entry.get("keywords") or []) if str(x).strip()])
        score = _score_text(q, title, content, tags, keywords, str(entry.get("source_path") or ""))
        if score <= 0.05:
            continue
        scored.append({"score": round(score, 4), "entry": entry})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return {"ok": True, "query": q, "results": scored[:k], "count": len(scored[:k])}


def _validate_args_basic(args_schema: dict[str, Any] | None, args: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    schema = args_schema if isinstance(args_schema, dict) else {}
    required = schema.get("required") or []
    properties_raw = schema.get("properties")
    props = properties_raw if isinstance(properties_raw, dict) else {}
    for key in required:
        if key not in args or args.get(key) in (None, ""):
            errors.append(f"missing required arg: {key}")
    type_map = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}
    for key, val in args.items():
        p = props.get(key)
        if not isinstance(p, dict):
            continue
        expected = p.get("type")
        if not isinstance(expected, str):
            continue
        py_t = type_map.get(expected)
        if py_t and val is not None:
            if expected in {"integer", "number"} and isinstance(val, bool):
                errors.append(f"arg {key} must be {expected}")
            elif not isinstance(val, py_t):
                errors.append(f"arg {key} must be {expected}")
    return errors


def _resolve_tool_def(tool_id: str, brain=None) -> dict[str, Any] | None:
    b = brain or load_brain()
    t = b.get_tool(tool_id)
    if t is not None:
        return t
    _ensure_registry()
    # Backward compat: allow registered/legacy tools not yet declared in manifest.
    # Manifest remains control plane for declared tools; undeclared registered tools are allowed with flag.
    reg = REGISTRY.get(tool_id)
    if reg is None:
        try:
            from .tools import TOOLS

            spec = TOOLS.get(tool_id) or {}
            fn = spec.get("fn")
            if callable(fn):
                REGISTRY.register(
                    tool_id,
                    fn,
                    meta={"description": spec.get("description", ""), "parameters": spec.get("parameters", {})},
                    source="tools.TOOLS.dynamic",
                )
                reg = REGISTRY.get(tool_id)
        except Exception:
            reg = None
    if reg is None:
        return None
    return {
        "id": tool_id,
        "type": "native",
        "handler": tool_id,
        "enabled": True,
        # P5-6: never default an undeclared handler to read-capable.
        "read_only": bool(reg.meta.get("read_only", False)),
        "description": reg.meta.get("description", ""),
        "args_schema": reg.meta.get("parameters", {"type": "object", "properties": {}}),
        "manifest_declared": False,
    }


def _metadata_bool(value: Any, default: bool = False) -> bool:
    """Parse a metadata boolean without treating the string 'false' as True."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
    return bool(value)


def _ctx_confirmed(ctx: dict[str, Any]) -> bool:
    """True only when the trusted execution context carries a confirmation proof."""
    if not isinstance(ctx, dict):
        return False
    if ctx.get("confirmed") is True:
        return True
    proofs = ctx.get("proofs")
    if isinstance(proofs, dict) and any(bool(proofs.get(k)) for k in _CONFIRMATION_PROOF_KEYS):
        return True
    ui = ctx.get("ui_context")
    if isinstance(ui, dict):
        if ui.get("confirmed") is True:
            return True
        ui_proofs = ui.get("proofs")
        if isinstance(ui_proofs, dict) and any(bool(ui_proofs.get(k)) for k in _CONFIRMATION_PROOF_KEYS):
            return True
    return False


def _enforce_tool_metadata(defn: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any] | None:
    """P5-6: enforce manifest/read_only metadata before dispatch.

    - A tool declared read-only may never dispatch a write-tier handler.
    - A write-capable tool requires an explicit confirmation proof in ctx.
    """
    tool_id = str(defn.get("id") or "")
    handler_id = str(defn.get("handler") or tool_id).strip()
    reg = REGISTRY.get(handler_id) if handler_id else None
    reg_read_only: bool | None = None
    reg_tier = "read"
    if reg is not None:
        reg_read_only = _metadata_bool(reg.meta.get("read_only"), reg.tier == "read")
        reg_tier = str(reg.meta.get("tier") or reg.tier or "read")

    declared = defn.get("read_only")
    if declared is None:
        if reg is not None:
            read_only = bool(reg_read_only)
        else:
            logger.warning("executor: tool %s declares no read_only metadata; treating as read-only", tool_id)
            read_only = True
    else:
        read_only = _metadata_bool(declared, False)

    if reg is not None and read_only and (reg_read_only is False or reg_tier != "read"):
        logger.warning(
            "executor: refusing tool %s: declared read-only but handler %s is registered as %s tier",
            tool_id,
            handler_id,
            reg_tier,
        )
        return {
            "ok": False,
            "error": "tool_metadata_conflict",
            "tool": tool_id,
            "handler": handler_id,
            "message": f"Tool '{tool_id}' is declared read-only but its handler is registered as a write.",
        }
    if not read_only and not _ctx_confirmed(ctx):
        return {
            "ok": False,
            "error": "confirmation_required",
            "tool": tool_id,
            "message": f"Tool '{tool_id}' can perform writes and requires explicit confirmation.",
        }
    return None


def execute(
    tool_id: str, args: dict[str, Any] | None = None, *, ctx: dict[str, Any] | None = None, brain=None
) -> dict[str, Any]:
    _ensure_registry()
    b = brain or load_brain()
    args = dict(args or {})
    ctx = dict(ctx or {})

    defn = _resolve_tool_def(tool_id, brain=b)
    if defn is None:
        available = [t.get("id") for t in b.tools(enabled_only=True) if t.get("id")]
        return {
            "ok": False,
            "error": f"Unknown tool '{tool_id}'",
            "available_tools": available,
        }
    if defn.get("enabled", True) is False:
        return {"ok": False, "error": f"Tool '{tool_id}' is disabled", "tool": tool_id}

    metadata_error = _enforce_tool_metadata(defn, ctx)
    if metadata_error is not None:
        return metadata_error

    arg_errors = _validate_args_basic(defn.get("args_schema"), args)
    if arg_errors:
        return {"ok": False, "error": "invalid_args", "details": arg_errors, "tool": tool_id}

    ttype = str(defn.get("type") or "native")
    try:
        if ttype == "knowledge":
            return _execute_knowledge(defn, args, b)
        if ttype == "composite":
            return _execute_composite(defn, args, ctx, b)
        if ttype == "native":
            return _execute_native(defn, args, ctx)
        return {"ok": False, "error": f"Unsupported tool type '{ttype}'", "tool": tool_id}
    except Exception as e:
        logger.warning("executor.execute failed for %s", tool_id, exc_info=True)
        return {"ok": False, "error": f"Tool '{tool_id}' failed: {e}", "tool": tool_id}


def _execute_knowledge(defn: dict[str, Any], args: dict[str, Any], brain) -> dict[str, Any]:
    query = str(args.get("query") or args.get("q") or "").strip()
    top_k = int(args.get("top_k") or 5)
    res = search_knowledge(query, top_k=top_k, brain=brain)
    res["tool"] = defn.get("id")
    return res


def _call_registered_tool(fn, args: dict[str, Any], ctx: dict[str, Any]) -> Any:
    """Call legacy one-arg or canonical two-arg tools without TypeError retry."""
    import inspect

    try:
        params = dict(inspect.signature(fn).parameters)
    except (TypeError, ValueError) as exc:
        name = getattr(fn, "__name__", type(fn).__name__)
        raise TypeError(f"{name} requires an inspectable canonical signature") from exc

    positional = [
        param
        for param in params.values()
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    keyword_only_ctx = params.get("ctx") is not None and params["ctx"].kind == inspect.Parameter.KEYWORD_ONLY
    has_var_keyword = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values())
    has_var_positional = any(param.kind == inspect.Parameter.VAR_POSITIONAL for param in params.values())

    if len(positional) >= 2:
        return fn(args, ctx)  # canonical (args, ctx)
    if keyword_only_ctx:
        return fn(args, ctx=ctx)  # explicit keyword-only ctx adapter
    if has_var_keyword:
        return fn(args, ctx=ctx)  # arbitrary keyword ctx adapter
    if has_var_positional:
        return fn(args, ctx)  # variadic positional ctx adapter
    # Explicit legacy adapter for handlers accepting only (args).
    return fn(args)


def _execute_native(defn: dict[str, Any], args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    handler_id = str(defn.get("handler") or defn.get("id") or "").strip()
    reg = REGISTRY.get(handler_id)
    if reg is None:
        return {"ok": False, "error": "handler_unavailable", "tool": defn.get("id"), "handler": handler_id}
    result = _call_registered_tool(reg.fn, args, ctx)
    if isinstance(result, dict):
        return result
    return {"ok": True, "result": result}


def _template_value(value: Any, *, args: dict[str, Any], steps: dict[str, Any], ctx: dict[str, Any]) -> Any:
    if isinstance(value, str):
        m = re.fullmatch(r"\$\{([a-zA-Z0-9_.-]+)\}", value)
        if m:
            path = m.group(1).split(".")
            root = {"args": args, "steps": steps, "ctx": ctx}
            cur: Any = root
            for p in path:
                if isinstance(cur, dict) and p in cur:
                    cur = cur[p]
                else:
                    return None
            return cur
        return value.format_map(_SafeMap({"args": args, "steps": steps, "ctx": ctx}))
    if isinstance(value, list):
        return [_template_value(v, args=args, steps=steps, ctx=ctx) for v in value]
    if isinstance(value, dict):
        return {k: _template_value(v, args=args, steps=steps, ctx=ctx) for k, v in value.items()}
    return value


class _SafeMap(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _execute_composite(defn: dict[str, Any], args: dict[str, Any], ctx: dict[str, Any], brain) -> dict[str, Any]:
    # P5-9: bound recursion depth; a composite can reference another composite.
    depth = 0
    if isinstance(ctx, dict):
        try:
            depth = int(ctx.get(_COMPOSITE_DEPTH_KEY) or 0)
        except (TypeError, ValueError):
            depth = 0
    if depth >= _MAX_COMPOSITE_DEPTH:
        logger.warning(
            "executor: composite recursion limit (%s) reached for %s", _MAX_COMPOSITE_DEPTH, defn.get("id")
        )
        return {
            "ok": False,
            "error": "composite recursion limit exceeded",
            "tool": defn.get("id"),
            "steps": [],
            "outputs": {},
        }
    steps_def = defn.get("steps") or []
    if not isinstance(steps_def, list) or not steps_def:
        return {"ok": False, "error": "composite tool has no steps", "tool": defn.get("id")}
    outputs: dict[str, Any] = {}
    trace: list[dict[str, Any]] = []
    failed_steps = 0
    dispatched_failures = 0
    for i, step in enumerate(steps_def):
        if not isinstance(step, dict):
            trace.append({"step": i, "ok": False, "error": "invalid step"})
            failed_steps += 1
            continue
        tool_id = str(step.get("tool") or "").strip()
        if not tool_id:
            trace.append({"step": i, "ok": False, "error": "missing tool"})
            failed_steps += 1
            continue
        step_args = _template_value(step.get("args") or {}, args=args, steps=outputs, ctx=ctx)
        if not isinstance(step_args, dict):
            step_args = {}
        step_ctx = {**(ctx or {}), _COMPOSITE_DEPTH_KEY: depth + 1}
        res = execute(tool_id, step_args, ctx=step_ctx, brain=brain)
        step_ok = not (isinstance(res, dict) and (res.get("error") or res.get("ok") is False))
        alias = str(step.get("as") or f"step_{i}")
        outputs[alias] = res
        trace.append({"step": i, "as": alias, "tool": tool_id, "ok": step_ok})
        if not step_ok:
            failed_steps += 1
            dispatched_failures += 1
        if step.get("stop_on_error") and not step_ok:
            break
    return {
        # P5-9: composite success requires every dispatched step to succeed.
        "ok": dispatched_failures == 0,
        "partial_failure": dispatched_failures > 0,
        "failed_steps": failed_steps,
        "tool": defn.get("id"),
        "steps": trace,
        "outputs": outputs,
    }
