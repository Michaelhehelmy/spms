"""Tests for B3 MCP read-only scaffold."""

from __future__ import annotations

import json

import app_core.mcp_server as mcp_server


def test_mcp_writes_disabled_by_default(monkeypatch):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    assert mcp_server.writes_enabled() is False

    server = mcp_server.MCPServer()
    tools = server.list_tools()
    names = {t["name"] for t in tools}

    # Read-tier canonical tools should be exposed.
    assert "list_capabilities" in names

    # Write/action placeholders must be hidden by default.
    for placeholder in mcp_server.ACTION_PLACEHOLDER_TOOLS:
        assert placeholder not in names


def test_mcp_write_tools_denied_when_writes_disabled(monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "false")
    server = mcp_server.MCPServer()

    for name in mcp_server.ACTION_PLACEHOLDER_TOOLS:
        res = server.call_tool(name, {"action_id": "test", "action_type": "noop"})
        assert res["ok"] is False
        assert res["error"] == "writes_disabled"
        assert res["tool"] == name


def test_mcp_action_tools_visible_and_functional_when_writes_enabled(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "true")
    server = mcp_server.MCPServer()
    names = {t["name"] for t in server.list_tools()}

    for placeholder in mcp_server.ACTION_PLACEHOLDER_TOOLS:
        assert placeholder in names

    # propose_action should create a durable pending action (validation may fail, but tool is implemented)
    res = server.call_tool("propose_action", {"action_type": "propose_add_pos_item", "args": {"reservation_id": 1, "item_id": 1, "qty": 1}})
    assert res.get("error") != "not_implemented"
    assert res["tool"] == "propose_action"
    assert "action_id" in res or isinstance(res.get("action"), dict)

    # get_action_status for unknown id
    status = server.call_tool("get_action_status", {"action_id": "missing"})
    assert status["ok"] is False
    assert status["error"] == "not_found"


def test_mcp_read_tool_call_works(clean_db, monkeypatch):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    server = mcp_server.MCPServer()
    res = server.call_tool("list_capabilities", {})
    assert isinstance(res, dict)
    # canonical tool returns payload; should not be write-gated
    assert res.get("error") != "writes_disabled"
    assert "capabilities" in res or "tools" in res or res.get("ok") is True


def test_mcp_cli_list_tools(monkeypatch, capsys):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    rc = mcp_server.main(["--list-tools"])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert isinstance(payload, list)
    names = {t["name"] for t in payload}
    assert "list_capabilities" in names
    assert "propose_action" not in names


def test_mcp_status_tool_always_available(monkeypatch):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    server = mcp_server.MCPServer()
    names = {t["name"] for t in server.list_tools()}
    assert "mcp_status" in names
    res = server.call_tool("mcp_status", {})
    assert res["ok"] is True
    assert res["mode"] == "read_only"
    assert res["write_enabled"] is False


def test_mcp_confirm_cancel_missing_action(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "true")
    server = mcp_server.MCPServer()
    missing = server.call_tool("confirm_action", {"action_id": "nope"})
    assert missing["ok"] is False
    assert missing["error"] == "not_found"
    cancelled = server.call_tool("cancel_action", {"action_id": "nope"})
    assert cancelled["ok"] is False


def test_mcp_stdio_list_tools(monkeypatch, capsys):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    import io, sys
    old_stdin = sys.stdin
    sys.stdin = io.StringIO('{"method":"list_tools"}\n')
    try:
        rc = mcp_server.main(["--stdio"])
    finally:
        sys.stdin = old_stdin
    assert rc == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out
    payload = json.loads(out[0])
    assert payload["ok"] is True
    names = {t["name"] for t in payload["tools"]}
    assert "mcp_status" in names
    assert "propose_action" not in names


