from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app_core.assistant import training


@pytest.fixture()
def training_env(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    data = root / "data"
    datasets = data / "datasets"
    raw = datasets / "raw"
    processed = datasets / "processed"
    raw.mkdir(parents=True)
    processed.mkdir(parents=True)
    (data / "assistant_nlu").mkdir(parents=True)
    (data / "assistant_knowledge").mkdir(parents=True)
    (data / "assistant_nlu" / "feedback.jsonl").write_text('{"a":1}\n', encoding="utf-8")
    (data / "assistant_nlu" / "intents_seed.jsonl").write_text('{"b":2}\n', encoding="utf-8")
    (data / "assistant_knowledge" / "agent_brain.json").write_text(json.dumps({"knowledge": [{"k": 1}]}), encoding="utf-8")
    manifest = {"datasets": []}
    (datasets / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (raw / "ext1.jsonl").write_text('{"x":1}\n', encoding="utf-8")

    monkeypatch.setattr(training, "PROJECT_ROOT", root)
    monkeypatch.setattr(training, "DATA_DIR", data)
    monkeypatch.setattr(training, "DATASETS_DIR", datasets)
    monkeypatch.setattr(training, "RAW_DIR", raw)
    monkeypatch.setattr(training, "PROCESSED_DIR", processed)
    monkeypatch.setattr(training, "MANIFEST_PATH", datasets / "manifest.json")
    monkeypatch.setattr(training, "RUNS_PATH", datasets / "training_runs.jsonl")
    return root


def test_dataset_fingerprint_includes_sanitized_dataset_manifest(training_env, monkeypatch):
    manifest = {
        "id": "sanitized-dataset-1",
        "sha256": "abc123",
        "bytes": 99,
        "record_count": 7,
        "version": 1,
    }
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: manifest if did == "sanitized-dataset-1" else None)
    fp = training.dataset_fingerprint(["spms_feedback"], "sklearn", "m", dataset_id="sanitized-dataset-1")
    assert isinstance(fp, str) and len(fp) == 64
    # different dataset manifest changes fingerprint
    manifest2 = dict(manifest, sha256="def456")
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: manifest2)
    fp2 = training.dataset_fingerprint(["spms_feedback"], "sklearn", "m", dataset_id="sanitized-dataset-1")
    assert fp != fp2


def test_estimate_training_uses_dataset_manifest_totals(training_env, monkeypatch):
    monkeypatch.setattr(training, "_device_profile", lambda: {"cpu_count": 4, "ram_gb": 8.0, "platform": "x", "machine": "x", "python": "3.12"})
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "record_count": 123, "bytes": 4567, "status": "ready"})
    est = training.estimate_training(["spms_feedback"], backend="sklearn", model="m", dataset_id="sanitized-dataset-1")
    assert est["total_rows"] == 123
    assert est["total_bytes"] == 4567


def test_start_training_dataset_path_and_job_create_failure(training_env, monkeypatch):
    monkeypatch.setattr(training, "_device_profile", lambda: {"cpu_count": 4, "ram_gb": 8.0, "platform": "x", "machine": "x", "python": "3.12"})
    # provide a sanitized dataset so dataset_path is set
    ds_path = training.PROCESSED_DIR / "sanitized-dataset-x.jsonl"
    ds_path.write_text('{"a":1}\n', encoding="utf-8")
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "status": "ready", "jsonl_path": str(ds_path.relative_to(training.PROJECT_ROOT))})

    # make model_ops.create_job fail to hit exception pass (384-385)
    import app_core.assistant.model_ops as model_ops
    monkeypatch.setattr(model_ops, "create_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    captured = {}

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(training.subprocess, "run", fake_run)
    res = training.start_training(["spms_feedback"], backend="sklearn", model="m", dataset_id="sanitized-dataset-x")
    assert res["ok"] is True
    # dataset_path was passed to command (covers 394)
    assert "--dataset" in captured["cmd"]
    ds_arg = captured["cmd"][captured["cmd"].index("--dataset") + 1]
    assert ds_arg.endswith("sanitized-dataset-x.jsonl")


def test_start_training_llm_prepared_includes_dataset_path_and_update_job_failure(training_env, monkeypatch):
    monkeypatch.setattr(training, "_device_profile", lambda: {"cpu_count": 4, "ram_gb": 8.0, "platform": "x", "machine": "x", "python": "3.12"})
    ds_path = training.PROCESSED_DIR / "sanitized-dataset-y.jsonl"
    ds_path.write_text('{"a":1}\n', encoding="utf-8")
    monkeypatch.setattr(training, "get_sanitized_dataset", lambda did: {"id": did, "status": "ready", "jsonl_path": str(ds_path.relative_to(training.PROJECT_ROOT))})

    import app_core.assistant.model_ops as model_ops
    # create_job succeeds so we get a job_id, but update_job fails to hit 442-443
    real_create = model_ops.create_job
    monkeypatch.setattr(model_ops, "create_job", lambda *a, **k: {"id": 999999})
    monkeypatch.setattr(model_ops, "update_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("upd fail")))

    captured = {}

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        captured.setdefault("cmds", []).append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="prep", stderr="")

    monkeypatch.setattr(training.subprocess, "run", fake_run)
    res = training.start_training(["spms_feedback"], backend="llm_lora", model="m", dataset_id="sanitized-dataset-y")
    assert res["ok"] is True
    assert res["run"]["status"] == "prepared"
    # prep cmd included dataset path (covers 410)
    prep_cmd = captured["cmds"][0]
    assert "--dataset" in prep_cmd
    ds_arg = prep_cmd[prep_cmd.index("--dataset") + 1]
    assert ds_arg.endswith("sanitized-dataset-y.jsonl")


def test_dataset_manifest_path_non_jsonl():
    p = Path("/tmp/opencode/example.txt")
    # _dataset_manifest_path is name-based; calling it directly is a real unit-level behavior check
    mp = training._dataset_manifest_path(p)
    assert mp.name == "example.txt.manifest.json"
