"""Shared intent example building/loading utilities (no duplication)."""
from __future__ import annotations

import json, random
from pathlib import Path
from typing import Any


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not path.exists():
        return items
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                items.append(obj)
        except Exception:
            pass
    return items


def dedupe_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    out = []
    for r in rows:
        text = str(r.get("text") or "").strip()
        label = str(r.get("label") or "").strip()
        if not text or not label:
            continue
        k = (text.lower(), label)
        if k in seen:
            continue
        seen.add(k)
        row = {"text": text, "label": label}
        for extra in ("source", "target_answer"):
            v = r.get(extra)
            if v not in (None, "", [], {}):
                row[extra] = v
        out.append(row)
    return out


def rows_from_record(r: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(r, dict):
        return rows
    text = str(r.get("text") or "").strip()
    label = str(r.get("label") or "").strip()
    if text and label:
        rows.append({"text": text, "label": label, "source": r.get("source") or ""})
    msg = str(r.get("message") or "").strip()
    if msg:
        intent = str(r.get("corrected_intent") or "").strip() or (
            str(r.get("predicted_intent") or "").strip() if int(r.get("rating") or 0) == 1 else ""
        )
        if intent:
            rows.append({"text": msg, "label": intent, "source": "feedback"})
    if r.get("type") == "history_qa" and r.get("question") and r.get("intent"):
        rows.append({"text": str(r["question"]), "label": str(r["intent"]), "source": "history_qa"})
    t = r.get("type")
    if t == "app_knowledge" and r.get("module"):
        rows.append({"text": f"How does {r['module']} work in SPMS?", "label": "capabilities_help", "source": "app_knowledge"})
    elif t == "ops_playbook" and r.get("name"):
        rows.append({"text": f"What is the SOP for {r['name']}?", "label": "capabilities_help", "source": "ops_playbook"})
    return rows


def load_rows_from_paths(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        for r in load_jsonl(p):
            rows.extend(rows_from_record(r))
    return dedupe_rows(rows)


def split_rows(rows: list[dict[str, Any]], test_ratio: float = 0.2, seed: int = 42):
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(str(r["label"]), []).append(r)
    train, test = [], []
    rng = random.Random(seed)
    for _lbl, items in by.items():
        items = list(items)
        rng.shuffle(items)
        n_test = max(1, int(len(items) * test_ratio)) if len(items) > 3 else (1 if len(items) > 1 else 0)
        test.extend(items[:n_test])
        train.extend(items[n_test:])
    rng.shuffle(train)
    rng.shuffle(test)
    return train, test


def build_intent_examples(*, seed_paths: list[Path], persona_rows: list[dict[str, Any]] | None = None, extra_paths: list[Path] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in seed_paths:
        for r in load_jsonl(p):
            rows.extend(rows_from_record(r))
    for r in persona_rows or []:
        rows.extend(rows_from_record(r))
    for p in extra_paths or []:
        for r in load_jsonl(p):
            rows.extend(rows_from_record(r))
    return dedupe_rows(rows)
