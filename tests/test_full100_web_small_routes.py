from __future__ import annotations

import io
import json
import os
import secrets
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer(os.environ["PM_WEB_SECRET_KEY"], salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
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
        if not str(services.get_setting("business_name", "") or "").strip():
            services.set_setting("business_name", "Test Property")
    except sqlite3.Error:
        pass
    yield {"tmp_path": tmp_path, "export_dir": export_dir, "invoice_dir": invoice_dir}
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
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data))
    return token


# ---- files.py ----

def test_files_invalid_name_rejected(client):
    _set_session(client, unlocked=True)
    # invalid char triggers regex/validation (line 20/23)
    r = client.get("/files/export/bad%20name.txt")
    assert r.status_code == 400
    # invalid kind
    r2 = client.get("/files/other/ok.txt")
    assert r2.status_code == 400


def test_files_helper_direct_invalid_cases():
    from ui.web.routes.files import _safe_download_name
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        _safe_download_name("export", "..")
    with pytest.raises(HTTPException):
        _safe_download_name("export", "bad/name.txt")
    with pytest.raises(HTTPException):
        _safe_download_name("badkind", "ok.txt")


def test_files_local_download_headers(client, web_env):
    (web_env["export_dir"] / "plain.txt").write_text("hello", encoding="utf-8")
    _set_session(client, unlocked=True)
    r = client.get("/files/export/plain.txt")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "attachment;" in r.headers["content-disposition"]


def test_files_r2_backend_paths(client, web_env, monkeypatch):
    from app_core import storage

    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")

    class FakeStorage:
        def get_bytes(self, key):
            if key.endswith("ok.txt"):
                return b"hello-r2"
            raise FileNotFoundError(key)

        def list(self, prefix):
            return []

    monkeypatch.setattr(storage, "get_storage", lambda: FakeStorage())
    # make tenant-prefix key resolution fail to hit exception handler (45-46)
    monkeypatch.setattr(storage, "storage_key_for_artifact", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))

    _set_session(client, unlocked=True)
    r = client.get("/files/export/ok.txt")
    assert r.status_code == 200
    assert r.content == b"hello-r2"


def test_files_r2_read_failure_and_local_fallback(client, web_env, monkeypatch):
    from app_core import storage

    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")

    class FailStorage:
        def get_bytes(self, key):
            raise RuntimeError("storage down")

    monkeypatch.setattr(storage, "get_storage", lambda: FailStorage())
    monkeypatch.setattr(storage, "storage_key_for_artifact", lambda *a, **k: "exports/missing.txt")

    _set_session(client, unlocked=True)
    r = client.get("/files/export/missing.txt")
    # storage read failed -> 502
    assert r.status_code == 502
    assert "Storage read failed" in r.text


def test_files_r2_missing_falls_back_to_local(client, web_env, monkeypatch):
    from app_core import storage

    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")

    class MissStorage:
        def get_bytes(self, key):
            raise FileNotFoundError(key)

    monkeypatch.setattr(storage, "get_storage", lambda: MissStorage())
    monkeypatch.setattr(storage, "storage_key_for_artifact", lambda *a, **k: "exports/local.txt")

    # local fallback file exists
    (web_env["export_dir"] / "local.txt").write_text("local-data", encoding="utf-8")
    _set_session(client, unlocked=True)
    r = client.get("/files/export/local.txt")
    assert r.status_code == 200
    assert r.text == "local-data"


# ---- guests.py ----

def test_guests_invalid_tab_falls_back(client):
    _set_session(client, unlocked=False)
    r = client.get("/guests?tab=weird")
    assert r.status_code == 200
    assert "Guests" in r.text


# ---- housekeeping.py ----

def test_housekeeping_overdue_and_blocks_exception(client, monkeypatch):
    # create a task with bad due_at to exercise parse exception branches; also force list_room_blocks error
    from app_core.commands import read_service as real_read

    class BadStr:
        def __init__(self):
            self.calls = 0
        def __str__(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return "2000-01-01 00:00"

    def fake_read(name, *args, **kwargs):
        if name == "list_housekeeping_tasks":
            return [
                {"id": 1, "status": "pending", "due_at": "not-a-date", "room_number": "101"},
                {"id": 2, "status": "pending", "due_at": "2000-01-01 00:00", "room_number": "102"},
                {"id": 3, "status": "pending", "due_at": BadStr(), "room_number": "103"},
            ]
        if name == "list_room_blocks":
            raise RuntimeError("blocks broken")
        return real_read(name, *args, **kwargs)

    monkeypatch.setattr("ui.web.routes.housekeeping.read_service", fake_read)
    _set_session(client, unlocked=False)
    r = client.get("/housekeeping?status=pending&block_status=active")
    assert r.status_code == 200
    assert "Housekeeping" in r.text


# ---- reports_analytics.py ----

def test_reports_invalid_tab_and_r2_list_exception(client, web_env, monkeypatch):
    from app_core import storage

    # Make storage backend look like r2 but list() fails to hit exception handlers
    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")

    class BadStorage:
        def list(self, prefix):
            raise RuntimeError("list boom")

    monkeypatch.setattr(storage, "get_storage", lambda: BadStorage())
    # Also make tenant resolution fail to hit inner except (42-43)
    monkeypatch.setattr(storage, "_normalize_key", lambda v: (_ for _ in ()).throw(RuntimeError("norm")))

    _set_session(client, unlocked=False)
    r = client.get("/reports?tab=not-a-tab")
    assert r.status_code == 200
    # invalid tab falls back to generate
    assert "Reports" in r.text


# ---- pos_inventory.py ----

def test_walkin_no_receipt_name_redirects_to_pos(client, monkeypatch):
    # Force complete_walkin_sale outcome to return no receipt_name
    from app_core import commands as cmd

    real_execute = cmd.execute_action

    def fake_execute(action, payload, ctx):
        if action == "complete_walkin_sale":
            class Outcome:
                def unwrap(self_inner):
                    return {"total_gross": 12.5, "pos_ids": [1], "receipt_name": ""}
            return Outcome()
        return real_execute(action, payload, ctx)

    monkeypatch.setattr("app_core.commands.execute_action", fake_execute)
    token = _set_session(client, unlocked=True)
    # seed cart in session
    # Need to set session with cart
    client.cookies.clear()
    data = {"csrf": token, "unlocked": True, "flashes": [], "walkin_cart": [{"desc": "X", "qty": 1, "price": 12.5, "inv_id": None}]}
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(data))

    r = client.post("/pos/walkin", data={"csrf": token, "method": "Cash", "notes": ""})
    assert r.status_code == 303
    assert r.headers["location"] == "/pos?tab=sell"


