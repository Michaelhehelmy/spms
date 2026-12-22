"""Business-plane backend: plans, subscriptions, usage, RBAC, registration controls.

Everything runs against an isolated tmp database/data dir via the shared
``clean_db`` fixture (tmp PM_DATA_DIR equivalent: ``paths.DATA_DIR`` is
monkeypatched to ``tmp_path`` for the duration of each test).
"""

from __future__ import annotations

import pytest

from app_core import commands, entitlements, services, tenant


# ── Plan management ──────────────────────────────────────────────────────


def test_plan_set_get_validation_and_audit(clean_db):
    tenant.provision_tenant("alpha-camp", name="Alpha", plan_name="starter")
    info = tenant.get_tenant_plan("alpha-camp")
    assert info["tenant_key"] == "alpha-camp"
    assert info["plan_name"] == "starter"
    assert info["plan"]["limits"]["rooms"] == 20
    assert info["subscription"]["status"] == "active"
    assert info["default_tenant"] is False
    assert info["plan_history"] == []

    updated = tenant.set_tenant_plan("alpha-camp", "pro", actor="admin@example.com", reason="upgrade")
    assert updated["plan_name"] == "pro"
    assert updated["plan"]["limits"]["rooms"] == 100
    entry = updated["plan_history"][-1]
    assert (entry["from"], entry["to"], entry["actor"], entry["reason"]) == (
        "starter",
        "pro",
        "admin@example.com",
        "upgrade",
    )

    row = tenant.get_tenant("alpha-camp")
    assert row["metadata"]["plan_changed_by"] == "admin@example.com"
    assert row["metadata"]["plan_history"][-1]["to"] == "pro"

    # Unknown plan names are refused, never silently written.
    with pytest.raises(ValueError, match="Unknown plan"):
        tenant.set_tenant_plan("alpha-camp", "platinum")
    assert tenant.get_tenant_plan("alpha-camp")["plan_name"] == "pro"

    with pytest.raises(LookupError):
        tenant.set_tenant_plan("ghost-camp", "pro")
    with pytest.raises(LookupError):
        tenant.get_tenant_plan("ghost-camp")

    # Unknown plan ids already in the registry stay readable (effective fallback).
    tenant.provision_tenant("gamma-camp", plan_name="not-a-real-plan")
    gamma = tenant.get_tenant_plan("gamma-camp")
    assert gamma["plan_known"] is False
    assert gamma["plan"]["name"] == "local_free"


def test_default_tenant_plan_is_readable_but_not_manageable(clean_db):
    info = tenant.get_tenant_plan(tenant.DEFAULT_TENANT_ID)
    assert info["default_tenant"] is True
    assert info["plan_name"] == "local_free"
    with pytest.raises(ValueError, match="default tenant"):
        tenant.set_tenant_plan(tenant.DEFAULT_TENANT_ID, "pro")
    with pytest.raises(ValueError, match="default tenant"):
        tenant.set_tenant_subscription(tenant.DEFAULT_TENANT_ID, "active")


# ── Subscription state ───────────────────────────────────────────────────


