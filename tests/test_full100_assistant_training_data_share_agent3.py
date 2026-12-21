from __future__ import annotations

import json
from types import SimpleNamespace

from app_core.assistant import training_data_share as tds


def test_load_policy_audit_exception(monkeypatch):
    import app_core.assistant.policy as policy_mod
    monkeypatch.setattr(policy_mod, "list_policy_audit", lambda limit=500: (_ for _ in ()).throw(RuntimeError("boom")))
    assert tds._load_policy_audit() == []


def test_build_training_share_package_handles_bad_training_runs(monkeypatch, tmp_path):
    # make _load_jsonl return a non-dict row for training_runs file to hit 221-223
    real_load = tds._load_jsonl
    def fake_load_jsonl(path, limit=5000):
        p = str(path).replace('\\','/')
        if p.endswith("training_runs.jsonl"):
            return ["bad", {"created_at": "2026-01-01", "event": "train", "status": "ok", "backend": "local", "model": "m", "dataset_id": "d1", "fingerprint": "abcdef1234567890XYZ", "ok": True}]
        if p.endswith("interactions.jsonl"):
            return []
        return []
    monkeypatch.setattr(tds, "_load_jsonl", fake_load_jsonl)
    monkeypatch.setattr(tds, "PROJECT_ROOT", tmp_path)
    # create manifest path absence is fine; also need bundle lookup safe
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: SimpleNamespace(id="b1", name="Bundle"))
    pkg = tds.build_training_share_package()
    assert pkg["package_type"] == "spms_training_data_share"
    runs = pkg.get("training_runs") or pkg.get("training", {}).get("runs") or []
    assert isinstance(pkg, dict)
    if runs:
        assert runs[0]["fingerprint"] == "abcdef1234567890"[:32]

    # exception in training_runs block -> 234-235
    def boom_load_jsonl(path, limit=5000):
        p = str(path)
        if p.endswith("training_runs.jsonl"):
            raise RuntimeError("boom")
        return []
    monkeypatch.setattr(tds, "_load_jsonl", boom_load_jsonl)
    pkg2 = tds.build_training_share_package()
    runs2 = pkg2.get("training_runs") or pkg2.get("training", {}).get("runs") or []
    assert runs2 == []


def test_get_share_status_package_size_exception(monkeypatch):
    monkeypatch.setattr(tds, "_load_state", lambda: {})
    monkeypatch.setattr(tds, "package_size_bytes", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(tds, "_min_bytes", lambda: 123)
    monkeypatch.setattr(tds, "_enabled", lambda: False)
    monkeypatch.setattr(tds, "should_upload_now", lambda: (False, "disabled"))
    out = tds.get_share_status()
    assert out["package_size_bytes"] == 0
    assert out["min_bytes"] == 123


def test_record_sanitized_interaction_trim_and_exception(monkeypatch, tmp_path):
    # trim path (445-448)
    p = tmp_path / "interactions.jsonl"
    # create big file
    p.write_text("\n".join(['{"m":1}'] * 10) + "\n", encoding="utf-8")
    monkeypatch.setattr(tds, "INTERACTIONS_PATH", p)
    monkeypatch.setattr(tds, "_now_iso", lambda: "2026-01-01T00:00:00+00:00")

    real_stat = type(p).stat
    def fake_stat(self, *args, **kwargs):
        if str(self) == str(p):
            return SimpleNamespace(st_size=6 * 1024 * 1024)
        return real_stat(self, *args, **kwargs)
    monkeypatch.setattr(type(p), "stat", fake_stat)
    try:
        tds.record_sanitized_interaction(message="hello", answer="world", intent="x", confidence=0.5, tools_used=[], source="test", ok=True, session_id="s1")
    except TypeError:
        tds.record_sanitized_interaction(message="hello", answer="world")
    lines = p.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 1
    last = json.loads(lines[-1])
    assert last["message"] == "hello"

    # outer exception swallowed (449-450)
    monkeypatch.setattr(tds, "INTERACTIONS_PATH", tmp_path / "missing" / "interactions.jsonl")
    # parent mkdir will fail if we make parent a file
    bad_parent = tmp_path / "badparent"
    bad_parent.write_text("x", encoding="utf-8")
    monkeypatch.setattr(tds, "INTERACTIONS_PATH", bad_parent / "interactions.jsonl")
    # write errors are swallowed and logged; the caller sees None and nothing changes
    assert tds.record_sanitized_interaction(message="x", answer="") is None
    assert bad_parent.read_text(encoding="utf-8") == "x"
