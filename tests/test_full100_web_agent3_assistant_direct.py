from __future__ import annotations

import asyncio
import sqlite3

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps


def _make_request(path="/assistant/x", method="POST", headers_extra=None):
    headers = []
    for k, v in (headers_extra or []):
        headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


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
    services.set_setting("assistant_require_unlock", "false")
    yield
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _run(coro):
    return asyncio.run(coro)


def test_direct_route_csrf_branches(web_env, monkeypatch):
    """Hit route-level CSRF rejection branches that middleware would otherwise catch."""
    from ui.web.routes import assistant as ar

    # allow assistant
    monkeypatch.setattr(ar, "_assistant_allowed", lambda req: True)
    # make csrf verify raise
    def bad_csrf(request, token):
        raise HTTPException(status_code=403, detail="bad csrf")
    monkeypatch.setattr(deps, "verify_csrf", bad_csrf)

    async def fake_form():
        return {"csrf": "bad"}
    async def fake_json():
        return {"csrf": "bad"}

    req = _make_request("/assistant/models/select", "POST")
    req.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    # monkeypatch request.form/json for handlers that call request.form()
    async def _form():
        return {"csrf": "bad"}
    req.form = _form  # type: ignore

    # select
    res = _run(ar.assistant_models_select(req))
    assert res.status_code == 403
    # rollback
    req2 = _make_request("/assistant/models/rollback", "POST")
    req2.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req2.form = _form  # type: ignore
    res2 = _run(ar.assistant_models_rollback(req2))
    assert res2.status_code == 403
    # eval
    req3 = _make_request("/assistant/models/eval", "POST")
    req3.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req3.form = _form  # type: ignore
    res3 = _run(ar.assistant_models_eval(req3))
    assert res3.status_code == 403
    # policy validate
    req4 = _make_request("/assistant/policy/validate", "POST")
    req4.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req4.form = _form  # type: ignore
    res4 = _run(ar.assistant_policy_validate(req4))
    assert res4.status_code == 403
    # models upsert
    req5 = _make_request("/assistant/models/upsert", "POST")
    req5.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req5.form = _form  # type: ignore
    res5 = _run(ar.assistant_models_upsert(req5))
    assert res5.status_code == 403
    # models delete
    req6 = _make_request("/assistant/models/delete", "POST")
    req6.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req6.form = _form  # type: ignore
    res6 = _run(ar.assistant_models_delete(req6))
    assert res6.status_code == 403
    # models verify
    req7 = _make_request("/assistant/models/verify", "POST")
    req7.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req7.form = _form  # type: ignore
    res7 = _run(ar.assistant_models_verify(req7))
    assert res7.status_code == 403
    # models install
    req8 = _make_request("/assistant/models/install", "POST")
    req8.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req8.form = _form  # type: ignore
    res8 = _run(ar.assistant_models_install(req8))
    assert res8.status_code == 403
    # pull bundle
    req9 = _make_request("/assistant/models/pull-bundle", "POST")
    req9.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req9.form = _form  # type: ignore
    res9 = _run(ar.assistant_models_pull_bundle(req9))
    assert res9.status_code == 403
    # build dataset
    req10 = _make_request("/assistant/training/build-dataset", "POST")
    req10.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req10.form = _form  # type: ignore
    res10 = _run(ar.assistant_training_build_dataset(req10))
    assert res10.status_code == 403
    # cancel job
    req11 = _make_request("/assistant/models/jobs/job1/cancel", "POST")
    req11.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req11.form = _form  # type: ignore
    res11 = _run(ar.assistant_models_job_cancel(req11, job_id=1))
    assert res11.status_code == 403
    # fail job
    req12 = _make_request("/assistant/models/jobs/job1/fail", "POST")
    req12.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req12.form = _form  # type: ignore
    res12 = _run(ar.assistant_models_job_fail(req12, job_id=1))
    assert res12.status_code == 403
    # finetune
    req13 = _make_request("/assistant/models/finetune", "POST")
    req13.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req13.form = _form  # type: ignore
    res13 = _run(ar.assistant_models_finetune(req13))
    assert res13.status_code == 403
    # pull bundle job
    req14 = _make_request("/assistant/models/pull-bundle-job", "POST")
    req14.state.session = {"csrf": "real", "assistant_history": [], "flashes": []}
    req14.form = _form  # type: ignore
    res14 = _run(ar.assistant_models_pull_bundle_job(req14))
    assert res14.status_code == 403
