from __future__ import annotations

from typing import Any, Callable

import pytest

from app_core.assistant import formatting as f


def test_friendly_open_returns_nonempty_text_exactly() -> None:
    assert f._friendly_open("") == "Sure — here's what I found based on real app data."
    assert f._friendly_open("   ") == "Sure — here's what I found based on real app data."
    assert f._friendly_open(None) == "Sure — here's what I found based on real app data."  # type: ignore[arg-type]
    assert f._friendly_open("  Real answer.  ") == "Real answer."
    assert f._friendly_open("Real answer.") == "Real answer."


def test_fmt_capabilities_duplicate_categories_and_mcp() -> None:
    out = f._fmt_capabilities(
        {
            "capabilities": [
                {"category": "Reports"},
                {"name": "reports"},
                {"category": ""},
                {"category": "note"},
                {"category": "notes"},
                "Reports",
                "reports",
                "Guests",
                "x" * 61,
                "bad " * 30,
                "agent_brain",
                "json",
                "",
                123,
                None,
            ],
            "mcp": {"available": True, "writes_enabled": False, "read_tools_registered": 2, "write_tools_registered": 0},
        }
    )
    areas_line = next(line for line in out.splitlines() if line.startswith("**Areas:**"))
    assert areas_line == "**Areas:** Reports, Guests"
    assert out.count("- MCP mode: **read-only (default)**; read tools registered: **2**; write/action tools registered: **0**.") == 1
    assert "agent_brain" not in areas_line
    assert "json" not in areas_line


def test_fmt_today_ops_daily_ops_list_and_scalar_and_string() -> None:
    out = f._fmt_today_ops(
        {
            "date": "2026-12-09",
            "daily_ops": {
                "arrivals": [1, 2],
                "departures": [],
                "in_house": [3],
                "stayovers": 4,
                "extra": 5,
            },
        }
    )
    assert "- Arrivals: **2**" in out
    assert "- Departures: **0**" in out
    assert "- In House: **1**" in out
    assert "- Stayovers: **4**" in out
    assert "- Extra" not in out

    text = f._fmt_today_ops({"daily_ops": "line1\n\nline2"})
    assert "Ops details:\nline1\nline2" in text


def test_fmt_report_scalar_string_metric_and_money_metric() -> None:
    out = f._fmt_report(
        {
            "start": "a",
            "end": "b",
            "report": {
                "revenue_total": 10,  # money only for names containing money tokens; scalar fallback otherwise
                "revenue": 12.5,  # money branch because revenue token
                "custom_note": "hello",
                "custom_number": 3,
                "custom_bool": True,
                "custom_none": None,
            },
        }
    )
    assert "- Revenue Total: **10.00**" in out
    assert "- Revenue: **12.50**" in out
    assert "- Custom Note: **hello**" in out
    assert "- Custom Number: **3.00**" in out
    assert "Custom Bool" not in out
    assert "Custom None" not in out


