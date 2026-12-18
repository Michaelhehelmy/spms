"""Golden intent-routing set for the deterministic assistant NLU.

Smart Mode is off in a clean DB, so ``classify_intent`` is rules-only and
deterministic: no sklearn/sentence-transformers imports and no model downloads.

The golden JSON contains:
- ``cases``: message -> expected intent (+ optional equally-reasonable aliases).
- ``known_routing_bugs``: real misroutes found while curating the set. They are
  pinned with ``pytest.xfail`` (never deleted and never accepted as correct), so
  they show up in the run summary and turn into passing tests once fixed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core.assistant.common import INTENT_LABELS
from app_core.assistant.nlu import classify_intent

_GOLDEN_PATH = Path(__file__).with_name("golden_intents.json")
_GOLDEN = json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))
CASES = _GOLDEN["cases"]
KNOWN_BUGS = _GOLDEN["known_routing_bugs"]

# Domains the golden set must keep covering (task contract).
REQUIRED_CATEGORIES = {
    "guest_search",
    "reservation_search",
    "inventory",
    "expiring_batches",
    "today_ops",
    "balances",
    "capabilities",
    "menu",
    "rate_plans",
    "barcode_trace",
    "update_status",
    "health_check",
}


def _allowed(case: dict) -> set[str]:
    return {case["expected"], *case.get("aliases", [])}


def _check_case(case: dict) -> str:
    result = classify_intent(case["message"])
    actual = result.get("intent")
    allowed = _allowed(case)
    assert actual in INTENT_LABELS, f"{case['message']!r}: {actual!r} is not a declared INTENT_LABEL"
    assert actual in allowed, f"{case['message']!r}: expected one of {sorted(allowed)}, got {actual!r} ({result})"
    return actual


@pytest.mark.parametrize("case", CASES, ids=[c["message"] for c in CASES])
def test_golden_intent(clean_db, case):
    _check_case(case)


def test_golden_accuracy_threshold(clean_db):
    hits = sum(1 for case in CASES if classify_intent(case["message"])["intent"] in _allowed(case))
    accuracy = hits / len(CASES)
    assert accuracy >= 0.80, f"golden intent accuracy {accuracy:.0%} ({hits}/{len(CASES)}) below 80%"


def test_golden_covers_required_categories():
    covered = {c.get("category") for c in CASES}
    missing = REQUIRED_CATEGORIES - covered
    assert not missing, f"golden set lost coverage for: {sorted(missing)}"
    assert len(CASES) >= 20


def test_golden_expectations_are_declared_intents():
    for case in CASES:
        for label in _allowed(case):
            assert label in INTENT_LABELS, f"{case['message']!r}: unknown intent label {label!r}"


@pytest.mark.parametrize("case", KNOWN_BUGS, ids=[c["message"] for c in KNOWN_BUGS])
def test_known_routing_bugs(clean_db, case):
    actual = classify_intent(case["message"])["intent"]
    if actual == case["expected"]:
        return  # fixed: this entry can be moved back into `cases`
    assert actual == case["actual"], (
        f"{case['message']!r}: documented misroute was {case['actual']!r}, now {actual!r}; "
        "update the bug ledger instead of hiding it"
    )
    pytest.xfail(f"known routing bug: expected {case['expected']}, got {actual} - {case['reason']}")
