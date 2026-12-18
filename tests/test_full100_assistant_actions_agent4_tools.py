from __future__ import annotations

from types import SimpleNamespace

import pytest

from app_core.assistant import tools


def test_tool_list_capabilities_missed_paths(monkeypatch, clean_db):
    # 98-99: load_brain raises
    import app_core.assistant.brain as brain

    monkeypatch.setattr(brain, "load_brain", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    out = tools.tool_list_capabilities()
    assert out["capabilities"] == ["Assistant capabilities are temporarily unavailable."]

    # 58-64: empty list_enabled -> tries to register TOOLS then fails => falls back to []
    class FakeBrain:
        name = "b"
        boundaries = []

        def tools(self, enabled_only=True):
            return []

        def skills(self, enabled_only=True):
            return []

    monkeypatch.setattr(brain, "load_brain", lambda: FakeBrain())

    import app_core.assistant.tool_registry as tr

    monkeypatch.setattr(tr.REGISTRY, "list_enabled", lambda: [])
    monkeypatch.setattr(tr, "register_tools_dict", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reg fail")))
    out2 = tools.tool_list_capabilities()
    # should still return structured response; all_tools fell back to []
    assert out2["agent"]["name"] == "b"
    assert out2["mcp"]["available"] is True
    assert out2["mcp"]["read_tools_registered"] == 0

    # 85-86: force exception inside try after load_brain by making REGISTRY.list_enabled raise
    monkeypatch.setattr(tr.REGISTRY, "list_enabled", lambda: (_ for _ in ()).throw(RuntimeError("boom2")))
    out3 = tools.tool_list_capabilities()
    assert out3["mcp"] == {"available": False}


def test_tool_guest_guards_and_last_visit_spend(monkeypatch):
    # 139
    assert tools.tool_get_guest_last_visit_spend({})["error"] == "guest_id is required"
    # 144
    monkeypatch.setattr(tools, "_read", lambda name, *a, **k: {"last_visit": {}} if name == "assistant_get_guest_last_visit" else None)
    out = tools.tool_get_guest_last_visit_spend({"guest_id": 1})
    assert out["spend"] is None
    # 156
    assert tools.tool_get_guest_portfolio({})["error"] == "guest_id is required"


def test_business_partner_briefing_watchouts_and_actions(monkeypatch):
    # Craft _read to trigger specific branches: 542,556,560,605,637
    def fake_read(name, *args, **kwargs):
        if name == "get_property_stats":
            return {"total_rooms": 10, "active_guests": 2, "occupied_rooms": 2, "total_revenue_all_time": 1000}
        if name == "get_front_desk_summary":
            return {"arrivals_today": 1, "departures_today": 1, "occupancy_pct": 20, "clean": 1, "dirty": 0, "maint": 2}
        if name == "report_pl_statement":
            return {"revenue": 100.0, "expenses": 150.0, "net_profit": -50.0}
        if name == "get_occupancy_for_window":
            return {"pct": 10, "adr": 50, "revpar": 5}
        if name == "list_reservation_balances":
            return []
        if name == "get_inventory_alerts":
            return {"low_stock": [], "overstock": []}
        if name == "get_top_selling_items":
            return []
        if name == "verify_ledger_integrity":
            return {"ok": True}
        return {}

    monkeypatch.setattr(tools, "_read", fake_read)
    # also monkeypatch tool_get_top_selling_items used inside briefing
    monkeypatch.setattr(tools, "tool_get_top_selling_items", lambda args=None: {"top_items": []})
    out = tools.tool_business_partner_briefing({"start": "2026-01-01", "end": "2026-01-31"})
    watch = "\n".join(out["insights"]["watchouts"])
    good = "\n".join(out["insights"]["good"])
    actions = "\n".join(out["insights"]["actions"])
    assert "Maintenance" in watch  # 542
    assert "negative for the period" in watch  # 556
    assert "Expenses exceed revenue" in watch  # 560
    assert "Inventory levels within thresholds" in good  # 605
    assert "Review expense drivers" in actions  # 637


def test_tool_limits_and_simple_guards(monkeypatch):
    # 770,804,806: limit clamping (pass limit < 1 and > max)
    import app_core.commands as cmd

    captured = []

    def fake_execute(name, args, ctx=None, **k):
        captured.append((name, dict(args)))
        # search_inventory expects rows list; search_reservations can return anything
        if name == "search_inventory":
            return SimpleNamespace(unwrap=lambda: [])
        return SimpleNamespace(unwrap=lambda: {"ok": True, "args": dict(args)})

    monkeypatch.setattr(cmd, "execute_action", fake_execute)

    # search_reservations limit < 1
    tools.tool_search_reservations({"limit": 0})
    assert captured[-1][0] == "search_reservations"
    assert captured[-1][1]["limit"] == 30

    # search_inventory limit < 1 and > 150
    tools.tool_search_inventory({"limit": 0})
    assert captured[-1][0] == "search_inventory"
    assert captured[-1][1]["limit"] == 40
    tools.tool_search_inventory({"limit": 999})
    assert captured[-1][1]["limit"] == 150

    # 1135, 1149
    assert tools.tool_get_approval({})["error"] == "approval_id is required"
    assert tools.tool_verify_reservation_financials({})["error"] == "reservation_id is required"


def test_tool_list_groups_and_packages_and_build_tools(monkeypatch):
    # 895 and 932
    monkeypatch.setattr(tools, "_read", lambda name, *a, **k: [
        {
            "id": 1, "name": "G1", "group_type": "tour", "status": "active", "member_count": 1,
            "totals": {}, "contact_name": "C",
            "members": [{"reservation_id": 10, "guest_name": "A", "room_number": "101", "reservation_status": "Reserved", "check_in_date": "2026-01-01", "check_out_date": "2026-01-02", "balance_due": 0, "role": "lead"}],
        }
    ] if name == "list_reservation_groups" else [
        {"id": 2, "name": "Pkg", "items": [{"id": 1, "description": "d", "service_name": "s", "quantity": 1, "unit_price": 5.0}]}
    ])
    g = tools.tool_list_reservation_groups({})
    assert g["count"] == 1
    assert g["groups"][0]["members"][0]["reservation_id"] == 10

    p = tools.tool_list_packages({})
    assert p["count"] == 1
    assert p["packages"][0]["items"][0]["description"] == "d"

    # 1716: _build_tools skips non-dict
    out = tools._build_tools({"ok": {"description": "x"}, "bad": "nope"})
    assert "ok" in out
    assert "bad" not in out
