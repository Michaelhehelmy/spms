from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from app_core.assistant import training


def test_start_finetune_job_validation_branches(monkeypatch):
    from app_core.assistant import model_ops

    # 792
    r = training.start_finetune_job("", dataset_id="", backend="", actor="mgr")
    assert r["ok"] is False and r["error"] == "model_id_required"

    # 797-798 catalog exception -> treated as empty
    monkeypatch.setattr(model_ops, "get_catalog", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    r = training.start_finetune_job("m1")
    assert r["error"] == "model_not_found"

    # model not found
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "other", "enabled": True}])
    r = training.start_finetune_job("m1")
    assert r["error"] == "model_not_found"

    # disabled model
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "enabled": False}])
    r = training.start_finetune_job("m1")
    assert r["error"] == "model_disabled"

    # unsupported backend name
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "enabled": True, "provider": "local_gguf"}])
    r = training.start_finetune_job("m1", backend="nope")
    assert r["error"] == "unsupported_backend"

    # backend not supported for model (llm_lora on deterministic-core / non-llm)
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "deterministic-core", "enabled": True, "provider": "internal", "method": "deterministic"}])
    r = training.start_finetune_job("deterministic-core", backend="llm_lora")
    assert r["error"] == "backend_not_supported_for_model"

    # dataset not found
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "enabled": True, "provider": "local_gguf", "method": "gguf"}])
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: None)
    r = training.start_finetune_job("m1", dataset_id="sanitized-dataset-x", backend="llm_lora")
    assert r["error"] == "dataset_not_found"

    # dataset not ready
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "status": "rejected_quality_gate"})
    r = training.start_finetune_job("m1", dataset_id="sanitized-dataset-x", backend="llm_lora")
    assert r["error"] == "dataset_not_ready"


def test_start_finetune_job_test_env_queued_path(clean_db, monkeypatch):
    from app_core.assistant import model_ops

    # ensure catalog has model
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "name": "Model 1", "enabled": True, "provider": "local_gguf", "method": "gguf", "version": "1", "checksum": "abc"}])
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "status": "ready", "path": "data/datasets/processed/x.jsonl", "fingerprint": "fp1", "version": 1})

    # ensure test-env path is taken (it will be, but be explicit)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "1")
    res = training.start_finetune_job("m1", dataset_id="sanitized-dataset-ok", backend="llm_lora", actor="tester")
    assert res["ok"] is True
    assert res["job_id"]
    assert res["status"] if "status" in res else True
    assert res["job"]["status"] == "queued"
    assert res["backend"] == "llm_lora"
    assert res["message"].startswith("Fine-tune job queued")


def test_start_finetune_job_default_backend_and_no_dataset(clean_db, monkeypatch):
    from app_core.assistant import model_ops

    # model not llm-capable => default backend falls back to sklearn
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "deterministic-core", "name": "Core", "enabled": True, "provider": "internal", "method": "deterministic"}])
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "1")
    res = training.start_finetune_job("deterministic-core", dataset_id="", backend="", actor="tester")
    assert res["ok"] is True
    assert res["backend"] == "sklearn"
    # no dataset_id means controlled_sources lineage
    job = model_ops.get_job(res["job_id"])
    assert job is not None
    assert job.get("dataset_ref") == "controlled_sources"


def test_start_finetune_job_background_thread_path(clean_db, monkeypatch):
    from app_core.assistant import model_ops
    import threading

    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "name": "Model 1", "enabled": True, "provider": "local_gguf", "method": "gguf", "version": "1", "checksum": "abc"}])
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "status": "ready", "path": "data/datasets/processed/x.jsonl", "fingerprint": "fp1", "version": 1})

    # Force non-test-env branch by hiding pytest from sys.modules and env flags
    fake_sys = SimpleNamespace(
        modules={k: v for k, v in sys.modules.items() if k != "pytest" and not k.startswith("pytest")},
        version=sys.version,
        executable=sys.executable,
        platform=sys.platform,
    )
    monkeypatch.setattr(training, "sys", fake_sys)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SPMS_DISABLE_BACKGROUND_TRAINING", raising=False)

    # run thread synchronously
    class _SyncThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target
            self.name = name
            self.daemon = daemon
        def start(self):
            if self._target:
                self._target()
    monkeypatch.setattr(training.threading, "Thread", _SyncThread)

    # make start_training return a controlled result
    monkeypatch.setattr(training, "start_training", lambda *a, **k: {"ok": True, "run": {"status": "success", "returncode": 0}, "estimate_seconds": 1})
    monkeypatch.setattr(training, "list_sources", lambda: [{"id": "spms_feedback", "default": True}])

    res = training.start_finetune_job("m1", dataset_id="sanitized-dataset-ok", backend="llm_lora", actor="tester")
    assert res["ok"] is True
    assert res["message"] == "Fine-tune job started."
    job = model_ops.get_job(res["job_id"])
    assert job is not None
    assert job.get("status") == "success"


def test_start_finetune_job_background_thread_failure(clean_db, monkeypatch):
    from app_core.assistant import model_ops

    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "name": "Model 1", "enabled": True, "provider": "local_gguf", "method": "gguf"}])
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: None)

    fake_sys = SimpleNamespace(
        modules={k: v for k, v in sys.modules.items() if k != "pytest" and not k.startswith("pytest")},
        version=sys.version,
        executable=sys.executable,
        platform=sys.platform,
    )
    monkeypatch.setattr(training, "sys", fake_sys)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SPMS_DISABLE_BACKGROUND_TRAINING", raising=False)

    class _SyncThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target
        def start(self):
            if self._target:
                self._target()
    monkeypatch.setattr(training.threading, "Thread", _SyncThread)

    monkeypatch.setattr(training, "start_training", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("train boom")))
    monkeypatch.setattr(training, "list_sources", lambda: [{"id": "spms_feedback", "default": True}])

    res = training.start_finetune_job("m1", dataset_id="", backend="sklearn", actor="tester")
    assert res["ok"] is True
    job = model_ops.get_job(res["job_id"])
    assert job is not None
    assert job.get("status") == "failed"
    assert "train boom" in (job.get("error") or "")
