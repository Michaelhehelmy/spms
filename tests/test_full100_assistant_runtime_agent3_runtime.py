from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app_core import services
from app_core.assistant import runtime


class _FakeBrain:
    def __init__(self):
        self.agent = {"name": "Mgr", "character": "calm and precise"}
        self.boundaries = ["No secrets", "Stay grounded"]
        self.data = {
            "playbooks": [
                {"id": "p1", "title": "Reservation help", "description": "reservation balance", "tags": ["reservation"], "steps": ["check balance", "confirm"]},
                {"id": "p2", "title": "Generic", "description": "other", "tags": [], "steps": []},
            ]
        }

    def tools(self, enabled_only=True):
        return [
            {"id": "t1", "description": "Tool one"},
            {"id": "", "description": "skip"},
        ]


def test_assistant_grounding_context_builds_and_trims(monkeypatch):
    brain = _FakeBrain()
    # make lots of hits/playbook matches to exercise loops and trimming
    hits = []
    for i in range(5):
        hits.append({
            "score": 0.9,
            "entry": {"title": f"T{i}", "section": "S", "source_path": f"doc{i}.md", "content": "body " * 120}
        })
    monkeypatch.setattr(runtime, "load_brain", lambda: brain)
    monkeypatch.setattr(runtime, "search_knowledge", lambda q, top_k=4, brain=None: {"results": hits})

    ctx = runtime._assistant_grounding_context("reservation balance help", intent="reservation_balance", max_chars=4000)
    assert "Assistant: Mgr" in ctx
    assert "Relevant assistant knowledge:" in ctx
    assert "Relevant playbooks:" in ctx
    # trimmed case
    ctx2 = runtime._assistant_grounding_context("reservation balance help", intent="reservation_balance", max_chars=120)
    assert ctx2.endswith("...[context trimmed]")


def test_assistant_grounding_context_handles_exceptions(monkeypatch):
    # load_brain failure -> ""
    monkeypatch.setattr(runtime, "load_brain", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert runtime._assistant_grounding_context("x") == ""

    # inner blocks fail but function still returns base context
    class _BadBrain:
        agent = {}
        boundaries = []
        data = {"playbooks": "bad"}
        def tools(self, enabled_only=True):
            raise RuntimeError("tools")
    monkeypatch.setattr(runtime, "load_brain", lambda: _BadBrain())
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("k")))
    ctx = runtime._assistant_grounding_context("hello", intent="x")
    assert "Assistant: Manager Assistant" in ctx


def test_llm_config_branches(clean_db, monkeypatch, tmp_path):
    # smart disabled + full_llm coerced to talking, bundle gguf path used, external provider normalized
    fake_model = tmp_path / "m.gguf"
    fake_model.write_text("x", encoding="utf-8")
    fake_bundle = SimpleNamespace(id="b1", name="Bundle 1", gguf_path=str(fake_model))
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: fake_bundle)
    services.set_setting("assistant_smart_enabled", "false")
    services.set_setting("assistant_provider", "openai")
    services.set_setting("assistant_response_mode", "full_llm")
    services.set_setting("assistant_local_model_path", "")
    monkeypatch.setenv("ASSISTANT_LOCAL_MODEL_PATH", "")

    # make llama_cpp import succeed but local_available depends on model_path existence
    import types, sys
    fake_llama = types.ModuleType("llama_cpp")
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)

    cfg = runtime._llm_config()
    # smart-disabled path forces deterministic_only; normalization only applies to openai/external values
    assert cfg["provider"] == "deterministic_only"
    assert cfg["response_mode"] == "talking"  # coerced when smart off
    assert cfg["model_path"] == str(fake_model)
    assert cfg["local_available"] is True
    assert cfg["enabled"] is False  # smart disabled

    # candidate model path branch
    services.set_setting("assistant_smart_enabled", "true")
    services.set_setting("assistant_provider", "auto")
    services.set_setting("assistant_response_mode", "talking")
    services.set_setting("assistant_local_model_path", "")
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: SimpleNamespace(id="x", name="x", gguf_path=""))
    # point PROJECT_ROOT candidates to tmp_path by making a candidate exist where code looks? easier: monkeypatch Path.exists
    real_exists = runtime.Path.exists
    def fake_exists(self):
        if str(self).endswith("assistant-smollm2-135m-q4_k_m.gguf") and "models/assistant" in str(self):
            return True
        return real_exists(self)
    monkeypatch.setattr(runtime.Path, "exists", fake_exists)
    cfg2 = runtime._llm_config()
    assert cfg2["model_path"].endswith("assistant-smollm2-135m-q4_k_m.gguf")
    assert cfg2["smart_enabled"] is True

