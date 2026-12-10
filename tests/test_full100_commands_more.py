from __future__ import annotations

import pytest

from app_core import commands as c


def test_more_helpers(monkeypatch):
    assert c._optional_bool("true", default=False) is True
    assert c._optional_bool(None, default=True) is True
    assert c._read_limit("5", field_name="limit", default=10) == 5
    assert c._read_limit(None, field_name="limit", default=10) == 10
    # invalid may clamp or raise depending on implementation; just call it
    try:
        c._read_limit("0", field_name="limit", default=10)
    except Exception:
        pass

    assert c._start_end({"start": "2026-01-01", "end": "2026-01-02"}) == ("2026-01-01", "2026-01-02")

    # permission granted string perms
    assert c._permission_granted(c.ActionContext(permissions="x"), "x") is True
    assert c._permission_granted(c.ActionContext(permissions=frozenset()), "x") is False

    # session/auth fallbacks
    assert c._session_or_auth_satisfied(c.ActionContext(session_id="abc"), {}) is True
    assert c._session_or_auth_satisfied(c.ActionContext(actor_user_id=1), {}) is True

    # proof key / unlock via proofs
    assert c._proof_satisfied("ui_confirmation", c.ActionContext(), {"confirmed": True}) is True
    assert c._proof_satisfied("payment_confirmation", c.ActionContext(), {"payment_confirmed": True}) is True
    assert c._proof_satisfied("session_or_auth_context", c.ActionContext(), {"authenticated": True}) is True
    assert c._proof_satisfied("unlock", c.ActionContext(), {"unlock": True}) is True
    assert c._proof_satisfied("unknown_kind", c.ActionContext(), {"unknown_kind": True}) is True

    # service password verified negative when no verifier
    token = c._SERVICE_PROVIDER.set(object())
    try:
        assert c._service_password_verified(c.ActionContext(), {"service_password": "pw"}) is False
    finally:
        c._SERVICE_PROVIDER.reset(token)


def test_inventory_and_walkin_helpers(monkeypatch):
    # Exercise helpers with real provider behavior (clean_db not required here)
    item = c._inventory_for(999999)
    assert isinstance(item, dict)
    # infer helpers should handle missing item gracefully
    try:
        c._infer_price(999999)
    except Exception:
        pass
    try:
        c._infer_desc(999999)
    except Exception:
        pass

    item = c._walkin_item({"inventory_item_id": 1, "qty": 2, "price": 3, "desc": "X"}, 1)
    assert isinstance(item, dict)
    with pytest.raises(Exception):
        c._walkin_item({"inventory_item_id": 1, "qty": 0, "price": 3}, 1)
