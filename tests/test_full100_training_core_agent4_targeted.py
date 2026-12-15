from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app_core import db, paths, services
from app_core.commands import ActionContext, ActionError
from app_core.assistant import model_ops, model_pull, training
from app_core import commands


class _DummyConn:
    def execute(self, *a, **k):
        raise RuntimeError("db down")

    def commit(self):
        return None

    def close(self):
        return None


class _ConnCtx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *a):
        return False


def test_model_pull_exception_fallback(monkeypatch, clean_db):
    # Covers model_pull.py 176-178: bundle discovery raises -> fallback to defaults.
    from app_core.assistant import bundles

    monkeypatch.setattr(bundles, "discover_bundles", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(model_pull, "_is_disabled", lambda: False)
    monkeypatch.setattr(model_pull, "_fetch", lambda url: b'{"files": []}')
    monkeypatch.setattr(model_pull, "_setting", lambda name, default="": "https://example.invalid/repo")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "")
    monkeypatch.delitem(sys.modules, "pytest", raising=False)

    res = model_pull.pull_bundle_on_startup(bundle_id="mybundle")
    assert res["bundle_id"] == "mybundle"
    assert res["repo"] == "https://example.invalid/repo"


def test_training_dataset_manifest_path_and_list_stat_error(monkeypatch, tmp_path):
    # training.py 470
    p = tmp_path / "sample.jsonl"
    p.write_text("{}\n", encoding="utf-8")
    mp = training._dataset_manifest_path(p)
    assert mp.name == "sample.manifest.json"

    # training.py 692-693: list_sanitized_datasets tolerates stat() error
    proc = tmp_path / "processed"
    proc.mkdir()
    monkeypatch.setattr(training, "PROCESSED_DIR", proc)
    manifest = proc / "sanitized-dataset-1.manifest.json"
    manifest.write_text(json.dumps({"jsonl_path": "x.jsonl", "path": "x.jsonl"}), encoding="utf-8")
    (proc / "x.jsonl").write_text("{}\n", encoding="utf-8")

    real_stat = Path.stat
    real_exists = Path.exists

    def bad_stat(self, *a, **k):
        if self.name == "x.jsonl":
            raise OSError("stat failed")
        return real_stat(self, *a, **k)

    def fake_exists(self):
        if self.name == "x.jsonl":
            return True
        return real_exists(self)

    monkeypatch.setattr(Path, "stat", bad_stat)
    monkeypatch.setattr(Path, "exists", fake_exists)
    items = training.list_sanitized_datasets(limit=10)
    assert len(items) == 1
    assert items[0]["jsonl_path"] == "x.jsonl"


def test_training_start_finetune_job_background_failure_update_fails(clean_db, monkeypatch):
    # training.py 934-935: outer exception handler swallows update_job failure
    monkeypatch.setattr(services, "get_setting", lambda name, default="": {
        "assistant_smart_enabled": "true",
        "assistant_backend": "local",
        "assistant_finetune_backend": "",
    }.get(name, default))
    monkeypatch.setattr(model_ops, "get_catalog", lambda: [{"id": "m1", "enabled": True, "installed": True, "name": "M1"}])
    monkeypatch.setattr(training, "estimate_training", lambda *a, **k: {
        "ok": True, "estimate_seconds": 1, "dataset": {"bytes": 10, "sha256": "abc", "id": "ds1", "manifest": {}, "ref": "x"}, "backend": "local",
        "plan": {"model": "m1"}, "cache_hit": False,
    })
    monkeypatch.setattr(model_ops, "create_job", lambda *a, **k: {"id": 77, "status": "queued"})
    monkeypatch.setattr(model_ops, "get_job", lambda jid: {"id": jid, "status": "queued"})


    calls = {"n": 0}

    def flaky_update(*a, **k):
        calls["n"] += 1
        # first call is status=running, let it pass; subsequent fail
        if calls["n"] == 1:
            return {"id": 77, "status": "running"}
        raise RuntimeError("update failed")

    monkeypatch.setattr(model_ops, "update_job", flaky_update)
    monkeypatch.setattr(training, "start_training", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("train boom")))
    monkeypatch.setattr(training, "list_sources", lambda: [])

    captured = {}

    class FakeThread:
        def __init__(self, target=None, daemon=None, name=None):
            captured["target"] = target
            captured["name"] = name
            self.daemon = daemon

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(threading, "Thread", FakeThread)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "")
    monkeypatch.delenv("SPMS_DISABLE_BACKGROUND_TRAINING", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)

    res = training.start_finetune_job(model_id="m1", actor="tester")
    assert res["ok"] is True
    assert captured["started"] is True
    # run the captured thread body; should swallow the update failure
    captured["target"]()
    assert calls["n"] >= 2


