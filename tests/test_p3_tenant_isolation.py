"""P3 multi-tenancy isolation regression tests (issue #152, P3-1..P3-7).

The file-per-tenant layout (ADR-001) is the primary boundary, but these tests
deliberately run several tenants against ONE database file (the legacy
shared-DB fallback for unprovisioned keys) so the row-level tenant filters
themselves are exercised. Each test asserts the negative direction: tenant B
must never see, mutate or delete tenant A's rows.
"""

from __future__ import annotations

import pytest

from app_core import db, paths, tenant


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Keep ambient deployment env from leaking into isolation assertions."""
    for name in (
        "SPMS_TENANT_ID",
        "SPMS_MODE",
        "SPMS_STRICT_TENANT",
        "SPMS_TENANT_STRICT",
        "SPMS_TENANT_HOST_ROUTING",
        "SPMS_TENANT_HEADER_ENABLED",
        "SPMS_TENANT_HOST_ALIASES",
    ):
        monkeypatch.delenv(name, raising=False)


def _insert_product(tenant_id: str, name: str, price: float = 10.0) -> int:
    from app_core.services import products

    conn = db.connect()
    product_id = products._insert_product(
        conn,
        {
            "tenant_id": tenant_id,
            "type": "product",
            "name": name,
            "base_price": price,
            "is_active": 1,
            "is_public": 1,
        },
    )
    conn.commit()
    return int(product_id)


# ── P3-1: pricing rules are tenant-filtered on read/update/delete ──────────


def test_pricing_rules_are_isolated_between_tenants(clean_db):
    from app_core.services import pricing

    with tenant.tenant_context("alpha-camp"):
        rule_id = pricing.add_pricing_rule("alpha fixed", "fixed", product_type="product", price=11.0)
        assert [r["id"] for r in pricing.list_pricing_rules()] == [rule_id]

    with tenant.tenant_context("beta-camp"):
        assert pricing.list_pricing_rules() == []
        assert pricing.get_pricing_rule(rule_id) is None
        assert pricing.set_pricing_rule_active(rule_id, False) is False
        assert pricing.delete_pricing_rule(rule_id) is False

    with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
        assert pricing.get_pricing_rule(rule_id) is None

    # The owner still sees and can mutate its own rule.
    with tenant.tenant_context("alpha-camp"):
        assert pricing.get_pricing_rule(rule_id)["name"] == "alpha fixed"
        assert pricing.set_pricing_rule_active(rule_id, False) is True
        assert pricing.delete_pricing_rule(rule_id) is True


def test_pricing_rules_fail_closed_without_tenant_context(clean_db, monkeypatch):
    from app_core.services import pricing

    with tenant.tenant_context("alpha-camp"):
        rule_id = pricing.add_pricing_rule("alpha fixed", "fixed", product_type="product", price=11.0)

    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "")
    assert pricing.list_pricing_rules() == []
    assert pricing.get_pricing_rule(rule_id) is None
    assert pricing.set_pricing_rule_active(rule_id, False) is False
    assert pricing.delete_pricing_rule(rule_id) is False


def test_price_resolution_ignores_other_tenants_rules(clean_db):
    from app_core.services import pricing

    product = {"id": 1, "type": "product", "base_price": 10.0}
    with tenant.tenant_context("alpha-camp"):
        pricing.add_pricing_rule("alpha price", "fixed", product_id=1, price=42.0)
        assert pricing.resolve_price(product)["unit_price"] == 42.0

    with tenant.tenant_context("beta-camp"):
        assert pricing.resolve_price(product)["unit_price"] == 10.0
        assert pricing.resolve_price(product)["rule_id"] is None


# ── P3-2: products and web orders are tenant-filtered ─────────────────────


def test_products_are_tenant_filtered(clean_db):
    from app_core.services import products

    alpha_id = _insert_product("alpha-camp", "Alpha product")
    beta_id = _insert_product("beta-camp", "Beta product")
    legacy_id = _insert_product(tenant.DEFAULT_TENANT_ID, "Legacy product")
    conn = db.connect()

    with tenant.tenant_context("alpha-camp"):
        ids = {p["id"] for p in products.list_products(conn)}
        # Own rows plus the legacy default bucket; never another tenant's.
        assert alpha_id in ids and legacy_id in ids and beta_id not in ids
        assert products.get_product(conn, alpha_id)["name"] == "Alpha product"
        assert products.get_product(conn, beta_id) is None

    with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
        ids = {p["id"] for p in products.list_products(conn)}
        assert legacy_id in ids and alpha_id not in ids and beta_id not in ids


def test_products_fail_closed_without_tenant_context(clean_db, monkeypatch):
    from app_core.services import products

    legacy_id = _insert_product(tenant.DEFAULT_TENANT_ID, "Legacy product")
    conn = db.connect()
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "")
    assert products.list_products(conn) == []
    assert products.get_product(conn, legacy_id) is None


def test_web_orders_are_tenant_filtered(clean_db):
    from app_core.services import web_orders

    product_id = _insert_product("alpha-camp", "Order product", price=12.5)
    with tenant.tenant_context("alpha-camp"):
        order = web_orders.create_web_order(
            {"name": "Alpha Buyer"}, [{"product_id": product_id, "quantity": 1}]
        )
    order_id = int(order["id"])

    with tenant.tenant_context("alpha-camp"):
        assert [o["id"] for o in web_orders.list_web_orders()] == [order_id]
        assert web_orders.get_web_order(order_id)["customer_name"] == "Alpha Buyer"
        assert web_orders.update_order_status(order_id, "paid")["order_status"] == "paid"

    with tenant.tenant_context("beta-camp"):
        assert web_orders.list_web_orders() == []
        assert web_orders.get_web_order(order_id) is None
        assert web_orders.get_order_by_number(order["order_number"]) is None
        with pytest.raises(ValueError, match="order not found"):
            web_orders.update_order_status(order_id, "cancelled")


def test_web_orders_fail_closed_without_tenant_context(clean_db, monkeypatch):
    from app_core.services import web_orders

    product_id = _insert_product("alpha-camp", "Order product", price=12.5)
    with tenant.tenant_context("alpha-camp"):
        order = web_orders.create_web_order(
            {"name": "Alpha Buyer"}, [{"product_id": product_id, "quantity": 1}]
        )
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "")
    assert web_orders.list_web_orders() == []
    assert web_orders.get_web_order(int(order["id"])) is None


# ── P3-3 / P3-6: deterministic slug mapping, no default-tenant fallback ────


def test_ambiguous_tenant_keys_are_rejected_not_merged(clean_db):
    from app_core.paths import TenantPathError

    # The sanitizer is lossy: a:b and a-b both become a-b ...
    assert tenant.safe_tenant_slug("a:b") == tenant.safe_tenant_slug("a-b") == "a-b"
    assert tenant.is_canonical_tenant_key("a-b") is True
    assert tenant.is_canonical_tenant_key("a:b") is False

    # ... so only the canonical form may map to a directory.
    assert paths.tenant_data_dir("a-b") == paths.DATA_DIR / "tenants" / "a-b"
    for ambiguous in ("a:b", "a.b", "A-B"):
        with pytest.raises(TenantPathError):
            paths.tenant_data_dir(ambiguous)

    with pytest.raises(ValueError):
        tenant.provision_tenant_data("a:b")


def test_slug_that_collapses_to_default_is_not_served_default_data(clean_db):
    from app_core.paths import TenantPathError

    # The default tenant's own key maps to DATA_DIR ...
    assert paths.tenant_data_dir(tenant.DEFAULT_TENANT_ID) == paths.DATA_DIR
    assert paths.tenant_data_dir(None) == paths.DATA_DIR
    # ... but any other spelling that sanitizes to it is refused, never
    # silently served the default tenant's database.
    with pytest.raises(TenantPathError, match="refusing to serve the default tenant"):
        paths.tenant_data_dir("local:default")
    with pytest.raises(TenantPathError):
        paths.tenant_data_dir("../local-default")


def test_db_refuses_default_fallback_in_strict_mode(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_STRICT", "1")
    with tenant.tenant_context("ghost-camp"):
        with pytest.raises(RuntimeError, match="cross-tenant safety"):
            db.effective_db_path()


# ── P3-4: strict hostname validation, explicit alias precedence ───────────


def test_hostname_validation_rejects_platform_domain(clean_db):
    with pytest.raises(ValueError, match="platform domain"):
        tenant.provision_tenant_data("alpha-camp", hostnames=["spmsos.com"])
    with pytest.raises(ValueError, match="platform domain"):
        tenant.provision_tenant_data("alpha-camp", hostnames=["other.spmsos.com"])
    # Nothing was provisioned by the rejected attempts.
    assert not paths.tenant_db_path("alpha-camp").exists()


@pytest.mark.parametrize("bad", ["not-a-host", "-bad.example.com", "bad..example.com", "bad host.com"])
def test_hostname_validation_rejects_malformed_hosts(clean_db, bad):
    with pytest.raises(ValueError, match="Invalid tenant hostname"):
        tenant._validate_hostnames([bad], tenant_key="alpha-camp")


def test_hostname_claim_is_exclusive_across_tenants(clean_db):
    tenant.provision_tenant_data("alpha-camp", name="Alpha", hostnames=["booking.example.com"])
    with pytest.raises(ValueError, match="already claimed"):
        tenant.provision_tenant_data("beta-camp", name="Beta", hostnames=["booking.example.com"])

    # Re-registering its own host stays idempotent for the owner.
    row = tenant.provision_tenant_data("alpha-camp", hostnames=["booking.example.com"])
    assert row["metadata"]["hostnames"] == ["booking.example.com"]


def test_alias_precedence_over_slug_is_explicit(clean_db, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    monkeypatch.setenv(tenant.TENANT_HOST_ALIASES_ENV, "sunrise.spmsos.com=beta-camp")
    req = type("R", (), {"headers": {"host": "sunrise.spmsos.com"}})()

    # The slug rules alone would pick "sunrise"; the explicit alias wins.
    assert tenant.resolve_tenant_from_host("sunrise.spmsos.com") == "sunrise"
    assert tenant.resolve_tenant_from_request(req) == "beta-camp"


# ── P3-5: strict tenant resolution fails closed ───────────────────────────


def test_strict_tenant_resolution_raises_instead_of_defaulting(clean_db, monkeypatch):
    from app_core.db import TenantResolutionError

    monkeypatch.setenv(tenant.TENANT_HOST_ROUTING_ENV, "1")
    monkeypatch.setenv(tenant.TENANT_BASE_DOMAIN_ENV, "spmsos.com")
    req = type("R", (), {"headers": {"host": "unknown.example.org"}})()

    # Default (local) behavior keeps the legacy fallback ...
    assert tenant.resolve_tenant_from_request(req) == tenant.DEFAULT_TENANT_ID

    # ... strict mode refuses instead of serving the default tenant.
    monkeypatch.setenv("SPMS_STRICT_TENANT", "1")
    with pytest.raises(TenantResolutionError):
        tenant.resolve_tenant_from_request(req)


# ── P3-7: entitlements use the tenant's plan and fail closed ───────────────


def test_entitlements_use_tenant_plan_in_hosted_mode(clean_db, monkeypatch):
    from app_core import entitlements

    monkeypatch.setenv("SPMS_MODE", "demo")
    tenant.provision_tenant("alpha-camp", plan_name="pro")
    tenant.provision_tenant("gamma-camp", plan_name="not-a-real-plan")

    with tenant.tenant_context("alpha-camp"):
        assert entitlements.get_plan()["name"] == "pro"
        assert entitlements.resolve_plan()["name"] == "pro"
        # Demo default caps rooms at 10; the tenant's pro plan allows 100.
        info = entitlements.check_limit("rooms", requested=1, current=99)
        assert info["plan"] == "pro" and info["allowed"] is True
        assert entitlements.check_limit("rooms", requested=1, current=100)["allowed"] is False

    with tenant.tenant_context("gamma-camp"):
        # Unknown plan names fall back to the mode default, never crash.
        assert entitlements.get_plan()["name"] == "demo"

    # Local mode stays permissive and ignores registry plans.
    monkeypatch.delenv("SPMS_MODE")
    with tenant.tenant_context("alpha-camp"):
        assert entitlements.get_plan()["name"] == "local_free"


def test_check_feature_enforces_tenant_plan(clean_db, monkeypatch):
    from app_core import entitlements

    monkeypatch.setenv("SPMS_MODE", "demo")
    tenant.provision_tenant("alpha-camp", plan_name="demo")
    tenant.provision_tenant("beta-camp", plan_name="pro")

    with tenant.tenant_context("alpha-camp"):
        assert entitlements.check_feature("exports")["allowed"] is False
        assert entitlements.check_feature("mcp")["allowed"] is False
        assert entitlements.check_feature("pos")["allowed"] is True
        with pytest.raises(ValueError, match="exports"):
            entitlements.require_feature("exports")

    with tenant.tenant_context("beta-camp"):
        assert entitlements.check_feature("exports")["allowed"] is True
        assert entitlements.require_feature("mcp")["allowed"] is True


def test_check_limit_denies_when_usage_count_is_unavailable(clean_db, monkeypatch):
    from app_core import entitlements

    monkeypatch.setenv("SPMS_MODE", "demo")
    monkeypatch.setattr(entitlements, "usage_snapshot", lambda tenant_id=None: {"counts": {"rooms": None}})
    info = entitlements.check_limit("rooms")
    assert info["allowed"] is False
    assert info["reason"] == "usage_unavailable"
    assert info["current"] is None


def test_check_limit_denies_when_usage_snapshot_raises(clean_db, monkeypatch):
    from app_core import entitlements

    monkeypatch.setenv("SPMS_MODE", "demo")

    def boom(tenant_id=None):
        raise RuntimeError("count failed")

    monkeypatch.setattr(entitlements, "usage_snapshot", boom)
    info = entitlements.check_limit("rooms")
    assert info["allowed"] is False and info["reason"] == "usage_unavailable"


def test_check_limit_local_mode_stays_permissive_on_count_error(clean_db, monkeypatch):
    from app_core import entitlements

    monkeypatch.delenv("SPMS_MODE", raising=False)
    monkeypatch.setattr(entitlements, "usage_snapshot", lambda tenant_id=None: {"counts": {"rooms": None}})
    info = entitlements.check_limit("rooms")
    assert info["allowed"] is True
    assert info["reason"] == "local_mode_allow"
