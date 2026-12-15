from __future__ import annotations

import sys
import types

import app_core.assistant.nlu as nlu
import app_core.assistant.feedback as feedback_mod


def test_rule_classify_guest_last_visit_when_did_boost():
    """Covers nlu.py 995 (guest_last_visit boost for 'when did' style)."""
    out = nlu.rule_classify("when was the last time this guest stayed with us?", {"context": {}})
    assert out["intent"] == "guest_last_visit"
    assert out["confidence"] > 0.2


def test_rule_classify_reservation_packages_applied_boost():
    """Covers nlu.py 1008 (reservation_packages_applied boost)."""
    out = nlu.rule_classify(
        "show packages on reservation #12 applied",
        {"reservation_id": 12, "context": {}},
    )
    assert out["intent"] == "reservation_packages_applied"


def test_rule_classify_guest_search_fallback(monkeypatch):
    """Covers nlu.py 1149 (fallback to guest_search when no scores but guest+find)."""
    # Force no cue scores so the fallback branch is taken.
    monkeypatch.setattr(nlu, "_INTENT_CUES", {})
    out = nlu.rule_classify("find guest qzxv", {"context": {}})
    assert out["intent"] == "guest_search"
    assert out["confidence"] == 0.5
    assert out["router"] == "rules"


def test_semantic_available_true_when_imports_present(monkeypatch):
    """Covers nlu.py 1194,1196."""
    # ensure imports succeed
    monkeypatch.setitem(sys.modules, "sentence_transformers", types.ModuleType("sentence_transformers"))
    monkeypatch.setitem(sys.modules, "numpy", types.ModuleType("numpy"))
    assert nlu._semantic_available() is True


def test_get_semantic_index_builds_and_caches(monkeypatch):
    """Covers nlu.py 1221,1223,1224."""
    # reset globals
    monkeypatch.setattr(nlu, "_SEMANTIC_INDEX", None)
    monkeypatch.setattr(nlu, "_SEMANTIC_MODEL", None)

    class FakeNP:
        @staticmethod
        def asarray(x):
            return x

    class FakeModel:
        def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
            # return one vector per text
            return [[float(i + 1)] for i in range(len(texts))]

    fake_st = types.ModuleType("sentence_transformers")
    fake_st.SentenceTransformer = lambda name: FakeModel()
    fake_np = types.ModuleType("numpy")
    fake_np.asarray = FakeNP.asarray

    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    idx = nlu._get_semantic_index()
    assert idx is not None
    assert idx["labels"]
    assert len(idx["labels"]) == len(idx["texts"]) == len(idx["embeddings"])

    # cached path (1221)
    idx2 = nlu._get_semantic_index()
    assert idx2 is idx


def test_semantic_classify_returns_ranked_result(monkeypatch):
    """Covers nlu.py 1234-1251 (semantic classify success path)."""
    class Vec(list):
        def __matmul__(self, other):
            return sum(a * b for a, b in zip(self, other))

        def __neg__(self):
            return Vec([-x for x in self])

        def __getitem__(self, idx):
            if isinstance(idx, slice):
                return Vec(super().__getitem__(idx))
            return super().__getitem__(idx)

    class Mat(list):
        def __matmul__(self, other):
            # matrix-vector -> list-like of dot products supporting negation
            return Vec([sum(a * b for a, b in zip(row, other)) for row in self])

    class FakeModel:
        def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
            return [[0.9, 0.1]]

    fake_np = types.ModuleType("numpy")
    fake_np.asarray = lambda x: Vec(x) if isinstance(x, list) and x and not isinstance(x[0], list) else Mat(x)
    fake_np.argsort = lambda arr: list(sorted(range(len(arr)), key=lambda i: arr[i]))

    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    idx = {
        "labels": ["occupancy_summary", "guest_profile"],
        "texts": ["occupancy today", "guest profile"],
        "embeddings": Mat([[0.8, 0.2], [0.1, 0.9]]),
    }
    monkeypatch.setattr(nlu, "_SEMANTIC_INDEX", idx)
    monkeypatch.setattr(nlu, "_SEMANTIC_MODEL", FakeModel())

    out = nlu.semantic_classify("how full are we", top_k=2)
    assert out is not None
    assert out["intent"] == "occupancy_summary"
    assert out["router"] == "semantic"
    assert out["confidence"] > 0
    assert len(out["candidates"]) == 2


def test_semantic_classify_exception_returns_none(monkeypatch):
    """Covers nlu.py 1258-1260."""
    monkeypatch.setattr(nlu, "_get_semantic_index", lambda: {"labels": ["a"], "texts": ["b"], "embeddings": object()})

    class BadModel:
        def encode(self, *a, **k):
            raise RuntimeError("encode fail")

    monkeypatch.setattr(nlu, "_SEMANTIC_MODEL", BadModel())
    # numpy import inside function must work; it's fine if real numpy exists or not - provide fake
    fake_np = types.ModuleType("numpy")
    fake_np.asarray = lambda x: x
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    out = nlu.semantic_classify("x")
    assert out is None