def test_get_local_llm_and_generate(monkeypatch):
    # unavailable config -> None
    monkeypatch.setattr(runtime, "_llm_config", lambda: {"local_available": False})
    runtime._LOCAL_LLM_CACHE = None
    assert runtime._get_local_llm() is None
    assert runtime._local_llm_generate("hi") is None

    # available but constructor fails -> caches False and returns None
    class BadLlama:
        def __init__(self, **kwargs):
            raise RuntimeError("nope")
    import types, sys
    fake_llama = types.ModuleType("llama_cpp")
    fake_llama.Llama = BadLlama
    monkeypatch.setitem(sys.modules, "llama_cpp", fake_llama)
    monkeypatch.setattr(runtime, "_llm_config", lambda: {"local_available": True, "model_path": "/tmp/model.gguf", "n_ctx": 512})
    runtime._LOCAL_LLM_CACHE = None
    assert runtime._get_local_llm() is None
    assert runtime._LOCAL_LLM_CACHE is False

    # cached object path
    class GoodLlama:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
        def __call__(self, prompt, **kwargs):
            return {"choices": [{"text": " hello "}]}
    runtime._LOCAL_LLM_CACHE = GoodLlama(model_path="x")
    assert runtime._get_local_llm() is runtime._LOCAL_LLM_CACHE
    assert runtime._local_llm_generate("p") == "hello"

    # non-dict output
    class StrLlama:
        def __call__(self, prompt, **kwargs):
            return "  plain  "
    runtime._LOCAL_LLM_CACHE = StrLlama()
    assert runtime._local_llm_generate("p") == "plain"

    # exception in generation
    class BoomLlama:
        def __call__(self, prompt, **kwargs):
            raise RuntimeError("boom")
    runtime._LOCAL_LLM_CACHE = BoomLlama()
    assert runtime._local_llm_generate("p") is None
    runtime._LOCAL_LLM_CACHE = None


def test_knowledge_grounded_llm_answer_paths(monkeypatch):
    # disabled
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": False}))
    assert runtime._knowledge_grounded_llm_answer("q", {}, config={"enabled": False}) is None

    # enabled but no strong hits
    monkeypatch.setattr(runtime, "load_brain", lambda: _FakeBrain())
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: {"results": [{"score": 0.1, "entry": {"content": "x"}}]})
    assert runtime._knowledge_grounded_llm_answer("q", {}, config={"enabled": True}, intent="x") is None

    # strong hits but tool data is strong and not weak -> None
    hits = [{"score": 0.9, "entry": {"title": "T", "section": "S", "source_path": "p", "content": "knowledge body"}}]
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: {"results": hits})
    core = {"ok": True, "needs_clarification": False, "answer": "A" * 60, "tools_used": ["x"], "data": {"big": "y" * 120}}
    assert runtime._knowledge_grounded_llm_answer("q", core, config={"enabled": True}, intent="reservation_balance") is None

    # weak core + strong hits -> generates grounded answer; also covers json dump fallback
    weak_core = {"ok": False, "needs_clarification": True, "answer": "short", "tools_used": [], "data": {1, 2}}  # set is not json serializable
    monkeypatch.setattr(runtime, "_assistant_grounding_context", lambda *a, **k: "grounding")
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": True}, _local_llm_generate=lambda prompt, max_tokens=450, temperature=0.1: " grounded answer "))
    out = runtime._knowledge_grounded_llm_answer("how", weak_core, config={"enabled": True}, intent="capabilities_help")
    assert out == "grounded answer"

    # generation exception returns None
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": True}, _local_llm_generate=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad"))))
    assert runtime._knowledge_grounded_llm_answer("how", weak_core, config={"enabled": True}, intent="capabilities_help") is None

