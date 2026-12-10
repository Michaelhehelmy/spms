from __future__ import annotations

import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from app_core.assistant.intent_training import train as it_train


def test_load_intent_dataset_defaults_optional_persona_include_paths_and_extra(tmp_path: Path) -> None:
    root = tmp_path
    for rel in it_train.DEFAULT_DATA_REL:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"text": rel, "label": "x"}) + "\n", encoding="utf-8")

    persona = root / it_train.OPTIONAL_COCAMP_PERSONA_REL
    persona.parent.mkdir(parents=True, exist_ok=True)
    persona.write_text(json.dumps({"text": "persona", "label": "x"}) + "\n", encoding="utf-8")

    extra_rel = tmp_path / "relative-extra.jsonl"
    extra_rel.write_text(json.dumps({"text": "extra-rel", "label": "x"}) + "\n", encoding="utf-8")
    extra_abs = tmp_path / "absolute-extra.jsonl"
    extra_abs.write_text(json.dumps({"text": "extra-abs", "label": "x"}) + "\n", encoding="utf-8")

    include = root / "included.jsonl"
    include.write_text(json.dumps({"text": "included", "label": "x"}) + "\n", encoding="utf-8")

    rows = it_train.load_intent_dataset(
        root,
        extra_jsonl="relative-extra.jsonl",
        include_cocamp_persona=True,
        include_paths=["included.jsonl", it_train.DEFAULT_DATA_REL[0]],
    )
    texts = {row["text"] for row in rows}
    assert texts.issuperset({"persona", "included", "extra-rel"})
    assert it_train.DEFAULT_DATA_REL[0] in texts

    rows_abs = it_train.load_intent_dataset(root, extra_jsonl=str(extra_abs))
    assert "extra-abs" in {row["text"] for row in rows_abs}


def test_load_intent_dataset_empty_root_and_missing_extra(tmp_path: Path) -> None:
    assert it_train.load_intent_dataset(tmp_path) == []
    assert it_train.load_intent_dataset(tmp_path, extra_jsonl="missing.jsonl") == []


def test_train_intent_model_rejects_unknown_backend_and_empty_labels_still_calls_backend() -> None:
    with pytest.raises(ValueError, match="unsupported backend: nope"):
        it_train.train_intent_model([], backend="nope")


def sample_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for label in ("greeting", "help"):
        for i in range(4):
            rows.append({"text": f"{label} {i}", "label": label})
    return rows


def install_fake_sklearn(monkeypatch: pytest.MonkeyPatch, dumps: list[tuple[Any, Path]]) -> None:
    sklearn = ModuleType("sklearn")
    feature_extraction = ModuleType("sklearn.feature_extraction")
    text = ModuleType("sklearn.feature_extraction.text")
    linear_model = ModuleType("sklearn.linear_model")
    metrics = ModuleType("sklearn.metrics")
    joblib = ModuleType("joblib")

    class FakeTfidfVectorizer:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def fit_transform(self, X: list[str]) -> list[str]:
            return X

        def transform(self, X: list[str]) -> list[str]:
            return X

    class FakeLogisticRegression:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def fit(self, X: list[str], y: list[str]) -> "FakeLogisticRegression":
            self.X = X
            self.y = y
            return self

        def predict(self, X: list[str]) -> list[str]:
            return [(self.y[0] if getattr(self, "y", []) else "x") for _ in X]

    def accuracy_score(y_true: list[str], y_pred: list[str]) -> float:
        return 1.0 if list(y_true) == list(y_pred) else 0.5

    def classification_report(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"fake": True}

    def dump(value: Any, path: Path) -> None:
        dumps.append((value, Path(path)))

    text.TfidfVectorizer = FakeTfidfVectorizer  # type: ignore[attr-defined]
    linear_model.LogisticRegression = FakeLogisticRegression  # type: ignore[attr-defined]
    metrics.accuracy_score = accuracy_score  # type: ignore[attr-defined]
    metrics.classification_report = classification_report  # type: ignore[attr-defined]
    joblib.dump = dump  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "sklearn", sklearn)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction", feature_extraction)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction.text", text)
    monkeypatch.setitem(sys.modules, "sklearn.linear_model", linear_model)
    monkeypatch.setitem(sys.modules, "sklearn.metrics", metrics)
    monkeypatch.setitem(sys.modules, "joblib", joblib)