def test_model_ops_allow_hosts_and_url_guards(monkeypatch, clean_db):
    # 79-85
    monkeypatch.setattr(services, "get_setting", lambda name, default="": "example.com; foo.com, .Bar.COM, , ")
    hosts = model_ops.get_download_allow_hosts()
    assert hosts.count("example.com") >= 1 and hosts.count("foo.com") >= 1 and hosts.count("bar.com") >= 1

    # 109 - credentials not allowed (host is allowlisted)
    monkeypatch.setattr(services, "get_setting", lambda name, default="": "")
    ok, why = model_ops.is_allowed_download_url("https://user@github.com/repo/file.bin")
    assert ok is False
    assert why == "url_credentials_not_allowed"


def test_model_ops_approved_path_allow_existing_anywhere_exception(monkeypatch, tmp_path):
    # 148-149
    p = tmp_path / "m.bin"
    p.write_text("x", encoding="utf-8")
    real_exists = Path.exists

    def bad_exists(self):
        if self == p:
            raise RuntimeError("boom")
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", bad_exists)
    assert model_ops.is_approved_model_path(p, allow_existing_anywhere=True) is False


def test_model_ops_catalog_status_eval_exception(monkeypatch, clean_db):
    # 211-212
    monkeypatch.setattr(model_ops, "latest_eval", lambda mid: (_ for _ in ()).throw(RuntimeError("eval boom")))
    monkeypatch.setattr(services, "get_setting", lambda name, default="": "")
    st = model_ops._catalog_model_status({"id": "m1", "path": "", "installed": True, "enabled": True}, active_id="")
    assert st["id"] == "m1"
    assert st["last_eval"] is None


def test_model_ops_select_threshold_and_pass_rate_parse_exceptions(monkeypatch, clean_db, tmp_path):
    # 417-418, 422-423
    model_path = tmp_path / "m1.bin"
    model_path.write_bytes(b"x")
    cat = [{"id": "m1", "enabled": True, "installed": True, "exists": True, "path": str(model_path), "checksum": ""}]
    monkeypatch.setattr(model_ops, "get_catalog", lambda: cat)
    monkeypatch.setattr(model_ops, "save_catalog", lambda c: None)
    monkeypatch.setattr(model_ops, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(model_ops, "is_approved_model_path", lambda p, allow_existing_anywhere=False: True)
    monkeypatch.setattr(model_ops, "latest_eval", lambda mid: {"passed": True, "metrics_json": {"pass_rate": "not-a-number"}})

    def fake_get_setting(name, default=""):
        if name == "assistant_eval_gate_enabled":
            return "true"
        if name == "assistant_eval_pass_threshold":
            return "bad-number"
        if name == "assistant_smart_model":
            return ""
        return default

    monkeypatch.setattr(services, "get_setting", fake_get_setting)
    monkeypatch.setattr(services, "set_setting", lambda *a, **k: None)
    res = model_ops.select_model("m1", actor="tester")
    # pass_rate parse failed -> 0.0; threshold parse failed -> 1.0; should block
    assert res["ok"] is False
    assert res["error"] == "eval_gate_blocked"
    assert res["threshold"] == 1.0


def test_model_ops_audit_exception_swallowed(monkeypatch):
    # 493-494
    monkeypatch.setattr(db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    model_ops._audit("x", "y", {"actor": "tester"})  # should not raise


def test_model_ops_start_bundle_pull_job_background_paths(clean_db, monkeypatch):
    # Covers 747,749-770 (background thread path)
    from app_core.assistant import bundles, model_pull as mpull

    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "b1")
    monkeypatch.setattr(mpull, "pull_bundle_on_startup", lambda bundle_id=None: {"failed": [], "downloaded": ["x"]})
    monkeypatch.setattr(model_ops, "_audit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit boom")))

    captured = {"targets": []}

    class FakeThread:
        def __init__(self, target=None, daemon=None, name=None):
            captured["targets"].append(target)
            captured["name"] = name

        def start(self):
            captured["started"] = captured.get("started", 0) + 1

    monkeypatch.setattr(model_ops.threading, "Thread", FakeThread)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "")
    monkeypatch.delenv("SPMS_DISABLE_MODEL_PULL", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)

    res = model_ops.start_bundle_pull_job(actor="tester")
    assert res["ok"] is True
    assert res["status"] == "running"
    # run success-path target (audit raises -> swallowed 759-761)
    captured["targets"][-1]()

    # case 2: pull raises and failed-status update also raises -> covers 762-766
    monkeypatch.setattr(mpull, "pull_bundle_on_startup", lambda bundle_id=None: (_ for _ in ()).throw(RuntimeError("pull boom")))
    real_update = model_ops.update_job

    def bad_update(*a, **k):
        if k.get("status") == "running":
            return real_update(*a, **k)
        raise RuntimeError("update boom")

    monkeypatch.setattr(model_ops, "update_job", bad_update)
    res2 = model_ops.start_bundle_pull_job(actor="tester")
    assert res2["ok"] is True
    captured["targets"][-1]()  # should swallow


