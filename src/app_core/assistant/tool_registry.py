"""Dynamic tool registry for SPMS assistant.

Handlers register here (decorator or explicit). The agent_brain.json manifest
controls which registered tools are exposed/enabled. JSON never executes code;
it only references allowlisted registered handlers/builtins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


ToolFn = Callable[..., Any]

TOOL_TIERS = ("read", "safe_write", "critical_write")


def _normalize_tool_metadata(meta: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Normalize canonical tool metadata with backward-compatible defaults."""
    raw = dict(meta or {})
    raw.update({k: v for k, v in kwargs.items() if v is not None})

    tier = str(raw.get("tier") or "read").strip().lower()
    if tier not in TOOL_TIERS:
        tier = "read"

    def _str_list(val: Any) -> list[str]:
        if not val:
            return []
        if isinstance(val, (list, tuple, set)):
            return [str(x).strip() for x in val if str(x).strip()]
        return [str(val).strip()]

    required_slots = _str_list(raw.get("required_slots"))
    optional_slots = _str_list(raw.get("optional_slots"))
    read_only = bool(raw.get("read_only", tier == "read"))
    mcp_exposed_default = True if tier == "read" else bool(raw.get("mcp_exposed", False))
    # For read tier default True; explicit value wins if provided.
    if "mcp_exposed" in raw and raw.get("mcp_exposed") is not None:
        mcp_exposed = bool(raw.get("mcp_exposed"))
    else:
        mcp_exposed = mcp_exposed_default

    return {
        "tier": tier,
        "required_slots": required_slots,
        "optional_slots": optional_slots,
        "requires_confirmation": bool(raw.get("requires_confirmation", False)),
        "requires_unlock": bool(raw.get("requires_unlock", False)),
        "idempotency_required": bool(raw.get("idempotency_required", False)),
        "mcp_exposed": bool(mcp_exposed),
        "audit_action": str(raw.get("audit_action") or "").strip(),
        "read_only": read_only,
    }


@dataclass
class RegisteredTool:
    handler_id: str
    fn: ToolFn
    meta: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    tier: str = "read"
    required_slots: list[str] = field(default_factory=list)
    optional_slots: list[str] = field(default_factory=list)
    requires_confirmation: bool = False
    requires_unlock: bool = False
    idempotency_required: bool = False
    mcp_exposed: bool = True
    audit_action: str = ""

    def __post_init__(self) -> None:
        norm = _normalize_tool_metadata(
            self.meta,
            tier=self.tier,
            required_slots=self.required_slots,
            optional_slots=self.optional_slots,
            requires_confirmation=self.requires_confirmation,
            requires_unlock=self.requires_unlock,
            idempotency_required=self.idempotency_required,
            mcp_exposed=self.mcp_exposed,
            audit_action=self.audit_action,
        )
        self.tier = norm["tier"]
        self.required_slots = list(norm["required_slots"])
        self.optional_slots = list(norm["optional_slots"])
        self.requires_confirmation = bool(norm["requires_confirmation"])
        self.requires_unlock = bool(norm["requires_unlock"])
        self.idempotency_required = bool(norm["idempotency_required"])
        self.mcp_exposed = bool(norm["mcp_exposed"])
        self.audit_action = str(norm["audit_action"] or "")
        # Keep meta canonical + backward compatible
        base = dict(self.meta or {})
        base.update(norm)
        self.meta = base


# Backward-compatible name requested by B1 metadata work.
ToolSpec = RegisteredTool


class ToolRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, RegisteredTool] = {}

    def register(
        self,
        handler_id: str,
        fn: ToolFn | None = None,
        *,
        meta: dict[str, Any] | None = None,
        source: str = "",
        tier: str | None = None,
        required_slots: list[str] | None = None,
        optional_slots: list[str] | None = None,
        requires_confirmation: bool | None = None,
        requires_unlock: bool | None = None,
        idempotency_required: bool | None = None,
        mcp_exposed: bool | None = None,
        audit_action: str | None = None,
    ):
        def wrap(f: ToolFn) -> ToolFn:
            merged_meta = dict(meta or {})
            norm = _normalize_tool_metadata(
                merged_meta,
                tier=tier,
                required_slots=required_slots,
                optional_slots=optional_slots,
                requires_confirmation=requires_confirmation,
                requires_unlock=requires_unlock,
                idempotency_required=idempotency_required,
                mcp_exposed=mcp_exposed,
                audit_action=audit_action,
            )
            merged_meta.update(norm)
            tool_fields = {
                k: v
                for k, v in norm.items()
                if k
                in {
                    "tier",
                    "required_slots",
                    "optional_slots",
                    "requires_confirmation",
                    "requires_unlock",
                    "idempotency_required",
                    "mcp_exposed",
                    "audit_action",
                }
            }
            self._handlers[handler_id] = RegisteredTool(
                handler_id=handler_id,
                fn=f,
                meta=merged_meta,
                source=source,
                **tool_fields,
            )
            return f

        if fn is not None:
            return wrap(fn)
        return wrap

    def get(self, handler_id: str) -> RegisteredTool | None:
        return self._handlers.get(handler_id)

    def has(self, handler_id: str) -> bool:
        return handler_id in self._handlers

    def handler_ids(self) -> list[str]:
        return sorted(self._handlers.keys())

    def items(self) -> list[RegisteredTool]:
        return [self._handlers[k] for k in sorted(self._handlers.keys())]

    def list_enabled(self) -> list[RegisteredTool]:
        """Canonical enabled view; read-tier tools remain enabled by default."""
        return self.items()

    def register_many(
        self,
        handlers: dict[str, ToolFn],
        *,
        source: str = "",
        metas: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        for handler_id, fn in handlers.items():
            if callable(fn):
                self.register(handler_id, fn, meta=(metas or {}).get(handler_id), source=source)

    def clear(self) -> None:
        self._handlers.clear()


REGISTRY = ToolRegistry()
tool_handler = REGISTRY.register


def sync_from_unified() -> int:
    """Generate this registry's view from the one unified action registry.

    `REGISTRY` is a backward-compatible generated view; canonical specs live in
    ``app_core.action_registry.UNIFIED``.
    """
    try:
        from app_core import action_registry
    except Exception:
        return len(REGISTRY.handler_ids())
    handlers: dict[str, ToolFn] = {}
    metas: dict[str, dict[str, Any]] = {}
    for spec in action_registry.UNIFIED.all():
        # Read tools (and read-only canonical commands carrying a read-tool fn).
        if not spec.read_only:
            continue
        fn = spec.fn
        if fn is None and spec.fn_ref:
            fn = action_registry.resolve_callable(spec.fn_ref)
        if not callable(fn):
            continue
        if spec.kind == "mcp_action":
            continue
        # Only schema-bearing read tools enter the read-tool registry.
        if spec.kind == "read_tool" or (spec.kind == "command" and spec.parameters is not None):
            meta = {
                "description": spec.description,
                "parameters": dict(spec.parameters or {}),
                "read_only": True,
                "tier": "read",
                "mcp_exposed": spec.mcp_exposed,
                "audit_action": spec.audit_action,
            }
            handlers[spec.name] = fn
            metas[spec.name] = meta
    REGISTRY.register_many(handlers, source="unified", metas=metas)
    return len(handlers)


def register_tools_dict(tools: dict[str, dict[str, Any]], *, source: str = "tools.TOOLS", replace: bool = False) -> int:
    """Auto-register existing TOOLS dict entries (id -> {fn, description, parameters, ...metadata})."""
    count = 0
    if replace:
        REGISTRY.clear()
    for tool_id, spec in (tools or {}).items():
        fn = (spec or {}).get("fn")
        if not callable(fn):
            continue
        meta = {
            "description": spec.get("description", ""),
            "parameters": spec.get("parameters", {}),
            "read_only": bool(spec.get("read_only", True)),
            "tier": spec.get("tier", "read"),
            "required_slots": list(spec.get("required_slots") or []),
            "optional_slots": list(spec.get("optional_slots") or []),
            "requires_confirmation": bool(spec.get("requires_confirmation", False)),
            "requires_unlock": bool(spec.get("requires_unlock", False)),
            "idempotency_required": bool(spec.get("idempotency_required", False)),
            "mcp_exposed": spec.get("mcp_exposed", True),
            "audit_action": spec.get("audit_action", ""),
        }
        REGISTRY.register(tool_id, fn, meta=meta, source=source)
        count += 1
    return count
