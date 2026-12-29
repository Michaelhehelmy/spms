from __future__ import annotations

import json

from app_core.assistant import training


def test_build_sanitized_dataset_model_ops_failure_is_swallowed(tmp_path, monkeypatch):
    # Make dataset build succeed but model_ops tracking fail -> covers lines 692-693.
    monkeypatch.setattr(training, "PROCESSED_DIR", tmp_path)
    monkeypatch.setattr(training, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(training, "DATASET_MIN_RECORDS", 1)
    monkeypatch.setattr(training, "DATASET_MAX_RECORDS", 999999)
    monkeypatch.setattr(training, "DATASET_MAX_BYTES", 10 * 1024 * 1024)

    pkg = {
        "package_type": "spms_training_data_share",
        "version": 1,
        "sha256": "abc",
        "bundle_id": "bundle-1",
        "app": {"name": "spms"},
        "counts": {"intent_seed": 1},
    }
    import app_core.assistant.training_data_share as tds
    monkeypatch.setattr(tds, "build_training_share_package", lambda: pkg)

    records = [
        {
            "_sanitized": True,
            "_provenance": {"source": "unit.test"},
            "text": "hello",
            "intent": "greet",
        }
    ]
    monkeypatch.setattr(training, "_iter_sanitized_dataset_records", lambda pkg: records)

    import app_core.assistant.model_ops as model_ops_mod
    monkeypatch.setattr(model_ops_mod, "create_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    res = training.build_sanitized_dataset(actor="tester")
    assert res["ok"] is True
    ds = res["dataset"]
    assert ds["record_count"] == 1
    assert ds["status"] == "ready"
    # manifest written
    assert (tmp_path / (ds["id"] + ".jsonl")).exists()
    assert (tmp_path / (ds["id"] + ".manifest.json")).exists()

from app_core.assistant import runtime


def test_runtime_chat_core_mode_sets_source_without_talking(clean_db, monkeypatch):
    # Covers lines 877-878: kg is None, mode is core -> source falls back to core_source.
    monkeypatch.setattr(runtime, "_ui_guidance", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "extract_slots", lambda *a, **k: {})
    monkeypatch.setattr(runtime, "classify_intent", lambda *a, **k: {"intent": "property_stats", "confidence": 0.99, "slots": {}, "router": "rules"})
    monkeypatch.setattr(runtime, "_execute_single", lambda *a, **k: {"ok": True, "intent": "property_stats", "answer": "ok", "data": {}, "tools_used": ["get_property_stats"], "needs_clarification": False, "source": "core_deterministic"})
    monkeypatch.setattr(runtime, "_knowledge_grounded_llm_answer", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "llm_route", lambda *a, **k: None)

    class FakePkg:
        def _llm_config(self):
            return {"response_mode": "core"}
        def talking_rephrase(self, *a, **k):
            return "polished"

    monkeypatch.setattr(runtime, "_pkg", lambda: FakePkg())

    # prevent DB/session side effects
    import app_core.services as services
    monkeypatch.setattr(services, "touch_session", lambda *a, **k: None)

    out = runtime.chat("show property stats", history=[], ui_context={})
    assert out["ok"] is True
    assert out["response_mode"] == "core"
    assert out["source"] == "core_deterministic"

from app_core.assistant import actions


def test_actions_execute_pending_action_invalid_type_returns_invalid():
    # Covers line 1693 return path for invalid/unknown action type.
    res = actions.execute_pending_action(
        {"status": "pending", "action_type": "totally_unknown_action", "args": {}},
        ui_context={},
    )
    assert res["ok"] is False
    assert res["status"] == "invalid"
    assert "not executable" in res["message"]


def test_actions_best_effort_verification_walkin_payment_branch(monkeypatch):
    # Covers line 1366: walk-in payment verification when no reservation_id is present.
    def fake_get_payment(pid):
        return {
            "id": pid,
            "reservation_id": None,
            "amount": 50.0,
            "method": "Cash",
            "payment_type": "Payment",
            "voided_at": None,
        }

    monkeypatch.setattr(actions.services, "get_payment", fake_get_payment)
    monkeypatch.setattr(actions.services, "get_payments_for_reservation", lambda rid: [])
    monkeypatch.setattr(actions, "_ledger_has", lambda *a, **k: True)

    out = actions._best_effort_verification(
        "execute_record_payment",
        {"amount": 50.0, "method": "Cash", "payment_type": "Payment"},
        {"ok": True, "affected_ids": {"payment_id": 123}, "result": {"payment_id": 123}},
    )
    assert out["checked"] is True
    checks = {c["name"]: c for c in out["checks"]}
    assert checks["payment_walkin"]["ok"] is True
    assert checks["payment_present"]["ok"] is True

import sys
import types
from pathlib import Path

from app_core.assistant import feedback


def test_feedback_load_setfit_router_returns_cached(monkeypatch):
    # Covers line 274: return cached setfit model when path unchanged.
    fake_setfit = types.ModuleType("setfit")
    fake_setfit.SetFitModel = types.SimpleNamespace(from_pretrained=lambda p: object())
    monkeypatch.setitem(sys.modules, "setfit", fake_setfit)

    monkeypatch.setattr(feedback, "_SETFIT_CACHE", "cached-model")
    monkeypatch.setattr(feedback, "_SETFIT_CACHE_PATH", "/tmp/fake-setfit-model")
    monkeypatch.setattr(feedback.services, "get_setting", lambda *a, **k: "/tmp/fake-setfit-model")
    monkeypatch.setattr(feedback, "_bundle_model_paths", lambda: {})

    got = feedback._load_setfit_router()
    assert got == "cached-model"
