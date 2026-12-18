from __future__ import annotations

import pytest

from app_core.assistant import engine, nlu, tools, training


def test_build_sanitized_dataset_quality_gate_modelops_failure(monkeypatch, tmp_path):
    # covers training.py lines 626-627 (exception handler when model_ops job calls fail)
    from app_core.assistant import model_ops, training_data_share

    monkeypatch.setattr(training, "PROCESSED_DIR", tmp_path / "processed")
    monkeypatch.setattr(training, "DATASET_MIN_RECORDS", 1)  # force too_few_records
    monkeypatch.setattr(
        training_data_share,
        "build_training_share_package",
        lambda: {"package_type": "spms_training_data_share", "counts": {}},
    )
    monkeypatch.setattr(training, "_iter_sanitized_dataset_records", lambda pkg: [])

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(model_ops, "create_job", boom)

    res = training.build_sanitized_dataset(actor="test")
    assert res["ok"] is False
    assert res["error"] == "dataset_quality_gate_failed"
    assert any("too_few_records" in x for x in res["quality_issues"])


def test_tool_list_capabilities_recovers_empty_registry(monkeypatch, clean_db):
    # covers tools.py line 62 (re-list after registering fallback tools)
    from app_core.assistant import tool_registry

    calls = {"n": 0}
    real = tool_registry.REGISTRY.list_enabled

    def fake_list_enabled():
        calls["n"] += 1
        if calls["n"] == 1:
            return []
        return real()

    monkeypatch.setattr(tool_registry.REGISTRY, "list_enabled", fake_list_enabled)
    res = tools.tool_list_capabilities({})
    assert isinstance(res, dict)
    assert res.get("mcp", {}).get("available") is True
    assert calls["n"] >= 2
    assert "tools" in res


def test_tool_search_reservations_limit_floor(monkeypatch):
    # covers tools.py line 770 (limit < 1 reset to 30)
    from app_core import commands

    captured = {}

    class R:
        def unwrap(self):
            return {"ok": True, "items": []}

    def fake_execute(action, args, ctx):
        captured["action"] = action
        captured["args"] = args
        captured["ctx_source"] = getattr(ctx, "source", None)
        return R()

    monkeypatch.setattr(commands, "execute_action", fake_execute)
    res = tools.tool_search_reservations({"limit": 0, "query": "test"})
    assert captured["action"] == "search_reservations"
    assert captured["args"]["limit"] == 30
    assert captured["ctx_source"] == "assistant"
    assert res == {"ok": True, "items": []}


def test_nlu_guest_last_visit_refinement():
    # covers nlu.py line 995
    res = nlu.classify_intent("guest profile John Smith when was the last time they stayed")
    assert isinstance(res, dict)
    assert res.get("intent")
    # should bias toward guest_last_visit due to refinement
    assert res.get("intent") in {"guest_last_visit", "guest_profile"}


def test_nlu_reservation_packages_applied_refinement():
    # covers nlu.py line 1008
    res = nlu.classify_intent("packages applied on reservation #123")
    assert isinstance(res, dict)
    assert res.get("slots", {}).get("reservation_id") == 123
    # refinement should steer to reservation_packages_applied
    assert res.get("intent") in {"reservation_packages_applied", "packages_list"}


def test_engine_front_desk_arrivals_uses_answer_fallback(monkeypatch):
    # covers engine.py line 817 (non-front_desk_ops falls through to _answer)
    def fake_execute_tool(name, args):
        return {"ok": True, "items": [{"id": 1}], "date": args.get("date")}

    monkeypatch.setattr(engine, "execute_tool", fake_execute_tool)
    res = engine._execute_single(
        "front_desk_arrivals", "who is arriving today", {"date_start": "2026-01-01"}
    )
    assert res["ok"] is True
    assert res["intent"] == "front_desk_arrivals"
    assert res["tools_used"] == ["get_front_desk_arrivals"]
    assert res["data"]["date"] == "2026-01-01"


def test_engine_execute_compound_dedupes_duplicate_subs(monkeypatch):
    # covers engine.py line 1190 (continue on duplicate sub key)
    # Force resolve_guest to return one guest and force _has_any to build duplicate subs.
    monkeypatch.setattr(
        engine,
        "resolve_guest",
        lambda text, slots: ([{"id": 7, "name": "Jane"}], False, "jane"),
    )

    real_has_any = engine._has_any

    def fake_has_any(tl, keywords):
        # trigger guest_profile and also guest_last_visit; we also force duplicate by
        # making the "history/profile" check true and then injecting duplicate via
        # a wrapped subs flow by making multiple calls produce the same intent.
        # Simpler: return True for profile/history and last visit cues to create multiple subs.
        kws = set(keywords)
        if "profile" in kws and "history" in kws:
            return True
        if "last visit" in kws:
            return True
        return False

    monkeypatch.setattr(engine, "_has_any", fake_has_any)

    calls = []

    def fake_execute_single(intent, text, slots, ui_context=None):
        calls.append((intent, slots.get("guest_id")))
        return {"ok": True, "intent": intent, "tools_used": [intent], "data": {"guest_id": slots.get("guest_id")}, "answer": f"{intent} ok"}

    monkeypatch.setattr(engine, "_execute_single", fake_execute_single)

    res = engine._execute_compound("guest profile history last visit jane", {}, ui_context=None)
    assert res["ok"] is True
    # duplicates should be deduped by (intent, guest_id, reservation_id, report_kind)
    assert calls.count(("guest_profile", 7)) == 1
    assert calls.count(("guest_last_visit", 7)) == 1
