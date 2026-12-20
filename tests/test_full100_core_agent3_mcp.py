from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest

from app_core import mcp_server


def test_call_action_tool_action_module_unavailable(monkeypatch):
    srv = mcp_server.MCPServer()
    import app_core.assistant as assistant_pkg

    # make `from app_core.assistant import actions` fail
    monkeypatch.delitem(sys.modules, "app_core.assistant.actions", raising=False)
    monkeypatch.setattr(assistant_pkg, "actions", None, raising=False)
    orig_import = __import__
    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app_core.assistant" and fromlist and "actions" in fromlist:
            raise ImportError("no actions")
        return orig_import(name, globals, locals, fromlist, level)
    monkeypatch.setattr("builtins.__import__", fake_import)
    res = srv._call_action_tool("propose_action", {"action_type": "x"}, ctx={})
    assert res["ok"] is False
    assert res["error"] == "action_module_unavailable"


def test_call_tool_non_dict_result(monkeypatch):
    srv = mcp_server.MCPServer(allow_writes=False)
    # use a read tool and monkeypatch executor.execute to return non-dict
    monkeypatch.setattr(mcp_server, "_canonical_tools", lambda: [{"name": "dummy_read", "tier": "read", "description": "d", "inputSchema": {"type": "object"}}])
    import app_core.assistant.executor as executor
    monkeypatch.setattr(executor, "execute", lambda *a, **k: "raw-string")
    out = srv.call_tool("dummy_read", {})
    assert out["ok"] is True
    assert out["result"] == "raw-string"


def test_register_mcp_tool_callable_factory():
    calls = {}
    def handler():
        return 1
    def factory():
        def registrar(fn):
            calls["fn"] = fn
        return registrar
    mcp = SimpleNamespace(tool=factory)
    ok = mcp_server._register_mcp_tool(mcp, "x", "desc", handler)
    assert ok is True
    assert calls["fn"] is handler


def test_create_fastmcp_server_and_call_wrapper(monkeypatch):
    # covers 399 by invoking the wrapper registered on fake FastMCP
    registered = {}

    class FakeFastMCP:
        def __init__(self, name):
            self.name = name
        def tool(self, *a, **k):
            name = k.get("name")
            def deco(fn):
                registered[name] = fn
                return fn
            return deco

    fake_module = SimpleNamespace(FastMCP=FakeFastMCP)
    monkeypatch.setitem(sys.modules, "fastmcp", fake_module)
    # ensure canonical tools non-empty
    monkeypatch.setattr(mcp_server, "_canonical_tools", lambda: [{"name": "t1", "description": "d", "inputSchema": {"type": "object"}}])
    # make server.call_tool deterministic
    monkeypatch.setattr(mcp_server.MCPServer, "call_tool", lambda self, name, arguments=None, ctx=None: {"ok": True, "name": name, "arguments": arguments})

    server = mcp_server.create_fastmcp_server(server_name="test")
    assert server is not None
    assert "t1" in registered
    assert registered["t1"]({"a": 1}) == {"ok": True, "name": "t1", "arguments": {"a": 1}}
    assert registered["t1"](None) == {"ok": True, "name": "t1", "arguments": {}}


def test_create_fastapi_router_import_error(monkeypatch):
    real_import = __import__
    def fake_import(name, *a, **k):
        if name == "fastapi":
            raise ImportError("no fastapi")
        return real_import(name, *a, **k)
    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(RuntimeError, match="FastAPI is required"):
        mcp_server.create_fastapi_router()


def test_fastapi_router_http_error_paths(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "test-mcp-token")
    srv = mcp_server.MCPServer()
    monkeypatch.setattr(srv, "call_tool", lambda name, args, ctx=None: {"error": "unknown_tool", "name": name})
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router(server=srv))
    client = TestClient(app)
    _auth = {"X-MCP-Token": "test-mcp-token"}

    # 454-455: invalid json body falls back to {}
    res = client.post(
        "/mcp/tools/nope/call", content="not-json", headers={"content-type": "application/json", **_auth}
    )
    # FastAPI may parse body itself; to hit our except we need request.json() to fail.
    # our endpoint catches Exception and sets body={}
    assert res.status_code == 404

    # 464 unknown tool -> 404
    res2 = client.post("/mcp/tools/missing/call", json={"arguments": {}}, headers=_auth)
    assert res2.status_code == 404


def test_stdio_unknown_method_and_invalid_request(monkeypatch):
    # covers 510 and 529
    lines = ['"just-a-string"\n', '{"method":"nope"}\n', '{"name":"x","arguments":{"a":1}}\n']
    stdin = io.StringIO("".join(lines))
    stdout = io.StringIO()

    class FakeServer:
        def list_tools(self):
            return []
        def call_tool(self, name, arguments=None, ctx=None):
            return {"echo": name, "arguments": arguments}

    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(mcp_server, "MCPServer", lambda allow_writes=False: FakeServer())

    rc = mcp_server.main(["--stdio"])
    assert rc == 0
    out_lines = [json.loads(l) for l in stdout.getvalue().strip().splitlines()]
    assert out_lines[0]["error"] == "invalid_request"
    assert out_lines[1]["error"] == "unknown_method"
    assert out_lines[2]["ok"] is True
    assert out_lines[2]["result"]["echo"] == "x"