def test_model_ops_safe_download_redirect_and_total_parse(monkeypatch, tmp_path):
    # Covers 929, 943-944
    import urllib.request

    captured = {}

    class FakeHeaders:
        def get(self, name, default=None):
            if name == "Content-Length":
                raise RuntimeError("bad header")
            return default

    class FakeResp:
        headers = FakeHeaders()

        def getheader(self, name, default=None):
            return self.headers.get(name, default)

        def read(self, n=-1):
            # return data once then empty
            if not hasattr(self, "_done"):
                self._done = True
                return b"hello"
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeOpener:
        def open(self, req, timeout=30):
            return FakeResp()

    def fake_build_opener(handler):
        captured["handler"] = handler
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    monkeypatch.setattr(model_ops, "is_allowed_download_url", lambda url: (True, "ok"))

    dest = tmp_path / "f.tmp"
    metrics = model_ops._safe_download("https://github.com/x.bin", dest, job_id=1)
    assert metrics["downloaded_bytes"] == 5
    assert metrics["total_bytes"] is None  # 943-944 hit
    assert dest.exists()

    # 929: allowed redirect path calls super().redirect_request
    sentinel = object()
    monkeypatch.setattr(urllib.request.HTTPRedirectHandler, "redirect_request", lambda self, req, fp, code, msg, headers, newurl: sentinel)
    handler = captured["handler"]
    req = urllib.request.Request("https://github.com/x.bin")
    inst = handler() if isinstance(handler, type) else handler
    out = inst.redirect_request(req, None, 302, "Found", {}, "https://github.com/other.bin")
    assert out is sentinel

    # also disallowed redirect raises
    monkeypatch.setattr(model_ops, "is_allowed_download_url", lambda url: (False, "host_not_allowlisted"))
    with pytest.raises(ValueError):
        inst.redirect_request(req, None, 302, "Found", {}, "https://evil.invalid/x")