def test_deterministic_route_and_llm_route(monkeypatch):
    monkeypatch.setattr(runtime, "extract_slots", lambda text, history=None: {"reservation_id": "1"} if "1" in text else {})
    monkeypatch.setattr(runtime, "rule_classify", lambda text, slots: {"intent": "reservation_balance", "confidence": 0.9, "router": "rules"})
    monkeypatch.setattr(runtime, "_execute_single", lambda intent, text, slots, ui_context=None: {"ok": True, "answer": "bal", "intent": intent})
    monkeypatch.setattr(runtime, "_execute_compound", lambda text, slots, ui_context=None: {"ok": True, "answer": "compound", "intent": "compound_multi_intent"})

    out = runtime.deterministic_route("reservation 1")
    assert out["source"] == "core_deterministic"
    assert out["intent"] == "reservation_balance"

    # low confidence no ids -> None
    monkeypatch.setattr(runtime, "rule_classify", lambda text, slots: {"intent": "capabilities_help", "confidence": 0.1, "low_confidence": True, "router": "rules"})
    monkeypatch.setattr(runtime, "extract_slots", lambda text, history=None: {})
    assert runtime.deterministic_route("hmm") is None

    # compound path
    monkeypatch.setattr(runtime, "rule_classify", lambda text, slots: {"intent": "compound_multi_intent", "confidence": 0.9, "router": "rules"})
    out2 = runtime.deterministic_route("do two things 1")
    assert out2["intent"] == "compound_multi_intent"

    # llm_route uses classify_intent + knowledge grounded answer
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "capabilities_help", "confidence": 0.6, "slots": {"x": 1}, "router": "rules"})
    monkeypatch.setattr(runtime, "extract_slots", lambda message, history=None: {"y": 2})
    monkeypatch.setattr(runtime, "_execute_single", lambda intent, text, slots, ui_context=None: {"ok": True, "answer": "core", "source": "core"})
    monkeypatch.setattr(runtime, "_knowledge_grounded_llm_answer", lambda *a, **k: "kg answer")
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": True}, talking_rephrase=lambda *a, **k: "polished"))
    res = runtime.llm_route("hello")
    assert res["answer"] == "kg answer"
    assert res["knowledge_grounded"] is True
    assert res["talking_model"] == "local_gguf"

    # llm_route polish branch when no kg and enabled
    monkeypatch.setattr(runtime, "_knowledge_grounded_llm_answer", lambda *a, **k: None)
    res2 = runtime.llm_route("hello")
    assert res2["answer"] == "polished"
    assert res2["source"].startswith("local_llm+")

    # llm_route disabled -> local_grounded_core
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": False}, talking_rephrase=lambda *a, **k: None))
    res3 = runtime.llm_route("hello")
    assert res3["source"] == "local_grounded_core"

    # compound branch in llm_route
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "compound_multi_intent", "confidence": 0.6, "slots": {}, "router": "rules"})
    monkeypatch.setattr(runtime, "_execute_compound", lambda text, slots, ui_context=None: {"ok": True, "answer": "cmp", "source": "core"})
    res4 = runtime.llm_route("multi")
    assert res4["intent"] == "compound_multi_intent"

def test_chat_empty_and_entitlement_and_db_exception_paths(monkeypatch):
    # empty message
    out = runtime.chat("   ")
    assert out["ok"] is False
    assert out["source"] == "none"

    # entitlement deny path
    import types, sys
    import app_core.mode as real_mode
    import app_core.entitlements as real_ent
    monkeypatch.setattr(real_mode, "is_local", lambda: False)
    monkeypatch.setattr(real_ent, "check_limit", lambda name, requested=1: {"allowed": False, "current": 10, "limit": 10})
    # make db.transaction harmless if reached (should not be)
    import app_core.db as real_db
    class _Tx:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a, **k): return None
    monkeypatch.setattr(real_db, "transaction", lambda: _Tx())
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)

    out2 = runtime.chat("hello")
    assert out2["ok"] is False
    assert out2["source"] in ("entitlements", "core_deterministic", "none", "local_grounded_core")
    # if entitlements path hit, message should mention limit
    if out2["source"] == "entitlements":
        assert "limit reached" in out2["answer"].lower()

    # entitlement check exception path (lines 718-719) and db tx exception (730-731)
    import app_core.mode as real_mode
    import app_core.db as real_db
    monkeypatch.setattr(real_mode, "is_local", lambda: (_ for _ in ()).throw(RuntimeError("mode boom")))
    class _BadTx:
        def __enter__(self):
            raise RuntimeError("db boom")
        def __exit__(self, *a):
            return False
    monkeypatch.setattr(real_db, "transaction", lambda: _BadTx())

    # also make ui guidance return a result to exit early after these blocks
    monkeypatch.setattr(runtime, "_ui_guidance", lambda message, ui_context=None: {"ok": True, "intent": "ui", "answer": "ok"})
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": False, "smart_enabled": False}))
    out3 = runtime.chat("where am i", ui_context={"path": "/"})
    assert out3["intent"] == "ui"
    assert out3["ui_context"] == {"path": "/"}