def test_simple_error_and_empty_returns_exact() -> None:
    error = {"error": "boom"}
    cases: list[tuple[Callable[[dict], str], str]] = [
        (f._fmt_outstanding, "I couldn’t load outstanding balances (boom)."),
        (f._fmt_inventory_alerts, "I couldn’t load inventory alerts (boom)."),
        (f._fmt_top_sellers, "I couldn’t load top sellers (boom)."),
        (f._fmt_expenses, "I couldn’t load expenses (boom)."),
        (f._fmt_sales_breakdown, "I couldn’t load sales breakdown (boom)."),
        (f._fmt_pipeline, "I couldn’t load the reservation pipeline (boom)."),
        (f._fmt_housekeeping, "I couldn’t load housekeeping summary (boom)."),
        (f._fmt_availability, "I couldn’t check availability (boom)."),
        (f._fmt_menu, "I couldn’t load the menu (boom)."),
        (f._fmt_rate_plans, "I couldn’t load rate plans (boom)."),
        (f._fmt_integrity, "I couldn’t run the integrity/health check (boom)."),
        (f._fmt_recent_activity, "I couldn’t load recent activity (boom)."),
        (f._fmt_activities_catalog, "I couldn’t load activities (boom)."),
        (f._fmt_activity_stats, "I couldn’t load activity stats (boom)."),
        (f._fmt_activity_bookings, "I couldn’t load activity bookings (boom)."),
        (f._fmt_reservation, "I couldn’t load the reservation (boom)."),
        (f._fmt_guest_search, "I couldn’t search guests (boom)."),
        (f._fmt_guest_profile, "I couldn’t load that guest profile (boom)."),
        (f._fmt_guest_last_visit, "I couldn’t load the last visit (boom)."),
        (f._fmt_guest_top_items, "I couldn’t load top ordered items (boom)."),
        (f._fmt_guest_last_visit_spend, "I couldn’t load last-visit spend (boom)."),
        (f._fmt_guest_portfolio, "I couldn’t load the guest portfolio (boom)."),
        (f._fmt_decision_support, "I couldn’t load decision support (boom)."),
        (f._fmt_reservation_search, "I couldn’t search reservations (boom)."),
        (f._fmt_inventory_search, "I couldn’t search inventory (boom)."),
        (f._fmt_inventory_item_details, "I couldn’t load that inventory item (boom)."),
        (f._fmt_walkin_sales_summary, "I couldn’t load walk-in sales (boom)."),
        (f._fmt_payments_summary, "I couldn’t load payments summary (boom)."),
        (f._fmt_reservation_groups, "I couldn’t load reservation groups (boom)."),
        (f._fmt_packages_list, "I couldn’t load packages (boom)."),
        (f._fmt_cash_shifts, "I couldn’t load cash shifts (boom)."),
        (f._fmt_night_audit_runs, "I couldn’t load night audit runs (boom)."),
        (f._fmt_room_blocks, "I couldn’t load room blocks (boom)."),
        (f._fmt_housekeeping_tasks, "I couldn’t load housekeeping tasks (boom)."),
        (f._fmt_reservation_packages_applied, "I couldn’t load reservation packages (boom)."),
        (f._fmt_reservation_group_detail, "I couldn’t load reservation group (boom)."),
        (f._fmt_housekeeping_ops_report, "I couldn’t load housekeeping ops report (boom)."),
        (f._fmt_rate_rules_list, "I couldn’t load rate rules (boom)."),
        (f._fmt_service_catalog_list, "I couldn’t load service catalog (boom)."),
        (f._fmt_discount_vouchers_list, "I couldn’t load discount vouchers (boom)."),
        (f._fmt_approvals_list, "I couldn’t load approvals (boom)."),
        (f._fmt_approval_detail, "I couldn’t load approval details (boom)."),
        (f._fmt_reservation_financial_integrity, "I couldn’t verify reservation financial integrity (boom)."),
    ]
    for fn, expected in cases:
        assert fn(error) == expected, fn.__name__

    assert f._fmt_activities_catalog({}) == (
        "No activities/trips are registered yet. You can register them in **POS / Inventory → Activities / Trips**."
    )
    assert f._fmt_activity_stats({}) == "No activity/trip statistics available yet."
    assert f._fmt_activity_bookings({}) == "No booked activities/trips found for the selected filter (real data)."


def test_expenses_more_than_twelve_categories() -> None:
    cats = [{"category": f"C{i}", "total": i, "net": i, "vat": 0, "count": 1} for i in range(14)]
    out = f._fmt_expenses({"start": "s", "end": "e", "total": 1, "by_category": cats})
    assert "- …and 2 more categories." in out
    assert "C12" not in out
    assert "C11" in out


def test_pipeline_more_than_ten_upcoming() -> None:
    upcoming = [{"id": i, "guest_name": f"G{i}", "check_in_date": "a", "check_out_date": "b"} for i in range(12)]
    out = f._fmt_pipeline({"by_status": {"Reserved": 1}, "upcoming_arrivals_7d": upcoming})
    assert "  - …and 2 more." in out


def test_availability_more_than_fifteen_uses_count() -> None:
    rooms = [{"room_number": i, "base_price": 1} for i in range(16)]
    out = f._fmt_availability({"start": "s", "end": "e", "rooms": rooms, "available_count": 17})
    assert "- …and 2 more." in out  # count=17, shown 15
    assert "- …and 1 more." not in out


def test_menu_active_inactive_and_more_than_twenty() -> None:
    meals = [{"name": f"M{i}", "selling_price": i, "active": bool(i % 2), "description": "d"} for i in range(22)]
    out = f._fmt_menu({"meals": meals})
    assert "M0 — $0.00 (inactive)" in out or "M0 — $0.00 (inactive): d" in out or "(inactive)" in out
    assert "M1 — $1.00 (active)" in out or "(active)" in out
    assert "- …and 2 more." in out
    active_only = f._fmt_menu({"meals": [{"name": "A", "active": True}, {"name": "B", "active": False}]})
    assert "(active)" in active_only and "(inactive)" in active_only


