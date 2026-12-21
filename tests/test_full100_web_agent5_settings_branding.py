from __future__ import annotations

import io
import secrets
import sqlite3
import sys
import types

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer("test-secret", salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setenv("PM_WEB_SECRET_KEY", "test-secret")
    test_db = tmp_path / "test.db"
    export_dir = tmp_path / "exports"
    invoice_dir = tmp_path / "invoices"
    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", tmp_path, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", tmp_path, raising=False)
    export_dir.mkdir(parents=True, exist_ok=True)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "analytics").mkdir(parents=True, exist_ok=True)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    services.init_db()
    services.set_super_password("testpass")
    try:
        services.set_setting("branding_configured", "true")
        services.set_setting("business_name", "Test Property")
    except sqlite3.Error:
        pass
    yield {"tmp_path": tmp_path}
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
@pytest.fixture
def client(web_env):
    from ui.web.server import create_app

    with TestClient(create_app(init_db=False, run_startup=False), raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


def _set_session(client: TestClient, unlocked: bool = False, extra: dict | None = None) -> str:
    token = secrets.token_urlsafe(24)
    client.cookies.clear()
    data = {"csrf": token, "unlocked": unlocked, "flashes": []}
    if extra:
        data.update(extra)
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data), path="/")
    return token


def test_settings_page_training_share_and_eval_branches(client, monkeypatch):
    # Covers 175-176 (training share status exception), 196-197 (latest_eval exception),
    # 200,203-207,221 (eval gate logic), 227-228 (training datasets exception)
    import app_core.assistant.training_data_share as tds
    import app_core.assistant.model_ops as model_ops
    import app_core.assistant.policy as policy
    import app_core.assistant.bundles as bundles

    monkeypatch.setattr(tds, "get_share_status", lambda: (_ for _ in ()).throw(RuntimeError("boom-share")))

    # catalog has two models: one with eval that fails threshold, one installed but eval below threshold -> blocked
    monkeypatch.setattr(
        model_ops,
        "get_catalog",
        lambda: [
            {"id": "m-fail", "installed": False, "selectable": True, "status": "installed"},
            {"id": "m-blocked", "installed": True, "selectable": True, "status": "installed"},
        ],
    )

    def fake_latest_eval(model_id):
        if model_id == "m-fail":
            return {"passed": False, "metrics_json": {"pass_rate": 0.2}}
        if model_id == "m-blocked":
            # passes eval flag? make passed True but below threshold to hit 207 branch variant, and also block
            return {"passed": True, "metrics": {"pass_rate": 0.5}}
        raise RuntimeError("eval-boom")

    monkeypatch.setattr(model_ops, "latest_eval", fake_latest_eval)
    monkeypatch.setattr(model_ops, "list_jobs", lambda limit=10: [])
    monkeypatch.setattr(policy, "list_policy_audit", lambda limit=20: [])
    monkeypatch.setattr(bundles, "list_bundles", lambda: [])
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "spms_default")

    # training datasets import should fail to hit 227-228
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "app_core.assistant.training":
            raise ImportError("no training module")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    # eval gate enabled and threshold high so m-blocked gets blocked_by_eval_gate
    services.set_setting("assistant_eval_gate_enabled", "true")
    services.set_setting("assistant_eval_pass_threshold", "0.9")

    token = _set_session(client, unlocked=True)
    r = client.get("/settings?tab=general")
    assert r.status_code == 200
    # page rendered despite exceptions
    assert "Settings" in r.text or "Branding" in r.text


