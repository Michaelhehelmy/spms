from __future__ import annotations

import pytest

from app_core import commands as c


def test_basic_helpers():
    assert c._bool(True) is True
    assert c._bool("yes") is True
    assert c._bool("0") is False
    assert c._bool(1) is True
    with pytest.raises(c.ActionError):
        c._bool(object())

    assert c._truthy("approved") is True
    assert c._truthy(0) is False

    assert c._norm_proofs({"A": 1, " B ": True}) == {"a": 1, "b": True}
    assert c._norm_proofs("nope") == {}

    assert c._mapping({"a": 1}, field_name="f") == {"a": 1}
    with pytest.raises(c.ActionError):
        c._mapping([], field_name="f")


def test_text_int_float_helpers():
    assert c._text(" hi ", field_name="x") == "hi"
    with pytest.raises(c.ActionError):
        c._text("", field_name="x", required=True)
    assert c._text(None, field_name="x", default="d") == "d"

    assert c._int("5", field_name="n") == 5
    assert c._int(None, field_name="n", default=7) == 7
    with pytest.raises(c.ActionError):
        c._int("bad", field_name="n", required=True)
    with pytest.raises(c.ActionError):
        c._int(True, field_name="n")

    assert c._float("1.5", field_name="n") == 1.5
    assert c._float(None, field_name="n", default=2.0) == 2.0
    with pytest.raises(c.ActionError):
        c._float("bad", field_name="n", required=True)


def test_proof_and_policy_helpers(monkeypatch):
    ctx = c.ActionContext(confirmed=True, actor="manager", session_id="s1", actor_user_id=1)
    proofs = {"ui_confirmation": True}
    assert c._confirmation_satisfied(ctx, proofs) is True
    assert c._session_or_auth_satisfied(ctx, proofs) is True
    # P0-3: ui_confirmation alone is not an unlock proof any more.
    assert c._unlock_satisfied(ctx, proofs) is False

    anon = c.ActionContext(actor="anonymous")
    assert c._session_or_auth_satisfied(anon, {}) is False

    # service password verified path
    provider = type("P", (), {"verify_password": staticmethod(lambda p: p == "pw"), "is_session_unlocked": staticmethod(lambda: False)})()
    token = c._SERVICE_PROVIDER.set(provider)
    try:
        assert c._service_password_verified(c.ActionContext(), {"service_password": "pw"}) is True
        assert c._service_password_verified(c.ActionContext(), {"service_password": "bad"}) is False
        assert c._unlock_satisfied(c.ActionContext(), {"password": "pw"}) is True
    finally:
        c._SERVICE_PROVIDER.reset(token)

    # permission granted fallbacks
    assert c._permission_granted(c.ActionContext(actor_role="admin"), "x") is True
    assert c._permission_granted(c.ActionContext(unlocked=True), "x") is True
    assert c._permission_granted(c.ActionContext(permissions=frozenset({"*"})), "x") is True
    assert c._permission_granted(c.ActionContext(permissions=frozenset({"x"})), "x") is True
    assert c._permission_granted(c.ActionContext(permissions=frozenset({"y"})), "x") is False


def test_action_result_and_errors():
    err = c.ActionError("boom", code="denied", details={"x": 1})
    res = c.ActionResult(ok=False, status="error", action="x", error=err)
    with pytest.raises(c.ActionError):
        res.unwrap()
    ok = c.ActionResult(ok=True, status="ok", action="x", data={"a": 1})
    assert ok.unwrap() == {"a": 1}
    assert ok.result == {"a": 1}