def test_train_intent_model_sklearn_with_fake_backend_and_optional_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dumps: list[tuple[Any, Path]] = []
    install_fake_sklearn(monkeypatch, dumps)
    out_file = tmp_path / "nested" / "intent.joblib"
    metrics = it_train.train_intent_model(sample_rows(), backend="SKLEARN", out_file=out_file)
    assert metrics["backend"] == "sklearn"
    assert metrics["train"] + metrics["test"] == 8
    assert metrics["labels"] == 2
    assert metrics["output"] == str(out_file)
    assert out_file.parent.exists() is True
    assert len(dumps) == 1
    payload, dumped_path = dumps[0]
    assert dumped_path == out_file
    assert payload["labels"] == ["greeting", "help"]
    assert set(payload) == {"vectorizer", "classifier", "labels"}


def test_train_intent_model_sklearn_no_test_and_out_file_required(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dumps: list[tuple[Any, Path]] = []
    install_fake_sklearn(monkeypatch, dumps)
    one = [{"text": "hello", "label": "greeting"}]
    metrics = it_train.train_intent_model(one, backend="sklearn", out_file=tmp_path / "one.joblib")
    assert metrics["test"] == 0
    assert "accuracy" not in metrics
    assert "report" not in metrics

    with pytest.raises(ValueError, match="out_file required for sklearn"):
        it_train.train_intent_model(one, backend="sklearn")


def install_fake_setfit(monkeypatch: pytest.MonkeyPatch, saved: list[str], trainer_calls: list[dict[str, Any]]) -> None:
    setfit = ModuleType("setfit")
    datasets = ModuleType("datasets")
    metrics = ModuleType("sklearn.metrics")

    class FakeSetFitModel:
        @classmethod
        def from_pretrained(cls, base_model: str) -> "FakeSetFitModel":
            obj = cls()
            obj.base_model = base_model
            return obj

        def predict(self, X: list[str]) -> list[str]:
            return ["greeting"] * len(X)

        def save_pretrained(self, path: str) -> None:
            saved.append(path)

    class FakeTrainingArguments:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class FakeTrainer:
        def __init__(self, **kwargs: Any) -> None:
            trainer_calls.append(kwargs)

        def train(self) -> None:
            return None

    class FakeDataset:
        @classmethod
        def from_list(cls, rows: list[dict[str, Any]]) -> dict[str, Any]:
            return {"rows": rows}

    setfit.SetFitModel = FakeSetFitModel  # type: ignore[attr-defined]
    setfit.Trainer = FakeTrainer  # type: ignore[attr-defined]
    setfit.TrainingArguments = FakeTrainingArguments  # type: ignore[attr-defined]
    datasets.Dataset = FakeDataset  # type: ignore[attr-defined]
    metrics.accuracy_score = lambda a, b: 1.0  # type: ignore[attr-defined]
    metrics.classification_report = lambda *a, **k: {"fake": True}  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "setfit", setfit)
    monkeypatch.setitem(sys.modules, "datasets", datasets)
    monkeypatch.setitem(sys.modules, "sklearn.metrics", metrics)


def test_train_intent_model_setfit_with_fake_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    saved: list[str] = []
    calls: list[dict[str, Any]] = []
    install_fake_setfit(monkeypatch, saved, calls)
    out_dir = tmp_path / "setfit-out"
    metrics = it_train.train_intent_model(sample_rows(), backend="setfit", base_model="local-fake", out_dir=out_dir)
    assert metrics["backend"] == "setfit"
    assert metrics["base_model"] == "local-fake"
    assert metrics["output"] == str(out_dir)
    assert metrics["accuracy"] == 1.0
    assert metrics["report"] == {"fake": True}
    assert saved == [str(out_dir)]
    assert out_dir.exists()
    written_metrics = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
    assert written_metrics == {k: v for k, v in metrics.items() if k != "output"}
    assert calls[0]["eval_dataset"] is not None
    args = calls[0]["args"].kwargs
    assert args["evaluation_strategy"] == "epoch"


def test_train_intent_model_setfit_no_test_and_out_dir_required(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    saved: list[str] = []
    calls: list[dict[str, Any]] = []
    install_fake_setfit(monkeypatch, saved, calls)
    one = [{"text": "hello", "label": "greeting"}]
    metrics = it_train.train_intent_model(one, backend="setfit", out_dir=tmp_path / "one")
    assert metrics["test"] == 0
    assert "accuracy" not in metrics
    assert calls[0]["eval_dataset"] is None
    args = calls[0]["args"].kwargs
    assert args["evaluation_strategy"] == "no"

    with pytest.raises(ValueError, match="out_dir required for setfit"):
        it_train.train_intent_model(one, backend="setfit")
