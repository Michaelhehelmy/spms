from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app_core.assistant import model_pull


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_apply_model_paths_env_set_exception(monkeypatch, tmp_path):
    # covers 122-123
    monkeypatch.setattr(model_pull, "DEST_DIR", tmp_path)
    monkeypatch.setattr(model_pull.services, "set_setting", lambda *a, **k: None)

    class BadEnv(dict):
        def __setitem__(self, key, value):
            if key == "BAD_ENV":
                raise RuntimeError("no env")
            return super().__setitem__(key, value)

    monkeypatch.setattr(model_pull.os, "environ", BadEnv())
    manifest = {"env": {"gguf": "BAD_ENV"}}
    targets = {"gguf": "model.gguf"}
    # should not raise
    model_pull._apply_model_paths(manifest, targets, tmp_path)


def test_pull_bundle_on_startup_bundle_resolution_fallback_and_success(monkeypatch, tmp_path):
    # covers 176-178, 188-189, 193-195, 220-221, 232-234, 239-240
    monkeypatch.setattr(model_pull, "_is_test_env", lambda: False)
    monkeypatch.setattr(model_pull, "_is_disabled", lambda: False)
    monkeypatch.setattr(model_pull, "DEST_DIR", tmp_path)
    monkeypatch.setenv("ASSISTANT_MODELS_REPO_URL", "https://repo.example")

    # force bundle resolution to throw -> fallback 176-178
    import app_core.assistant.bundles as bundles
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    # manifest not dict case
    monkeypatch.setattr(model_pull, "_fetch", lambda url: b'["not-a-dict"]')
    res = model_pull.pull_bundle_on_startup(bundle_id="b1")
    assert res["bundle_id"] == "b1"
    assert res["downloaded"] == []

    # manifest with no files but has targets (covers 193-195)
    manifest = {"files": [], "models": {"gguf": {"path": "models/m.gguf"}}}
    payload = b"hello"
    good_sha = _sha(payload)
    def fetch(url):
        if url.endswith("manifest.json"):
            return json.dumps(manifest).encode("utf-8")
        return payload
    monkeypatch.setattr(model_pull, "_fetch", fetch)
    monkeypatch.setattr(model_pull, "_sha256", lambda p: good_sha)  # so skip path not taken first time; but file doesn't exist
    # make apply fail to cover 239-240
    monkeypatch.setattr(model_pull, "_apply_model_paths", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("apply boom")))
    res2 = model_pull.pull_bundle_on_startup(bundle_id="b2")
    assert "models/m.gguf" in res2["downloaded"]

    # now existing file with matching sha triggers skip (220-221)
    # precreate dest
    dest = tmp_path / "b2" / "models" / "m.gguf"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    manifest2 = {"files": [{"path": "models/m.gguf", "sha256": good_sha}]}
    monkeypatch.setattr(model_pull, "_fetch", lambda url: json.dumps(manifest2).encode("utf-8") if url.endswith("manifest.json") else payload)
    monkeypatch.setattr(model_pull, "_sha256", lambda p: good_sha)
    # allow apply to succeed
    monkeypatch.setattr(model_pull, "_apply_model_paths", lambda *a, **k: None)
    res3 = model_pull.pull_bundle_on_startup(bundle_id="b2")
    assert "models/m.gguf" in res3["skipped"]


def test_pull_bundle_on_startup_no_files_no_targets_and_bad_entry(monkeypatch, tmp_path):
    # covers 197-198, 208, 212-215, 225-227
    monkeypatch.setattr(model_pull, "_is_test_env", lambda: False)
    monkeypatch.setattr(model_pull, "_is_disabled", lambda: False)
    monkeypatch.setattr(model_pull, "DEST_DIR", tmp_path)

    # no files and no targets
    monkeypatch.setattr(model_pull, "_fetch", lambda url: b'{"files":[]}')
    res = model_pull.pull_bundle_on_startup(bundle_id="cocamp")
    assert res["downloaded"] == []

    # bad entry (no rel) and invalid rel and checksum mismatch
    manifest = {"files": [
        {"path": ""},
        {"path": "../evil.bin"},
        {"path": "models/ok.bin", "sha256": "deadbeef"},
    ]}
    def fetch(url):
        if url.endswith("manifest.json"):
            return json.dumps(manifest).encode("utf-8")
        return b"DATA"
    monkeypatch.setattr(model_pull, "_fetch", fetch)
    res2 = model_pull.pull_bundle_on_startup(bundle_id="cocamp")
    # empty path skipped (continue), bad rel recorded as failed, checksum mismatch failed
    assert any("evil.bin" in x for x in res2["failed"])
    assert any("models/ok.bin" in x for x in res2["failed"])


def test_pull_models_on_startup_paths(monkeypatch, tmp_path):
    # covers 288 and some similar branches in legacy pull
    monkeypatch.setattr(model_pull, "_is_test_env", lambda: False)
    monkeypatch.setattr(model_pull, "_is_disabled", lambda: False)
    monkeypatch.setattr(model_pull, "DEST_DIR", tmp_path)
    monkeypatch.setattr(model_pull, "_setting", lambda key, default="": default)

    # manifest not dict
    monkeypatch.setattr(model_pull, "_fetch", lambda url: b'[]')
    assert model_pull.pull_models_on_startup()["downloaded"] == []

    # no files
    monkeypatch.setattr(model_pull, "_fetch", lambda url: b'{"files":[]}')
    assert model_pull.pull_models_on_startup()["downloaded"] == []

    # entry with empty path -> continue (288)
    payload = b"hi"
    manifest = {"files": [{"path": ""}, {"path": "a.bin", "sha256": _sha(payload)}]}
    def fetch(url):
        if url.endswith("manifest.json"):
            return json.dumps(manifest).encode("utf-8")
        return payload
    monkeypatch.setattr(model_pull, "_fetch", fetch)
    res = model_pull.pull_models_on_startup()
    assert "a.bin" in res["downloaded"]


def test_start_pull_on_startup_runs_thread_and_handles_errors(monkeypatch):
    # covers 347-348
    monkeypatch.setattr(model_pull, "_is_test_env", lambda: False)

    class _SyncThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target
            self.name = name
        def start(self):
            if self._target:
                self._target()
    monkeypatch.setattr(model_pull.threading, "Thread", _SyncThread)

    # make pull_models_on_startup ok, but active bundle pull throws
    monkeypatch.setattr(model_pull, "pull_models_on_startup", lambda: {"downloaded": []})
    import app_core.assistant.bundles as bundles
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "other")
    monkeypatch.setattr(bundles, "COCAMP_BUNDLE_ID", "cocamp")
    monkeypatch.setattr(model_pull, "pull_bundle_on_startup", lambda: (_ for _ in ()).throw(RuntimeError("bundle fail")))

    t = model_pull.start_pull_on_startup()
    assert t is not None
    assert t.name == "spms-assistant-model-pull"
