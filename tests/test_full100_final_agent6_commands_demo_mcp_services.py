from __future__ import annotations

import importlib
import runpy
import sys
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app_core import commands as c
from app_core import demo, mcp_server


def test_resolve_barcode_non_mapping_falls_through(monkeypatch):
    # covers commands.py line 287 (final return None when resolved is not a Mapping)
    monkeypatch.setattr(c.services, "resolve_barcode", lambda value: 12345)
    assert c._resolve_barcode("ABC") is None


def test_unlock_satisfied_session_unlocked(monkeypatch):
    # covers commands.py line 1164 (_session_unlocked() True path)
    provider = type(
        "P",
        (),
        {
            "verify_password": staticmethod(lambda p: False),
            "is_session_unlocked": staticmethod(lambda: True),
        },
    )()
    token = c._SERVICE_PROVIDER.set(provider)
    try:
        ctx = c.ActionContext(confirmed=False, unlocked=False, actor="user")
        assert c._unlock_satisfied(ctx, {}) is True
    finally:
        c._SERVICE_PROVIDER.reset(token)


def test_reset_demo_db_outer_import_failure_still_copies(monkeypatch, tmp_path):
    # covers demo.py lines 154,156 (outer except when db import fails)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "hms.db"
    db_path.write_text("old", encoding="utf-8")
    seed = tmp_path / "seed.db"
    seed.write_text("new-seed", encoding="utf-8")

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo.paths, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(demo.paths, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(demo.paths, "DB_PATH", str(db_path))
    # force `from . import db as dbmod` inside reset_demo_db to fail
    monkeypatch.setitem(sys.modules, "app_core.db", None)

    res = demo.reset_demo_db(seed_db_path=str(seed))
    assert res["ok"] is True
    assert db_path.read_text(encoding="utf-8") == "new-seed"


def test_mcp_http_call_tool_bad_json_body(monkeypatch):
    # covers mcp_server.py request.json() parse failure -> body={}
    # (HTTP auth is now mandatory: P0-12)
    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "test-mcp-token")
    server = mcp_server.MCPServer()
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router(server=server))
    client = TestClient(app)

    res = client.post(
        "/mcp/tools/mcp_status/call",
        content="not-json{{{",
        headers={"content-type": "application/json", "X-MCP-Token": "test-mcp-token"},
    )
    assert res.status_code == 200
    body = res.json()
    assert isinstance(body, dict)
    # mcp_status should still return a valid status payload
    assert body.get("ok") is True or "writes_enabled" in body


def test_mcp_server_main_guard(monkeypatch):
    # covers mcp_server.py line 541 (if __name__ == "__main__": raise SystemExit(main()))
    monkeypatch.setattr(sys, "argv", ["mcp_server.py", "--list-tools"])
    with pytest.raises(SystemExit) as ei:
        runpy.run_path("src/app_core/mcp_server.py", run_name="__main__")
    assert ei.value.code == 0


def test_services_facade_print_raw_alias_and_exception_branch(monkeypatch):
    # covers services/__init__.py lines 60,63,64
    import app_core.services as svc

    real_monolith = sys.modules["app_core.services._monolith"]
    required_names = [
        "SETTINGS_CATALOG",
        "ANALYTICS_EXPORT_DIR",
        "EXPORT_SCHEMA_VERSION",
        "ANALYTICS_PRESETS",
        "SEED_CONFIG_FORMAT",
        "SEED_CONFIG_VERSION",
        "_session",
        "_lang",
    ]

    def _make_fake():
        fake = types.ModuleType("app_core.services._monolith")
        for name in required_names:
            if hasattr(real_monolith, name):
                setattr(fake, name, getattr(real_monolith, name))
        # keep star-import small and safe
        fake.__all__ = [name for name in required_names if hasattr(fake, name)]
        return fake

    # Case 1: hit line 60 by providing a _print_raw attribute on a fake monolith.
    # Use __getattr__ so vars() doesn't expose it (vars() copy would mask the alias block).
    class RawMonolith(types.ModuleType):
        def __getattr__(self, item):
            if item == "_print_raw":
                return lambda *a, **k: "printed"
            raise AttributeError(item)

    fake = RawMonolith("app_core.services._monolith")
    for name in required_names:
        if hasattr(real_monolith, name):
            setattr(fake, name, getattr(real_monolith, name))
    fake.__all__ = [name for name in required_names if hasattr(fake, name)]

    monkeypatch.setitem(sys.modules, "app_core.services._monolith", fake)
    monkeypatch.setattr(sys.modules["app_core.services"], "_monolith", fake, raising=False)
    svc.__dict__.pop("_print_raw", None)
    reloaded = importlib.reload(svc)
    try:
        assert reloaded._print_raw() == "printed"
    finally:
        monkeypatch.setattr(sys.modules["app_core.services"], "_monolith", real_monolith, raising=False)
        monkeypatch.setitem(sys.modules, "app_core.services._monolith", real_monolith)
        importlib.reload(sys.modules["app_core.services"])

    # Case 2: hit lines 63-64 by making alias setup raise.
    class BoomMonolith(types.ModuleType):
        def __init__(self, name):
            super().__init__(name)
            self._net_types_calls = 0

        def __getattr__(self, item):
            if item == "net_types":
                self._net_types_calls += 1
                # 1st access (hasattr) succeeds, 2nd (getattr in assignment) raises.
                if self._net_types_calls >= 2:
                    raise RuntimeError("boom")
                return "NET"
            raise AttributeError(item)

    boom = BoomMonolith("app_core.services._monolith")
    for name in required_names:
        if hasattr(real_monolith, name):
            setattr(boom, name, getattr(real_monolith, name))
    boom.__all__ = [name for name in required_names if hasattr(boom, name)]

    monkeypatch.setitem(sys.modules, "app_core.services._monolith", boom)
    monkeypatch.setattr(sys.modules["app_core.services"], "_monolith", boom, raising=False)
    svc2 = sys.modules["app_core.services"]
    svc2.__dict__.pop("net_types", None)
    reloaded2 = importlib.reload(svc2)
    try:
        # module should still import successfully despite the alias exception
        assert hasattr(reloaded2, "SETTINGS_CATALOG")
    finally:
        monkeypatch.setattr(sys.modules["app_core.services"], "_monolith", real_monolith, raising=False)
        monkeypatch.setitem(sys.modules, "app_core.services._monolith", real_monolith)
        importlib.reload(sys.modules["app_core.services"])