# ---- support.py ----

def test_support_report_dict_non_dict():
    from ui.web.routes.support import _report_dict
    assert _report_dict(None) == {}
    assert _report_dict([1, 2]) == {}
    assert _report_dict({"a": 1}) == {"a": 1}


def test_support_send_turnstile_failure_returns_json(client, monkeypatch):
    from fastapi import HTTPException
    import ui.web.routes.support as support_route

    def boom(*a, **k):
        raise HTTPException(status_code=400, detail="Bot verification failed. Please try again.")

    monkeypatch.setattr(support_route.deps, "enforce_turnstile", boom)
    token = _set_session(client, unlocked=True)
    r = client.post("/support/report/send", json={"report": {"title": "t"}}, headers={"X-CSRF-Token": token})
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False
    assert "Bot verification failed" in body["error"]


def test_support_send_upload_limit_and_entitlement_exception(client, monkeypatch):
    import ui.web.routes.support as support_route
    from app_core import entitlements

    monkeypatch.setattr(support_route.deps, "enforce_turnstile", lambda *a, **k: None)
    monkeypatch.setattr(support_route, "record_support_report", lambda report: type("P", (), {"name": "r1.json"})())
    monkeypatch.setattr(support_route, "read_service", lambda *a, **k: "false")

    # entitlement check raises -> should be swallowed (lines 164-165) then proceed to upload
    def raise_ent(*a, **k):
        raise RuntimeError("ent boom")

    monkeypatch.setattr(entitlements, "check_limit", raise_ent)
    monkeypatch.setattr(support_route, "upload_support_report", lambda report, upload_url=None: {"ok": True})
    token = _set_session(client, unlocked=True)
    r = client.post("/support/report/send", json={"share": True, "report": {"title": "t"}}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200
    body = r.json()
    assert body["uploaded"] is True

    # now entitlement denies -> 403 path (160-163)
    monkeypatch.setattr(entitlements, "check_limit", lambda *a, **k: {"allowed": False, "current": 1, "limit": 1})
    r2 = client.post("/support/report/send", json={"share": True, "report": {"title": "t2"}}, headers={"X-CSRF-Token": token})
    assert r2.status_code == 403
    body2 = r2.json()
    assert body2["ok"] is True  # recorded True
    assert body2["upload"]["error"] == "upload_limit_reached"


# ---- saas.py ----

def test_saas_provision_invalid_json_and_form_fallback(client, monkeypatch):
    # force saas admin guard to pass
    import ui.web.routes.saas as saas_route
    monkeypatch.setattr(saas_route, "_require_saas_admin", lambda request, require_unlock=False: None)

    # invalid JSON payload
    token = _set_session(client, unlocked=True)
    r = client.post("/api/saas/tenants", content="not-json", headers={"content-type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 400

    # form path where get_form raises non-HTTPException -> payload becomes {} then tenant_key missing
    async def bad_form(request):
        raise RuntimeError("bad form")

    monkeypatch.setattr("ui.web.deps.get_form", bad_form)
    token2 = _set_session(client, unlocked=True)
    r2 = client.post("/api/saas/tenants", data={"csrf": token2, "tenant_key": "x"})
    # get_form raised RuntimeError, route catches and sets payload={}, then 400 tenant_key required
    assert r2.status_code == 400
    assert "tenant_key" in r2.text


def test_saas_demo_reset_invalid_request_and_seed_exception(client, monkeypatch):
    from app_core import demo as demo_mod, mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)

    async def bad_form(request):
        raise RuntimeError("bad form")

    monkeypatch.setattr("ui.web.deps.get_form", bad_form)
    token = _set_session(client, unlocked=True)
    r = client.post("/api/demo/reset", data={"csrf": token})
    assert r.status_code == 400

    # now valid form/CSRF but reset_demo_db raises to hit lines 161-162 and seed extraction exception path
    async def ok_form(request):
        # return an object with .get that raises on seed to hit 157-158
        class F:
            def get(self, k, default=None):
                if k == "seed":
                    raise RuntimeError("seed boom")
                if k == "csrf":
                    return "tok"
                return default
        return F()

    monkeypatch.setattr("ui.web.deps.get_form", ok_form)
    monkeypatch.setattr("ui.web.deps.verify_csrf", lambda request, token: None)
    monkeypatch.setattr("ui.web.deps.require_unlock", lambda request: None)
    monkeypatch.setattr(demo_mod, "reset_demo_db", lambda seed_db_path=None: (_ for _ in ()).throw(ValueError("reset failed")))
    token2 = _set_session(client, unlocked=True)
    r2 = client.post("/api/demo/reset", data={"csrf": token2})
    assert r2.status_code == 400
    assert "reset failed" in r2.text
