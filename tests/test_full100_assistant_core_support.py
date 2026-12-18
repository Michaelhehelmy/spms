from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys
import types

import pytest

from app_core.assistant import bundles
from app_core.assistant import common
from app_core.assistant import executor
from app_core.assistant import feedback
from app_core.assistant import memory
from app_core.assistant import playbooks
from app_core.assistant import tool_registry
from app_core.assistant import training_data_share


def test_common_date_range_branches_and_followup_context(clean_db):
    today = common._today()
    s, e = common._parse_date_range("from 2026-03-10 to 2026-03-01")
    assert (s, e) == ("2026-03-01", "2026-03-10")

    s, e = common._parse_date_range("this quarter")
    q = (today.month - 1) // 3
    assert s == common._iso(today.replace(month=q * 3 + 1, day=1))
    assert e == common._iso(today)

    s, e = common._parse_date_range("last quarter")
    q = (today.month - 1) // 3
    this_q_start = today.replace(month=q * 3 + 1, day=1)
    last_q_end = this_q_start - timedelta(days=1)
    last_q = (last_q_end.month - 1) // 3
    last_q_start = last_q_end.replace(month=last_q * 3 + 1, day=1)
    assert (s, e) == (common._iso(last_q_start), common._iso(last_q_end))

    s, e = common._parse_date_range("last 90 days")
    assert e == common._iso(today)
    assert s == common._iso(today - timedelta(days=89))

    history = [
        {"role": "assistant", "intent": "guest_profile", "resolved_guest_id": 42, "slots": {"date_start": "2026-01-01"}},
        {"role": "user", "text": "hi"},
    ]
    slots = common.extract_slots("what about same period for 2026-01-01", history=history)
    assert slots["guest_id"] == 42
    assert slots["context"]["last_intent"] == "guest_profile"
    assert slots["date_start"] == "2026-01-01"
    slots_fb = common.extract_slots("what about same period", history=[{"role":"assistant","intent":"x","slots":{"reservation_id": 99}}])
    assert slots_fb["reservation_id"] == 99

    slots2 = common.extract_slots("trace ABC123")
    assert slots2["code"] == "ABC123"
    slots3 = common.extract_slots("trace barcode")
    assert "code" not in slots3

    guests, explicit, q = common.resolve_guest("guest 42")
    assert explicit == 42
    assert q is None