def test_model_ops_download_job_paths(clean_db, monkeypatch, tmp_path):
    # 997: path_not_allowed
    monkeypatch.setattr(model_ops, "is_allowed_download_url", lambda url: (True, "ok"))
    monkeypatch.setattr(model_ops, "model_dir_for_downloads", lambda: tmp_path)
    monkeypatch.setattr(model_ops, "is_approved_model_path", lambda p, allow_existing_anywhere=False: False)
    res = model_ops.start_model_download_job("m1", "https://github.com/a.bin", checksum="0" * 64, actor="t")
    assert res["ok"] is False
    assert res["error"] == "path_not_allowed"

    # prepare for real-ish download runs
    monkeypatch.setattr(model_ops, "is_approved_model_path", lambda p, allow_existing_anywhere=False: True)
    monkeypatch.setattr(model_ops, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(model_ops, "verify_catalog_model", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(model_ops, "upsert_catalog_model", lambda *a, **k: {"ok": True})

    content = b"model-bytes"
    digest = hashlib.sha256(content).hexdigest()

    def fake_safe_download(url, dest_tmp, job_id):
        Path(dest_tmp).write_bytes(content)
        return {
            "downloaded_bytes": len(content),
            "total_bytes": len(content),
            "duration_seconds": 0.01,
            "sha256": digest,
        }

    monkeypatch.setattr(model_ops, "_safe_download", fake_safe_download)

    # 1066-1067: chmod raises but success continues
    real_chmod = os.chmod
    def bad_chmod(path, mode):
        if str(path).endswith(".bin"):
            raise RuntimeError("chmod nope")
        return real_chmod(path, mode)
    monkeypatch.setattr(os, "chmod", bad_chmod)
    res2 = model_ops.start_model_download_job("m2", "https://github.com/a.bin", checksum=digest, filename="m2.bin", actor="t")
    assert res2["status"] in {"success", "running", "skipped"}, res2  # in test env runs sync
    # job may be success
    assert res2["ok"] is True

    # 1101-1102: post-success audit/update raises -> outer exception handler catches
    # Make _audit raise only on the success audit (ok True)
    def audit_maybe_fail(action, target_id, details):
        if action == "assistant_model_download" and details.get("ok") is True:
            raise RuntimeError("audit fail")
        return None
    monkeypatch.setattr(model_ops, "_audit", audit_maybe_fail)
    # also make update_job fail when marking failed in outer handler? to cover 1114-1115
    real_update = model_ops.update_job
    state = {"n": 0}
    def flaky_update(job_id, **fields):
        state["n"] += 1
        # let normal success update pass, but fail on failed status updates from outer handler
        if fields.get("status") == "failed":
            raise RuntimeError("update fail")
        return real_update(job_id, **fields)
    monkeypatch.setattr(model_ops, "update_job", flaky_update)
    res3 = model_ops.start_model_download_job("m3", "https://github.com/a.bin", checksum=digest, filename="m3.bin", actor="t")
    # outer handler swallowed update failure; function still returns (test env path) job status
    assert "job_id" in res3

    # 1107-1108 and 1114-1115: download raises, tmp unlink raises, failed update raises
    def boom_download(url, dest_tmp, job_id):
        Path(dest_tmp).write_bytes(b"partial")
        raise RuntimeError("net down")
    monkeypatch.setattr(model_ops, "_safe_download", boom_download)
    real_unlink = Path.unlink
    def bad_unlink(self, *a, **k):
        if str(self).endswith(".tmp"):
            raise RuntimeError("unlink fail")
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", bad_unlink)
    # update_job already fails for failed status
    res4 = model_ops.start_model_download_job("m4", "https://github.com/a.bin", checksum=digest, filename="m4.bin", actor="t")
    assert "job_id" in res4

    # 1134-1136: non-test env thread path
    monkeypatch.setattr(Path, "unlink", real_unlink)
    monkeypatch.setattr(model_ops, "update_job", real_update)
    monkeypatch.setattr(model_ops, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(model_ops, "_safe_download", fake_safe_download)
    captured = {}
    class FakeThread:
        def __init__(self, target=None, daemon=None, name=None):
            captured["target"] = target
            captured["name"] = name
        def start(self):
            captured["started"] = True
    monkeypatch.setattr(model_ops.threading, "Thread", FakeThread)
    # bypass test env check inside download_model (uses local _os/_sys imports)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "")
    monkeypatch.delenv("SPMS_DISABLE_MODEL_PULL", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)
    res5 = model_ops.start_model_download_job("m5", "https://github.com/a.bin", checksum=digest, filename="m5.bin", actor="t")
    assert res5["ok"] is True
    assert res5["status"] == "running"
    assert captured["started"] is True
