"""Behavior/contract tests for unified business-model assistant tools.

Covers the read-only product, order, and pricing tools added for retail/F&B/
services/rental businesses: registration metadata, MCP read-tier exposure,
grounded results from real services, and graceful handling of unknown ids.
"""

from __future__ import annotations

import pytest

from app_core import db, mcp_server, services
from app_core.assistant import tools as tools_mod
from app_core.assistant.executor import _ensure_registry
from app_core.assistant.tool_registry import REGISTRY
from app_core.services import pricing, products

BUSINESS_TOOLS = [
    "list_products",
    "get_product_details",
    "list_orders",
    "get_order_details",
    "get_order_by_number",
    "get_order_stats",
    "list_pricing_rules",
    "quote_product_price",
]


@pytest.fixture(scope="module", autouse=True)
def _registry_loaded():
    _ensure_registry()


def _seed_product(name: str = "Sunset Lamp", price: float = 25.0, **extra) -> int:
    payload = {
        "type": "product",
        "name": name,
        "base_price": price,
        "is_public": 1,
        "is_active": 1,
        **extra,
    }
    conn = db.connect()
    product_id = products._insert_product(conn, payload)
    conn.commit()
    return int(product_id)


def _seed_order(product_id: int) -> dict:
    return services.create_web_order(
        {"name": "Test Buyer", "email": "buyer@example.com"},
        [{"product_id": product_id, "quantity": 2}],
    )


# ── Registration/metadata ─────────────────────────────────────────────────


def test_business_tools_are_registered_as_read_only():
    for name in BUSINESS_TOOLS:
        spec = tools_mod.TOOLS[name]
        assert callable(spec["fn"]), name
        assert spec["tier"] == "read", name
        assert spec["read_only"] is True, name
        assert spec["mcp_exposed"] is True, name
        assert spec["requires_confirmation"] is False, name
        assert isinstance(spec["description"], str) and spec["description"].strip(), name
        assert len(spec["description"]) <= 100, name
        params = spec["parameters"]
        assert params["type"] == "object", name
        assert params["additionalProperties"] is False, name
        assert isinstance(params["properties"], dict), name

    # Required slots are declared where the tool cannot work without them.
    assert tools_mod.TOOLS["get_product_details"]["parameters"]["required"] == ["product_id"]
    assert tools_mod.TOOLS["get_order_details"]["parameters"]["required"] == ["order_id"]
    assert tools_mod.TOOLS["get_order_by_number"]["parameters"]["required"] == ["order_number"]
    assert tools_mod.TOOLS["quote_product_price"]["parameters"]["required"] == ["product_id"]
    assert "required" not in tools_mod.TOOLS["list_orders"]["parameters"]


def test_business_tools_resolve_in_registry():
    for name in BUSINESS_TOOLS:
        registered = REGISTRY.get(name)
        assert registered is not None, f"{name}: missing from REGISTRY"
        assert registered.tier == "read", name
        assert registered.fn is tools_mod.TOOLS[name]["fn"], name


def test_business_tools_exposed_over_mcp_read_tier():
    exposed = {t["name"]: t for t in mcp_server.MCPServer(allow_writes=False).list_tools()}
    for name in BUSINESS_TOOLS:
        assert name in exposed, f"{name}: missing from MCP read-tier tool list"
        assert exposed[name]["inputSchema"].get("type") == "object", name


def test_brain_manifest_declares_business_tools():
    from app_core.assistant.brain import load_brain

    brain = load_brain(force=True)
    declared = {t.get("id") for t in brain.tools(enabled_only=True)}
    for name in BUSINESS_TOOLS:
        assert name in declared, f"{name}: missing from brain manifest"


# ── Grounded behavior ─────────────────────────────────────────────────────


def test_product_tools(clean_db):
    product_id = _seed_product(category="Decor")

    listed = tools_mod.tool_list_products({})
    assert isinstance(listed, list)
    assert [p["id"] for p in listed] == [product_id]

    assert [p["id"] for p in tools_mod.tool_list_products({"type": "product"})] == [product_id]
    assert [p["id"] for p in tools_mod.tool_list_products({"category": "Decor"})] == [product_id]
    assert tools_mod.tool_list_products({"category": "Missing"}) == []

    detail = tools_mod.tool_get_product_details({"product_id": product_id})
    assert detail["id"] == product_id
    assert detail["name"] == "Sunset Lamp"
    assert detail["base_price"] == 25.0


def test_order_tools(clean_db):
    product_id = _seed_product()
    order = _seed_order(product_id)

    listed = tools_mod.tool_list_orders({})
    assert [o["id"] for o in listed] == [order["id"]]
    assert [o["id"] for o in tools_mod.tool_list_orders({"status": "pending"})] == [order["id"]]
    assert tools_mod.tool_list_orders({"status": "completed"}) == []

    detail = tools_mod.tool_get_order_details({"order_id": order["id"]})
    assert detail["id"] == order["id"]
    assert detail["order_number"] == order["order_number"]
    assert len(detail["items"]) == 1
    assert detail["items"][0]["product_id"] == product_id

    by_number = tools_mod.tool_get_order_by_number({"order_number": order["order_number"]})
    assert by_number["id"] == order["id"]
    assert by_number["items"][0]["item_name"] == "Sunset Lamp"

    stats = tools_mod.tool_get_order_stats({})
    assert stats["order_count"] == 1
    assert stats["by_status"]["pending"]["count"] == 1
    assert stats["pending_count"] == 1
    assert stats["payments_collected"] == 0.0


def test_pricing_tools(clean_db):
    product_id = _seed_product(price=25.0)
    rule_id = pricing.add_pricing_rule(
        "bulk",
        "per_unit",
        product_id=product_id,
        params={"tiers": [{"min_qty": 2, "price": 20}]},
    )

    rules = tools_mod.tool_list_pricing_rules({})
    assert [r["id"] for r in rules] == [rule_id]
    assert rules[0]["params"]["tiers"][0]["price"] == 20
    assert [r["id"] for r in tools_mod.tool_list_pricing_rules({"product_id": product_id})] == [rule_id]

    quote = tools_mod.tool_quote_product_price({"product_id": product_id, "qty": 2})
    assert quote["product_id"] == product_id
    assert quote["quantity"] == 2
    assert quote["unit_price"] == 20.0
    assert quote["subtotal"] == 40.0
    assert quote["rule_id"] == rule_id

    base = tools_mod.tool_quote_product_price({"product_id": product_id})
    assert base["quantity"] == 1
    assert base["unit_price"] == 25.0


def test_unknown_ids_return_error_dicts_without_raising(clean_db):
    cases = [
        ("get_product_details", {"product_id": 999999}),
        ("get_order_details", {"order_id": 999999}),
        ("get_order_by_number", {"order_number": "WEB-NOPE"}),
        ("quote_product_price", {"product_id": 999999}),
        # Missing required ids are rejected up front.
        ("get_product_details", {}),
        ("get_order_details", {}),
        ("get_order_by_number", {}),
        ("quote_product_price", {}),
    ]
    for name, args in cases:
        out = tools_mod.TOOLS[name]["fn"](args)
        assert isinstance(out, dict), name
        assert out.get("error"), f"{name}: expected an error dict, got {out!r}"

    # List tools stay non-raising and simply return no rows.
    assert tools_mod.tool_list_orders({"status": "no-such-status"}) == []
    assert tools_mod.tool_list_pricing_rules({"product_id": 999999}) == []
