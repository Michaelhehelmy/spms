from __future__ import annotations

import json
import sys
import types

import pytest

from app_core import mcp_server


def test_mcp_module_helpers_and_unknown_action_tool(monkeypatch):
    tools = mcp_server.list_tools()
    assert isinstance(tools, list)

    # unknown tool via module-level call_tool (344)
    r = mcp_server.call_tool("nope_tool_xyz", {})
    assert r["ok"] is False

    # 273 unknown action tool through server
    srv = mcp_server.MCPServer()
    out = srv._call_action_tool("nope", {}, ctx={})
    assert out["error"] == "unknown_action_tool"


def test_mcp_action_tool_error_branches(monkeypatch):
    srv = mcp_server.MCPServer()


    # missing action_type (147)
    r2 = srv._call_action_tool("propose_action", {"action_type": ""}, ctx={})
    assert r2["error"] == "missing_action_type"

    # invalid_action_tier (150) - use a read action
    r3 = srv._call_action_tool("propose_action", {"action_type": "get_app_update_status", "args": {}}, ctx={})
    assert r3["error"] == "invalid_action_tier"

    # missing action_id branches (175,189,198)
    assert srv._call_action_tool("get_action_status", {}, ctx={})["error"] == "missing_action_id"
    assert srv._call_action_tool("cancel_action", {}, ctx={})["error"] == "missing_action_id"
    assert srv._call_action_tool("confirm_action", {}, ctx={})["error"] == "missing_action_id"

    # not found branches
    import app_core.assistant.actions as actions
    monkeypatch.setattr(actions, "get_pending_action", lambda aid: None)
    nf1 = srv._call_action_tool("get_action_status", {"action_id": "a1"}, ctx={})
    assert nf1["error"] == "not_found"
    nf2 = srv._call_action_tool("confirm_action", {"action_id": "a1"}, ctx={})
    assert nf2["error"] == "not_found"


def test_mcp_confirm_action_proof_branches(monkeypatch):
    srv = mcp_server.MCPServer()
    import app_core.assistant.actions as actions
    import app_core.services as services

    row = {"action_id": "p1", "execute_action_type": "record_payment", "action_type": "record_payment", "requires_unlock": True}
    monkeypatch.setattr(actions, "get_pending_action", lambda aid: row)
    # meta raises (216-217) -> falls back to {}
    def bad_meta(name):
        raise RuntimeError("boom")
    monkeypatch.setattr(actions, "get_action_metadata", bad_meta)

    # requires_unlock path but no password (238)
    no_pw = srv._call_action_tool("confirm_action", {"action_id": "p1", "proofs": {}, "confirm": True}, ctx={"actor": "mcp:test"})
    assert no_pw["error"] == "proof_required"

    # invalid proof (241-242)
    monkeypatch.setattr(services, "verify_password", lambda pw: False)
    bad_pw = srv._call_action_tool("confirm_action", {"action_id": "p1", "proofs": {"password": "bad"}, "confirm": True}, ctx={"actor": "mcp:test"})
    assert bad_pw["error"] == "invalid_proof"

    # proof_check_failed (249-250)
    def boom_pw(pw):
        raise RuntimeError("boom")
    monkeypatch.setattr(services, "verify_password", boom_pw)
    err = srv._call_action_tool("confirm_action", {"action_id": "p1", "proofs": {"password": "x"}, "confirm": True}, ctx={"actor": "mcp:test"})
    assert err["error"] == "proof_check_failed"

    # success path with valid password (also covers 331 result return style through call_tool)
    monkeypatch.setattr(services, "verify_password", lambda pw: True)
    monkeypatch.setattr(actions, "execute_pending_action", lambda row, **k: {"ok": True, "result": {"done": True}})
    ok = srv._call_action_tool("confirm_action", {"action_id": "p1", "proofs": {"password": "ok"}, "confirm": True}, ctx={"actor": "mcp:test"})
    assert ok["ok"] is True


def test_create_fastmcp_server_and_register(monkeypatch):
    # 384-388 when fastmcp missing
    real_import = __import__
    def fake_import(name, *a, **k):
        if name == "fastmcp":
            raise ImportError("no")
        return real_import(name, *a, **k)
    monkeypatch.setattr("builtins.__import__", fake_import)
    assert mcp_server.create_fastmcp_server() is None

    # fake fastmcp present (390-406)
    class FakeFastMCP:
        def __init__(self, name):
            self.name = name
            self.tools = []
        def tool(self, *a, **kw):
            # decorator factory style: tool(name=..., description=...)(handler)
            def deco(fn):
                self.tools.append((kw, fn))
                return fn
            return deco
    fake_mod = types.SimpleNamespace(FastMCP=FakeFastMCP)
    monkeypatch.setitem(sys.modules, "fastmcp", fake_mod)
    # make importlib.import_module return it
    import importlib
    monkeypatch.setattr(importlib, "import_module", lambda name: fake_mod if name == "fastmcp" else importlib.import_module(name))
    srv = mcp_server.create_fastmcp_server(server_name="t")
    assert srv is not None
    assert len(srv.tools) >= 1

    # 371-373 legacy tool_factory registration
    class LegacyMCP:
        def tool(self):
            def deco(fn):
                self.fn = fn
                return fn
            return deco
    legacy = LegacyMCP()
    def handler(arguments=None):
        return {"ok": True}
    handler.__name__ = "legacy"
    handler.__doc__ = "desc"
    assert mcp_server._register_mcp_tool(legacy, "legacy", "desc", handler) is True


def test_main_cli_branches(monkeypatch, capsys):
    # 536-537 help
    rc = mcp_server.main([])
    assert rc == 0

    # 492-500 invalid args json
    rc2 = mcp_server.main(["--call", "mcp_status", "--args", "{not-json"])
    assert rc2 == 2

    # invalid args non-object
    rc3 = mcp_server.main(["--call", "mcp_status", "--args", "[]"])
    assert rc3 == 2

    # valid call
    rc4 = mcp_server.main(["--call", "mcp_status", "--args", "{}"])
    assert rc4 == 0
    out = capsys.readouterr().out
    assert '"ok"' in out

    # --list
    rc5 = mcp_server.main(["--list"])
    assert rc5 == 0

    # serve-stdio one line (514-531)
    lines = [
        json.dumps({"id": 1, "method": "list_tools"}) + "\n",
        json.dumps({"id": 2, "method": "call_tool", "name": "mcp_status", "arguments": {}}) + "\n",
        json.dumps({"id": 3, "name": "mcp_status", "arguments": {}}) + "\n",
        "not-json\n",
        "\n",
    ]
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(lines)))
    rc6 = mcp_server.main(["--stdio"])
    assert rc6 == 0
    out2 = capsys.readouterr().out
    assert "list_tools" in out2 or "mcp_status" in out2