def test_settings_page_eval_no_eval_and_blocked_reason_lines(client, monkeypatch):
    # Ensure 200/203-207/221 are exercised clearly: model with eval present and one that becomes blocked.
    import app_core.assistant.model_ops as model_ops
    import app_core.assistant.policy as policy
    import app_core.assistant.bundles as bundles
    import app_core.assistant.training_data_share as tds

    monkeypatch.setattr(tds, "get_share_status", lambda: {"enabled": False})
    monkeypatch.setattr(
        model_ops,
        "get_catalog",
        lambda: [{"id": "m1", "installed": True, "selectable": True, "status": "ready"}],
    )
    # eval exists but passed False so eval_block_reason becomes eval_failed
    monkeypatch.setattr(model_ops, "latest_eval", lambda mid: {"passed": False, "metrics_json": {"pass_rate": 0.0}})
    monkeypatch.setattr(model_ops, "list_jobs", lambda limit=10: [])
    monkeypatch.setattr(policy, "list_policy_audit", lambda limit=20: [])
    monkeypatch.setattr(bundles, "list_bundles", lambda: [])
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "spms_default")
    services.set_setting("assistant_eval_gate_enabled", "true")
    services.set_setting("assistant_eval_pass_threshold", "1.0")
    token = _set_session(client, unlocked=True)
    r = client.get("/settings?tab=general")
    assert r.status_code == 200


def test_assistant_bundle_select_brain_and_cache_exceptions(client, monkeypatch):
    # Covers 396-397, 400-401
    import app_core.assistant.bundles as bundles
    import app_core.assistant.brain as brain
    import app_core.assistant.feedback as feedback

    # make a valid bundle
    fake_bundle = types.SimpleNamespace(name="Default")
    monkeypatch.setattr(bundles, "discover_bundles", lambda: {"spms_default": fake_bundle})
    monkeypatch.setattr(bundles, "get_active_bundle_id", lambda: "spms_default")
    monkeypatch.setattr(brain, "load_brain", lambda force=True: (_ for _ in ()).throw(RuntimeError("brain boom")))
    monkeypatch.setattr(feedback, "clear_ml_caches", lambda: (_ for _ in ()).throw(RuntimeError("cache boom")))

    token = _set_session(client, unlocked=True)
    r = client.post("/settings/assistant-bundle/select", data={"csrf": token, "bundle_id": "spms_default"})
    assert r.status_code == 303
    assert "/settings" in r.headers.get("location", "")


def test_training_share_consent_default_text_and_actor_exception(client, monkeypatch):
    # Covers 433, 437-438
    import app_core.assistant.training_data_share as tds

    captured = {}

    def fake_set_share_consent(enabled, actor="", consent_text=""):
        captured["enabled"] = enabled
        captured["actor"] = actor
        captured["consent_text"] = consent_text
        return {"enabled": enabled}

    monkeypatch.setattr(tds, "set_share_consent", fake_set_share_consent)

    # force get_current_user to raise to hit 437-438
    from ui.web import deps as depsmod
    monkeypatch.setattr(depsmod, "get_current_user", lambda request: (_ for _ in ()).throw(RuntimeError("no user")))

    token = _set_session(client, unlocked=True)
    # enabled=1, consent=1, no consent_text -> should default (433)
    r = client.post(
        "/settings/training-share/consent",
        data={"csrf": token, "enabled": "1", "consent": "1", "consent_text": ""},
    )
    assert r.status_code == 303
    assert captured.get("enabled") is True
    assert "consent" in (captured.get("consent_text") or "").lower()
    assert captured.get("actor") == ""


def test_training_share_upload_now_limit_success_and_exception(client, monkeypatch):
    # Covers 464,469-471,476,479-480
    from app_core import entitlements
    import app_core.assistant.training_data_share as tds

    token = _set_session(client, unlocked=True)

    # limit reached branch (464,469-471)
    monkeypatch.setattr(entitlements, "check_limit", lambda key, requested=1: {"allowed": False, "current": 2, "limit": 2})
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303
    assert "/settings" in r.headers.get("location", "")

    # success branch (476)
    monkeypatch.setattr(entitlements, "check_limit", lambda key, requested=1: {"allowed": True})
    monkeypatch.setattr(tds, "upload_training_package", lambda: {"ok": True, "size_bytes": 321})
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303

    # exception branch (479-480)
    monkeypatch.setattr(tds, "upload_training_package", lambda: (_ for _ in ()).throw(RuntimeError("upload boom")))
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/training-share/upload-now", data={"csrf": token})
    assert r.status_code == 303