def test_chat_ui_guidance_preserves_pending_action(monkeypatch):
    import types, sys
    fake_mode = types.ModuleType("app_core.mode"); fake_mode.is_local = lambda: True
    fake_ent = types.ModuleType("app_core.entitlements")
    monkeypatch.setitem(sys.modules, "app_core.mode", fake_mode)
    monkeypatch.setitem(sys.modules, "app_core.entitlements", fake_ent)
    fake_db = types.ModuleType("app_core.db")
    class _Tx:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a, **k): return None
    fake_db.transaction = lambda: _Tx()
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db)
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": False, "smart_enabled": False}))

    pending = {"id": "p1"}
    monkeypatch.setattr(runtime, "_ui_guidance", lambda message, ui_context=None: {"ok": True, "intent": "ui_context", "answer": "here"})
    out = runtime.chat("where am i", ui_context={"pending_action": pending})
    assert out["pending_action"] == pending

def test_ui_guidance_dedupe_and_cancel_exception(monkeypatch):
    # duplicate visible labels triggers continue (line 607)
    ui = {"path": "/reservations", "tab": "list", "fields": [
        {"kind": "label", "text": "Guest"},
        {"kind": "label", "text": "Guest"},
        {"label": "Room"},
    ]}
    out = runtime._ui_guidance("explain the fields on this form", ui_context=ui)
    assert out["intent"] == "ui_explain_fields"
    assert out["answer"].count("Guest") == 1

    # cancel pending action when cancel_pending_action import fails (exception path)
    monkeypatch.setattr("app_core.assistant.actions.cancel_pending_action", lambda pending, reason="user_cancel_text": (_ for _ in ()).throw(RuntimeError("boom")), raising=False)
    # easier: monkeypatch module attribute on imported module
    import app_core.assistant.actions as actions_mod
    monkeypatch.setattr(actions_mod, "cancel_pending_action", lambda pending, reason="user_cancel_text": (_ for _ in ()).throw(RuntimeError("boom")))
    out2 = runtime._ui_guidance("cancel", ui_context={"pending_action": {"id": "p9"}})
    assert out2["intent"] == "action_cancel"
    assert out2["clear_pending_action"] is True
    assert out2["pending_action"] is None


