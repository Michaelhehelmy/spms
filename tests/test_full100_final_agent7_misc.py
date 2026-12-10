from __future__ import annotations

import sys

import pytest


def test_reset_demo_db_tolerates_db_import_failure(tmp_path, monkeypatch):
    # covers demo.py lines 154-156 (outer except when db module import/use fails)
    from app_core import demo, paths

    seed = tmp_path / "seed.db"
    seed.write_bytes(b"demo-seed-content")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "app.db"
    target.write_bytes(b"old")

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", target)
    monkeypatch.setattr(paths, "ensure_data_dirs", lambda: None)
    monkeypatch.setenv("SPMS_DEMO_SEED_DB", str(seed))
    # Force `from . import db as dbmod` inside reset_demo_db to fail.
    monkeypatch.setitem(sys.modules, "app_core.db", None)

    res = demo.reset_demo_db(seed_db_path=seed)
    assert res["ok"] is True
    assert res["demo_mode"] is True
    assert target.read_bytes() == b"demo-seed-content"
    assert res["db_path"] == str(target)
    assert res["seed_path"] == str(seed.resolve())


def test_candidate_manifest_paths_includes_repo_manifest_json(tmp_path, monkeypatch):
    # covers bundles.py line 196 (repo assistant_bundles */manifest.json candidate)
    from app_core.assistant import bundles

    repo = tmp_path / "repo"
    manifest = repo / "assistant_bundles" / "demo" / "manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('{"id":"demo","name":"Demo","version":"0.0.1"}', encoding="utf-8")

    monkeypatch.setattr(bundles, "PROJECT_ROOT", repo)
    monkeypatch.setattr(bundles, "PULLED_MODELS_DIR", tmp_path / "pulled_none")
    monkeypatch.setattr(bundles, "BUNDLES_DIR", tmp_path / "bundles_none")

    paths = bundles._candidate_manifest_paths()
    assert (manifest, "builtin") in paths


def test_validate_tool_args_rejects_wrong_integer_type():
    # covers executor.py line 112 (type mismatch error append for non-bool wrong type)
    from app_core.assistant import executor

    errs = executor._validate_args_basic(
        {"properties": {"n": {"type": "integer"}}, "required": []},
        {"n": "not-an-int"},
    )
    assert errs == ["arg n must be integer"]


def test_create_proposal_policy_evaluate_failure_is_non_fatal(monkeypatch):
    # covers actions.py lines 712-713 (outer except swallows policy evaluation failure)
    from app_core.assistant import actions
    from app_core.assistant import action_validation as av
    import app_core.assistant.policy as policy

    action_type = sorted(actions.PROPOSAL_ACTION_TYPES)[0]
    monkeypatch.setattr(
        av,
        "build_prechecks",
        lambda *a, **k: {
            "ok": True,
            "errors": [],
            "warnings": [],
            "checks": [],
            "resolved": {},
            "preview": {},
        },
    )
    monkeypatch.setattr(av, "normalize_action_args", lambda action_type, args: dict(args or {}))

    def boom(**kwargs):
        raise RuntimeError("policy down")

    monkeypatch.setattr(policy, "evaluate", boom)
    monkeypatch.setattr(policy, "log_decision", lambda *a, **k: None)

    res = actions.create_proposal(
        action_type,
        {"note": "hi"},
        ui_context={"session_id": "s1", "actor": "u1", "actor_role": "manager"},
    )
    assert res["ok"] is True
    assert res["status"] in {"pending", "preview"}
    assert res["action_type"] == action_type
    assert isinstance(res.get("action_id"), str) and res["action_id"]


def test_tool_search_reservations_clamps_limit_below_one(monkeypatch):
    # covers tools.py line 770 (limit < 1 reset to 30)
    from app_core.assistant import tools
    from app_core import commands

    captured = {}

    class R:
        def unwrap(self):
            return {"ok": True, "items": []}

    def fake_execute(action, args, ctx):
        captured["action"] = action
        captured["args"] = args
        captured["ctx_source"] = getattr(ctx, "source", None)
        return R()

    monkeypatch.setattr(commands, "execute_action", fake_execute)
    out = tools.tool_search_reservations({"limit": 0, "query": "smith"})
    assert out == {"ok": True, "items": []}
    assert captured["action"] == "search_reservations"
    assert captured["args"]["limit"] == 30
    assert captured["ctx_source"] == "assistant"
