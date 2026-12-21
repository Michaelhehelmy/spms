from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from app_core import db, services
from app_core.assistant import model_ops, policy, memory, playbooks, business_map, training


def _s(monkeypatch, extra=None):
    m = {
        "assistant_smart_enabled":"false","assistant_action_policy_json":"[]","assistant_property_rules":"",
        "assistant_policy_audit_enabled":"true","assistant_session_memory_enabled":"true","assistant_session_memory_ttl_minutes":"120",
        "assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_smart_model_previous":"",
        "assistant_eval_gate_enabled":"true","assistant_eval_pass_threshold":"1.0","assistant_active_bundle":"spms_default",
    }
    if extra: m.update(extra)
    monkeypatch.setattr(services, "get_setting", lambda k,d=None: m.get(k,d))
    monkeypatch.setattr(services, "set_setting", lambda k,v: m.__setitem__(k,str(v)))
    return m


def _db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path/"t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    return tmp_path


def test_policy_validate_effective_and_edges(monkeypatch, tmp_path):
    _s(monkeypatch, {"assistant_policy_audit_enabled":"true"})
    _db(tmp_path, monkeypatch)
    # invalid json
    v = policy.validate_policy_config("{bad", "")
    assert v["ok"] is False
    # valid rules
    v = policy.validate_policy_config(json.dumps([{"id":"r1","effect":"deny","action_types":["x"],"reason":"no"}]), "ask: intent=foo; reason=bar")
    assert v["ok"] is True and v["effective_count"] >= 3
    eff = policy.effective_policy_summary()
    assert eff["count"] >= 1
    # audit list
    d = policy.evaluate(message="show password", intent="x", action_type="")
    policy.log_decision(d, session_id="s", actor="a", message="m", intent="i", action_type="a", args={"password":"x"}, outcome="blocked")
    items = policy.list_policy_audit(10)
    assert isinstance(items, list)


def test_memory_branches(monkeypatch, tmp_path):
    _s(monkeypatch)
    _db(tmp_path, monkeypatch)
    ctx = {"session_id":"s1","actor_user_id":1}
    memory.update_after_chat("hi", {"intent":"greeting_smalltalk","slots":{},"proposed_action":{"action_type":"x","status":"pending","summary":"s"}}, ui_context=ctx)
    loaded = memory.load_for_chat(ui_context=ctx)
    assert loaded.get("memory",{}).get("last_intent") == "greeting_smalltalk"
    # expired
    with db.connect() as conn:
        conn.execute("UPDATE assistant_session_memory SET expires_at='2000-01-01T00:00:00+00:00' WHERE session_id='s1'")
        conn.commit()
    assert memory.load_for_chat(ui_context=ctx) == {}
    # disabled
    _s(monkeypatch, {"assistant_session_memory_enabled":"false"})
    assert memory.load_for_chat(ui_context=ctx) == {}


def test_playbooks_and_business_map(monkeypatch, tmp_path):
    _db(tmp_path, monkeypatch)
    # brain playbooks
    from app_core.assistant import brain
    b = brain.get_brain()
    pbs = playbooks.list_playbooks()
    assert isinstance(pbs, list) and len(pbs) >= 1
    rel = playbooks.find_relevant("pay now", "record_payment")
    assert rel
    ranked = business_map.rank("check reservation check in", "reservation_lookup")
    assert ranked and ranked[0]["id"] == "reservations"
    assert business_map.get_map()


def test_model_ops_catalog_jobs_eval_select(monkeypatch, tmp_path):
    store=_s(monkeypatch)
    _db(tmp_path, monkeypatch)
    cat = model_ops.get_catalog()
    assert any(m["id"]=="deterministic-core" for m in cat)
    # upsert
    p = tmp_path/"models"/"m.gguf"; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"abc")
    monkeypatch.setattr("app_core.paths.PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("app_core.paths.DATA_DIR", tmp_path/"data")
    res = model_ops.upsert_catalog_model({"id":"m1","name":"M1","path":str(p),"checksum":"","provider":"local_gguf","enabled":True}, actor="t")
    assert res["ok"]
    v = model_ops.verify_catalog_model("m1", actor="t")
    assert v["ok"] and v["exists"] is True
    # eval and select blocked by eval gate? deterministic can be selected
    ev = model_ops.run_eval("deterministic-core", actor="t")
    assert ev["passed"] is True
    sel = model_ops.select_model("deterministic-core", actor="t")
    assert sel["ok"]
    # create job/update/cancel/fail
    j = model_ops.create_job("train","m1","ds","fp",{"a":1},"t")
    jid=j["id"]
    model_ops.update_job(jid, status="running")
    got = model_ops.get_job(jid)
    assert got["status"]=="running"
    c = model_ops.cancel_job(jid, actor="t", reason="stop")
    assert c["ok"]
    j2 = model_ops.create_job("train","m1","ds","fp",{},"t")
    f = model_ops.mark_job_failed(j2["id"], actor="t", reason="boom")
    assert f["ok"]
    # delete
    d = model_ops.delete_catalog_model("m1", actor="t")
    assert d["ok"]


def test_model_ops_more_branches(monkeypatch, tmp_path):
    store=_s(monkeypatch)
    _db(tmp_path, monkeypatch)
    monkeypatch.setattr("app_core.paths.PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("app_core.paths.DATA_DIR", tmp_path/"data")
    # select missing/disabled/not installed
    assert model_ops.select_model("missing")["ok"] is False
    model_ops.upsert_catalog_model({"id":"d1","name":"D","installed":False,"enabled":False})
    assert model_ops.select_model("d1")["error"] in ("model_disabled","model_not_installed","eval_gate_blocked")
    # upsert requires id
    assert model_ops.upsert_catalog_model({"name":"x"})["ok"] is False
    # verify missing
    assert model_ops.verify_catalog_model("nope")["ok"] is False
    # delete missing/active
    assert model_ops.delete_catalog_model("nope")["ok"] is False
    # rollback
    r = model_ops.rollback_model("t")
    assert "ok" in r
    # jobs listing
    assert isinstance(model_ops.list_jobs(10), list)
    # eval returns checks
    ev = model_ops.run_eval("deterministic-core")
    assert ev["metrics"]["checks_total"] >= 1
    # start bundle pull job (test env skips inside model_pull)
    j = model_ops.start_bundle_pull_job("t")
    assert j["ok"] is True and j["status"] in ("running","skipped","success")