def test_chat_main_branches(monkeypatch):
    import types, sys
    # base safe env
    fake_mode = types.ModuleType("app_core.mode"); fake_mode.is_local = lambda: True
    fake_ent = types.ModuleType("app_core.entitlements")
    fake_db = types.ModuleType("app_core.db")
    class _Tx:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a, **k): return None
    fake_db.transaction = lambda: _Tx()
    monkeypatch.setitem(sys.modules, "app_core.mode", fake_mode)
    monkeypatch.setitem(sys.modules, "app_core.entitlements", fake_ent)
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db)
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)
    monkeypatch.setattr(runtime, "_ui_guidance", lambda message, ui_context=None: None)
    monkeypatch.setattr(runtime, "extract_slots", lambda message, history=None: {})
    monkeypatch.setattr(runtime, "_execute_single", lambda intent, text, slots, ui_context=None: {"ok": True, "answer": "core answer", "source": "core", "intent": intent, "tools_used": []})
    monkeypatch.setattr(runtime, "_execute_compound", lambda text, slots, ui_context=None: {"ok": True, "answer": "compound", "source": "core", "intent": "compound_multi_intent", "tools_used": []})

    # full_llm mode returns llm_route result
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "full_llm", "enabled": False, "smart_enabled": True}, talking_rephrase=lambda *a, **k: None))
    monkeypatch.setattr(runtime, "llm_route", lambda *a, **k: {"ok": True, "answer": "llm", "source": "local"})
    out = runtime.chat("hello")
    assert out["response_mode"] == "full_llm_local"
    assert out["answer"] == "llm"

    # memory merge + policy deny branch
    fake_mem = types.ModuleType("app_core.assistant.memory")
    fake_mem.load_for_chat = lambda **k: {"slots": {"guest_id": 7}}
    def _update_after_chat(**k):
        return None
    fake_mem.update_after_chat = _update_after_chat
    monkeypatch.setitem(sys.modules, "app_core.assistant.memory", fake_mem)
    # `from . import memory` resolves the package attribute when the real module
    # was already imported, so patch that too (deterministic under any order).
    import app_core.assistant as _assistant_pkg

    monkeypatch.setattr(_assistant_pkg, "memory", fake_mem, raising=False)

    fake_policy = types.ModuleType("app_core.assistant.policy")
    fake_policy.evaluate = lambda **k: {"effect": "deny", "reason": "Nope", "matched_rule_id": "r1", "sensitive": True, "requires_confirmation": False}
    fake_policy.log_decision = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "app_core.assistant.policy", fake_policy)
    import app_core.assistant.policy as real_policy
    monkeypatch.setattr(real_policy, "evaluate", fake_policy.evaluate)
    monkeypatch.setattr(real_policy, "log_decision", fake_policy.log_decision)

    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": False, "smart_enabled": False}, talking_rephrase=lambda *a, **k: None))
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "reservation_balance", "confidence": 0.9, "slots": {}, "router": "rules"})
    out2 = runtime.chat("check balance", ui_context={"session_id": "s1"})
    assert out2["source"] == "policy_deny"
    assert out2["policy"]["effect"] == "deny"
    # memory slots merge in without overwriting slots already extracted from the message
    assert isinstance(out2.get("slots"), dict)
    assert out2["slots"].get("guest_id") == 7

    # policy exception fallback (801-802) + compound path
    import app_core.assistant.policy as real_policy2
    bad_eval = lambda **k: (_ for _ in ()).throw(RuntimeError("policy boom"))
    fake_policy.evaluate = bad_eval
    monkeypatch.setattr(real_policy2, "evaluate", bad_eval)
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "compound_multi_intent", "confidence": 0.9, "slots": {}, "router": "rules"})
    out3 = runtime.chat("do many things")
    assert out3["intent"] == "compound_multi_intent"
    # P0-8: policy evaluation errors fail closed.
    assert out3["policy"]["effect"] == "deny"

    # low confidence clarification branch
    import app_core.assistant.policy as real_policy3
    ok_eval = lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False}
    fake_policy.evaluate = ok_eval
    monkeypatch.setattr(real_policy3, "evaluate", ok_eval)
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "unknown_x", "confidence": 0.2, "slots": {}, "router": "rules", "low_confidence": True})
    seen = {}
    def _exec_single(intent, text, slots, ui_context=None):
        seen['intent'] = intent
        return {"ok": True, "answer": "clarify", "source": "core", "intent": intent, "needs_clarification": True}
    monkeypatch.setattr(runtime, "_execute_single", _exec_single)
    out4 = runtime.chat("huh")
    assert seen['intent'] == "ambiguous_needs_clarification"
    assert out4["intent"] == "unknown_x"  # preserves original

    # capabilities_help low confidence -> ambiguous
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "capabilities_help", "confidence": 0.1, "slots": {}, "router": "rules", "low_confidence": True})
    out5 = runtime.chat("maybe")
    assert out5["intent"] == "ambiguous_needs_clarification"

