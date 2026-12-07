from __future__ import annotations

import pytest

from app_core.assistant.executor import _call_registered_tool
from app_core.mcp_server import _register_mcp_tool
from app_core.signature_compat import accepts_keyword, has_keyword_parameter


def test_assistant_registered_tools_use_explicit_arity_without_retry():
    legacy_calls: list[dict] = []

    def legacy_args_only(args=None):
        legacy_calls.append(dict(args or {}))
        return {"ok": True}

    assert _call_registered_tool(legacy_args_only, {"x": 1}, {"ctx": True}) == {"ok": True}
    assert legacy_calls == [{"x": 1}]

    canonical_calls: list[tuple[dict, dict]] = []

    def canonical_args_ctx(args=None, ctx=None):
        canonical_calls.append((dict(args or {}), dict(ctx or {})))
        return {"ok": True}

    assert _call_registered_tool(canonical_args_ctx, {"x": 1}, {"ctx": True}) == {"ok": True}
    assert canonical_calls == [({"x": 1}, {"ctx": True})]


def test_assistant_registered_tool_internal_typeerror_is_not_retried():
    calls: list[dict] = []

    def broken(args=None):
        calls.append(dict(args or {}))
        raise TypeError("internal TypeError, not a signature mismatch")

    with pytest.raises(TypeError, match="internal TypeError"):
        _call_registered_tool(broken, {"x": 1}, {})
    assert len(calls) == 1


def test_web_assistant_chat_legacy_signature_adapter_and_internal_typeerror(monkeypatch):
    import ui.web.routes.assistant as assistant_route

    calls: list[dict] = []

    def legacy_chat(message, history=None):
        calls.append({"message": message, "history": history})
        return "ok"

    monkeypatch.setattr(assistant_route.assistant, "chat", legacy_chat)
    assert assistant_route._call_assistant_chat("hello", [], {"page": "x"}) == "ok"
    assert calls == [{"message": "hello", "history": []}]

    calls.clear()

    def broken_chat(message, history=None, ui_context=None):
        calls.append({"message": message, "history": history, "ui_context": ui_context})
        raise TypeError("internal TypeError")

    monkeypatch.setattr(assistant_route.assistant, "chat", broken_chat)
    with pytest.raises(TypeError, match="internal TypeError"):
        assistant_route._call_assistant_chat("hello", [], {"page": "x"})
    assert len(calls) == 1
    assert calls[0]["ui_context"] == {"page": "x"}


def test_web_execute_pending_action_explicit_legacy_adapter_and_internal_typeerror(monkeypatch):
    import ui.web.routes.assistant as assistant_route

    calls: list[dict] = []

    def legacy_execute(action, request=None, password=None, proof=None):
        calls.append({"action": action, "request": request, "password": password, "proof": proof})
        return {"ok": True}

    monkeypatch.setattr(assistant_route, "execute_pending_action", legacy_execute)
    request = object()
    result = assistant_route._call_execute_pending_action(
        {"id": "a1"}, request=request, proof="secret", ui_context={"source": "test"}
    )
    assert result == {"ok": True}
    assert calls == [{"action": {"id": "a1"}, "request": request, "password": "secret", "proof": "secret"}]

    calls.clear()

    def broken_execute(pending=None, **kwargs):
        calls.append({"pending": pending, **kwargs})
        raise TypeError("internal TypeError")

    monkeypatch.setattr(assistant_route, "execute_pending_action", broken_execute)
    with pytest.raises(TypeError, match="internal TypeError"):
        assistant_route._call_execute_pending_action(
            {"id": "a1"}, request=request, proof="secret", ui_context={"source": "test"}
        )
    assert len(calls) == 1


