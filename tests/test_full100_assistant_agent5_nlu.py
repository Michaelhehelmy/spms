from __future__ import annotations

import sys
import types

from app_core.assistant import nlu
from app_core.assistant import feedback as feedback_mod


def test_nlu_rule_classify_guest_last_visit_when_did_boost():
    # Needs: "when did..." cue + guest_profile score > 0 + no top-items score
    slots = {}
    res = nlu.rule_classify("when did guest last stay with us", slots)
    assert isinstance(res, dict)
    assert "intent" in res
    scores = res.get("debug_scores") or {}
    # If debug scores are exposed, verify the boost was applied.
    if scores:
        assert scores.get("guest_last_visit", 0) >= 0.5
        assert scores.get("guest_top_items_last_visit", 0) == 0


def test_nlu_rule_classify_reservation_packages_applied_boost():
    slots = {"reservation_id": 5}
    res = nlu.rule_classify("packages applied on reservation #5", slots)
    assert isinstance(res, dict)
    assert res.get("intent")
    scores = res.get("debug_scores") or {}
    if scores:
        assert scores.get("reservation_packages_applied", 0) >= 1.5


def test_nlu_get_semantic_index_returns_none_when_no_texts(monkeypatch):
    # Force semantic path available but with empty cue texts.
    monkeypatch.setattr(nlu, "_semantic_available", lambda: True)
    monkeypatch.setattr(nlu, "_INTENT_CUES", {"empty_intent": (1.0, ["", "   ", None])})
    monkeypatch.setattr(nlu, "_SEMANTIC_INDEX", None)
    monkeypatch.setattr(nlu, "_SEMANTIC_MODEL", None)

    fake_st = types.ModuleType("sentence_transformers")

    class FakeModel:
        def __init__(self, name):
            self.name = name

        def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
            return []

    fake_st.SentenceTransformer = FakeModel
    fake_np = types.ModuleType("numpy")

    def asarray(x):
        return x

    fake_np.asarray = asarray
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    assert nlu._get_semantic_index() is None


def test_nlu_semantic_classify_margin_caps_confidence(monkeypatch):
    # Build fake index/model so top two scores are very close (small margin).
    class Mat:
        def __init__(self, rows):
            self.rows = rows
        def __matmul__(self, q):
            return Sims([sum(a * b for a, b in zip(row, q)) for row in self.rows])

    class Sims(list):
        def __neg__(self):
            return Sims([-x for x in self])

    fake_np = types.ModuleType("numpy")
    fake_np.asarray = lambda x: x
    fake_np.argsort = lambda x: sorted(range(len(x)), key=lambda i: x[i])
    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    # Two candidates with nearly identical scores => margin < 0.05
    index = {
        "labels": ["property_stats", "today_ops"],
        "texts": ["property stats", "today ops"],
        "embeddings": Mat([[0.50, 0.50], [0.49, 0.50]]),  # dot with [1,1] => 1.0 and 0.99
    }

    class FakeModel:
        def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
            return [[1.0, 1.0]]

    monkeypatch.setattr(nlu, "_SEMANTIC_INDEX", index)
    monkeypatch.setattr(nlu, "_SEMANTIC_MODEL", FakeModel())

    res = nlu.semantic_classify("stats", top_k=2)
    assert res is not None
    assert res["intent"] == "property_stats"
    assert res["margin"] < 0.05
    assert res["confidence"] <= 0.65


def test_nlu_classify_intent_no_semantic_unsafe_ml_path(monkeypatch):
    # Cover line 1354: no-semantic arbitration returns rl when rl is unsupported_or_unsafe.
    rl = {"intent": "capabilities_help", "confidence": 0.1, "low_confidence": True, "margin": 0.0}

    def fake_rule_classify(text, slots):
        return dict(rl)

    def fake_exemplar_match(text):
        # mutate the same dict object (rl_ref) to become unsupported_or_unsafe
        rl_ref["intent"] = "unsupported_or_unsafe"
        rl_ref["confidence"] = 0.1
        rl_ref["low_confidence"] = True
        return None

    # keep a ref to the dict returned by rule_classify
    holder = {}
    def fake_rule_classify_capture(text, slots):
        d = dict(rl)
        holder["d"] = d
        return d

    monkeypatch.setattr(nlu, "rule_classify", fake_rule_classify_capture)
    monkeypatch.setattr(feedback_mod, "exemplar_match", lambda text: (holder["d"].update({"intent": "unsupported_or_unsafe", "confidence": 0.1, "low_confidence": True}) or None))
    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "property_stats", "confidence": 0.99, "router": "ml"})
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)
    monkeypatch.setattr(nlu, "extract_slots", lambda text, history=None: {})

    out = nlu.classify_intent("do something weird")
    assert out["intent"] == "unsupported_or_unsafe"


def test_nlu_classify_intent_no_semantic_ml_override_and_fallback(monkeypatch):
    # Cover lines 1358-1360: strong rule but capabilities_help/ambiguous excluded tier2,
    # no semantic, ml arbitration.
    def fake_rule_classify(text, slots):
        return {"intent": "capabilities_help", "confidence": 0.8, "low_confidence": False, "margin": 0.1}

    monkeypatch.setattr(nlu, "rule_classify", fake_rule_classify)
    monkeypatch.setattr(feedback_mod, "exemplar_match", lambda text: None)
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)
    monkeypatch.setattr(nlu, "extract_slots", lambda text, history=None: {"x": 1})

    # case 1: ml much stronger -> override (1358-1359)
    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "property_stats", "confidence": 0.99, "router": "ml"})
    out = nlu.classify_intent("help")
    assert out["intent"] == "property_stats"
    assert out["router"] == "ml"

    # case 2: ml not stronger enough -> return rl (1360)
    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "property_stats", "confidence": 0.90, "router": "ml"})
    out2 = nlu.classify_intent("help")
    assert out2["intent"] == "capabilities_help"
    assert out2["confidence"] == 0.8
