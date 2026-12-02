from __future__ import annotations

import pytest
from fastapi.responses import JSONResponse

from app_core import demo, mode, tenant
from tests.web.conftest import set_session


def test_assistant_request_entitlement_allows_local(clean_db, monkeypatch):
    monkeypatch.delenv("SPMS_MODE", raising=False)
    from app_core.assistant import runtime
    # Should not be blocked in local mode; may return normal response or error depending on environment,
    # but must not be entitlement-blocked.
    res = runtime.chat("hello", history=[], ui_context={})
    assert res.get("intent") != "assistant_limit"


def test_assistant_request_entitlement_blocks_when_limited(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MODE", "demo")
    from app_core import entitlements
    from app_core.assistant import runtime

    real_check = entitlements.check_limit

    def fake_check(resource, requested=1, current=None, mode=None, tenant_id=None):
        if resource == "assistant_requests":
            return {"allowed": False, "resource": resource, "current": 200, "limit": 200, "plan": "demo", "mode": "demo", "reason": "limit_exceeded"}
        return real_check(resource, requested=requested, current=current, mode=mode, tenant_id=tenant_id)

    monkeypatch.setattr(entitlements, "check_limit", fake_check)
    res = runtime.chat("hello", history=[], ui_context={})
    assert res.get("ok") is False
    assert res.get("intent") == "assistant_limit"
    assert "limit" in (res.get("answer") or "").lower()
