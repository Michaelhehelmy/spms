from __future__ import annotations

import json
from pathlib import Path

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
    (datasets / "manifest.json").write_text(json.dumps({"datasets": []}), encoding="utf-8")

    monkeypatch.setattr(training, "PROJECT_ROOT", root)
    monkeypatch.setattr(training, "DATA_DIR", data)
    monkeypatch.setattr(training, "DATASETS_DIR", datasets)
    monkeypatch.setattr(training, "RAW_DIR", raw)
    monkeypatch.setattr(training, "PROCESSED_DIR", processed)
    monkeypatch.setattr(training, "MANIFEST_PATH", datasets / "manifest.json")
    monkeypatch.setattr(training, "RUNS_PATH", datasets / "training_runs.jsonl")
    return root


def _pkg_with_all_records():
    return {
        "package_type": "spms_training_data_share",
        "version": 1,
        "created_at": "2026-01-01T00:00:00Z",
        "sha256": "pkgsha",
        "bundle_id": "b1",
        "app": "spms",
        "counts": {"x": 1},
        "data": {
            "feedback": [{"text": "fb"}],
            "intent_seed": [{"text": "is"}],
            "persona_examples": [{"text": "pe"}],
            "business_history": [{"text": "bh"}],
            "app_operations_knowledge": [{"text": "ok"}],
            "grounded_chat": [{"text": "gc"}],
            "intent_examples_processed": [{"text": "ie"}],
            "eval_rows": [{"text": "ev"}],
            "policy_audit": [{"text": "pa"}],
            "assistant_interactions": [{"text": "ai"}],
            "training_runs": [{"text": "tr"}],
        },
    }


def test_iter_sanitized_dataset_records_covers_all_kinds():
    rows = training._iter_sanitized_dataset_records(_pkg_with_all_records())
    kinds = {r["_dataset_kind"] for r in rows}
    assert kinds == {
        "feedback",
        "intent_seed",
        "persona",
        "business_history",
        "ops_knowledge",
        "grounded_chat",
        "intent_examples",
        "eval_case",
        "policy_audit",
        "assistant_interaction",
        "training_run_meta",
    }
    assert all(r["_sanitized"] is True for r in rows)
    assert all(r["_provenance"]["source"] for r in rows)


def test_build_sanitized_dataset_quality_gate_too_many_records(training_env, monkeypatch):
    # force small max to trigger too_many_records
    monkeypatch.setattr(training, "DATASET_MAX_RECORDS", 2)
    pkg = _pkg_with_all_records()
    import app_core.assistant.training_data_share as tds
    monkeypatch.setattr(tds, "build_training_share_package", lambda: pkg)

    res = training.build_sanitized_dataset(actor="tester")
    assert res["ok"] is False
    assert res["error"] == "dataset_quality_gate_failed"
    assert any("too_many_records" in x for x in res["quality_issues"])


def test_build_sanitized_dataset_quality_gate_bad_record_markers(training_env, monkeypatch):
    # make _iter_sanitized_dataset_records return records missing markers / non-dict
    import app_core.assistant.training_data_share as tds
    monkeypatch.setattr(tds, "build_training_share_package", lambda: {"package_type": "spms_training_data_share", "version": 1, "data": {}})
    monkeypatch.setattr(training, "_iter_sanitized_dataset_records", lambda pkg: [
        "not-a-dict",
        {"_sanitized": False, "_provenance": {}},
        {"_sanitized": True, "_provenance": "bad"},
    ])
    res = training.build_sanitized_dataset(actor="tester")
    assert res["ok"] is False
    assert any("record_quality_markers_missing" in x for x in res["quality_issues"])


def test_build_sanitized_dataset_quality_gate_too_large(training_env, monkeypatch):
    monkeypatch.setattr(training, "DATASET_MAX_BYTES", 10)
    pkg = _pkg_with_all_records()
    import app_core.assistant.training_data_share as tds
    monkeypatch.setattr(tds, "build_training_share_package", lambda: pkg)
    res = training.build_sanitized_dataset(actor="tester")
    assert res["ok"] is False
    assert any("dataset_too_large" in x for x in res["quality_issues"])


def test_list_sanitized_datasets_handles_bad_manifest_and_stat_errors(training_env, monkeypatch):
    processed = training.PROCESSED_DIR
    processed.mkdir(parents=True, exist_ok=True)
    # bad json
    (processed / "sanitized-dataset-bad.manifest.json").write_text("{not json", encoding="utf-8")
    # non-dict json
    (processed / "sanitized-dataset-nondict.manifest.json").write_text(json.dumps([1,2,3]), encoding="utf-8")
    # good manifest but referenced jsonl path exists and stat will fail via monkeypatch on Path.stat? easier: point to existing file then monkeypatch
    good = processed / "sanitized-dataset-good.manifest.json"
    payload = {"id": "sanitized-dataset-good", "status": "ready", "jsonl_path": "data/datasets/processed/sanitized-dataset-good.jsonl", "path": "data/datasets/processed/sanitized-dataset-good.jsonl"}
    good.write_text(json.dumps(payload), encoding="utf-8")
    target = training.PROJECT_ROOT / payload["jsonl_path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('{"a":1}\n', encoding="utf-8")

    real_exists = Path.exists
    real_stat = Path.stat
    def fake_exists(self):
        if self.name == "sanitized-dataset-good.jsonl":
            return True
        return real_exists(self)
    def flaky_stat(self, *a, **k):
        if self.name == "sanitized-dataset-good.jsonl":
            raise OSError("stat fail")
        return real_stat(self, *a, **k)
    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(Path, "stat", flaky_stat)

    items = training.list_sanitized_datasets(limit=10)
    # bad and nondict skipped; good included despite stat error
    assert any(it.get("id") == "sanitized-dataset-good" for it in items)
    assert all(isinstance(it, dict) for it in items)


def test_get_sanitized_dataset_edge_cases(training_env):
    assert training.get_sanitized_dataset("") is None
    assert training.get_sanitized_dataset("../x") is None
    assert training.get_sanitized_dataset("missing-id") is None
    # invalid json
    mp = training.PROCESSED_DIR / "sanitized-dataset-badjson.manifest.json"
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text("{bad", encoding="utf-8")
    assert training.get_sanitized_dataset("sanitized-dataset-badjson") is None
    # valid
    good = training.PROCESSED_DIR / "sanitized-dataset-ok.manifest.json"
    good.write_text(json.dumps({"id": "sanitized-dataset-ok", "status": "ready"}), encoding="utf-8")
    got = training.get_sanitized_dataset("sanitized-dataset-ok")
    assert got and got["id"] == "sanitized-dataset-ok"