def test_login_logout_audit_exception_branches(client, monkeypatch):
    # Covers 673-674 and 708-709 (audit exceptions swallowed)
    # login path: make verify_user_password return a user and make services._m._audit raise
    # Need a real user in db or monkeypatch verify_user_password.
    monkeypatch.setattr(services, "verify_user_password", lambda u, p: {"id": 1, "username": "u1", "display_name": "U1", "role": "manager"})
    monkeypatch.setattr(services._m, "_audit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit boom")))

    token = _set_session(client, unlocked=False)
    r = client.post("/settings/users/login", data={"csrf": token, "username": "u1", "user_password": "pw"})
    assert r.status_code == 303
    # login should still succeed (flash success) despite audit failure

    # logout path with current user set; audit raises
    token = _set_session(client, unlocked=False, extra={"current_user": {"id": 1, "username": "u1", "role": "manager"}})
    r = client.post("/settings/users/logout", data={"csrf": token})
    assert r.status_code == 303


def test_seed_import_upload_limit_reached(client, monkeypatch):
    # Covers 809
    from app_core import entitlements

    monkeypatch.setattr(entitlements, "check_limit", lambda key, requested=1: {"allowed": False, "current": 5, "limit": 5})
    token = _set_session(client, unlocked=True)
    r = client.post(
        "/settings/seed/import",
        data={"csrf": token, "confirm": "IMPORT"},
        files={"seed_file": ("seed.json", b"{}", "application/json")},
    )
    assert r.status_code == 303
    # should redirect back to settings?tab=data on error
    assert "settings" in r.headers.get("location", "")


def test_updates_check_error_and_available_branches(client, monkeypatch):
    # Covers 932-933, 935-936, 943
    import app_core.commands as commands

    token = _set_session(client, unlocked=False)

    # error result
    monkeypatch.setattr(commands, "execute_action", lambda *a, **k: types.SimpleNamespace(unwrap=lambda: {"error": "nope"}))
    r = client.post("/settings/updates/check", data={"csrf": token})
    assert r.status_code == 303

    # update available
    token = _set_session(client, unlocked=False)
    monkeypatch.setattr(
        commands,
        "execute_action",
        lambda *a, **k: types.SimpleNamespace(unwrap=lambda: {"update_available": True, "commits_behind": 3}),
    )
    r = client.post("/settings/updates/check", data={"csrf": token})
    assert r.status_code == 303


def test_updates_apply_and_apply_now_outcome_not_ok(client, monkeypatch):
    # Covers 985 and 1385
    import app_core.commands as commands
    from app_core import demo
    from app_core import updater

    # avoid demo guard blocking
    monkeypatch.setattr(demo, "demo_guard", lambda action: (True, ""))

    # updates_apply: outcome not ok
    monkeypatch.setattr(commands, "execute_action", lambda *a, **k: types.SimpleNamespace(ok=False, error="apply failed", unwrap=lambda: {}))
    token = _set_session(client, unlocked=True)
    r = client.post("/settings/updates/apply", data={"csrf": token, "confirm": "UPDATE APP"})
    assert r.status_code == 303

    # updates_apply_now: outcome not ok (covers 1385)
    monkeypatch.setattr(updater, "get_cached_update_notice", lambda force=False, timeout=4: {"url": "https://example.test/release"})
    monkeypatch.setattr(updater, "get_local_state", lambda: {"is_git_repo": True, "dirty": False})
    monkeypatch.setattr(commands, "execute_action", lambda *a, **k: types.SimpleNamespace(ok=False, error="apply-now failed", unwrap=lambda: {}))
    token = _set_session(client, unlocked=True)
    r = client.post("/updates/apply-now", data={"csrf": token})
    assert r.status_code == 303
    assert "/settings" in r.headers.get("location", "")