def test_fuse_rule_semantic_same_intent_carries_subintents():
    """Covers nlu.py 1272."""
    rl = {"intent": "occupancy", "confidence": 0.6, "router": "rules", "sub_intents": ["occupancy", "revenue"]}
    sem = {"intent": "occupancy", "confidence": 0.7, "router": "semantic", "candidates": []}
    out = nlu._fuse_rule_semantic(rl, sem, {})
    assert out["intent"] == "occupancy"
    assert out["router"] == "rule+semantic"
    assert out["sub_intents"] == ["occupancy", "revenue"]


def test_classify_intent_strong_rule_overridden_by_much_stronger_ml(monkeypatch):
    monkeypatch.setattr(nlu, "_smart_mode_enabled", lambda: True)  # ML/semantic tiers run in smart mode
    """Covers nlu.py 1324-1325."""
    monkeypatch.setattr(feedback_mod, "exemplar_match", lambda text: None)
    monkeypatch.setattr(
        nlu,
        "rule_classify",
        lambda text, slots: {"intent": "occupancy_summary", "confidence": 0.8, "slots": slots, "router": "rules", "margin": 0.5},
    )
    monkeypatch.setattr(
        feedback_mod,
        "_predict_intent_ml",
        lambda text: {"intent": "report_occupancy", "confidence": 0.99, "router": "ml"},
    )
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)

    out = nlu.classify_intent("occupancy report now")
    assert out["intent"] == "report_occupancy"
    assert out["router"] == "ml"


def test_classify_intent_semantic_fusion_ml_agrees_and_overrides(monkeypatch):
    monkeypatch.setattr(nlu, "_smart_mode_enabled", lambda: True)  # ML/semantic tiers run in smart mode
    """Covers nlu.py 1343-1348."""
    # rule weak -> semantic path used
    monkeypatch.setattr(feedback_mod, "exemplar_match", lambda text: None)
    monkeypatch.setattr(
        nlu,
        "rule_classify",
        lambda text, slots: {"intent": "occupancy_summary", "confidence": 0.4, "slots": slots, "router": "rules", "margin": 0.1, "low_confidence": True},
    )
    monkeypatch.setattr(
        nlu,
        "semantic_classify",
        lambda text: {"intent": "occupancy_summary", "confidence": 0.7, "router": "semantic", "candidates": []},
    )
    # ML agrees strongly
    monkeypatch.setattr(
        feedback_mod,
        "_predict_intent_ml",
        lambda text: {"intent": "occupancy_summary", "confidence": 0.8, "router": "ml"},
    )

    out = nlu.classify_intent("how full")
    assert out["intent"] == "occupancy_summary"
    assert "+ml" in out["router"]

    # ML disagrees strongly and fused not unsupported -> ML wins (1347-1348)
    monkeypatch.setattr(
        feedback_mod,
        "_predict_intent_ml",
        lambda text: {"intent": "report_pl", "confidence": 0.95, "router": "ml"},
    )
    out2 = nlu.classify_intent("how full")
    assert out2["intent"] == "report_pl"
    assert out2["router"] == "ml"


def test_classify_intent_no_semantic_ml_paths(monkeypatch):
    monkeypatch.setattr(nlu, "_smart_mode_enabled", lambda: True)  # ML/semantic tiers run in smart mode
    """Covers nlu.py 1354, 1358-1360."""
    monkeypatch.setattr(feedback_mod, "exemplar_match", lambda text: None)
    monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)

    # 1354: rule is unsupported_or_unsafe => return rule even if ml exists
    monkeypatch.setattr(
        nlu,
        "rule_classify",
        lambda text, slots: {"intent": "unsupported_or_unsafe", "confidence": 0.2, "slots": slots, "router": "rules", "margin": 0.0, "low_confidence": True},
    )
    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "occupancy_summary", "confidence": 0.99, "router": "ml"})
    out = nlu.classify_intent("do something weird")
    assert out["intent"] == "unsupported_or_unsafe"

    # 1358-1360: strong rule, ml much higher => ml wins; else rule wins
    monkeypatch.setattr(
        nlu,
        "rule_classify",
        lambda text, slots: {"intent": "occupancy_summary", "confidence": 0.8, "slots": slots, "router": "rules", "margin": 0.5, "low_confidence": False},
    )
    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "report_occupancy", "confidence": 0.96, "router": "ml"})
    out2 = nlu.classify_intent("occupancy")
    assert out2["intent"] == "report_occupancy"

    monkeypatch.setattr(feedback_mod, "_predict_intent_ml", lambda text: {"intent": "report_occupancy", "confidence": 0.81, "router": "ml"})
    out3 = nlu.classify_intent("occupancy")
    assert out3["intent"] == "occupancy_summary"
