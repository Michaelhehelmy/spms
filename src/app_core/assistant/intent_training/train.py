"""Shared intent training (sklearn/setfit) - single implementation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .build import load_jsonl, rows_from_record, dedupe_rows, split_rows


# sklearn accepts 0 here; its stub types the param as str.
_ZERO_DIVISION: Any = 0

DEFAULT_DATA_REL = [
    "data/assistant_nlu/intents_seed.jsonl",
    "data/assistant_nlu/feedback.jsonl",
    "data/datasets/processed/intent_examples.jsonl",
    "data/datasets/curated/business_history.jsonl",
    "data/datasets/curated/app_operations_knowledge.jsonl",
]
OPTIONAL_COCAMP_PERSONA_REL = "co-camp/co_camp/data/persona_examples.jsonl"


def load_intent_dataset(root: Path, extra_jsonl: str = "", include_cocamp_persona: bool = False, include_paths: list[str] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rels = list(DEFAULT_DATA_REL)
    if include_cocamp_persona:
        rels.append(OPTIONAL_COCAMP_PERSONA_REL)
    for rel in include_paths or []:
        if rel not in rels:
            rels.append(rel)
    for rel in rels:
        p = root / rel
        for r in load_jsonl(p):
            rows.extend(rows_from_record(r))
    if extra_jsonl:
        p = Path(extra_jsonl)
        if not p.is_absolute():
            p = root / p
        for r in load_jsonl(p):
            rows.extend(rows_from_record(r))
    return dedupe_rows(rows)


def train_intent_model(rows: list[dict[str, Any]], *, backend: str = "sklearn", base_model: str = "sentence-transformers/paraphrase-MiniLM-L3-v2", out_dir: Path | None = None, out_file: Path | None = None) -> dict[str, Any]:
    backend = (backend or "sklearn").lower()
    if backend not in ("sklearn", "setfit"):
        raise ValueError(f"unsupported backend: {backend}")
    train, test = split_rows(rows)
    metrics: dict[str, Any] = {"backend": backend, "train": len(train), "test": len(test), "labels": len({r['label'] for r in rows})}
    if backend == "sklearn":
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import classification_report, accuracy_score
        import joblib
        Xtr = [r["text"] for r in train]; ytr = [r["label"] for r in train]
        Xte = [r["text"] for r in test]; yte = [r["label"] for r in test]
        vec = TfidfVectorizer(ngram_range=(1, 2), analyzer="char_wb", min_df=1)
        clf = LogisticRegression(max_iter=400)
        clf.fit(vec.fit_transform(Xtr), ytr)
        if Xte:
            pred = clf.predict(vec.transform(Xte))
            metrics["accuracy"] = float(accuracy_score(yte, pred))
            metrics["report"] = classification_report(yte, pred, zero_division=_ZERO_DIVISION, output_dict=True)
        if out_file is None:
            raise ValueError("out_file required for sklearn")
        out_file.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"vectorizer": vec, "classifier": clf, "labels": sorted({r["label"] for r in rows})}, out_file)
        metrics["output"] = str(out_file)
        return metrics
    # setfit
    from setfit import SetFitModel, Trainer, TrainingArguments
    from datasets import Dataset
    from sklearn.metrics import classification_report, accuracy_score
    ds_train = Dataset.from_list(train)
    ds_test = Dataset.from_list(test) if test else None
    model = SetFitModel.from_pretrained(base_model)
    args = TrainingArguments(batch_size=16, num_epochs=1, evaluation_strategy="no" if ds_test is None else "epoch", save_strategy="no")
    Trainer(model=model, args=args, train_dataset=ds_train, eval_dataset=ds_test, metric="accuracy").train()
    metrics["base_model"] = base_model
    if test:
        preds = model.predict([r["text"] for r in test])
        yte = [r["label"] for r in test]
        metrics["accuracy"] = float(accuracy_score(yte, preds))
        metrics["report"] = classification_report(yte, preds, zero_division=_ZERO_DIVISION, output_dict=True)
    if out_dir is None:
        raise ValueError("out_dir required for setfit")
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(out_dir))
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    metrics["output"] = str(out_dir)
    return metrics
