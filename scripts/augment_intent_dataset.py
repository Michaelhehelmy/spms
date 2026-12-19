#!/usr/bin/env python3
"""Augment the intent dataset with FLAN-T5 paraphrases (optional).

Requires the optional ML stack (transformers + torch, see
scripts/train_assistant_router_deberta.py). Reads the canonical intent
dataset, asks FLAN-T5 to paraphrase each text, keeps distinct non-empty
outputs, and writes JSONL with ``source="flan_t5_augmented"``. The canonical
seed files are never modified.

    python scripts/augment_intent_dataset.py --limit 2000
    # then train with the augmented file included:
    python scripts/train_assistant_intent.py --extra-jsonl data/assistant_nlu/intents_augmented.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.intent_training import load_intent_dataset  # noqa: E402

PROMPT = (
    "Paraphrase this request a user makes to a business-management assistant. "
    "Keep the meaning and do not add facts.\nRequest: {text}\nParaphrase:"
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate FLAN-T5 paraphrase augmentations for intent training.")
    ap.add_argument("--model", default="google/flan-t5-small")
    ap.add_argument("--limit", type=int, default=1000, help="max seed rows to paraphrase (0 = all)")
    ap.add_argument("--out", default=str(ROOT / "data" / "assistant_nlu" / "intents_augmented.jsonl"))
    args = ap.parse_args(argv)

    rows = load_intent_dataset(ROOT)
    if args.limit and args.limit < len(rows):
        rows = rows[: args.limit]
    if not rows:
        raise SystemExit("No intent examples found.")

    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.model)  # nosec B615 - operator-supplied model id; offline training script
    model = AutoModelForSeq2SeqLM.from_pretrained(args.model)  # nosec B615 - operator-supplied model id; offline training script
    model.eval()

    generated: list[dict] = []
    with torch.no_grad():
        for row in rows:
            inputs = tokenizer(
                PROMPT.format(text=row["text"]), return_tensors="pt", truncation=True, max_length=128
            )
            output_ids = model.generate(**inputs, max_new_tokens=48, num_beams=2, do_sample=False)
            text = tokenizer.decode(output_ids[0], skip_special_tokens=True).strip()
            if text and text.lower() != str(row["text"]).strip().lower():
                generated.append({"text": text, "label": row["label"], "source": "flan_t5_augmented"})

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for row in generated:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(
        json.dumps(
            {"model": args.model, "seed_rows": len(rows), "generated": len(generated), "output": str(out_path)},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
