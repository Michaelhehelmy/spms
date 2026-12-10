from __future__ import annotations

from app_core.assistant import executor
from app_core.assistant.tool_registry import REGISTRY


def test_ensure_registry_sync_exception_then_fallback_exception(monkeypatch):
    # Force entry into _ensure_registry
    monkeypatch.setattr(REGISTRY, "handler_ids", lambda: [])

    def boom_sync():
        raise RuntimeError("sync boom")

    # First try: sync_from_unified raises -> lines 32-33
    monkeypatch.setattr("app_core.assistant.tool_registry.sync_from_unified", boom_sync)

    # Second try: register_tools_dict raises -> lines 38-39
    def boom_register(*args, **kwargs):
        raise RuntimeError("register boom")

    monkeypatch.setattr(executor, "register_tools_dict", boom_register)

    # Should not raise; both exceptions are swallowed/logged
    executor._ensure_registry()


def test_ensure_registry_sync_false_then_register_raises(monkeypatch):
    # Covers 38-39 specifically via sync returning False path
    monkeypatch.setattr(REGISTRY, "handler_ids", lambda: [])
    monkeypatch.setattr("app_core.assistant.tool_registry.sync_from_unified", lambda: False)

    def boom_register(*args, **kwargs):
        raise RuntimeError("register boom")

    monkeypatch.setattr(executor, "register_tools_dict", boom_register)
    executor._ensure_registry()


def test_validate_args_basic_integer_bool_and_type_errors():
    # Covers integer/bool guard (line 108-111 path) and general type mismatch.
    schema = {
        "required": ["count"],
        "properties": {
            "count": {"type": "integer"},
            "name": {"type": "string"},
        },
    }
    errs = executor._validate_args_basic(schema, {"count": True, "name": 123})
    assert "arg count must be integer" in errs
    assert "arg name must be string" in errs

    errs2 = executor._validate_args_basic(schema, {"name": "ok"})
    assert "missing required arg: count" in errs2
