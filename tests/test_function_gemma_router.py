"""FunctionGemma intent-router adapter (optional function-calling tier)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core.assistant import function_calling as fc
from app_core.assistant import nlu


def test_prompt_lists_closed_intents_and_tools():
    prompt = fc.build_prompt("find my guest Ahmed", history=[{"role": "user", "content": "hi"}])
    assert "Allowed intents:" in prompt
    assert "guest_search" in prompt
    assert "Available tools" in prompt
    assert "User message: find my guest Ahmed" in prompt
    assert "Recent conversation:" in prompt
    assert '"intent"' in prompt


def test_parse_response_validates_and_normalizes():
    assert fc.parse_response('{"intent": "guest_search", "confidence": 0.8, "slots": {"q": "a"}}') == {
        "intent": "guest_search",
        "confidence": 0.8,
        "slots": {"q": "a"},
    }
    fenced = fc.parse_response('text ```json\n{"intent": "guest_search", "confidence": 5}\n``` more')
    assert fenced is not None and fenced["confidence"] == 0.99  # clamped
    assert fc.parse_response('{"intent": "not_a_real_intent"}') is None
    assert fc.parse_response("no json here") is None
    assert fc.parse_response("") is None
    assert fc.parse_response('{"name": "guest_search"}')["intent"] == "guest_search"


def test_resolve_model_path_env_wins(tmp_path, monkeypatch):
    model = tmp_path / "functiongemma.gguf"
    model.write_bytes(b"x")
    monkeypatch.setenv("ASSISTANT_FUNCTION_GEMMA_PATH", str(model))
    assert fc.resolve_model_path() == str(model)
    assert fc.available() is True
    monkeypatch.setenv("ASSISTANT_NLU", "setfit")
    assert fc.available() is False  # backend not selected


def test_resolve_model_path_catalog_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("ASSISTANT_FUNCTION_GEMMA_PATH", raising=False)
    model = tmp_path / "catalog.gguf"
    model.write_bytes(b"x")
    from app_core.assistant import model_ops

    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "functiongemma", "installed": True, "path": str(model)}])
    assert fc.resolve_model_path() == str(model)


class _FakeLLM:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def __call__(self, prompt, **kwargs):
        self.calls += 1
        assert "Allowed intents:" in prompt
        return {"choices": [{"text": self.text}]}


def test_route_intent_with_fake_model(monkeypatch):
    fake = _FakeLLM('{"intent": "guest_search", "confidence": 0.9}')
    monkeypatch.setattr(fc, "_get_llm", lambda: fake)
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    result = fc.route_intent("find Ahmed")
    assert result["intent"] == "guest_search"
    assert result["router"] == "functiongemma"
    assert fake.calls == 1

    monkeypatch.setenv("ASSISTANT_NLU", "sklearn")
    assert fc.route_intent("find Ahmed") is None


def test_route_intent_handles_bad_model_output(monkeypatch):
    monkeypatch.setattr(fc, "_get_llm", lambda: _FakeLLM("not json"))
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    assert fc.route_intent("find Ahmed") is None


def test_route_intent_never_raises_on_model_error(monkeypatch):
    def boom(prompt, **kwargs):
        raise RuntimeError("model crashed")

    monkeypatch.setattr(fc, "_get_llm", lambda: boom)
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    assert fc.route_intent("find Ahmed") is None


def test_classify_intent_uses_functiongemma_result(monkeypatch):
    monkeypatch.setattr(nlu, "_smart_mode_enabled", lambda: True)
    monkeypatch.setattr(fc, "route_intent", lambda text, history=None: {"intent": "guest_search", "confidence": 0.9, "slots": {}, "router": "functiongemma"})
    monkeypatch.setattr(nlu.feedback_mod, "_predict_intent_ml", lambda text: None)
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)
    result = nlu.classify_intent("blorp flim flam")
    assert result["intent"] == "guest_search"
    assert result["router"] == "functiongemma"


def test_classify_intent_setfit_wins_when_stronger(monkeypatch):
    monkeypatch.setattr(nlu, "_smart_mode_enabled", lambda: True)
    monkeypatch.setattr(fc, "route_intent", lambda text, history=None: {"intent": "guest_search", "confidence": 0.55, "slots": {}, "router": "functiongemma"})
    monkeypatch.setattr(
        nlu.feedback_mod, "_predict_intent_ml", lambda text: {"intent": "reservation_search", "confidence": 0.9, "router": "setfit"}
    )
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)
    result = nlu.classify_intent("blorp flim flam")
    assert result["intent"] == "reservation_search"
    assert result["router"] == "setfit"


# ── Native FunctionGemma output + HTTP backend ─────────────────────────


def test_parse_function_call_native_format():
    raw = "<start_function_call>call:search_guests{query:<escape>Ahmed<escape>}"
    assert fc.parse_function_call(raw) == {"tool": "search_guests", "arguments": {"query": "Ahmed"}}
    closed = "<start_function_call>call:get_expiring_batches{within_days:7}<end_function_call>"
    assert fc.parse_function_call(closed) == {
        "tool": "get_expiring_batches",
        "arguments": {"within_days": "7"},
    }
    multi = "<start_function_call>call:search_reservations{query:<escape>Sara<escape>,status:Reserved}<end_function_call>"
    assert fc.parse_function_call(multi) == {
        "tool": "search_reservations",
        "arguments": {"query": "Sara", "status": "Reserved"},
    }
    assert fc.parse_function_call("plain prose") is None


def test_route_intent_maps_native_call_via_http(monkeypatch):
    monkeypatch.setenv("ASSISTANT_FUNCTION_GEMMA_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    monkeypatch.setattr(
        fc, "_call_http", lambda message, history=None: "<start_function_call>call:search_guests{query:<escape>Ahmed<escape>}"
    )
    result = fc.route_intent("find my guest Ahmed")
    assert result["intent"] == "guest_search"
    assert result["tool"] == "search_guests"
    assert result["slots"] == {"query": "Ahmed"}
    assert result["router"] == "functiongemma"


def test_route_intent_ignores_unmapped_tool(monkeypatch):
    monkeypatch.setenv("ASSISTANT_FUNCTION_GEMMA_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    monkeypatch.setattr(fc, "_call_http", lambda message, history=None: "<start_function_call>call:not_a_tool{}")
    assert fc.route_intent("do something") is None


def test_route_intent_http_errors_fall_back(monkeypatch):
    monkeypatch.setenv("ASSISTANT_FUNCTION_GEMMA_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("ASSISTANT_NLU", "auto")

    def boom(message, history=None):
        raise OSError("connection refused")

    monkeypatch.setattr(fc, "_call_http", boom)
    assert fc.route_intent("find Ahmed") is None


def test_export_tool_schemas_prioritizes_routing_tools(monkeypatch):
    schemas = fc.export_tool_schemas(limit=5)
    names = [s["function"]["name"] for s in schemas]
    assert names[:2] == ["search_guests", "search_reservations"]
    assert len(schemas) == 5


def test_available_with_http_endpoint(monkeypatch):
    monkeypatch.delenv("ASSISTANT_FUNCTION_GEMMA_PATH", raising=False)
    monkeypatch.setenv("ASSISTANT_FUNCTION_GEMMA_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    assert fc.available() is True
    monkeypatch.setenv("ASSISTANT_NLU", "setfit")
    assert fc.available() is False
