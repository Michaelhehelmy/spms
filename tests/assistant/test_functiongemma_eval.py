"""Real-model FunctionGemma intent-routing eval (marked assistant_ml).

Runs only when a FunctionGemma backend is configured:

    ASSISTANT_FUNCTION_GEMMA_URL=http://127.0.0.1:39090 pytest tests/assistant/test_functiongemma_eval.py
    # or ASSISTANT_FUNCTION_GEMMA_PATH=/path/to/functiongemma.gguf

The threshold is calibrated from a real run of FunctionGemma 270M IT
(Q4_K_M): it is a routing *aid*, not an authority, so the bar is deliberately
modest and the test never executes tools.
"""

from __future__ import annotations

import os

import pytest

from app_core.assistant import function_calling

pytestmark = pytest.mark.assistant_ml

# (message, acceptable intents). Kept small and unambiguous; the model is 270M.
EVAL_CASES = (
    ("find my guest Ahmed", {"guest_search"}),
    ("show reservations for Sara", {"reservation_search"}),
    ("what expires soon?", {"expiring_batches"}),
    ("trace barcode LOT-123", {"trace_barcode"}),
    ("show me the menu", {"menu_info"}),
    ("rate plans", {"rate_plans"}),
    ("low stock items", {"inventory_alerts"}),
    ("how many rooms do I have?", {"property_stats", "occupancy_summary"}),
    ("run a health check", {"health_diagnostics"}),
    ("what is my business type?", {"property_stats"}),
)

# Calibrated floor from a real run of FunctionGemma 270M IT Q4_K_M (40%:
# 4/10 routes correct, several requests produce no call). This is a
# regression floor for an optional aid tier - SetFit/sklearn/rules remain the
# fallback and strong rule matches always outrank it.
MIN_ACCURACY = 0.4


def _backend_configured() -> bool:
    return bool(os.environ.get("ASSISTANT_FUNCTION_GEMMA_URL")) or function_calling.resolve_model_path() is not None


@pytest.fixture(scope="module", autouse=True)
def _require_model():
    if not _backend_configured():
        pytest.skip("FunctionGemma backend not configured (ASSISTANT_FUNCTION_GEMMA_URL/PATH)")


def test_functiongemma_routes_real_messages():
    hits = 0
    misses = []
    for message, acceptable in EVAL_CASES:
        result = function_calling.route_intent(message)
        intent = (result or {}).get("intent")
        if intent in acceptable:
            hits += 1
        else:
            misses.append((message, intent, sorted(acceptable)))
    accuracy = hits / len(EVAL_CASES)
    assert accuracy >= MIN_ACCURACY, (
        f"FunctionGemma accuracy {accuracy:.0%} below calibrated floor {MIN_ACCURACY:.0%}; misses={misses}"
    )