def test_mcp_canonical_legacy_and_internal_typeerror_registration():
    class CanonicalMCP:
        def __init__(self):
            self.registered = []

        def tool(self, *, name=None, description=None):
            def register(fn):
                self.registered.append((name, description, fn))
                return fn

            return register

    mcp = CanonicalMCP()

    def handler(arguments=None):
        return {"ok": True}

    assert _register_mcp_tool(mcp, "probe", "Probe tool", handler) is True
    assert len(mcp.registered) == 1
    assert mcp.registered[0][0:2] == ("probe", "Probe tool")

    class LegacyAddToolMCP:
        def __init__(self):
            self.registered = []

        def add_tool(self, fn, name=None, description=None):
            self.registered.append((fn, name, description))

    legacy = LegacyAddToolMCP()
    assert _register_mcp_tool(legacy, "probe", "Probe tool", handler) is True
    assert legacy.registered == [(handler, "probe", "Probe tool")]

    class BrokenMCP:
        def __init__(self):
            self.factory_calls = 0
            self.registration_calls = 0
            self.add_tool_calls = 0

        def tool(self, *, name=None, description=None):
            self.factory_calls += 1

            def register(fn):
                self.registration_calls += 1
                raise TypeError("internal TypeError")

            return register

        def add_tool(self, fn, name=None, description=None):
            self.add_tool_calls += 1

    broken = BrokenMCP()
    with pytest.raises(TypeError, match="internal TypeError"):
        _register_mcp_tool(broken, "probe", "Probe tool", handler)
    assert broken.factory_calls == 1
    assert broken.registration_calls == 1
    assert broken.add_tool_calls == 0


def test_cli_execute_action_does_not_retry_internal_typeerror(monkeypatch):
    import app_core.commands as commands

    calls: list[dict] = []

    def broken_handler(raw, ctx):
        calls.append(dict(raw))
        raise TypeError("internal TypeError")

    monkeypatch.setitem(
        commands._ACTIONS,
        "probe_typeerror_no_retry",
        commands.ActionSpec(name="probe_typeerror_no_retry", handler=broken_handler, read_only=True),
    )
    outcome = commands.execute_action("probe_typeerror_no_retry", {"x": 1}, commands.ActionContext(source="cli"))
    assert outcome.ok is False
    assert "internal TypeError" in str(outcome.error)
    assert calls == [{"x": 1}]


def test_cli_sft_config_explicit_signature_adapters():
    from scripts.train_assistant_llm import _make_sft_config

    class LegacySFT:
        def __init__(self, output_dir, max_seq_length=None):
            self.output_dir = output_dir
            self.max_seq_length = max_seq_length

    legacy = _make_sft_config(LegacySFT, {"output_dir": "x", "max_seq_length": 1024})
    assert legacy.max_seq_length == 1024

    class RenamedSFT:
        def __init__(self, output_dir, max_length=None):
            self.output_dir = output_dir
            self.max_length = max_length

    renamed = _make_sft_config(RenamedSFT, {"output_dir": "x", "max_seq_length": 1024})
    assert renamed.max_length == 1024
    assert not hasattr(renamed, "max_seq_length")

    class NoMaxLengthSFT:
        def __init__(self, output_dir):
            self.output_dir = output_dir

    no_max = _make_sft_config(NoMaxLengthSFT, {"output_dir": "x", "max_seq_length": 1024})
    assert no_max.output_dir == "x"

    class BrokenSFT:
        calls = 0

        def __init__(self, output_dir, max_seq_length=None):
            type(self).calls += 1
            raise TypeError("internal TypeError")

    with pytest.raises(TypeError, match="internal TypeError"):
        _make_sft_config(BrokenSFT, {"output_dir": "x", "max_seq_length": 1024})
    assert BrokenSFT.calls == 1


def test_signature_helpers_require_explicit_keyword_shape():
    def fn(a, *, b=None, **kwargs):
        return a, b, kwargs

    assert has_keyword_parameter(fn, "b") is True
    assert has_keyword_parameter(fn, "c") is False
    assert accepts_keyword(fn, "c") is True  # accepted through **kwargs
    assert accepts_keyword(fn, "b") is True
