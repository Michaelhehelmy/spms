"""Coverage for entitlement plan selection, usage snapshots, and limit edge cases."""
from __future__ import annotations

from app_core import entitlements, mode


def test_plan_selection_copy_and_invalid_mode(monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    local = entitlements.get_plan("local")
    assert local["name"] == "local_free" and local["unlimited"] is True
    local["limits"]["rooms"] = 0
    assert entitlements.PLAN_DEFINITIONS["local_free"]["limits"]["rooms"] is None

    demo = entitlements.get_plan("demo")
    assert demo["name"] == "demo" and demo["limits"]["rooms"] == 10
    starter = entitlements.get_plan("cloud")
    assert starter["name"] == "starter"
    assert entitlements.get_plan("bogus")["name"] in {"local_free", "starter"}


def test_usage_snapshot_and_check_limit_edges(clean_db, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    snap = entitlements.usage_snapshot(tenant_id="t1")
    assert snap["tenant_id"] == "t1"
    assert snap["mode"] == "demo"
    assert "rooms" in snap["counts"] and "pos_items" in snap["counts"]

    # Unlimited resource in non-local mode.
    unlimited = entitlements.check_limit("unknown_resource", requested=999, current=0, mode="demo")
    assert unlimited["allowed"] is True and unlimited["limit"] is None

    # Non-local limit exceeded + safe current/requested coercion + negative requested clamp.
    blocked = entitlements.check_limit("rooms", requested=999, current=999999, mode="demo")
    assert blocked["allowed"] is False and blocked["reason"] == "limit_exceeded"
    coerced = entitlements.check_limit("rooms", requested="not-a-number", current="not-a-number", mode="demo")
    assert coerced["allowed"] is True
    assert coerced["current"] == 0
    neg = entitlements.check_limit("rooms", requested=-5, current=0, mode="demo")
    assert neg["allowed"] is True

    # Local mode always allows while still reporting limits.
    local = entitlements.check_limit("rooms", requested=999, current=999999, mode="local")
    assert local["allowed"] is True and local["reason"] == "local_mode_allow"

    diag = entitlements.entitlement_diagnostics()
    assert diag["mode"] == "demo" and diag["enforcement"] == "scaffold"
