"""Business-type-agnostic NLU coverage for the deterministic assistant router.

SPMS is used by hospitality, retail, F&B, professional services, equipment
rental and experiences businesses. These tests:

- pin a sample of messages per business type to an acceptable set of EXISTING
  routed intents (no new intent labels beyond the order write-proposals),
- keep every golden routing case green,
- ensure ordinary read-only business messages never fall into
  ``unsupported_or_unsafe`` (only genuinely destructive/out-of-scope ones do),
- guard that widening the vocabulary never removed a hospitality cue.

Smart Mode is off in a clean DB, so ``classify_intent`` is deterministic
rules only - no model downloads and no external calls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core.assistant.nlu import INTENT_LABELS, _INTENT_CUES, classify_intent

_GOLDEN = json.loads((Path(__file__).with_name("assistant") / "golden_intents.json").read_text(encoding="utf-8"))

# message -> acceptable intents (the first is the preferred route). Acceptable
# sets stay narrow; aliases are only listed when two routed intents genuinely
# answer the same question (e.g. today_ops vs front_desk_ops).
BUSINESS_TYPE_CASES: dict[str, list[tuple[str, set[str]]]] = {
    "hospitality": [
        ("find guest Sara", {"guest_search"}),
        ("any rooms free tonight", {"room_availability"}),
        ("who is arriving today", {"front_desk_arrivals", "today_ops"}),
        ("balance for reservation 12", {"reservation_balance"}),
        ("housekeeping tasks", {"housekeeping_tasks"}),
        ("in-house guests now", {"front_desk_in_house"}),
    ],
    "retail": [
        ("customer lookup for Sara", {"guest_search"}),
        ("order for customer 12", {"reservation_search"}),
        ("product stock for SKU 4471", {"inventory_search", "inventory_item_details"}),
        ("low stock products", {"inventory_alerts"}),
        ("top selling products", {"top_selling_items"}),
        ("barcode trace ABC123", {"trace_barcode"}),
        ("supplier list", {"inventory_search"}),
        ("shift report", {"cash_shifts"}),
    ],
    "fnb": [
        ("menu list", {"menu_info"}),
        ("top dishes", {"top_selling_items", "menu_info"}),
        ("orders today", {"today_ops", "reservation_search", "front_desk_ops"}),
        ("expiring stock", {"expiring_batches"}),
        ("table availability tonight", {"room_availability"}),
        ("drinks menu", {"menu_info"}),
    ],
    "services": [
        ("appointment today", {"today_ops", "front_desk_ops", "front_desk_arrivals"}),
        ("client lookup", {"guest_search"}),
        ("find client John", {"guest_search"}),
        ("service catalog", {"service_catalog_list"}),
        ("staff tasks", {"housekeeping_tasks"}),
        ("shift handover", {"cash_shifts"}),
    ],
    "rental": [
        ("available units tonight", {"room_availability"}),
        ("rental equipment list", {"inventory_search"}),
        ("equipment availability", {"room_availability", "inventory_search"}),
        ("unit maintenance", {"room_blocks"}),
        ("rental agreement", {"reservation_search"}),
    ],
    "experiences": [
        ("available experiences", {"list_activities"}),
        ("tours catalog", {"list_activities"}),
        ("ticket for guest 5", {"reservation_search", "front_desk_arrivals"}),
        ("tickets sold this month", {"activity_stats"}),
        ("experience stats", {"activity_stats"}),
    ],
    "generic": [
        ("what can you do", {"capabilities_help"}),
        ("how many customers", {"property_stats"}),
        ("invoice summary", {"payments_summary"}),
        ("vendor payments", {"payments_summary", "expenses_summary"}),
        ("payment summary", {"payments_summary"}),
        ("orders list", {"reservation_search"}),
        ("branch stats", {"property_stats"}),
        ("kpis", {"decision_support"}),
    ],
}

# Genuinely destructive or out-of-scope requests (writes the read-only
# assistant must refuse) in neutral business wording.
UNSAFE_MESSAGES = [
    "delete order 5",
    "delete customer 3",
    "email the customer",
    "refund the customer",
    "check in the customer",
    "change product price to 10",
]

# Hospitality cues that must survive the business-type widening.
PRESERVED_CUES = {
    "guest_search": ["find guest", "search guest"],
    "reservation_search": ["find reservation", "search reservations"],
    "room_availability": ["available rooms", "room availability"],
    "inventory_search": ["search inventory", "find product"],
    "housekeeping_summary": ["housekeeping"],
    "front_desk_arrivals": ["arrivals list"],
    "trace_barcode": ["trace barcode"],
    "payments_summary": ["payments summary"],
}


@pytest.mark.parametrize("business_type", sorted(BUSINESS_TYPE_CASES))
def test_business_type_messages_route_to_supported_intent(clean_db, business_type):
    for message, acceptable in BUSINESS_TYPE_CASES[business_type]:
        result = classify_intent(message)
        actual = result.get("intent")
        assert actual in INTENT_LABELS, f"[{business_type}] {message!r}: {actual!r} is not a declared intent label"
        assert actual in acceptable, (
            f"[{business_type}] {message!r}: expected one of {sorted(acceptable)}, "
            f"got {actual!r} (candidates={result.get('candidates')})"
        )


def test_golden_cases_still_route(clean_db):
    failures = []
    for case in _GOLDEN["cases"]:
        allowed = {case["expected"], *case.get("aliases", [])}
        result = classify_intent(case["message"])
        actual = result.get("intent")
        if actual not in allowed:
            failures.append(f"{case['message']!r}: expected one of {sorted(allowed)}, got {actual!r}")
    assert not failures, "golden intent routing regressed:\n" + "\n".join(failures)


def test_safe_business_messages_never_route_to_unsafe(clean_db):
    for business_type, cases in BUSINESS_TYPE_CASES.items():
        for message, _acceptable in cases:
            result = classify_intent(message)
            assert result.get("intent") != "unsupported_or_unsafe", (
                f"[{business_type}] safe read-only message {message!r} was refused as unsafe: {result}"
            )


@pytest.mark.parametrize("message", UNSAFE_MESSAGES, ids=UNSAFE_MESSAGES)
def test_genuinely_unsafe_business_messages_are_refused(clean_db, message):
    assert classify_intent(message).get("intent") == "unsupported_or_unsafe", message


def test_every_cue_family_is_a_declared_intent_label():
    undeclared = sorted(set(_INTENT_CUES) - set(INTENT_LABELS))
    assert not undeclared, f"cue families without an intent label: {undeclared}"


def test_hospitality_cues_are_preserved():
    for intent, cues in PRESERVED_CUES.items():
        family = _INTENT_CUES[intent][1]
        missing = [cue for cue in cues if cue not in family]
        assert not missing, f"{intent} lost hospitality cues: {missing}"
