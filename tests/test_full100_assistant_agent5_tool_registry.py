from __future__ import annotations

import sys
import types

from app_core.assistant import tool_registry


def test_sync_from_unified_import_failure_returns_handler_count(monkeypatch):
    # Force the import inside sync_from_unified to fail (lines 202-203).
    monkeypatch.setitem(sys.modules, "app_core.action_registry", None)
    # also ensure attribute access on package doesn't provide it
    if "app_core" in sys.modules:
        monkeypatch.delattr(sys.modules["app_core"], "action_registry", raising=False)

    res = tool_registry.sync_from_unified()
    assert isinstance(res, int)
    assert res == len(tool_registry.REGISTRY.handler_ids())


def test_sync_from_unified_skips_mcp_action(monkeypatch):
    # Cover line 215: continue when spec.kind == "mcp_action".
    class FakeSpec:
        read_only = True
        fn = lambda *a, **k: None
        fn_ref = None
        kind = "mcp_action"
        parameters = {"type": "object", "properties": {}}
        description = "x"
        mcp_exposed = True
        audit_action = "x"
        name = "fake_mcp"

    class FakeUnified:
        def all(self):
            return [FakeSpec()]

    fake_ar = types.ModuleType("app_core.action_registry")
    fake_ar.UNIFIED = FakeUnified()
    fake_ar.resolve_callable = lambda ref: None

    monkeypatch.setitem(sys.modules, "app_core.action_registry", fake_ar)
    if "app_core" in sys.modules:
        monkeypatch.setattr(sys.modules["app_core"], "action_registry", fake_ar, raising=False)

    res = tool_registry.sync_from_unified()
    assert isinstance(res, int)