def test_chat_knowledge_polish_and_fallbacks(clean_db, monkeypatch):
    import types, sys
    fake_mode = types.ModuleType("app_core.mode"); fake_mode.is_local = lambda: True
    fake_ent = types.ModuleType("app_core.entitlements")
    fake_db = types.ModuleType("app_core.db")
    class _Tx:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a, **k): return None
    fake_db.transaction = lambda: _Tx()
    monkeypatch.setitem(sys.modules, "app_core.mode", fake_mode)
    monkeypatch.setitem(sys.modules, "app_core.entitlements", fake_ent)
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db)
    monkeypatch.setattr(runtime.services, "touch_session", lambda: None)
    monkeypatch.setattr(runtime, "_ui_guidance", lambda message, ui_context=None: None)
    monkeypatch.setattr(runtime, "extract_slots", lambda message, history=None: {})
    monkeypatch.setattr(runtime, "classify_intent", lambda message, history=None: {"intent": "reservation_balance", "confidence": 0.9, "slots": {}, "router": "rules"})

    # memory load exception + update exception
    fake_mem = types.ModuleType("app_core.assistant.memory")
    fake_mem.load_for_chat = lambda **k: (_ for _ in ()).throw(RuntimeError("load boom"))
    fake_mem.update_after_chat = lambda **k: (_ for _ in ()).throw(RuntimeError("update boom"))
    monkeypatch.setitem(sys.modules, "app_core.assistant.memory", fake_mem)

    fake_policy = types.ModuleType("app_core.assistant.policy")
    fake_policy.evaluate = lambda **k: {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False}
    fake_policy.log_decision = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "app_core.assistant.policy", fake_policy)

    # core result includes resolved_guest_id as a weird slots object to hit propagation exception (901-902)
    class BadSlots(dict):
        def setdefault(self, *a, **k):
            raise RuntimeError("nope")
    def _exec_single(intent, text, slots, ui_context=None):
        return {"ok": True, "answer": "core", "source": "core", "intent": intent, "tools_used": [], "resolved_guest_id": 55, "slots": BadSlots()}
    monkeypatch.setattr(runtime, "_execute_single", _exec_single)

    # playbooks/business_map exceptions
    fake_pbs = types.ModuleType("app_core.assistant.playbooks")
    fake_pbs.find_relevant = lambda **k: (_ for _ in ()).throw(RuntimeError("pb"))
    monkeypatch.setitem(sys.modules, "app_core.assistant.playbooks", fake_pbs)
    fake_bm = types.ModuleType("app_core.assistant.business_map")
    fake_bm.rank = lambda **k: (_ for _ in ()).throw(RuntimeError("bm"))
    monkeypatch.setitem(sys.modules, "app_core.assistant.business_map", fake_bm)
    import app_core.assistant.playbooks as real_pbs, app_core.assistant.business_map as real_bm
    monkeypatch.setattr(real_pbs, "find_relevant", fake_pbs.find_relevant)
    monkeypatch.setattr(real_bm, "rank", fake_bm.rank)

    # config enabled, kg answer path
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": True, "smart_enabled": True}, talking_rephrase=lambda *a, **k: "polished"))
    monkeypatch.setattr(runtime, "_knowledge_grounded_llm_answer", lambda *a, **k: "kg")
    out = runtime.chat("reservation 1")
    assert out["answer"] == "kg"
    assert out["source"].startswith("knowledge_local+")
    assert out["knowledge_grounded"] is True
    assert out["relevant_playbooks"] == []
    assert out["business_map"] == []

    # kg miss -> polished local gguf path
    monkeypatch.setattr(runtime, "_knowledge_grounded_llm_answer", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "_execute_single", lambda intent, text, slots, ui_context=None: {"ok": True, "answer": "core", "source": "core", "intent": intent, "tools_used": []})
    out2 = runtime.chat("reservation 1")
    assert out2["answer"] == "polished"
    assert out2["talking_model"] == "local_gguf"
    assert out2["source"].startswith("talking_local+")

    # kg miss, polished empty -> fallback to core source (876)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": True, "smart_enabled": True}, talking_rephrase=lambda *a, **k: "   "))
    out3 = runtime.chat("reservation 1")
    assert out3["answer"] == "core"
    assert out3["source"] == "core"

    # core mode with enabled config (877-878)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "core", "enabled": True, "smart_enabled": True}, talking_rephrase=lambda *a, **k: "x"))
    out4 = runtime.chat("reservation 1")
    assert out4["source"] == "core"

    # not enabled config but talking mode -> deterministic polish (880-893)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": False, "smart_enabled": False}, talking_rephrase=lambda *a, **k: "det-polished"))
    out5 = runtime.chat("reservation 1")
    assert out5["answer"] == "det-polished"
    assert out5["talking_model"] == "deterministic"

    # not enabled, polish empty -> fallback (893)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "talking", "enabled": False, "smart_enabled": False}, talking_rephrase=lambda *a, **k: ""))
    out6 = runtime.chat("reservation 1")
    assert out6["source"] == "core"

    # not enabled, core mode (895)
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"response_mode": "core", "enabled": False, "smart_enabled": False}, talking_rephrase=lambda *a, **k: "x"))
    out7 = runtime.chat("reservation 1")
    assert out7["source"] == "core"

def test_knowledge_grounded_returns_none_when_model_empty(monkeypatch):
    monkeypatch.setattr(runtime, "load_brain", lambda: _FakeBrain())
    hits = [{"score": 0.9, "entry": {"title": "T", "section": "S", "source_path": "p", "content": "knowledge body"}}]
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: {"results": hits})
    monkeypatch.setattr(runtime, "_assistant_grounding_context", lambda *a, **k: "ctx")
    # weak core so it proceeds
    weak_core = {"ok": False, "answer": "", "tools_used": [], "data": {}}
    monkeypatch.setattr(runtime, "_pkg", lambda: SimpleNamespace(_llm_config=lambda: {"enabled": True}, _local_llm_generate=lambda *a, **k: ""))
    assert runtime._knowledge_grounded_llm_answer("q", weak_core, config={"enabled": True}, intent="capabilities_help") is None
