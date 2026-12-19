#!/usr/bin/env python3
"""Expand the assistant intent dataset across business types.

The NLU cue families in ``app_core.assistant.nlu._INTENT_CUES`` are the single
source of truth for deterministic intent routing. This script walks every
family and wraps each cue with vocabulary from a business-type bank so the
training data covers the businesses SPMS serves: hospitality, retail, F&B,
professional services, equipment rental and experiences (plus a generic bank).

Generation is fully deterministic (no RNG, no external calls): the business
type, entity, place and wrapper for a cue are picked from its position in the
family. Rows are deduped by normalized text against every row already in
``data/assistant_nlu/intents_seed.jsonl`` and within the generated batch, then
appended to that file by default with ``source="business_type_expansion"``.

    python scripts/expand_intent_dataset.py --dry-run   # report only
    python scripts/expand_intent_dataset.py             # append for real
    python scripts/expand_intent_dataset.py --out /tmp/new_rows.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core.assistant.common import SEED_INTENTS_PATH, _norm_text  # noqa: E402
from app_core.assistant.nlu import _INTENT_CUES  # noqa: E402

SOURCE = "business_type_expansion"

BUSINESS_TYPES = (
    "hospitality",
    "retail",
    "fnb",
    "services",
    "rental",
    "experiences",
    "generic",
)

# Vocabulary banks: entity/object/place phrases a manager in each business
# type would actually type. Kept small on purpose - cues carry the meaning.
BANKS = {
    "hospitality": {
        "business": "the hotel",
        "entity": ("guest Sara", "room 101", "reservation 12", "the in-house guest"),
        "object": ("room", "reservation", "guest folio", "housekeeping task"),
        "place": ("the front desk", "the Main Street property", "the Riverside branch"),
    },
    "retail": {
        "business": "the retail store",
        "entity": ("customer Sara", "SKU 4471", "order 1042", "the supplier invoice"),
        "object": ("product", "order", "invoice", "stock item"),
        "place": ("the Downtown store", "the Main Street shop", "the warehouse"),
    },
    "fnb": {
        "business": "the restaurant",
        "entity": ("table 4", "the lunch order", "menu item 7", "the kitchen team"),
        "object": ("dish", "order", "receipt", "ingredient"),
        "place": ("the dining room", "the Downtown restaurant", "the bar"),
    },
    "services": {
        "business": "the clinic",
        "entity": ("client Sara", "appointment 9", "service package 3", "the consultant"),
        "object": ("appointment", "invoice", "service", "staff member"),
        "place": ("the Downtown office", "the Main Street clinic", "the Riverside branch"),
    },
    "rental": {
        "business": "the rental desk",
        "entity": ("customer Sara", "rental unit 12", "equipment order 88", "the depot"),
        "object": ("unit", "rental agreement", "invoice", "equipment item"),
        "place": ("the Downtown depot", "the Main Street counter", "the warehouse"),
    },
    "experiences": {
        "business": "the tour operator",
        "entity": ("guest Sara", "tour ticket 55", "experience booking 3", "the guide"),
        "object": ("experience", "ticket", "booking", "tour"),
        "place": ("the ticket desk", "the Downtown office", "the beach location"),
    },
    "generic": {
        "business": "the business",
        "entity": ("customer Sara", "order 1042", "invoice 77", "the branch manager"),
        "object": ("order", "invoice", "item", "shift"),
        "place": ("the Downtown branch", "the Main Street location", "head office"),
    },
}

WRAPPERS = (
    "{cue} for {entity}",
    "{cue} at {place}",
    "please {cue}",
    "{cue} today",
    "{cue} this week",
    "can you {cue}",
    "{cue} - {business}",
    "{cue} for {place}",
)

# Greetings are short social openers; wrapping them ("hi for guest Sara")
# would only add noise.
_NO_WRAP_INTENTS = {"greeting_smalltalk"}

# Cues that already end in a preposition must not get another one from the
# wrapper ("create order for" + "for guest Sara" -> "create order for guest Sara").
_DANGLING_TAILS = {"for", "to", "with", "on", "of", "at", "by", "from", "in"}


def _render_wrapper(wrapper: str, cue: str, bank: dict) -> str:
    text = wrapper.format(
        cue=cue,
        entity=bank["entity"],
        place=bank["place"],
        business=bank["business"],
    )
    tokens = cue.split()
    if tokens and tokens[-1] in _DANGLING_TAILS:
        text = text.replace(f"{cue} for ", f"{cue} ").replace(f"{cue} at ", f"{cue} ")
    return text


def load_seed_rows(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def generate_rows(cues=None, existing_rows=None):
    """Deterministically expand the cue families into labeled rows.

    Returns ``(rows, stats)`` where stats has per-business-type and per-label
    counts. Existing rows are only used for dedupe (normalized text).
    """
    cues = _INTENT_CUES if cues is None else cues
    existing_rows = existing_rows or []
    seen = {_norm_text(str(r.get("text") or "")) for r in existing_rows}
    seen.discard("")
    rows: list[dict] = []
    by_type: Counter = Counter()
    by_label: Counter = Counter()
    # A cue shared by several families is ambiguous: assigning it to whichever
    # family is iterated first injects label noise, so skip shared cues.
    cue_owners: dict[str, set[str]] = {}
    for intent, (_w, family_cues) in cues.items():
        for cue in family_cues:
            key = _norm_text(str(cue or ""))
            if key:
                cue_owners.setdefault(key, set()).add(intent)
    skipped_shared = 0
    for intent, (_weight, family_cues) in cues.items():
        for i, cue in enumerate(family_cues):
            cue = str(cue or "").strip()
            if not cue:
                continue
            if len(cue_owners.get(_norm_text(cue), set())) > 1:
                skipped_shared += 1
                continue
            btype = BUSINESS_TYPES[i % len(BUSINESS_TYPES)]
            bank = BANKS[btype]
            texts = [cue]
            if intent not in _NO_WRAP_INTENTS:
                selected_bank = {
                    "entity": bank["entity"][i % len(bank["entity"])],
                    "place": bank["place"][i % len(bank["place"])],
                    "business": bank["business"],
                }
                texts.append(_render_wrapper(WRAPPERS[i % len(WRAPPERS)], cue, selected_bank))
            for text in texts:
                key = _norm_text(text)
                if not key or key in seen:
                    continue
                seen.add(key)
                rows.append({"text": text, "label": intent, "source": SOURCE})
                by_type[btype] += 1
                by_label[intent] += 1
    stats = {
        "existing_rows": len(existing_rows),
        "new_rows": len(rows),
        "skipped_shared_cues": skipped_shared,
        "by_business_type": dict(sorted(by_type.items())),
        "by_label": dict(sorted(by_label.items())),
    }
    return rows, stats


def append_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_newline = path.exists() and path.stat().st_size > 0
    if needs_newline:
        with path.open("rb") as fh:
            fh.seek(-1, 2)
            needs_newline = fh.read(1) != b"\n"
    with path.open("a", encoding="utf-8") as fh:
        if needs_newline:
            fh.write("\n")
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--out",
        default=None,
        help="write only the new rows to this JSONL file instead of appending them to the seed file",
    )
    ap.add_argument("--dry-run", action="store_true", help="report what would be added without writing anything")
    ap.add_argument("--seed", default=str(SEED_INTENTS_PATH), help="seed file used for dedupe (and default output)")
    args = ap.parse_args(argv)

    seed_path = Path(args.seed)
    existing = load_seed_rows(seed_path)
    rows, stats = generate_rows(existing_rows=existing)

    target = Path(args.out) if args.out else seed_path
    if not args.dry_run:
        if args.out:
            write_rows(target, rows)
        else:
            append_rows(target, rows)
    stats["mode"] = "dry_run" if args.dry_run else ("wrote_new_rows" if args.out else "appended")
    stats["output"] = None if args.dry_run else str(target)
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