def test_mcp_fastapi_router_read_only(clean_db, monkeypatch):
    fastapi = __import__("pytest").importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "readonly-secret")
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router())
    client = TestClient(app)

    # P0-12: HTTP token is required; unauthenticated requests are rejected (401).
    r = client.get("/mcp/status")
    assert r.status_code == 401

    r = client.get("/mcp/status", headers={"Authorization": "Bearer readonly-secret"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["mode"] == "read_only"

    r = client.get("/mcp/tools", headers={"X-MCP-Token": "readonly-secret"})
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["tools"]}
    assert "list_capabilities" in names
    assert "propose_action" not in names

    r = client.post(
        "/mcp/tools/propose_action/call",
        json={"arguments": {"action_type": "x"}},
        headers={"Authorization": "Bearer readonly-secret"},
    )
    assert r.status_code == 200
    assert r.json()["error"] == "writes_disabled"


def test_mcp_confirm_requires_unlock_proof(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "true")
    server = mcp_server.MCPServer()
    from app_core.assistant import actions
    actions.save_pending_action(
        {
            "action_id": "act_unlock_1",
            "action_type": "propose_record_payment",
            "execute_action_type": "execute_record_payment",
            "status": "pending",
            "tier": "critical_write",
            "requires_unlock": True,
            "args": {"reservation_id": 1, "amount": 10, "method": "Cash"},
            "ui_context": {"source": "mcp"},
            "expires_at": "2099-01-01T00:00:00Z",
        },
        source="mcp",
    )
    res = server.call_tool("confirm_action", {"action_id": "act_unlock_1", "proofs": {}, "confirm": True}, ctx={"actor": "mcp:tester"})
    assert res["ok"] is False
    assert res["error"] == "proof_required"


def test_mcp_fastapi_router_token_auth(clean_db, monkeypatch):
    fastapi = __import__("pytest").importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "secret123")
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router())
    client = TestClient(app)

    r = client.get("/mcp/status")
    assert r.status_code == 401
    r = client.get("/mcp/status", headers={"Authorization": "Bearer secret123"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    r = client.get("/mcp/tools", headers={"X-MCP-Token": "secret123"})
    assert r.status_code == 200


def test_mcp_action_lifecycle_propose_status_cancel(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "true")
    server = mcp_server.MCPServer()

    # Prechecks may fail on empty DB, but propose_action should still be handled (not writes_disabled/not_implemented).
    proposed = server.call_tool(
        "propose_action",
        {
            "action_type": "propose_add_pos_item",
            "args": {"reservation_id": 999999, "item_id": 999999, "qty": 1},
            "idempotency_key": "mcp-test-key-1",
        },
        ctx={"actor": "mcp-test", "session_id": "ses_test"},
    )
    assert proposed.get("error") != "writes_disabled"
    assert proposed.get("tool") == "propose_action"

    # Durable lifecycle: create a pending action directly, then status/cancel via MCP.
    from app_core.assistant import actions
    saved = actions.save_pending_action(
        {
            "action_id": "act_mcp_test_1",
            "action_type": "propose_add_pos_item",
            "execute_action_type": "execute_add_pos_item",
            "status": "pending",
            "args": {"reservation_id": 1, "item_id": 1, "qty": 1},
            "ui_context": {"source": "mcp"},
            "expires_at": "2099-01-01T00:00:00Z",
        },
        source="mcp",
        actor="mcp-test",
        session_id="ses_test",
    )
    assert saved.get("action_id") == "act_mcp_test_1"

    status = server.call_tool("get_action_status", {"action_id": "act_mcp_test_1"})
    assert status["ok"] is True
    assert status["action"]["action_id"] == "act_mcp_test_1"

    cancelled = server.call_tool("cancel_action", {"action_id": "act_mcp_test_1", "reason": "test"})
    assert cancelled["ok"] is True
    assert cancelled["action"]["status"] == "cancelled"

    status2 = server.call_tool("get_action_status", {"action_id": "act_mcp_test_1"})
    assert status2["ok"] is True
    assert status2["action"]["status"] == "cancelled"
