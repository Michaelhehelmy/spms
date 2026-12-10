from __future__ import annotations

from types import SimpleNamespace

from app_core import services
from app_core.assistant import feedback


def test_jaccard_and_exemplar_empty_text_skip(clean_db, monkeypatch):
    assert feedback._jaccard(set(), {"a"}) == 0.0

    feedback._EXEMPLAR_CACHE = [
        {"text": "   ", "label": "bad", "slots": {}},
        {"text": "open reservations", "label": "open_reservations", "slots": {"x": 1}},
    ]
    out = feedback.exemplar_match("open reservations now")
    assert out is not None
    assert out["intent"] == "open_reservations"
    feedback._EXEMPLAR_CACHE = None


def test_load_sklearn_and_setfit_cache_paths(monkeypatch, tmp_path):
    import sys, types
    monkeypatch.setitem(sys.modules, "joblib", types.ModuleType("joblib"))
    fake_setfit_mod = types.ModuleType("setfit")
    fake_setfit_mod.SetFitModel = object
    monkeypatch.setitem(sys.modules, "setfit", fake_setfit_mod)

    monkeypatch.setattr(services, "get_setting", lambda *a, **k: "")
    monkeypatch.delenv("ASSISTANT_SKLEARN_MODEL", raising=False)
    monkeypatch.delenv("ASSISTANT_SETFIT_MODEL_DIR", raising=False)
    monkeypatch.setattr(feedback, "_bundle_model_paths", lambda: {"sklearn_path": "/tmp/fake-sklearn.joblib", "setfit_dir": "/tmp/fake-setfit"})

    # sklearn cache hit
    fake_model = object()
    feedback._SKLEARN_CACHE = fake_model
    feedback._SKLEARN_CACHE_PATH = "/tmp/fake-sklearn.joblib"
    got = feedback._load_sklearn_router()
    assert got is fake_model

    # setfit cache hit
    fake_setfit = object()
    feedback._SETFIT_CACHE = fake_setfit
    feedback._SETFIT_CACHE_PATH = "/tmp/fake-setfit"
    got2 = feedback._load_setfit_router()
    assert got2 is fake_setfit

    # reset globals
    feedback._SKLEARN_CACHE = None
    feedback._SKLEARN_CACHE_PATH = None
    feedback._SETFIT_CACHE = None
    feedback._SETFIT_CACHE_PATH = None


def test_first_prediction_variants():
    # tolist() returns string (line 301)
    class StrArr:
        def tolist(self):
            return "hello"
    assert feedback._first_prediction(StrArr()) == "hello"

    # tolist() returns None (304-305)
    class NoneArr:
        def tolist(self):
            return None
    assert feedback._first_prediction(NoneArr()) is None

    # tolist() returns object that causes recursive _first_prediction to fail -> 308-309
    class WeirdArr:
        def tolist(self):
            return 5  # int: _first_prediction(int) will hit len() exception path returning None, not throw; but exercise branch
    # int has no tolist and len(int) fails -> returns None via exception handler
    assert feedback._first_prediction(WeirdArr()) is None


def test_predict_intent_ml_setfit_and_sklearn_branches(monkeypatch):
    # setfit path: empty label -> return None (line 325)
    class EmptyModel:
        def predict(self, texts):
            return [""]
    monkeypatch.setattr(feedback, "_load_setfit_router", lambda: EmptyModel())
    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: None)
    monkeypatch.setenv("ASSISTANT_NLU", "setfit")
    assert feedback._predict_intent_ml("hi") is None

    # setfit prediction exception -> logged and returns None when mode setfit (338-341)
    class BoomModel:
        def predict(self, texts):
            raise RuntimeError("boom")
    monkeypatch.setattr(feedback, "_load_setfit_router", lambda: BoomModel())
    assert feedback._predict_intent_ml("hi") is None

    # sklearn decision_function confidence path (363-364) and success
    class Vec:
        def transform(self, texts):
            return texts
    class Clf:
        def predict(self, X):
            return ["reservation_balance"]
        def decision_function(self, X):
            # return 2d-like with no predict_proba
            return [[1.0, 2.0, 0.5]]
    monkeypatch.setenv("ASSISTANT_NLU", "sklearn")
    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: {"vectorizer": Vec(), "classifier": Clf()})
    out = feedback._predict_intent_ml("balance")
    assert out["intent"] == "reservation_balance"
    assert out["router"] == "sklearn"
    assert 0.0 < out["confidence"] <= 1.0

    # sklearn prediction exception (370-371)
    class BadClf:
        def predict(self, X):
            raise RuntimeError("bad")
    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: {"vectorizer": Vec(), "classifier": BadClf()})
    assert feedback._predict_intent_ml("balance") is None
