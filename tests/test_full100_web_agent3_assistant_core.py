from __future__ import annotations

import json
import secrets
import sqlite3
import types

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from starlette.requests import Request

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer("test-secret", salt="pm-session")


def _make_request(path="/assistant", method="POST", headers_extra=None):
    headers = []
    for k, v in (headers_extra or []):
        headers.append((k.lower().encode(), str(v).encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path.split("?")[0],
        "query_string": path.split("?", 1)[1].encode() if "?" in path else b"",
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
    try:
        services.set_setting("branding_configured", "true")
        services.set_setting("business_name", "Test Property")
        services.set_setting("assistant_require_unlock", "false")
    except sqlite3.Error:
        pass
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


# ---- direct helper coverage ----

def test_execute_pending_action_legacy_form_proofs_branch(monkeypatch):
    # Covers assistant.py line 79
    from ui.web.routes import assistant as ar

    captured = {}

    def legacy_executor(pending, form_proofs=None):
        captured["pending"] = pending
        captured["form_proofs"] = form_proofs
        return {"ok": True}

    # emulate legacy signature (has form_proofs, no password/proof, no **kwargs)
    monkeypatch.setattr(ar, "execute_pending_action", legacy_executor)
    req = _make_request()
    out = ar._call_execute_pending_action({"id": "a1"}, request=req, proof="pw", ui_context={})
    assert out["ok"] is True
    assert captured["form_proofs"]["password"] == "pw"
    assert captured["form_proofs"]["proof"] == "pw"


def test_json_safe_value_fallback_exception_path():
    # Covers assistant.py 114-115
    from ui.web.routes.assistant import _json_safe_value

    class BadStr:
        __module__ = "traceback"
        __name__ = "weird"

        @property
        def __class__(self):
            class C:
                __module__ = "traceback"
                __name__ = "FrameType"
            raise RuntimeError("boom")

    # Should not raise; returns stringified fallback via exception handler
    # We need an object whose __class__ access raises inside try.
    class Evil:
        def __getattribute__(self, name):
            if name == "__class__":
                raise RuntimeError("boom")
            return super().__getattribute__(name)

    # _json_safe_value will try isinstance checks first (which use __class__); to hit 114-115
    # use an object that passes earlier checks oddly is hard. Easier: make a plain object whose class props raise.
    class C:
        pass
    o = C()
    # monkeypatch type access by making __class__ property that raises when read as attribute in that block
    # The code does: value.__class__.__module__ ... inside try/except; so override __class__ descriptor on instance won't work.
    # Instead create a class whose __module__ property blows up.
    class BadMeta(type):
        @property
        def __module__(cls):
            raise RuntimeError("boom")

    class Bad(metaclass=BadMeta):
        pass

    # But isinstance(Bad(), ...) is fine. The try block will read value.__class__.__module__ which triggers BadMeta.__module__.
    # Bad() is not None/bool/int/float/str/BaseException/dict/list/tuple/set so it reaches the try.
    res = _json_safe_value(Bad())
    # should fall back to str(value) after except
    assert isinstance(res, str)


def test_normalize_pending_action_proposal_like_branch():
    # Covers 184-186
    from ui.web.routes.assistant import _normalize_pending_action

    proposed = {
        "action_type": "create_reservation",
        "prechecks": {"ok": True},
        # no id, no type -> goes into normalization branch
    }
    out = _normalize_pending_action(proposed)
    assert out is not None
    assert out["type"] == "create_reservation"
    assert "id" in out


def test_set_and_get_pending_action_branches(client, monkeypatch):
    # Covers 251-252,257-261,264,286-290,304-305 and set/get flow
    from ui.web.routes import assistant as ar

    token = _set_session(client, unlocked=True)

    # Patch save_pending_action to return action with expires_at but no expires_at_ts (hits 251-252 or 257-261)
    def fake_save(action, **kwargs):
        a = dict(action)
        a["action_id"] = "act-1"
        a["expires_at"] = "2030-01-01T00:00:00Z"
        a.pop("expires_at_ts", None)
        return a
    monkeypatch.setattr(ar, "save_pending_action", fake_save)
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: (_ for _ in ()).throw(RuntimeError("durable boom")))

    # Use ask flow to set pending action via proposed_action result
    def fake_chat(message, history=None, ui_context=None):
        return {
            "ok": True,
            "answer": "propose",
            "intent": "create_reservation",
            "confidence": 0.9,
            "tools_used": [],
            "source": "llm",
            "ui_actions": [],
            "proposed_action": {
                "id": "act-1",
                "type": "create_reservation",
                "summary": "Create reservation",
                "risk": "medium",
                "args": {},
                "expires_at_ts": 9999999999,
            },
        }
    monkeypatch.setattr(ar, "_call_assistant_chat", fake_chat)

    r = client.post("/assistant/ask", data={"message": "book room", "csrf": token}, headers={"accept": "application/json"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("pending_action") is not None

    # Now set pending action to None path (264) by calling helper directly
    req = _make_request()
    req.state.session = deps.get_session_from_cookie(req) if False else {"csrf": "x"}
    # easier: use internal API with a request that has state.session
    req.state.session = {"csrf": "x", "assistant_history": []}
    out = ar.set_pending_action(req, None)
    assert out is None


def test_pending_action_refresh_and_expiry_branches(monkeypatch):
    # Covers 286-290, 304-305
    from ui.web.routes import assistant as ar

    req = _make_request()
    req.state.session = {"csrf": "x"}

    # Case: durable returns executed action -> clears and returns None (286-288)
    req.state.session[ar.PENDING_ACTION_SESSION_KEY] = {"id": "a1", "action_id": "a1", "type": "x"}
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: {"action_id": "a1", "status": "executed", "type": "x"})
    assert ar.get_pending_action(req) is None

    # Case: durable throws -> logs and continues (289-290), then bad expires_at parse (304-305)
    req2 = _make_request()
    req2.state.session = {"csrf": "x", ar.PENDING_ACTION_SESSION_KEY: {"id": "a2", "action_id": "a2", "type": "x", "expires_at": "not-a-date"}}
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: (_ for _ in ()).throw(RuntimeError("boom")))
    # should not crash; expires_at unparsable -> exp 0, returns action
    got = ar.get_pending_action(req2, clear_if_expired=True)
    assert isinstance(got, dict)


def test_set_pending_write_draft_and_messages_ctx(monkeypatch):
    # Covers 324-328, 354-366
    from ui.web.routes import assistant as ar

    req = _make_request()
    req.state.session = {"csrf": "tok", "assistant_history": [{"role": "user", "content": "hi"}], "flashes": []}

    ar.set_pending_write_draft(req, {"action_type": "create_reservation", "args": {"guest_name": "A"}})
    assert req.state.session[ar.PENDING_WRITE_DRAFT_SESSION_KEY]["action_type"] == "create_reservation"

    ar.set_pending_write_draft(req, None)
    assert ar.PENDING_WRITE_DRAFT_SESSION_KEY not in req.state.session

    # _messages_ctx (needs get_pending_action which reads session; monkeypatch to avoid durable)
    monkeypatch.setattr(ar, "get_durable_pending_action", lambda aid: None)
    ctx = ar._messages_ctx(req, extra_key="yes")
    assert ctx["extra_key"] == "yes"
    assert "history" in ctx
