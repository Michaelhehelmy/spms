#!/usr/bin/env python3
"""Generate Co-Camp persona training examples (thin wrapper over shared build utils).

Co-Camp-specific persona generation stays here; generic load/dedupe/split lives in
app_core.assistant.intent_training.
"""
from __future__ import annotations

import ast, json, sys
from pathlib import Path

CO_CAMP = Path(__file__).resolve().parents[1]   # .../co-camp
SPMS = Path(__file__).resolve().parents[2]       # SPMS app repo
SRC = SPMS / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.intent_training import dedupe_rows, load_jsonl  # noqa: E402
from .persona import NAME, PERSONA_QA  # noqa: E402

APP_COMMON = SPMS / "src" / "app_core" / "assistant" / "common.py"
SEED = SPMS / "data" / "assistant_nlu" / "intents_seed.jsonl"
OUT = CO_CAMP / "co_camp" / "data" / "persona_examples.jsonl"


def app_intent_labels():
    tree = ast.parse(APP_COMMON.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "INTENT_LABELS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError(f"INTENT_LABELS not found in {APP_COMMON}")


def seed_rows():
    rows = []
    for r in load_jsonl(SEED):
        if r.get("text") and r.get("label"):
            rows.append({"text": r["text"], "label": r["label"]})
    return rows


def generate_persona_examples(app_labels=None, rows=None):
    app_labels = app_labels if app_labels is not None else app_intent_labels()
    rows = rows if rows is not None else seed_rows()
    out = []
    # preserve existing curated/rich examples
    if OUT.exists():
        for r in load_jsonl(OUT):
            src = str(r.get("source") or "")
            if src.startswith("curated") or src == "seed_original":
                out.append({"text": r.get("text", ""), "label": r.get("label", ""), "source": src, "target_answer": r.get("target_answer")})
    # persona identity / role / expertise
    for text, label in PERSONA_QA:
        out.append({"text": text, "label": label, "source": "persona_qa"})
    # Co-Camp-flavored variants of real SPMS seed examples
    per_label = {}
    for r in rows:
        per_label.setdefault(r["label"], []).append(r["text"])
    for label in app_labels:
        for text in per_label.get(label, [])[:4]:
            out.append({"text": f"{NAME}, {text}", "label": label, "source": "persona_seed_variant"})
    # per-intent Co-Camp capability questions
    for label in app_labels:
        human = label.replace("_", " ")
        out.append({"text": f"{NAME} — do you know how to help with '{human}'?", "label": "capabilities_help", "source": "persona_capability"})
        out.append({"text": f"Can you help with {human} in SPMS?", "label": "capabilities_help", "source": "persona_capability"})
    return dedupe_rows(out)


def main():
    examples = generate_persona_examples()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as f:
        for r in examples:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"Generated {len(examples)} persona examples -> {OUT}")


if __name__ == "__main__":
    main()
