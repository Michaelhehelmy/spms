from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import fastapi
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app_core import mcp_server


def _make_client():
    srv = mcp_server.MCPServer()
    router = mcp_server.create_fastapi_router(server=srv, prefix="")
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), srv


def test_http_call_tool_invalid_json_falls_back_to_empty_body(monkeypatch):
    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "agent5-secret")
    client, _srv = _make_client()

    # /status is a no-arg tool; invalid JSON should be treated as empty args.
    # P0-12: HTTP token is required.
    resp = client.post(
        "/tools/mcp_status/call",
        content="{not-json",
        headers={
            "content-type": "application/json",
            "Authorization": "Bearer agent5-secret",
        },
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    assert "tool" in payload
    assert payload["tool"] == "mcp_status"


def test_http_call_tool_unknown_tool_returns_404(monkeypatch):
    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "agent5-secret")
    client, _srv = _make_client()

    # P0-12: HTTP token is required.
    resp = client.post(
        "/tools/no_such_tool/call",
        json={"arguments": {}},
        headers={"Authorization": "Bearer agent5-secret"},
    )

    assert resp.status_code == 404
    detail = resp.json()["detail"]
    assert detail["ok"] is False
    assert detail["error"] == "unknown_tool"
    assert detail["tool"] == "no_such_tool"


def test_module_main_entrypoint_lists_tools():
    env = os.environ.copy()
    env.pop("E2E_DEMO", None)
    env["PM_WEB_SECRET_KEY"] = "test-secret"
    # Ensure src is importable when running as module from repo root.
    env["PYTHONPATH"] = "src" + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )

    proc = subprocess.run(
        [sys.executable, "-m", "app_core.mcp_server", "--list-tools"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, list)
    names = {t["name"] for t in payload}
    assert "mcp_status" in names
