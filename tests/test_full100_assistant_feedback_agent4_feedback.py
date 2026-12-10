from __future__ import annotations

import app_core.assistant.feedback as feedback


def test_first_prediction_recursion_error_returns_none():
    """Covers feedback.py lines 308-309 (recursive tolist() path exception)."""

    class Loop:
        def tolist(self):
            return self

    # _first_prediction should defensively return None on recursion
    assert feedback._first_prediction(Loop()) is None


def test_predict_intent_ml_sklearn_decision_function_confidence(monkeypatch):
    """Covers feedback.py lines 363-364 (decision_function softmax confidence)."""
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    monkeypatch.setattr(feedback, "_load_setfit_router", lambda: None)

    class FakeVec:
        def transform(self, texts):
            return texts

    class FakeDecision:
        ndim = 2

        def __getitem__(self, i):
            return self

        def tolist(self):
            return [0.1, 2.0, 0.5]

    class FakeClf:
        # no predict_proba on purpose
        def predict(self, X):
            return ["occupancy"]

        def decision_function(self, X):
            return FakeDecision()

    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: {"vectorizer": FakeVec(), "classifier": FakeClf()})

    out = feedback._predict_intent_ml("show occupancy")
    assert out is not None
    assert out["intent"] == "occupancy"
    assert out["router"] == "sklearn"
    # confidence should be softmax-like max/sum
    assert 0.6 < out["confidence"] < 0.8
