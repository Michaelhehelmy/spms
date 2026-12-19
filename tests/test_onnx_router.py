"""ONNX (DeBERTa) intent-router plumbing: loading, prediction, fallback."""

from __future__ import annotations

import json

import pytest

from app_core.assistant import feedback


class _FakeTokenizer:
    def encode(self, text):
        return type("Enc", (), {"ids": [1, 2, 3, 4]})()


class _FakeInput:
    name = "input_ids"


class _FakeSession:
    def __init__(self, logits):
        self._logits = logits
        self.last_feed = None

    def get_inputs(self):
        return [_FakeInput(), type("I", (), {"name": "attention_mask"})()]

    def run(self, _outputs, feed):
        self.last_feed = feed
        return [self._logits]


def _fake_router(logits):
    return {"session": _FakeSession(logits), "tokenizer": _FakeTokenizer(), "labels": ["a", "b", "c"]}


def test_onnx_prediction_branch(monkeypatch):
    router = _fake_router([[0.1, 2.0, 0.2]])
    monkeypatch.setattr(feedback, "_load_onnx_router", lambda: router)
    monkeypatch.setenv("ASSISTANT_NLU", "onnx")
    out = feedback._predict_intent_ml("anything")
    assert out["intent"] == "b"
    assert out["router"] == "onnx"
    assert 0.5 < out["confidence"] <= 1.0
    assert set(router["session"].last_feed) == {"input_ids", "attention_mask"}


def test_onnx_falls_back_when_unavailable(monkeypatch):
    monkeypatch.setattr(feedback, "_load_onnx_router", lambda: None)
    monkeypatch.setattr(feedback, "_load_setfit_router", lambda: None)
    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: None)
    monkeypatch.setenv("ASSISTANT_NLU", "auto")
    assert feedback._predict_intent_ml("anything") is None


def test_onnx_backend_selection_is_explicit(monkeypatch):
    monkeypatch.setattr(feedback, "_load_onnx_router", lambda: _fake_router([[3.0, 0.0, 0.0]]))
    monkeypatch.setattr(feedback, "_load_sklearn_router", lambda: None)
    monkeypatch.setattr(feedback, "_load_setfit_router", lambda: None)
    monkeypatch.setenv("ASSISTANT_NLU", "sklearn")
    # Explicit sklearn selection must not silently use ONNX.
    assert feedback._predict_intent_ml("anything") is None
    monkeypatch.setenv("ASSISTANT_NLU", "onnx")
    assert feedback._predict_intent_ml("anything")["intent"] == "a"


def test_onnx_loader_returns_none_without_artifact(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_ONNX_MODEL_DIR", str(tmp_path / "missing"))
    assert feedback._load_onnx_router() is None
    monkeypatch.setenv("ASSISTANT_NLU", "onnx")
    assert feedback._predict_intent_ml("anything") is None


def test_onnx_loader_reads_artifact_layout(monkeypatch, tmp_path):
    onnxruntime = pytest.importorskip("onnxruntime")
    tokenizers = pytest.importorskip("tokenizers")
    pytest.importorskip("onnx")
    import onnx
    from onnx import TensorProto, helper

    out_dir = tmp_path / "router"
    out_dir.mkdir()
    graph = helper.make_graph(
        [
            helper.make_node("MatMul", ["input_ids_f", "W"], ["logits"]),
            helper.make_node("Cast", ["input_ids"], ["input_ids_f"], to=TensorProto.FLOAT),
        ],
        "tiny-router",
        [helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["batch", "seq"])],
        [helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["batch", 2])],
        [helper.make_tensor("W", TensorProto.FLOAT, [1, 2], [1.0, 0.0])],
    )
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)]), str(out_dir / "model.onnx"))

    words = ["hello", "world"]
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocab={w: i for i, w in enumerate(words)}, unk_token="hello"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.save(str(out_dir / "tokenizer.json"))
    (out_dir / "labels.json").write_text(json.dumps(["a", "b"]), encoding="utf-8")

    monkeypatch.setenv("ASSISTANT_ONNX_MODEL_DIR", str(out_dir))
    monkeypatch.setenv("ASSISTANT_NLU", "onnx")
    feedback.clear_ml_caches()
    router = feedback._load_onnx_router()
    assert router is not None and router["labels"] == ["a", "b"]
    result = feedback._predict_intent_ml("hello")
    assert result is not None and result["router"] == "onnx"
    assert result["intent"] in ("a", "b")
    feedback.clear_ml_caches()
