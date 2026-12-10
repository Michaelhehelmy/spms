from __future__ import annotations

import builtins

from app_core.assistant import engine


def _stub_tool(name, args):
    return {"ok": True, "tool": name, "args": dict(args)}


def test_engine_extract_write_args_amount_parse_exception(monkeypatch):
    real_float = builtins.float

    def fake_float(v):
        if v == "12.5":
            raise ValueError("boom")
        return real_float(v)

    monkeypatch.setattr(engine, "float", fake_float, raising=False)
    out = engine._extract_write_args("amount 12.5 for reservation 1", {"reservation_id": 1}, None)
    # amount parse failed but rest should still parse
    assert out.get("reservation_id") == 1
    assert "amount" not in out


def test_engine_expiring_batches_keyword_days_parse_exception(monkeypatch):
    real_int = builtins.int

    def fake_int(v, *a, **k):
        if str(v) == "30":
            raise ValueError("bad int")
        return real_int(v, *a, **k)

    monkeypatch.setattr(engine, "int", fake_int, raising=False)
    monkeypatch.setattr(engine, "execute_tool", _stub_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools, data: {"intent": intent, "tools": tools, "data": data})
    res = engine._execute_single("unknown", "what expires in 30 days", {}, ui_context=None)
    assert res["intent"] == "expiring_batches"
    assert res["tools"] == ["get_expiring_batches"]
    assert res["data"]["args"]["within_days"] is None
    assert res["data"]["args"]["include_expired"] is True


def test_engine_reservation_financial_integrity_rid_parse_exception(monkeypatch):
    real_int = builtins.int

    def fake_int(v, *a, **k):
        if str(v) == "77":
            raise ValueError("bad rid")
        return real_int(v, *a, **k)

    monkeypatch.setattr(engine, "int", fake_int, raising=False)
    monkeypatch.setattr(engine, "execute_tool", _stub_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools, data: {"intent": intent, "tools": tools, "data": data})
    # no rid in slots, text has reservation #77 but int() fails -> falls through to _need
    res = engine._execute_single("reservation_financial_integrity", "check reservation #77 financial integrity", {}, ui_context=None)
    assert res["needs_clarification"] is True
    assert "reservation ID" in res["answer"]


def test_engine_approval_detail_parse_exception(monkeypatch):
    real_int = builtins.int

    def fake_int(v, *a, **k):
        if str(v) == "88":
            raise ValueError("bad aid")
        return real_int(v, *a, **k)

    monkeypatch.setattr(engine, "int", fake_int, raising=False)
    monkeypatch.setattr(engine, "execute_tool", _stub_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools, data: {"intent": intent, "tools": tools, "data": data})
    res = engine._execute_single("approval_detail", "approval #88 detail", {}, ui_context=None)
    assert res["needs_clarification"] is True
    assert "approval ID" in res["answer"]


def test_engine_simple_readonly_intent_mapping(monkeypatch):
    monkeypatch.setattr(engine, "execute_tool", _stub_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools, data: {"intent": intent, "tools": tools, "data": data})
    res = engine._execute_single("property_stats", "property stats", {}, ui_context=None)
    assert res["intent"] == "property_stats"
    assert res["tools"] == ["get_property_stats"]
    assert res["data"]["tool"] == "get_property_stats"


def test_engine_trace_barcode_falls_back_to_last_token(monkeypatch):
    monkeypatch.setattr(engine, "execute_tool", _stub_tool)
    monkeypatch.setattr(engine, "_answer", lambda intent, tools, data: {"intent": intent, "tools": tools, "data": data})
    # no barcode/sku/code/lot prefix pattern match, but has tokens; should pick last token
    res = engine._execute_single("trace_barcode", "please find ?? ~~", {"query": ""}, ui_context=None)
    # no usable token in "?? ~~" -> code may be None; use a text with tokens but no prefix
    res2 = engine._execute_single("trace_barcode", "lookup this one ABC123", {}, ui_context=None)
    assert res2["intent"] == "trace_barcode"
    assert res2["data"]["args"]["code"] == "ABC123"


def test_engine_compose_report_expiring_and_dedup(monkeypatch):
    calls = []

    def fake_execute_single(intent, text, slots, ui_context=None):
        calls.append(intent)
        return {"ok": True, "intent": intent, "tools_used": [intent], "data": {"intent": intent}, "answer": f"ans-{intent}"}

    monkeypatch.setattr(engine, "_execute_single", fake_execute_single)
    # includes report cue (profit and loss -> report_pl, line 1046)
    # includes expiring cue (expires soon -> expiring_batches, line 1082)
    # duplicate report cue via two matching cues? profit and loss appears once, but add another report too
    # to hit dedup continue (1190) we need same (intent, guest_id,reservation_id,report_kind) twice.
    # "profit and loss" matches pl; "pnl" also matches pl -> will append report_pl twice.
    text = "profit and loss pnl and what expires soon and what expires soon"
    res = engine._execute_compound(text, {}, ui_context=None)
    assert res["intent"] == "compound_multi_intent"
    # report_pl should be deduped (continue hit) and expiring_batches deduped
    assert calls.count("report_pl") == 1
    assert calls.count("expiring_batches") == 1
    assert "report_pl" in res["data"]
    assert "expiring_batches" in res["data"]
