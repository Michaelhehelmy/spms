from __future__ import annotations

import json

from app_core.assistant import formatting, nlu
from app_core.assistant.tools import tool_search_reservations


def test_formatting_decision_support_list_dict_and_financial_summary():
    # Covers formatting.py missed lines: list branch (1025-1027), dict branch (1031-1033),
    # and financial_summary block (1047-1050).
    data = {
        "start": "2026-01-01",
        "end": "2026-01-31",
        "decision_support": {
            "risks": ["Occupancy dipped", {"note": "Weekend softness"}],
            "kpis": {"occupancy_pct": 72.5, "adr": 120.0},
            "summary": "Stable month overall.",
        },
        "financial_summary": {
            "revenue": 12000.0,
            "expenses": 4500.0,
            "note": "ok",
        },
    }

    out = formatting._fmt_decision_support(data)

    assert "Decision support for **2026-01-01 → 2026-01-31**" in out
    assert "**Risks:**" in out
    assert "- Occupancy dipped" in out
    assert '"note": "Weekend softness"' in out
    assert "**Kpis:**" in out
    assert "- occupancy_pct: 72.5" in out
    assert "Summary: Stable month overall." in out
    assert "**Financial summary:**" in out
    assert "- Revenue:" in out
    assert "- Note: **ok**" in out


def test_nlu_packages_applied_on_reservation_scores_intent():
    # Covers nlu.py line 1008 (reservation_packages_applied refinement).
    r = nlu.classify_intent("packages applied for reservation #12")
    assert r.get("intent") == "reservation_packages_applied"
    assert (r.get("slots") or {}).get("reservation_id") == 12


def test_tool_search_reservations_limit_floor(clean_db):
    # Covers tools.py line 770 (limit < 1 reset to 30).
    res = tool_search_reservations({"query": "", "limit": 0})
    assert isinstance(res, dict)
    # action unwrap returns the result payload (not necessarily {ok:...})
    assert res.get("limit") == 30
    assert "reservations" in res or "items" in res or "count" in res
