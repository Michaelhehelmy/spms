from app_core.assistant import actions, policy
from app_core.assistant.tool_registry import (
    REGISTRY,
    RegisteredTool,
    ToolRegistry,
    ToolSpec,
    register_tools_dict,
)
from app_core.assistant.tools import TOOLS


def test_read_tools_default_metadata():
    # All existing TOOLS are read-only; B1 metadata should default accordingly.
    assert TOOLS, "TOOLS registry should not be empty"
    for name, spec in TOOLS.items():
        assert spec.get("tier") == "read", name
        assert spec.get("mcp_exposed") is True, name
        assert spec.get("requires_confirmation") is False, name
        assert spec.get("requires_unlock") is False, name
        assert spec.get("idempotency_required") is False, name
        assert isinstance(spec.get("required_slots"), list), name
        assert isinstance(spec.get("optional_slots"), list), name
        assert isinstance(spec.get("audit_action"), str) and spec.get("audit_action"), name


def test_tool_registry_metadata_defaults_and_backward_compat():
    reg = ToolRegistry()

    def handler(args=None):
        return {"ok": True, "args": args or {}}

    reg.register("simple_read", handler, meta={"description": "simple", "parameters": {"type": "object", "properties": {}}})
    tool = reg.get("simple_read")
    assert tool is not None
    assert isinstance(tool, (RegisteredTool, ToolSpec))
    assert tool.tier == "read"
    assert tool.mcp_exposed is True
    assert tool.requires_confirmation is False
    assert tool.requires_unlock is False
    assert tool.idempotency_required is False
    assert tool.required_slots == []
    assert tool.optional_slots == []
    assert isinstance(tool.audit_action, str)
    # Backward compat: meta still exposed
    assert tool.meta.get("description") == "simple"


def test_register_tools_dict_propagates_metadata():
    reg = ToolRegistry()
    old = REGISTRY
    try:
        # isolate global by swapping module REGISTRY reference is not possible here; use local reg directly
        pass
    finally:
        _ = old

    tools = {
        "t1": {
            "fn": lambda args=None: {"ok": True},
            "description": "t1",
            "parameters": {"type": "object", "properties": {}},
            "tier": "read",
            "mcp_exposed": True,
            "required_slots": ["a"],
            "optional_slots": ["b"],
            "requires_confirmation": False,
            "requires_unlock": False,
            "idempotency_required": False,
            "audit_action": "tool.t1",
        }
    }
    # register_tools_dict uses global REGISTRY; test via a temporary swap
    import app_core.assistant.tool_registry as tr

    old_reg = tr.REGISTRY
    tr.REGISTRY = reg
    try:
        n = register_tools_dict(tools, source="test")
        assert n == 1
        got = reg.get("t1")
        assert got is not None
        assert got.tier == "read"
        assert got.mcp_exposed is True
        assert got.required_slots == ["a"]
        assert got.optional_slots == ["b"]
        assert got.audit_action == "tool.t1"
    finally:
        tr.REGISTRY = old_reg


def test_action_metadata_exists_for_proposals():
    assert hasattr(actions, "ACTION_METADATA")
    assert hasattr(actions, "get_action_metadata")
    assert isinstance(actions.ACTION_METADATA, dict)

    # Proposal action types should have metadata.
    proposal_types = {
        "propose_add_pos_item",
        "propose_complete_walkin_sale",
        "propose_record_payment",
        "propose_book_activity",
        "propose_create_reservation",
    }
    for at in proposal_types:
        meta = actions.get_action_metadata(at)
        assert meta["tier"] in {"safe_write", "critical_write"}, at
        assert isinstance(meta["required_slots"], list), at
        assert isinstance(meta["optional_slots"], list), at
        assert isinstance(meta["requires_confirmation"], bool), at
        assert isinstance(meta["requires_unlock"], bool), at
        assert isinstance(meta["idempotency_required"], bool), at
        assert isinstance(meta.get("audit_action", ""), str), at

    # Write action metadata should require confirmation.
    for at, meta in actions.ACTION_METADATA.items():
        if str(at).startswith(("propose_", "execute_")):
            assert meta.get("requires_confirmation") is True, at
            assert meta.get("tier") in {"safe_write", "critical_write"}, at


def test_policy_evaluate_accepts_tier_metadata_backward_compat(clean_db):
    # Backward compat: old call style still works
    d = policy.evaluate(message="hello", intent="greeting", action_type="")
    assert d["effect"] in {"allow", "ask", "deny"}
    assert "requires_confirmation" in d

    # New metadata-aware call
    d2 = policy.evaluate(
        message="record payment",
        intent="record_payment",
        action_type="propose_record_payment",
        tier="critical_write",
        metadata={
            "tier": "critical_write",
            "requires_confirmation": True,
            "requires_unlock": False,
            "idempotency_required": True,
        },
    )
    assert d2["tier"] == "critical_write"
    assert d2["requires_confirmation"] is True
    assert d2["sensitive"] is True
    assert d2["effect"] in {"ask", "deny"}  # critical/sensitive should not silently allow
