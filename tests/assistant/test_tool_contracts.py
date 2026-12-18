"""Contract tests for the assistant read-tool surface.

These pin the shape shared by ``tools.TOOLS`` (generated read-tool schema view),
``tool_registry.REGISTRY`` (generated runtime view) and the MCP exposure:
- every entry has a name, description, object JSON schema and a callable,
- tier metadata is canonical (``read`` by default) and read tools are read-only,
- write-tier entries are never advertised as read-only,
- MCP exposes exactly the same read tool set (and hides write actions by default),
- every TOOLS entry resolves in REGISTRY with identical metadata.
"""

from __future__ import annotations

import pytest

from app_core import action_registry, mcp_server
from app_core.assistant import tools as tools_mod
from app_core.assistant.executor import _ensure_registry
from app_core.assistant.tool_registry import REGISTRY, TOOL_TIERS, ToolSpec


@pytest.fixture(scope="module", autouse=True)
def _registry_loaded():
    _ensure_registry()


def _tier(spec) -> str:
    if isinstance(spec, ToolSpec):
        return str(spec.tier or "read")
    return str((spec or {}).get("tier") or "read")


def test_tools_entries_have_contract_shape():
    assert tools_mod.TOOLS, "TOOLS must not be empty"
    for name, spec in tools_mod.TOOLS.items():
        assert isinstance(name, str) and name.strip(), name
        assert isinstance(spec, dict), name
        assert callable(spec.get("fn")), f"{name}: fn must be callable"
        assert isinstance(spec.get("description"), str) and spec["description"].strip(), name
        params = spec.get("parameters")
        assert isinstance(params, dict), f"{name}: parameters must be a JSON schema object"
        assert params.get("type") == "object", f"{name}: parameters.type must be 'object'"
        if "properties" in params:
            assert isinstance(params["properties"], dict), name


def test_tools_match_read_tool_specs():
    assert set(tools_mod.TOOLS) == set(tools_mod._READ_TOOL_SPECS)


def test_no_duplicate_tool_names():
    names = list(tools_mod.TOOLS)
    assert len(names) == len(set(names))
    assert len({n.lower() for n in names}) == len(names), "tool names collide case-insensitively"
    handler_ids = REGISTRY.handler_ids()
    assert len(handler_ids) == len(set(handler_ids))
    for name in names:
        assert handler_ids.count(name) == 1


def test_read_tier_tools_are_read_only():
    for name, spec in tools_mod.TOOLS.items():
        tier = _tier(spec)
        assert tier in TOOL_TIERS, f"{name}: unknown tier {tier!r}"
        # canonical vocabulary splits into read vs write tiers
        assert tier == "read" or tier.endswith("_write"), (name, tier)
        if tier == "read":
            assert spec.get("read_only") is True, name


def test_write_tier_entries_are_never_read_only():
    entries = list(tools_mod.TOOLS.items()) + [(t.handler_id, t) for t in REGISTRY.items()]
    for name, spec in entries:
        if _tier(spec) == "read":
            continue
        if isinstance(spec, ToolSpec):
            assert spec.meta.get("read_only") is not True, name
        else:
            assert spec.get("read_only") is not True, name
    # The canonical write actions exist and are all non-read-only, whether or
    # not a write tool is registered in TOOLS today.
    for name, spec in action_registry.CANONICAL_WRITES.items():
        assert spec.read_only is False, name


def test_mcp_default_tool_list_equals_tools(monkeypatch):
    monkeypatch.delenv(mcp_server.WRITE_ENABLED_ENV, raising=False)
    exposed = {t["name"] for t in mcp_server.MCPServer(allow_writes=False).list_tools()}
    exposed.discard("mcp_status")
    assert exposed == set(tools_mod.TOOLS)


def test_mcp_hides_write_action_tools_by_default(monkeypatch):
    monkeypatch.delenv(mcp_server.WRITE_ENABLED_ENV, raising=False)
    default_names = {t["name"] for t in mcp_server.MCPServer().list_tools()}
    write_action_names = set(mcp_server.ACTION_PLACEHOLDER_TOOLS)
    assert write_action_names, "canonical MCP action tools should exist"
    assert default_names.isdisjoint(write_action_names)

    enabled_names = {t["name"] for t in mcp_server.MCPServer(allow_writes=True).list_tools()}
    assert enabled_names >= write_action_names


def test_mcp_call_tool_denies_write_action_without_writes():
    server = mcp_server.MCPServer(allow_writes=False)
    name = sorted(mcp_server.ACTION_PLACEHOLDER_TOOLS)[0]
    out = server.call_tool(name, {})
    assert out.get("ok") is False
    assert out.get("error") == "writes_disabled"
    assert out.get("write_enabled") is False


def test_every_tool_resolves_in_registry():
    for name, spec in tools_mod.TOOLS.items():
        registered = REGISTRY.get(name)
        assert registered is not None, f"{name}: missing from REGISTRY"
        assert isinstance(registered, ToolSpec)
        assert callable(registered.fn), name
        assert registered.fn is spec["fn"], name
        meta = registered.meta or {}
        assert meta.get("description") == spec["description"], name
        assert meta.get("parameters") == spec["parameters"], name
        assert meta.get("read_only") is spec.get("read_only"), name
        assert meta.get("tier", "read") == spec.get("tier", "read"), name


def test_registry_metadata_is_canonical():
    for item in REGISTRY.items():
        assert isinstance(item, ToolSpec)
        assert item.tier in TOOL_TIERS, item.handler_id
        meta = item.meta or {}
        assert meta.get("tier") == item.tier, item.handler_id
        if item.tier == "read":
            assert meta.get("read_only") is True, item.handler_id
        else:
            assert meta.get("read_only") is not True, item.handler_id
        params = meta.get("parameters")
        if params is not None:
            assert isinstance(params, dict), item.handler_id
            assert params.get("type") == "object", item.handler_id