def test_recent_activity_more_than_twenty() -> None:
    rows = [{"at": str(i), "action": "A", "detail": "D"} for i in range(22)]
    out = f._fmt_recent_activity({"recent_audit": rows})
    assert "- …and 2 more." in out


def test_activity_catalog_stats_bookings_overflow_and_render() -> None:
    items = [{"name": f"A{i}", "id": i, "unit_price": 1} for i in range(27)]
    out = f._fmt_activities_catalog({"activities": items})
    assert "- …and 2 more." in out

    stats = [{"activity_name": f"A{i}", "activity_id": i, "bookings": 1} for i in range(22)]
    out = f._fmt_activity_stats({"activity_stats": stats})
    assert "- …and 2 more." in out

    bookings = [{"activity_name": f"A{i}", "quantity": 1, "unit_price": 1} for i in range(22)]
    out = f._fmt_activity_bookings({"bookings": bookings, "count": 22})
    assert "- …and 2 more." in out


def test_reservation_summary_all_optional_fields() -> None:
    out = f._fmt_reservation(
        {
            "reservation_id": 12,
            "guest_name": "Guest",
            "guest_id": 3,
            "status": "Reserved",
            "room_number": "101",
            "room_type": "King",
            "check_in_date": "2026-12-01",
            "check_out_date": "2026-12-02",
            "nights": 1,
            "source": "Direct",
            "rate_plan": "Flex",
            "agreed_nightly_rate": 100,
            "tax_amount": 5,
            "pos_count": 2,
            "notes": "hello " * 50,
        }
    )
    assert "- Guest: Guest" in out
    assert "- Source: Direct" in out
    assert "- Nightly rate: 100.00" in out
    assert "- Tax: 5.00" in out
    assert "- POS/activity items: 2" in out
    assert "- Notes: hello" in out


def test_guest_search_more_than_ten_and_profile_flat_and_notes() -> None:
    guests = [{"id": i, "name": f"G{i}"} for i in range(12)]
    out = f._fmt_guest_search({"query": "G", "guests": guests})
    assert "- …and 2 more." in out

    profile = f._fmt_guest_profile({"id": 1, "name": "Flat", "notes": "n" * 200, "recent_reservations": []})
    assert "**Flat** (#1, real data):" in profile
    assert "- Notes: " + "n" * 159 + "…" in profile


def test_guest_last_visit_source_and_guest_top_and_spend_errors() -> None:
    out = f._fmt_guest_last_visit(
        {
            "guest_id": 1,
            "found": True,
            "last_visit": {"reservation_id": 2, "source": "Direct", "status": "Checked Out"},
        }
    )
    assert "- Source: Direct" in out

    top_error = f._fmt_guest_top_items({"error": "boom"})
    assert top_error == "I couldn’t load top ordered items (boom)."

    spend_error = f._fmt_guest_last_visit_spend({"error": "boom"})
    assert spend_error == "I couldn’t load last-visit spend (boom)."


def test_guest_portfolio_more_than_eight_trips() -> None:
    trips = [{"id": i, "check_in_date": "a", "check_out_date": "b"} for i in range(10)]
    out = f._fmt_guest_portfolio({"guest": {"id": 1, "name": "G"}, "trips": trips})
    assert "- …and 2 more stays (open the guest portfolio in the app for full per-stay detail)." in out