def test_bundles_candidate_paths_and_builtin_fallback(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bundles, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(bundles, "PULLED_MODELS_DIR", tmp_path / "pulled")
    monkeypatch.setattr(bundles, "BUNDLES_DIR", tmp_path / "bundles")
    (tmp_path / "assistant_bundles" / "spms_default").mkdir(parents=True)
    (tmp_path / "assistant_bundles" / "spms_default" / "bundle.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pulled" / "x").mkdir(parents=True)
    (tmp_path / "pulled" / "x" / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "bundles" / "y").mkdir(parents=True)
    (tmp_path / "bundles" / "y" / "manifest.json").write_text("{}", encoding="utf-8")
    paths = bundles._candidate_manifest_paths()
    assert any(p.name == "bundle.json" for p, _src in paths)
    assert any(src == "pulled" for _p, src in paths)

    from app_core.assistant import brain as brain_mod
    manifest_path = tmp_path / "assistant_bundles" / "spms_default" / "bundle.json"
    manifest_path.write_text(json.dumps({"id": "spms_default", "brain_path": "missing.json"}), encoding="utf-8")
    monkeypatch.setattr(bundles, "load_manifest", lambda p: {"id": "spms_default", "brain_path": "missing.json"})
    fake = bundles.Bundle(id="spms_default", name="SPMS", brain_path=tmp_path / "nope.json")
    monkeypatch.setattr(bundles, "bundle_from_manifest", lambda *a, **k: fake)
    b = bundles._builtin_default_bundle()
    assert b.brain_path == brain_mod.BRAIN_PATH


def test_tool_registry_branches(monkeypatch):
    reg = tool_registry.ToolRegistry()
    reg.register("t1", lambda: 1, meta={"tier": "weird", "required_slots": "guest_id", "mcp_exposed": None})
    spec = reg.get("t1")
    assert spec is not None
    assert spec.tier == "read"
    assert spec.required_slots == ["guest_id"]
    assert spec.mcp_exposed is True

    reg.clear()
    assert reg.handler_ids() == []

    reg.register("keep", lambda: 2)
    n = tool_registry.register_tools_dict({"bad": {"fn": None}, "ok": {"fn": lambda x: x, "description": "d"}}, replace=True)
    assert n == 1
    assert tool_registry.REGISTRY.get("ok") is not None
    tool_registry.REGISTRY.clear()

    class FakeUnified:
        def all(self):
            return [
                SimpleNamespace(read_only=True, fn=None, fn_ref="nope.missing", kind="read_tool", name="x", mcp_exposed=True, audit_action="", description="", parameters={}),
                SimpleNamespace(read_only=True, fn="notcallable", fn_ref=None, kind="read_tool", name="y", mcp_exposed=True, audit_action="", description="", parameters={}),
                SimpleNamespace(read_only=False, fn=lambda: None, fn_ref=None, kind="read_tool", name="z", mcp_exposed=True, audit_action="", description="", parameters={}),
            ]
    fake_ar = SimpleNamespace(UNIFIED=FakeUnified(), resolve_callable=lambda ref: None)
    import app_core.action_registry as real_ar
    monkeypatch.setattr(real_ar, "UNIFIED", fake_ar.UNIFIED)
    monkeypatch.setattr(real_ar, "resolve_callable", fake_ar.resolve_callable)
    tool_registry.REGISTRY.clear()
    got = tool_registry.sync_from_unified()
    assert got == 0


def test_playbooks_branches(monkeypatch, tmp_path: Path):
    assert playbooks._as_str_list("one step") == ["one step"]
    assert playbooks._as_str_list({"x": 1}) == []
    assert playbooks.normalize_playbook({"description": "x"}) is None
    pb = playbooks.normalize_playbook({"title": "My Playbook", "description": "Do the thing"}, source="t")
    assert pb["id"] == "my_playbook"
    assert pb["steps"] == ["Do the thing"]
    pb2 = playbooks.normalize_playbook({"id": "x", "title": "X", "steps": ["s"], "intent": "greeting_smalltalk", "module": "m", "version": "1"})
    assert pb2["intent"] == "greeting_smalltalk"

    assert playbooks.validate_playbook("nope") == ["playbook must be an object"]
    errs = playbooks.validate_playbook({"id": "", "title": "", "keywords": "x", "enabled": "yes"})
    assert "id is required" in errs
    assert "title/name is required" in errs
    assert any("keywords must be a list" in e for e in errs)
    assert "enabled must be boolean" in errs

    assert playbooks._load_json_file(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert playbooks._load_json_file(bad) is None

    monkeypatch.setattr(playbooks, "PLAYBOOKS_PATH", tmp_path / "none.json")
    assert playbooks.load_playbooks_file() == []
    p = tmp_path / "playbooks.json"
    p.write_text(json.dumps({"playbooks": "nope"}), encoding="utf-8")
    assert playbooks.load_playbooks_file(p) == []
    p.write_text(json.dumps({"playbooks": [
        {"id": "", "title": ""},
        {"id": "off", "title": "Off", "steps": ["s"], "enabled": False},
        "not-a-dict",
        {"id": "ok", "title": "OK", "steps": ["s"], "enabled": True},
    ]}), encoding="utf-8")
    real_norm = playbooks.normalize_playbook
    def norm_patch(raw, *, source=""):
        pb = real_norm(raw, source=source)
        if pb and pb.get("id") == "ok":
            pb["enabled"] = "yes"
        return pb
    monkeypatch.setattr(playbooks, "normalize_playbook", norm_patch)
    items = playbooks.load_playbooks_file(p)
    assert items == []
    monkeypatch.setattr(playbooks, "normalize_playbook", real_norm)
    p.write_text(json.dumps({"playbooks": [{"id": "ok2", "title": "OK2", "steps": ["s"], "enabled": True}]}), encoding="utf-8")
    items2 = playbooks.load_playbooks_file(p)
    assert [x["id"] for x in items2] == ["ok2"]

    monkeypatch.setattr(playbooks, "load_playbooks_file", lambda path=None: [
        {"id": "checkin_checkout", "title": "Override", "enabled": True, "keywords": [], "steps": [], "routes": [], "actions": [], "tags": []},
        {"id": "custom", "title": "Custom", "enabled": False, "keywords": [], "steps": [], "routes": [], "actions": [], "tags": []},
    ])
    import app_core.assistant.brain as brain_mod
    monkeypatch.setattr(brain_mod, "load_brain", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    listed = playbooks.list_playbooks(include_disabled=True)
    assert any(x["id"] == "checkin_checkout" for x in listed)
    assert any(x["id"] == "custom" for x in listed)
    assert playbooks.get_playbook("") is None
    assert playbooks.get_playbook("definitely_missing") is None
    assert playbooks.get_playbook("checkin_checkout")["id"] == "checkin_checkout"

    rel = playbooks.find_relevant("I need to create reservation and booking walk in guest", intent="create_reservation", limit=3)
    assert isinstance(rel, list)


def test_memory_branches(monkeypatch):
    monkeypatch.setattr(memory.services, "get_setting", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert memory._enabled() is True
    assert memory._ttl_minutes() == 120

    assert memory._sanitize("hello", "x") == "hello"
    assert memory._sanitize("x", "x", depth=7) == "<max_depth>"
    assert memory._sanitize("secret", "guest_name") == "<redacted>"
    assert memory._sanitize([1] * 40, "x") == [1] * 30
    out = memory._sanitize("s" * 400, "note")
    assert isinstance(out, str) and out.endswith("...")

    monkeypatch.setattr(memory, "_enabled", lambda: False)
    assert memory.load_for_chat({"session_id": "s1"}) == {}
    memory.update_after_chat("hi", {"ok": True}, {"session_id": "s1"})

    monkeypatch.setattr(memory, "_enabled", lambda: True)
    monkeypatch.setattr(memory, "_ttl_minutes", lambda: 120)

    class FakeConn:
        def __init__(self, row):
            self.row = row
            self.executed = []
        def execute(self, sql, params=()):
            self.executed.append((sql, params))
            return SimpleNamespace(fetchone=lambda: self.row)
        def commit(self):
            self.executed.append(("COMMIT", ()))
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False

    old = {"expires_at": (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(), "memory_json": "{}"}
    conn = FakeConn(old)
    monkeypatch.setattr(memory.db, "connect", lambda: conn)
    assert memory.load_for_chat({"session_id": "s1"}) == {}
    assert any("DELETE FROM assistant_session_memory" in sql for sql, _ in conn.executed)

    conn2 = FakeConn({"expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "memory_json": "[]"})
    monkeypatch.setattr(memory.db, "connect", lambda: conn2)
    assert memory.load_for_chat({"session_id": "s2"}) == {}

    monkeypatch.setattr(memory.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    assert memory.load_for_chat({"session_id": "s3"}) == {}
    memory.update_after_chat("hi", {"ok": True}, {})

    store = {}
    class DB2:
        def execute(self, sql, params=()):
            if sql.strip().startswith("SELECT"):
                row = store.get("row")
                return SimpleNamespace(fetchone=(lambda: row))
            if "INSERT INTO assistant_session_memory" in sql:
                store["row"] = {"memory_json": params[2], "updated_at": params[3], "expires_at": params[4]}
            return SimpleNamespace(fetchone=lambda: None)
        def commit(self):
            store["committed"] = True
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False
    monkeypatch.setattr(memory.db, "connect", lambda: DB2())
    memory.update_after_chat("hello there", {"intent": "greeting_smalltalk", "resolved_guest_id": 7, "slots": {"guest_id": 7}, "proposed_action": {"action_type": "x", "status": "pending", "summary": "s"}}, {"session_id": "sess"})
    mem = json.loads(store["row"]["memory_json"])
    assert mem["last_intent"] == "greeting_smalltalk"
    assert mem["last_guest_id"] == 7

    monkeypatch.setattr(memory.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    memory.clear_session("s")
    memory.clear_session("")


def test_executor_branches(monkeypatch):
    tool_registry.REGISTRY.clear()
    import app_core.assistant.tool_registry as tr
    monkeypatch.setattr(tr, "sync_from_unified", lambda: 0)
    # _ensure_registry with TOOLS registration failure is tolerated
    import builtins
    real_import = builtins.__import__
    def fake_import(name, *a, **k):
        if name == "app_core.assistant.tools":
            raise RuntimeError("no tools")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    executor._ensure_registry()
    monkeypatch.setattr(builtins, "__import__", real_import)

    assert executor._score_text("cash", "cash flow summary") == 0.85
    errs = executor._validate_args_basic({"properties": {"a": "nope", "b": {"type": "integer"}}, "required": []}, {"a": 1, "b": True})
    assert any("arg b must be integer" in e for e in errs)

    class FakeBrain:
        def get_tool(self, tool_id):
            return None
    monkeypatch.setattr(executor, "_ensure_registry", lambda: None)
    monkeypatch.setattr(tool_registry, "REGISTRY", tool_registry.ToolRegistry())
    # executor imported REGISTRY by value; patch its reference too so the
    # dynamically registered fake tool cannot leak into the real registry.
    monkeypatch.setattr(executor, "REGISTRY", tool_registry.REGISTRY)
    fake_tools = {"dyn": {"fn": lambda args: {"ok": True}, "description": "d", "parameters": {"type": "object", "properties": {}}}}
    mod = types.ModuleType("app_core.assistant.tools")
    mod.TOOLS = fake_tools
    monkeypatch.setitem(sys.modules, "app_core.assistant.tools", mod)
    d = executor._resolve_tool_def("dyn", brain=FakeBrain())
    assert d and d["id"] == "dyn" and d["manifest_declared"] is False

    def one(a):
        return a
    def two(a, b):
        return (a, b)
    def kw(a, *, ctx=None):
        return (a, ctx)
    def varkw(a, **k):
        return (a, k.get("ctx"))
    def varpos(*a):
        return a
    assert executor._call_registered_tool(one, {"x": 1}, {"c": 1}) == {"x": 1}
    assert executor._call_registered_tool(two, {"x": 1}, {"c": 1}) == ({"x": 1}, {"c": 1})
    assert executor._call_registered_tool(kw, {"x": 1}, {"c": 1}) == ({"x": 1}, {"c": 1})
    assert executor._call_registered_tool(varkw, {"x": 1}, {"c": 1})[1] == {"c": 1}
    assert executor._call_registered_tool(varpos, {"x": 1}, {"c": 1}) == ({"x": 1}, {"c": 1})
    assert executor._SafeMap({}).__missing__("k") == "{k}"

    defn = {"id": "comp", "steps": ["bad", {"as": "s1", "tool": "", "args": {}}]}
    res = executor._execute_composite(defn, {}, {}, brain=FakeBrain())
    assert res["ok"] is True


def test_training_data_share_and_feedback_light(monkeypatch, tmp_path: Path):
    # training_data_share
    rows = [{"message": "hello email a@b.com", "outcome": "accepted", "predicted_intent": "reservation_summary", "corrected_intent": "guest_profile", "confidence": 0.9, "user_note": "555-111-2222", "expected_answer": "ok"}]
    out = training_data_share._sanitize_feedback(rows)
    assert out[0]["sanitized"] is True
    assert "[REDACTED_EMAIL]" in out[0]["message"]

    # record_sanitized_interaction signature varies; smoke via sanitize only

    # feedback
    feedback.clear_ml_caches()
    pred = feedback._first_prediction([("reservation_summary", 0.9)])
    assert pred is None or isinstance(pred, (tuple, list))
