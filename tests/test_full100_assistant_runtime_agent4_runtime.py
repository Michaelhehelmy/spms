from __future__ import annotations

import json
from types import SimpleNamespace

import app_core.assistant.runtime as runtime


def _base_config(**overrides):
    cfg = {
        "enabled": False,
        "smart_enabled": False,
        "provider": "auto",
        "response_mode": "core",
        "bundle_id": "spms_default",
        "bundle_name": "SPMS Default",
        "local_model_path": "",
        "local_n_ctx": 2048,
        "local_available": False,
        "external": False,
    }
    cfg.update(overrides)
    return cfg


def test_grounding_context_playbooks_exception_is_swallowed(monkeypatch):
    """Covers runtime.py 117-118 (playbooks block except)."""

    class BadData(dict):
        def get(self, k, d=None):
            if k == "playbooks":
                raise RuntimeError("boom")
            return super().get(k, d)

    brain = SimpleNamespace(
        agent={"name": "Mgr", "character": "calm"},
        boundaries=["b1"],
        data=BadData(),
        tools=lambda enabled_only=True: [],
    )
    monkeypatch.setattr(runtime, "load_brain", lambda: brain)
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: {"results": []})

    ctx = runtime._assistant_grounding_context("occupancy today", intent="occupancy")
    assert "Assistant: Mgr" in ctx
    assert "Relevant playbooks" not in ctx


def test_knowledge_grounded_answer_data_json_fallback(monkeypatch):
    """Covers runtime.py 266-267 (json.dumps fallback to str)."""
    # make brain/search_knowledge produce a strong knowledge hit
    brain = SimpleNamespace(agent={}, boundaries=[], data={}, tools=lambda enabled_only=True: [])
    monkeypatch.setattr(runtime, "load_brain", lambda: brain)
    monkeypatch.setattr(runtime, "_assistant_grounding_context", lambda *a, **k: "ctx")

    monkeypatch.setattr(
        runtime,
        "search_knowledge",
        lambda *a, **k: {
            "results": [
                {
                    "score": 0.9,
                    "entry": {"title": "Occupancy", "section": "ops", "source_path": "kb.md", "content": "Use occupancy report."},
                }
            ]
        },
    )

    captured = {}

    def fake_gen(prompt, max_tokens=450, temperature=0.1):
        captured["prompt"] = prompt
        return "grounded answer"

    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_local_llm_generate=fake_gen))

    circular = {}
    circular["self"] = circular
    core_result = {"ok": False, "answer": "", "data": circular, "tools_used": [], "needs_clarification": True}

    out = runtime._knowledge_grounded_llm_answer("occupancy?", core_result, config=_base_config(enabled=True), intent="occupancy")
    assert out == "grounded answer"
    # fallback used str() representation (circular dict) rather than raising
    assert "Grounded data (JSON):" in captured["prompt"]
    assert "{'self': {...}}" in captured["prompt"] or "self" in captured["prompt"]