def test_inventory_item_money_format_failure_falls_back_original(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(value: object) -> str:
        raise ValueError("bad money")

    monkeypatch.setattr(f, "_fmt_money", explode)
    out = f._fmt_inventory_item_details({"item": {"id": 1, "name": "I", "selling_price": "not-money", "unit_cost": "nope"}})
    assert "- Selling price: **not-money**" in out
    assert "- Unit cost: **nope**" in out


def test_night_audit_exception_json_non_list_and_overflow_fields() -> None:
    class ExplodingList(list[Any]):
        def __bool__(self) -> bool:
            return True

        def __len__(self) -> int:
            raise RuntimeError("len failed")

    runs: list[dict[str, Any]] = [{"id": 1, "exceptions_json": ExplodingList([1])}]
    out = f._fmt_night_audit_runs({"night_audit_runs": runs})
    assert "exceptions **0**" in out

    out = f._fmt_night_audit_runs({"night_audit_runs": [{"id": 1, "exceptions_json": "not-list"}]})
    assert "exceptions **0**" in out


def test_reservation_financial_integrity_more_than_ten_warnings() -> None:
    warnings = [{"type": "w", "n": i} for i in range(12)]
    out = f._fmt_reservation_financial_integrity({"reservation_id": 1, "ok": False, "warnings": warnings})
    assert "  - …and 2 more" in out


def test_proactive_suggestions_inventory_alerts_variants_and_duplicate_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Want to see top-selling items to prioritize what to restock?" in f._proactive_suggestions("inventory_alerts", {"alerts": {"low": [1]}})
    assert "Want to check batches expiring soon or top-selling items?" in f._proactive_suggestions("inventory_alerts", {"alerts": {}})
    assert "Want to check batches expiring soon or top-selling items?" in f._proactive_suggestions("inventory_alerts", {"alerts": {"low": [], "negative": []}})


def test_proactive_suggestions_guest_portfolio_matrix() -> None:
    outst = f._proactive_suggestions("guest_portfolio", {"guest": {"id": 1}, "stats": {"total_outstanding": 5}})
    assert outst == ["This guest has an outstanding balance — want details on which reservation is due?"]
    gid = f._proactive_suggestions("guest_portfolio", {"guest_id": 1, "stats": {"total_outstanding": 0}})
    assert gid == ["Want to see booked activities/trips for guest #1?"]
    neither = f._proactive_suggestions("guest_portfolio", {})
    assert neither == ["Want to see this guest’s booked activities or last visit details?"]
    # Non-numeric outstanding triggers the guarded fallback path in the first proactive section.
    fallback = f._proactive_suggestions("guest_portfolio", {"guest_id": 2, "stats": {"total_outstanding": "bad"}})
    assert fallback == []  # first section aborted before adding a suggestion


def test_proactive_suggestions_guest_search_reservation_summary_and_secondary_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert f._proactive_suggestions("guest_search", {"guests": []}) == []
    assert f._proactive_suggestions("guest_search", {"guests": [{"id": 1}]}) == ["Tell me the guest ID to open their full portfolio or last visit."]
    assert f._proactive_suggestions("reservation_summary", {"reservation_id": 1, "balance_due": 0}) == ["Want the guest portfolio or related reservation group details?"]
    assert f._proactive_suggestions("reservation_summary", {"reservation_id": 1, "balance_due": 1}) == [
        "Reservation #1 has a balance due — want the folio breakdown?"
    ]
    assert f._proactive_suggestions("expiring_batches", {"count": "bad"}) == []  # both proactive sections reject bad counts


def test_fmt_report_keys_order_scalar_non_money_metric() -> None:
    out = f._fmt_report({"report": {"occupancy_pct": 42}})
    assert "- Occupancy Pct: **42**" in out
    assert "- Occupancy Pct: **42.00**" not in out


def test_approvals_list_executed_at_marker() -> None:
    out = f._fmt_approvals_list(
        {"approvals": [{"id": 1, "status": "executed", "created_at": "2026-12-01", "executed_at": "2026-12-02"}]}
    )
    assert "2026-12-01" in out
    assert "executed" in out


def test_proactive_suggestions_skips_blank_and_duplicate_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    class BlankStr:
        def strip(self) -> str:
            return ""

    monkeypatch.setattr(f, "str", lambda value: BlankStr(), raising=False)
    assert f._proactive_suggestions("capabilities_help", {}) == []


def test_apply_proactive_empty_answer_and_blank_pick(monkeypatch: pytest.MonkeyPatch) -> None:
    assert f._apply_proactive("x", {}, "") == ""
    assert f._apply_proactive("x", {}, "   ") == "   "

    monkeypatch.setattr(f, "_proactive_suggestions", lambda intent, data, answer_text="": [""])
    assert f._apply_proactive("x", {}, "Base answer.") == "Base answer."


def test_local_talking_rephrase_empty_formatted_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f, "_format_for_intent", lambda intent, data, fallback_title="Result": "   ")
    assert f._local_talking_rephrase("hello", {"intent": "unknown", "data": {}}) == (
        "I can help with that using real app data. What would you like to know?"
    )
