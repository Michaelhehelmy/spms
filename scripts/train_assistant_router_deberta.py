#!/usr/bin/env python3
"""Fine-tune DeBERTa-v3-small as the SPMS intent router and export ONNX.

Requires the optional ML stack (not in the base install):

    pip install torch --index-url https://download.pytorch.org/whl/cpu
    pip install transformers tokenizers onnx onnxruntime

Output (default models/assistant_intent_deberta/):
    model.onnx, tokenizer.json, labels.json, metrics.json

The runtime loads it via app_core.assistant.feedback._load_onnx_router()
(ASSISTANT_NLU=onnx, or auto where ONNX is tried before SetFit/sklearn).
The artifact path is resolved from DATA_DIR/models by default, so copy the
directory to <DATA_DIR>/models/ on a deployment.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.intent_training import load_intent_dataset  # noqa: E402
from app_core.assistant.intent_training.build import split_rows  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Train + export the DeBERTa-v3 ONNX intent router.")
    ap.add_argument("--base-model", default="microsoft/deberta-v3-small")
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--max-length", type=int, default=64)
    ap.add_argument("--learning-rate", type=float, default=3e-5)
    ap.add_argument("--limit", type=int, default=0, help="cap examples (0 = all; useful on CPU)")
    ap.add_argument("--out-dir", default=str(ROOT / "models" / "assistant_intent_deberta"))
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args(argv)

    rows = load_intent_dataset(ROOT)
    if args.limit and args.limit < len(rows):
        rows = rows[: args.limit]
    if not rows:
        raise SystemExit("No labeled intent examples found (data/assistant_nlu/*.jsonl).")
    train_rows, test_rows = split_rows(rows)
    labels = sorted({r["label"] for r in rows})
    label2id = {label: i for i, label in enumerate(labels)}
    print(f"examples={len(rows)} train={len(train_rows)} test={len(test_rows)} labels={len(labels)}")

    import numpy as np
    import torch
    from torch.utils.data import Dataset
    from transformers import (
        AutoModelForSequenceClassification,
        AutoTokenizer,
        Trainer,
        TrainingArguments,
    )

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, use_fast=True)  # nosec B615 - operator-supplied model id; offline training script

    class IntentDataset(Dataset):
        def __init__(self, data: list[dict]):
            self.data = data

        def __len__(self) -> int:
            return len(self.data)

        def __getitem__(self, index: int) -> dict:
            row = self.data[index]
            encoded = tokenizer(
                row["text"],
                truncation=True,
                max_length=args.max_length,
                padding="max_length",
            )
            item = {k: torch.tensor(v) for k, v in encoded.items()}
            item["labels"] = torch.tensor(label2id[row["label"]])
            return item

    def compute_metrics(pred) -> dict:
        logits, y_true = pred
        preds = np.argmax(logits, axis=-1)
        return {"accuracy": float((preds == y_true).mean())}

    model = AutoModelForSequenceClassification.from_pretrained(  # nosec B615 - operator-supplied model id; offline training script
        args.base_model,
        num_labels=len(labels),
        id2label={i: label for label, i in label2id.items()},
        label2id=label2id,
    )
    training_args = TrainingArguments(
        output_dir=tempfile.mkdtemp(prefix="spms-deberta-train-"),
        num_train_epochs=args.epochs,
        per_device_train_batch_size=args.batch_size,
        per_device_eval_batch_size=args.batch_size,
        learning_rate=args.learning_rate,
        eval_strategy="epoch",
        save_strategy="no",
        logging_steps=100,
        report_to=[],
        use_cpu=True,
        warmup_steps=50,
        seed=args.seed,
    )
    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=IntentDataset(train_rows),
        eval_dataset=IntentDataset(test_rows) if test_rows else None,
        compute_metrics=compute_metrics,
    )
    trainer.train()
    metrics = trainer.evaluate() if test_rows else {}

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model.eval()
    dummy = tokenizer(
        "hello world", return_tensors="pt", max_length=args.max_length, padding="max_length", truncation=True
    )
    input_names = [name for name in ("input_ids", "attention_mask", "token_type_ids") if name in dummy]
    dynamic_axes = {name: {0: "batch", 1: "sequence"} for name in input_names}
    dynamic_axes["logits"] = {0: "batch"}
    torch.onnx.export(
        model,
        tuple(dummy[name] for name in input_names),
        str(out_dir / "model.onnx"),
        input_names=input_names,
        output_names=["logits"],
        dynamic_axes=dynamic_axes,
        opset_version=17,
    )
    tokenizer.save_pretrained(str(out_dir))
    (out_dir / "labels.json").write_text(json.dumps(labels), encoding="utf-8")
    summary = {
        "base_model": args.base_model,
        "examples": len(rows),
        "train": len(train_rows),
        "test": len(test_rows),
        "labels": len(labels),
        "epochs": args.epochs,
        "max_length": args.max_length,
        **{k: v for k, v in metrics.items() if k.startswith("eval_")},
        "output": str(out_dir),
    }
    (out_dir / "metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
