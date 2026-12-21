from __future__ import annotations

import json
import sqlite3

from app_core import services
from tests.web.conftest import set_session


def test_assistant_smart_status_and_policy_audit(client, monkeypatch):
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: {
        "assistant_smart_enabled": "false",
        "assistant_smart_model": "",
        "assistant_policy_audit_enabled": "true",
        "assistant_session_memory_enabled": "true",
        "assistant_playbooks_enabled": "true",
        "assistant_eval_gate_enabled": "true",
        "assistant_model_catalog_json": "[]",
    }.get(k, d))
    set_session(client, unlocked=True, csrf="tok")
    r = client.get("/assistant/smart/status")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    assert "catalog" in j

    r2 = client.get("/assistant/policy/audit?limit=5")
    assert r2.status_code == 200
    assert r2.json()["ok"] is True


def test_assistant_model_select_eval_rollback(client, monkeypatch):
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: {
        "assistant_model_catalog_json": "[]",
        "assistant_smart_model": "",
        "assistant_smart_model_previous": "",
        "assistant_eval_gate_enabled": "true",
        "assistant_policy_audit_enabled": "false",
    }.get(k, d))
    store = {}
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    set_session(client, unlocked=True, csrf="tok")

    # eval deterministic
    r = client.post("/assistant/models/eval", data={"csrf": "tok", "model_id": "deterministic-core"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # select deterministic
    r = client.post("/assistant/models/select", data={"csrf": "tok", "model_id": "deterministic-core"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.json().get("ok") is True

    # rollback
    r = client.post("/assistant/models/rollback", data={"csrf": "tok"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200


def test_assistant_policy_validate_and_model_ops(client, monkeypatch, tmp_path):
    from app_core import services, db
    store = {
        "assistant_action_policy_json": "[]",
        "assistant_property_rules": "",
        "assistant_model_catalog_json": "[]",
        "assistant_smart_model": "",
        "assistant_eval_gate_enabled": "true",
        "assistant_policy_audit_enabled": "false",
    }
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    set_session(client, unlocked=True, csrf="tok")

    r = client.post("/assistant/policy/validate", data={"csrf":"tok","assistant_action_policy_json":"[]","assistant_property_rules":"ask: intent=report_*"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    p = tmp_path / "m.gguf"
    p.write_bytes(b"x")
    r = client.post("/assistant/models/upsert", data={"csrf":"tok","id":"m1","name":"M1","path":str(p)}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client.post("/assistant/models/verify", data={"csrf":"tok","model_id":"m1"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client.post("/assistant/models/delete", data={"csrf":"tok","model_id":"m1"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_assistant_model_jobs_and_pull_job(client, monkeypatch, tmp_path):
    from app_core import services, db
    store = {"assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_eval_gate_enabled":"true","assistant_policy_audit_enabled":"false"}
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    set_session(client, unlocked=True, csrf="tok")
    r = client.get("/assistant/models/jobs?limit=5")
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client.post("/assistant/models/pull-bundle-job", data={"csrf":"tok"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200
    assert r.json().get("ok") is True


def test_assistant_models_install_register_and_validation(client, monkeypatch, tmp_path):
    from app_core import services, db
    store = {"assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_eval_gate_enabled":"true","assistant_policy_audit_enabled":"false"}
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    set_session(client, unlocked=True, csrf="tok")

    # register by approved/test path
    p = tmp_path / "m.gguf"
    p.write_bytes(b"abc")
    r = client.post("/assistant/models/install", data={"csrf":"tok","id":"m2","name":"M2","path":str(p)}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True

    # remote download requires checksum
    r = client.post("/assistant/models/install", data={"csrf":"tok","id":"m3","url":"https://huggingface.co/org/model.gguf","checksum":""}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False
    assert j["error"] == "checksum_required"

    # disallowed host
    r = client.post("/assistant/models/install", data={"csrf":"tok","id":"m4","url":"https://example.com/model.gguf","checksum":"a"*64}, headers={"X-CSRF-Token":"tok"})
    j = r.json()
    assert j["ok"] is False
    assert j["error"] == "url_not_allowed"


def test_assistant_models_catalog_has_availability(client, monkeypatch, tmp_path):
    from app_core import services, db
    store = {"assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_eval_gate_enabled":"true","assistant_policy_audit_enabled":"false"}
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    set_session(client, unlocked=True, csrf="tok")

    r = client.get("/assistant/models/catalog")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    cat = j["catalog"]
    assert any(m["id"] == "deterministic-core" for m in cat)
    for m in cat:
        assert "selectable" in m
        assert "availability_reason" in m
        assert "provider" in m


def test_assistant_policy_effective_and_playbooks(client, monkeypatch):
    from app_core import services
    store={"assistant_action_policy_json":"[]","assistant_property_rules":"","assistant_policy_audit_enabled":"true"}
    monkeypatch.setattr(services,"get_setting",lambda k,d=None: store.get(k,d))
    monkeypatch.setattr(services,"set_setting",lambda k,v: store.__setitem__(k,str(v)))
    set_session(client, unlocked=True, csrf="tok")
    r = client.get("/assistant/policy/effective")
    assert r.status_code==200 and r.json()["ok"] is True
    r = client.get("/assistant/playbooks?q=payment")
    assert r.status_code==200 and r.json()["ok"] is True


def test_assistant_models_job_lifecycle(client, monkeypatch, tmp_path):
    from app_core import services, db
    store={"assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_eval_gate_enabled":"true","assistant_policy_audit_enabled":"false"}
    monkeypatch.setattr(services,"get_setting",lambda k,d=None: store.get(k,d))
    monkeypatch.setattr(services,"set_setting",lambda k,v: store.__setitem__(k,str(v)))
    monkeypatch.setattr(db,"DB_PATH", tmp_path/"t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    set_session(client, unlocked=True, csrf="tok")
    # create a job via model_ops directly then use endpoints
    from app_core.assistant import model_ops
    j = model_ops.create_job("train","m","ds","fp",{},"t")
    jid=j["id"]
    r=client.get(f"/assistant/models/jobs/{jid}")
    assert r.status_code==200 and r.json()["ok"] is True
    r=client.post(f"/assistant/models/jobs/{jid}/cancel", data={"csrf":"tok"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code==200
    j2 = model_ops.create_job("train","m","ds","fp",{},"t")
    r=client.post(f"/assistant/models/jobs/{j2['id']}/fail", data={"csrf":"tok","reason":"x"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code==200


def test_assistant_training_dataset_endpoints(client, monkeypatch, tmp_path):
    from app_core import services, db
    import app_core.paths as paths
    store={"assistant_policy_audit_enabled":"false"}
    monkeypatch.setattr(services,"get_setting",lambda k,d=None: store.get(k,d))
    monkeypatch.setattr(services,"set_setting",lambda k,v: store.__setitem__(k,str(v)))
    monkeypatch.setattr(db,"DB_PATH", tmp_path/"t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    monkeypatch.setattr(paths,"PROJECT_ROOT", tmp_path)
    set_session(client, unlocked=True, csrf="tok")
    # build dataset - mock build_training_share_package with valid sanitized package
    import app_core.assistant.training_data_share as tds
    monkeypatch.setattr(tds, "build_training_share_package", lambda: {
        "package_type": "spms_training_data_share",
        "version": 1,
        "created_at": "2026-01-01T00:00:00Z",
        "sha256": "pkgsha",
        "bundle_id": "spms_default",
        "app": "SPMS",
        "counts": {"feedback": 1},
        "data": {"feedback": [{"message": "hello", "rating": 1, "sanitized": True}]},
    })
    r = client.post("/assistant/training/build-dataset", data={"csrf":"tok"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code==200
    j=r.json()
    assert j.get("ok") is True
    assert j.get("dataset", {}).get("pii_secrets_redacted") is True
    r = client.get("/assistant/training/datasets")
    assert r.status_code==200
    assert any(d.get("id") == j["dataset"]["id"] for d in r.json().get("datasets", []))


def test_assistant_more_endpoints(client, monkeypatch, tmp_path):
    from app_core import services, db
    import app_core.paths as paths
    store={"assistant_action_policy_json":"[]","assistant_property_rules":"","assistant_model_catalog_json":"[]","assistant_smart_model":"","assistant_smart_model_previous":"","assistant_eval_gate_enabled":"true","assistant_eval_pass_threshold":"1.0","assistant_policy_audit_enabled":"true","assistant_session_memory_enabled":"true","assistant_playbooks_enabled":"true","assistant_smart_enabled":"false"}
    monkeypatch.setattr(services,"get_setting",lambda k,d=None: store.get(k,d))
    monkeypatch.setattr(services,"set_setting",lambda k,v: store.__setitem__(k,str(v)))
    monkeypatch.setattr(db,"DB_PATH", tmp_path/"t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    monkeypatch.setattr(paths,"PROJECT_ROOT", tmp_path)
    set_session(client, unlocked=True, csrf="tok")
    # status/catalog/jobs
    assert client.get("/assistant/smart/status").status_code==200
    assert client.get("/assistant/models/catalog").status_code==200
    assert client.get("/assistant/models/jobs").status_code==200
    # pull bundle (sync)
    r=client.post("/assistant/models/pull-bundle", data={"csrf":"tok"}, headers={"X-CSRF-Token":"tok"})
    assert r.status_code==200
    # playbooks
    assert client.get("/assistant/playbooks").status_code==200
    assert client.get("/assistant/playbooks?q=payment&relevant=1").status_code==200


def test_assistant_clear_clears_session_memory(client, monkeypatch, tmp_path):
    from app_core import db, services
    from app_core.assistant import memory
    from tests.web.conftest import get_csrf

    store = {"assistant_require_unlock": "true", "assistant_session_memory_enabled": "true"}
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()

    set_session(client, unlocked=True, extra={"assistant_session_id": "sess-clear", "assistant_history": [{"role": "user", "content": "hi"}]})
    memory.update_after_chat("hi", {"intent": "capabilities_help", "slots": {"reservation_id": 5}}, ui_context={"session_id": "sess-clear"})
    assert memory.load_for_chat(ui_context={"session_id": "sess-clear"}).get("slots", {}).get("reservation_id") == 5

    page = client.get("/assistant")
    csrf = get_csrf(page.text)
    r = client.post("/assistant/clear", data={"csrf": csrf})
    assert r.status_code in (200, 303)
    assert memory.load_for_chat(ui_context={"session_id": "sess-clear"}) == {}


def test_assistant_ask_includes_playbooks_and_business_map(client, monkeypatch):
    import ui.web.routes.assistant as ar
    from tests.web.conftest import get_csrf

    monkeypatch.setattr(ar.services, "get_setting", lambda k, d=None: "true" if k == "assistant_require_unlock" else d)
    monkeypatch.setattr(ar.assistant, "INTENT_LABELS", {"capabilities_help": "Help"}, raising=False)
    monkeypatch.setattr(ar.assistant, "get_llm_config", lambda: {"provider":"auto","response_mode":"talking","local_available":False,"enabled":False,"external":False})
    monkeypatch.setattr(ar.assistant, "chat", lambda msg, history=None, ui_context=None: {
        "ok": True, "answer": "ok", "intent": "propose_record_payment", "confidence": 0.9,
        "tools_used": [], "source": "mock", "ui_actions": [], "slots": {},
        "relevant_playbooks": [{"id":"record_payment","title":"Record reservation payment","routes":["/reservations"]}],
        "business_map": [{"id":"reservations","label":"Reservations","route":"/reservations","score":2.0}],
    })
    set_session(client, unlocked=True)
    page = client.get("/assistant")
    csrf = get_csrf(page.text)
    r = client.post("/assistant/ask", data={"csrf": csrf, "message": "record payment"}, headers={"Accept": "application/json"})
    assert r.status_code == 200
    j = r.json()
    assert j["relevant_playbooks"][0]["id"] == "record_payment"
    assert j["business_map"][0]["id"] == "reservations"


def test_assistant_training_dataset_build_and_finetune_routes(client, monkeypatch, tmp_path):
    from app_core import db
    from app_core.assistant import training
    from app_core.assistant import training_data_share

    store = {
        "assistant_model_catalog_json": json.dumps([
            {"id": "deterministic-core", "name": "Deterministic Core", "provider": "local", "method": "rules/template", "installed": True, "active": True, "enabled": True},
            {"id": "llm1", "name": "LLM1", "provider": "local_gguf", "method": "gguf/local", "installed": False, "active": False, "enabled": True},
        ]),
        "assistant_smart_model": "deterministic-core",
        "assistant_eval_gate_enabled": "true",
        "assistant_policy_audit_enabled": "false",
    }
    monkeypatch.setattr(services, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(services, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    db.migrate()
    monkeypatch.setattr(training, "DATASETS_DIR", tmp_path / "datasets")
    monkeypatch.setattr(training, "RAW_DIR", tmp_path / "datasets" / "raw")
    monkeypatch.setattr(training, "PROCESSED_DIR", tmp_path / "datasets" / "processed")
    monkeypatch.setattr(training, "MANIFEST_PATH", tmp_path / "datasets" / "manifest.json")
    monkeypatch.setattr(training, "RUNS_PATH", tmp_path / "datasets" / "training_runs.jsonl")
    monkeypatch.setattr(training_data_share, "build_training_share_package", lambda: {
        "package_type": "spms_training_data_share", "version": 1, "created_at": "2026-01-01T00:00:00Z",
        "sha256": "pkgsha", "bundle_id": "spms_default", "app": "SPMS", "counts": {"feedback": 1},
        "data": {"feedback": [{"message": "hello", "rating": 1, "sanitized": True}]},
    })
    set_session(client, unlocked=True, csrf="tok")

    r = client.post("/assistant/training/build-dataset", data={"csrf": "tok"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True
    did = j["dataset"]["id"]
    assert j["dataset"]["pii_secrets_redacted"] is True

    r = client.get("/assistant/training/datasets?limit=5")
    assert r.status_code == 200
    assert any(d["id"] == did for d in r.json().get("datasets", []))

    r = client.post("/assistant/models/finetune", data={"csrf": "tok", "model_id": "llm1", "dataset_id": did, "backend": "sklearn"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    fj = r.json()
    assert fj["ok"] is True
    assert fj.get("job", {}).get("job_type") == "finetune" or fj.get("job_id")