def test_subscription_state_affects_entitlements(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MODE", "demo")
    tenant.provision_tenant("alpha-camp", plan_name="pro")
    with tenant.tenant_context("alpha-camp"):
        assert entitlements.resolve_plan()["name"] == "pro"
        assert entitlements.check_feature("api")["allowed"] is True

    info = tenant.set_tenant_subscription(
        "alpha-camp", "past_due", billing_email="Billing@Example.com", actor="admin", reason="card declined"
    )
    assert info["subscription"]["status"] == "past_due"
    assert info["subscription"]["billing_email"] == "billing@example.com"
    assert info["subscription_history"][-1]["status_from"] == "active"
    assert info["subscription_history"][-1]["status_to"] == "past_due"

    with tenant.tenant_context("alpha-camp"):
        plan = entitlements.resolve_plan()
        # The plan stays visible, but grants nothing until the subscription is active.
        assert plan["name"] == "pro"
        assert plan["subscription_inactive"] is True
        assert plan["subscription_status"] == "past_due"
        assert plan["limits"]["rooms"] == 0
        limited = entitlements.check_limit("rooms", requested=1, current=0)
        assert limited["allowed"] is False and limited["reason"] == "subscription_inactive"
        denied = entitlements.check_feature("api")
        assert denied["allowed"] is False and denied["reason"] == "subscription_inactive"
        with pytest.raises(ValueError, match="subscription"):
            entitlements.require_feature("api")

    tenant.set_tenant_subscription("alpha-camp", "active")
    with tenant.tenant_context("alpha-camp"):
        assert entitlements.check_feature("api")["allowed"] is True
        assert entitlements.check_limit("rooms", requested=1, current=0)["allowed"] is True

    tenant.set_tenant_subscription("alpha-camp", "canceled")
    with tenant.tenant_context("alpha-camp"):
        # `pro` normally allows exports; canceled denies every gated feature.
        assert entitlements.check_feature("exports")["allowed"] is False

    # Local mode is unrestricted regardless of subscription metadata.
    monkeypatch.delenv("SPMS_MODE", raising=False)
    with tenant.tenant_context("alpha-camp"):
        assert entitlements.check_feature("api")["allowed"] is True
        assert entitlements.check_limit("rooms", requested=1, current=0)["allowed"] is True

    trial = tenant.set_tenant_subscription("alpha-camp", "trial", trial_ends_at="2027-01-02")
    assert trial["subscription"]["status"] == "trial"
    assert trial["subscription"]["trial_ends_at"].startswith("2027-01-02T00:00:00")

    with pytest.raises(ValueError, match="subscription status"):
        tenant.set_tenant_subscription("alpha-camp", "delinquent")
    with pytest.raises(ValueError, match="billing email"):
        tenant.set_tenant_subscription("alpha-camp", "active", billing_email="not-an-email")
    with pytest.raises(ValueError, match="ISO-8601"):
        tenant.set_tenant_subscription("alpha-camp", trial_ends_at="not-a-date")


# ── Usage snapshot ──────────────────────────────────────────────────────


def test_tenant_usage_snapshot(clean_db):
    tenant.provision_tenant_data("alpha-camp", name="Alpha", plan_name="starter")
    with tenant.tenant_context("alpha-camp"):
        before = entitlements.usage_snapshot()["counts"]["rooms"]
        services.add_room("W2-101", "Standard", 100.0)

    usage = tenant.tenant_usage("alpha-camp")
    assert usage["tenant_key"] == "alpha-camp"
    assert usage["plan_name"] == "starter"
    assert usage["limits"]["rooms"] == 20
    assert usage["usage"]["rooms"] == int(before) + 1
    assert "rooms" not in usage["over_limit"]
    assert usage["warning"] == ""
    assert usage["subscription"]["status"] == "active"
    assert usage["generated_at"]

    # The control-plane tenant is always usable for diagnostics.
    default_usage = tenant.tenant_usage(tenant.DEFAULT_TENANT_ID)
    assert default_usage["tenant_key"] == tenant.DEFAULT_TENANT_ID
    assert default_usage["plan_name"] == "local_free"


# ── RBAC / user permissions ─────────────────────────────────────────────


def test_user_role_permissions_expansion(clean_db):
    uid = services.create_user("frontdesk1", display_name="FD", role="front_desk", password="pw")

    perms = services.user_permissions({"role": "front_desk"})
    assert "reservations.*" in perms  # wildcard kept for future namespaces
    assert "reservations.read" in perms  # expanded from the catalog
    assert services.permission_matches(perms, "reservations.create")
    assert not services.permission_matches(perms, "settings.manage")

    # Username/user-id resolution gives the same effective set.
    assert services.user_permissions("frontdesk1") == services.user_permissions(uid) == perms

    # Canonical action layer honors supplied permissions, including wildcards.
    ctx = commands.ActionContext(actor_role="front_desk", permissions=perms)
    assert commands._permission_granted(ctx, "reservations.create") is True
    assert commands._permission_granted(ctx, "settings.manage") is False

    # Legacy manager/admin/unlocked semantics are unchanged.
    assert commands._permission_granted(commands.ActionContext(actor_role="manager"), "settings.manage") is True
    assert commands._permission_granted(commands.ActionContext(unlocked=True), "settings.manage") is True
    assert commands._permission_granted(commands.ActionContext(actor_role="front_desk"), "reservations.create") is True
    assert commands._permission_granted(commands.ActionContext(actor_role="front_desk"), "settings.manage") is False

    # Role administration verifies the acting credential and validates the role.
    services.set_user_role(uid, "housekeeping", "testpass")
    hk = services.user_permissions(uid)
    assert "housekeeping.*" in hk
    assert services.permission_matches(hk, "housekeeping.read")

    with pytest.raises(PermissionError):
        services.set_user_role(uid, "admin", "wrong-password")
    with pytest.raises(ValueError, match="Unknown role"):
        services.set_user_role(uid, "wizard", "testpass")
    with pytest.raises(ValueError, match="User not found"):
        services.set_user_role(999999, "admin", "testpass")

    services.set_user_role(uid, "admin", "testpass")
    assert services.user_permissions(uid) == frozenset({"*"})


# ── Registration controls ──────────────────────────────────────────────


def test_registration_approve_reject_and_rate_limit(clean_db, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, "0")
    monkeypatch.delenv(tenant.TENANT_REQUIRE_EMAIL_VERIFICATION_ENV, raising=False)

    row = tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise", owner_email="o@example.com")
    assert row["status"] == "pending"
    state = tenant.tenant_registration_state("sunrise-camp")
    assert state["status"] == "pending"
    assert state["email_verified"] is False
    assert state["can_approve"] is True

    approved = tenant.approve_tenant_registration("sunrise-camp")
    assert approved["status"] == "active"
    assert tenant.tenant_registration_state("sunrise-camp")["can_approve"] is False

    tenant.request_tenant_registration("dune-camp", camp_name="Dune", owner_email="d@example.com")
    rejected = tenant.reject_tenant_registration("dune-camp")
    assert rejected["status"] == "rejected"
    assert tenant.tenant_registration_state("dune-camp")["can_reject"] is False
    with pytest.raises(ValueError, match="rejected"):
        tenant.approve_tenant_registration("dune-camp")

    # Email verification gates approval when required.
    monkeypatch.setenv(tenant.TENANT_REQUIRE_EMAIL_VERIFICATION_ENV, "1")
    pending = tenant.request_tenant_registration("verify-camp", camp_name="Verify", owner_email="v@example.com")
    assert pending["status"] == "pending_verification"
    with pytest.raises(ValueError, match="Email verification"):
        tenant.approve_tenant_registration("verify-camp")
    info = tenant.issue_email_verification("verify-camp")
    verified = tenant.verify_tenant_email("verify-camp", info["token"])
    assert verified["verified"] is True
    assert verified["activated"] is False  # manual approval is still required
    assert tenant.tenant_registration_state("verify-camp")["can_approve"] is True
    assert tenant.approve_tenant_registration("verify-camp")["status"] == "active"

    # The rate-limit setting is shared by every transport (default 5/hour).
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_RATE_LIMIT_ENV, "7")
    assert tenant.registration_rate_limit() == 7
    settings = tenant.registration_rate_limit_settings()
    assert settings["limit"] == 7 and settings["window_seconds"] == 3600
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_RATE_LIMIT_ENV, "0")
    assert tenant.registration_rate_limit() == 1
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_RATE_LIMIT_ENV, "999")
    assert tenant.registration_rate_limit() == 100
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_RATE_LIMIT_ENV, "not-a-number")
    assert tenant.registration_rate_limit() == 5
