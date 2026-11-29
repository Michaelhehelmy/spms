#!/usr/bin/env python3
"""Fine-tune Co-Camp intent router - thin wrapper over shared SPMS training.

Co-Camp-specific: includes persona overlay by default and writes to Co-Camp model dirs.
Generic logic: app_core.assistant.intent_training.
"""
from __future__ import annotations

import argparse, json, sys
from pathlib import Path

CO_CAMP = Path(__file__).resolve().parents[1]   # .../co-camp
SPMS = Path(__file__).resolve().parents[2]       # SPMS app repo
SRC = SPMS / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.intent_training import load_intent_dataset, train_intent_model  # noqa: E402

SK_OUT = CO_CAMP / "models" / "assistant_intent_sklearn.joblib"
SF_OUT = CO_CAMP / "models" / "assistant_intent_setfit"


def main():
    ap = argparse.ArgumentParser(description="Fine-tune Co-Camp intent router on SPMS data + Co-Camp persona overlay.")
    ap.add_argument("--backend", choices=["sklearn", "setfit"], default="setfit")
    ap.add_argument("--base-model", default="sentence-transformers/paraphrase-MiniLM-L3-v2")
    ap.add_argument("--extra-jsonl", default="")
    ap.add_argument("--no-persona", action="store_true", help="Exclude Co-Camp persona overlay (not recommended for Co-Camp bundle).")
    args = ap.parse_args()

    rows = load_intent_dataset(SPMS, extra_jsonl=args.extra_jsonl, include_cocamp_persona=not args.no_persona)
    if not rows:
        raise SystemExit("No training data found. Ensure data/assistant_nlu/intents_seed.jsonl exists under the SPMS app repo.")
    print(f"Loaded {len(rows)} labeled examples ({len({r['label'] for r in rows})} intents)")
    if args.backend == "sklearn":
        metrics = train_intent_model(rows, backend="sklearn", out_file=SK_OUT)
    else:
        metrics = train_intent_model(rows, backend="setfit", base_model=args.base_model, out_dir=SF_OUT)
    metrics["bundle"] = "cocamp"
    metrics["persona_overlay"] = not args.no_persona
    out = Path(metrics.get("output") or "")
    if out.is_dir():
        (out / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    print(f"Saved: {metrics.get('output')}")


if __name__ == "__main__":
    main()