def _patch_chat_basics(monkeypatch, *, config=None, core=None, cls=None, mem_ctx=None, ui_res=None):
    cfg = config or _base_config()
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: cfg, talking_rephrase=lambda *a, **k: None))
    monkeypatch.setattr(runtime, "_ui_guidance", lambda *a, **k: ui_res)
    monkeypatch.setattr(runtime, "extract_slots", lambda *a, **k: {})
    monkeypatch.setattr(runtime, "classify_intent", lambda *a, **k: cls or {"intent": "occupancy", "confidence": 0.9, "slots": {}, "router": "rules"})
    base_core = {"ok": True, "answer": "core ans", "data": {"v": 1}, "tools_used": ["t1"], "needs_clarification": False}
    if core:
        base_core.update(core)
    monkeypatch.setattr(runtime, "_execute_compound", lambda *a, **k: dict(base_core))
    monkeypatch.setattr(runtime, "_execute_single", lambda *a, **k: dict(base_core))
    # memory
    import app_core.assistant.memory as mem

    monkeypatch.setattr(mem, "load_for_chat", lambda **k: mem_ctx if mem_ctx is not None else {})
    monkeypatch.setattr(mem, "update_after_chat", lambda **k: None)
    # policy
    import app_core.assistant.policy as policy

    monkeypatch.setattr(policy, "evaluate", lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False})
    monkeypatch.setattr(policy, "log_decision", lambda *a, **k: None)
    # playbooks/business map
    import app_core.assistant.playbooks as pbs
    import app_core.assistant.business_map as bmap

    monkeypatch.setattr(pbs, "find_relevant", lambda **k: [])
    monkeypatch.setattr(bmap, "rank", lambda **k: [])
    # entitlements/mode/db touch: keep harmless
    import app_core.mode as mode_mod
    import app_core.entitlements as ent

    monkeypatch.setattr(mode_mod, "is_local", lambda: True)
    monkeypatch.setattr(ent, "check_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)
    return base_core


def test_chat_db_metering_exception_is_swallowed(monkeypatch):
    """Covers runtime.py 718-719 (entitlement check except) and db metering path resilience."""
    _patch_chat_basics(monkeypatch)

    import app_core.mode as mode_mod
    import app_core.db as db

    def boom_local():
        raise RuntimeError("mode broken")

    # entitlement block except (718-719)
    monkeypatch.setattr(mode_mod, "is_local", boom_local)

    # also make db transaction raise to exercise its own except path
    def boom_tx():
        raise RuntimeError("db down")

    monkeypatch.setattr(db, "transaction", boom_tx)

    res = runtime.chat("show occupancy")
    assert res["ok"] is True
    assert res["answer"] == "core ans"


def test_chat_memory_slots_merge_success(monkeypatch):
    """Covers runtime.py 780 (slots merge loop)."""
    _patch_chat_basics(monkeypatch, mem_ctx={"slots": {"guest_id": 55, "room": "101"}})
    res = runtime.chat("show occupancy")
    assert res["ok"] is True
    # merged defaults should be present
    assert res["slots"].get("guest_id") == 55
    assert res["slots"].get("room") == "101"


def test_chat_memory_slots_merge_exception_falls_back(monkeypatch):
    """Covers runtime.py 779-782 (mem_ctx slots merge except)."""
    # slots value is not a dict with .items() producing expected pairs; make .items() raise
    class BadSlots:
        def items(self):
            raise RuntimeError("bad slots")

    _patch_chat_basics(monkeypatch, mem_ctx={"slots": BadSlots()})

    res = runtime.chat("show occupancy")
    assert res["ok"] is True
    # chat should continue despite memory merge failure
    assert res["intent"] == "occupancy"


def test_chat_memory_update_exception_is_swallowed(monkeypatch):
    """Covers runtime.py 850-851 (update_after_chat except)."""
    _patch_chat_basics(monkeypatch)

    import app_core.assistant.memory as mem

    def boom(**k):
        raise RuntimeError("persist fail")

    monkeypatch.setattr(mem, "update_after_chat", boom)

    res = runtime.chat("show occupancy")
    assert res["ok"] is True
    assert res["source"] in ("core_deterministic", "talking_local+core_deterministic")


def test_chat_resolved_guest_propagation_exception_is_swallowed(monkeypatch):
    """Covers runtime.py 901-902 (resolved_guest_id propagation except)."""

    class WeirdCore(dict):
        def setdefault(self, key, default=None):
            if key == "slots":
                raise RuntimeError("slots broken")
            return super().setdefault(key, default)

    cfg = _base_config(enabled=False, response_mode="core")
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: cfg, talking_rephrase=lambda *a, **k: None))
    monkeypatch.setattr(runtime, "_ui_guidance", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "extract_slots", lambda *a, **k: {})
    monkeypatch.setattr(runtime, "classify_intent", lambda *a, **k: {"intent": "guest_profile", "confidence": 0.9, "slots": {}, "router": "rules"})

    weird = WeirdCore({
        "ok": True,
        "answer": "core ans",
        "data": {"v": 1},
        "tools_used": ["t1"],
        "needs_clarification": False,
        "resolved_guest_id": 123,
    })
    monkeypatch.setattr(runtime, "_execute_compound", lambda *a, **k: weird)
    monkeypatch.setattr(runtime, "_execute_single", lambda *a, **k: weird)

    import app_core.assistant.memory as mem
    import app_core.assistant.policy as policy
    import app_core.assistant.playbooks as pbs
    import app_core.assistant.business_map as bmap
    import app_core.mode as mode_mod
    import app_core.entitlements as ent

    monkeypatch.setattr(mem, "load_for_chat", lambda **k: {})
    monkeypatch.setattr(mem, "update_after_chat", lambda **k: None)
    monkeypatch.setattr(policy, "evaluate", lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False})
    monkeypatch.setattr(policy, "log_decision", lambda *a, **k: None)
    monkeypatch.setattr(pbs, "find_relevant", lambda **k: [])
    monkeypatch.setattr(bmap, "rank", lambda **k: [])
    monkeypatch.setattr(mode_mod, "is_local", lambda: True)
    monkeypatch.setattr(ent, "check_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)

    res = runtime.chat("show guest")
    # should not raise; propagation failure is swallowed
    assert res["ok"] is True
    assert res["resolved_guest_id"] == 123
