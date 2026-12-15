#!/usr/bin/env python3
"""Train assistant intent router (sklearn or SetFit) - thin CLI wrapper.

Canonical implementation: app_core.assistant.intent_training.
"""
from __future__ import annotations

import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.intent_training import load_intent_dataset, load_rows_from_paths, train_intent_model  # noqa: E402

SK_OUT = ROOT / "models" / "assistant_intent_sklearn.joblib"
SF_OUT = ROOT / "models" / "assistant_intent_setfit"


def main():
    ap = argparse.ArgumentParser(description="Train SPMS assistant intent router from seed/feedback/curated data.")
    ap.add_argument("--backend", choices=["sklearn", "setfit"], default="sklearn")
    ap.add_argument("--base-model", default="sentence-transformers/paraphrase-MiniLM-L3-v2")
    ap.add_argument("--extra-jsonl", default="")
    ap.add_argument("--dataset", default="", help="Train ONLY from this built dataset JSONL (takes precedence over seed/feedback defaults).")
    ap.add_argument("--include-cocamp-persona", action="store_true", help="Include optional Co-Camp persona overlay examples.")
    args = ap.parse_args()

    if args.dataset:
        rows = load_rows_from_paths([Path(args.dataset) if Path(args.dataset).is_absolute() else ROOT / args.dataset])
    else:
        rows = load_intent_dataset(ROOT, extra_jsonl=args.extra_jsonl, include_cocamp_persona=args.include_cocamp_persona)
    if not rows:
        raise SystemExit("No training data found. Ensure data/assistant_nlu/intents_seed.jsonl exists.")
    print(f"Loaded {len(rows)} labeled examples ({len({r['label'] for r in rows})} intents)")
    if args.backend == "sklearn":
        metrics = train_intent_model(rows, backend="sklearn", out_file=SK_OUT)
    else:
        metrics = train_intent_model(rows, backend="setfit", base_model=args.base_model, out_dir=SF_OUT)
    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    print(f"Saved: {metrics.get('output')}")


if __name__ == "__main__":
    main()
