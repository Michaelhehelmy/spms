"""End-to-end tests for the unified order write actions.

Covers the canonical policy/proof/idempotency machinery for
``create_order``, ``record_order_payment``, and ``update_order_status``:

* canonical registry/proposal/preview/execution/MCP views exist
* proposals are read-only previews; execution is denied without trusted
  confirmation/proofs and succeeds with a proper :class:`ActionContext`
* durable idempotency replays instead of duplicating writes
* order lifecycle rules (payment only while pending, forward-only status
  transitions, terminal orders) are enforced by the service inside the action
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from app_core import action_registry, db, services
from app_core.assistant import actions as actions_mod
from app_core.assistant import engine
from app_core.commands import ActionContext, execute_action
from app_core.mcp_server import ACTION_PLACEHOLDER_TOOLS, MCPServer
from app_core.services import products as products_service

ORDER_WRITES = ("create_order", "record_order_payment", "update_order_status")

# Trusted transport context: confirmed UI, authenticated session, unlocked.
CONFIRMED = ActionContext(
    source="test",
    actor="tester",
    session_id="sess-order-1",
    confirmed=True,
    unlocked=True,
)

UI_CONTEXT = {
    "source": "test",
    "actor": "tester",
    "actor_role": "manager",
    "session_id": "sess-order-1",
    "unlocked": True,
}


def _seed_product(name: str = "Order Soda", price: float = 10.0, stock: int = 50) -> int:
    conn = db.connect()
    pid = products_service._insert_product(
        conn,
        {
            "type": "product",
            "name": name,
            "base_price": price,
            "is_public": 1,
            "is_active": 1,
            "track_stock": 1,
            "stock_qty": stock,
        },
    )
    conn.commit()
    return int(pid)


def _order_count() -> int:
    return int(db.connect().execute("SELECT COUNT(*) FROM orders").fetchone()[0])


def _order_row(order_id: int) -> dict | None:
    row = db.connect().execute("SELECT * FROM orders WHERE id=?", (int(order_id),)).fetchone()
    return dict(row) if row else None


def _order_args(product_id: int, qty: int = 2, **extra) -> dict:
    args = {
        "customer_name": "Alice",
        "customer_email": "alice@example.com",
        "items": [{"product_id": product_id, "quantity": qty}],
    }
    args.update(extra)
    return args


def _create_order(product_id: int, qty: int = 2) -> dict:
    out = execute_action("create_order", _order_args(product_id, qty), CONFIRMED)
    assert out.ok, out.error
    return out.data


# ── canonical registration ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", ORDER_WRITES)
def test_canonical_order_writes_registered(name):
    spec = action_registry.CANONICAL_WRITES[name]
    assert spec.handler_ref == f"app_core.commands:_{name}"
    assert spec.tier == "safe_write"
    assert spec.proofs == ("ui_confirmation", "session_or_auth_context")
    assert spec.read_only is False
    assert spec.requires_confirmation is True
    assert spec.requires_unlock is True
    assert spec.mcp_exposed is False
    assert spec.proposal_type == f"propose_{name}"
    assert spec.preview_type == f"preview_{name}"
    assert spec.execute_type == f"execute_{name}"
    assert spec.inputs, name
    assert action_registry.UNIFIED.get(name) is not None


@pytest.mark.parametrize("name", ORDER_WRITES)
def test_order_workflow_schemas_generated(name):
    assert action_registry.proposal_schema(name) is not None
    assert action_registry.preview_schema(name) is not None
    assert action_registry.execution_schema(name) is not None
    assert action_registry.canonical_action_name(f"propose_{name}") == name
    assert action_registry.action_map()[f"propose_{name}"] == (f"preview_{name}", f"execute_{name}")
    assert f"execute_{name}" in actions_mod._EXECUTORS


def test_mcp_action_tools_exist_and_are_hidden_by_default(monkeypatch):
    monkeypatch.delenv("SPMS_MCP_ALLOW_WRITES", raising=False)
    default_names = {t["name"] for t in MCPServer(allow_writes=False).list_tools()}
    assert set(ACTION_PLACEHOLDER_TOOLS)
    assert default_names.isdisjoint(set(ACTION_PLACEHOLDER_TOOLS))
    enabled_names = {t["name"] for t in MCPServer(allow_writes=True).list_tools()}
    assert set(ACTION_PLACEHOLDER_TOOLS) <= enabled_names

    propose_schema = ACTION_PLACEHOLDER_TOOLS["propose_action"]["inputSchema"]
    for name in ORDER_WRITES:
        assert f"propose_{name}" in propose_schema["x-proposal-schemas"], name
        assert f"preview_{name}" in propose_schema["x-preview-schemas"], name
        assert f"execute_{name}" in propose_schema["x-execution-schemas"], name


def test_business_write_intent_examples_cover_each_order_intent():
    path = Path(__file__).resolve().parents[2] / "data" / "assistant_nlu" / "intents_business_writes.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_label = Counter(str(r.get("label")) for r in rows)
    for label in ("propose_create_order", "propose_record_order_payment", "propose_update_order_status"):
        assert 10 <= by_label[label] <= 20, (label, by_label[label])
    assert all(r.get("source") == "business_writes" for r in rows)
    assert all(isinstance(r.get("text"), str) and r["text"].strip() for r in rows)


# ── proposal is a read-only preview ─────────────────────────────────────────


def test_create_order_proposal_previews_totals_without_writing(clean_db):
    pid = _seed_product(price=10.0)
    before = _order_count()
    proposal = actions_mod.create_proposal(
        "propose_create_order",
        _order_args(pid, 2),
        ui_context=dict(UI_CONTEXT),
    )
    assert proposal["ok"] is True, proposal.get("errors")
    assert proposal["execute_action_type"] == "execute_create_order"
    assert set(proposal["required_proofs"]) == {"ui_confirmation", "session_or_auth_context"}
    preview = proposal["preview"]
    assert preview["item_count"] == 1
    assert preview["estimated_subtotal"] == 20.0
    assert preview["estimated_total"] >= preview["estimated_subtotal"]
    assert preview["items"][0]["product_id"] == pid
    assert _order_count() == before


def test_update_order_status_proposal_rejects_invalid_transition(clean_db):
    pid = _seed_product()
    order = _create_order(pid)
    proposal = actions_mod.create_proposal(
        "propose_update_order_status",
        {"order_id": order["id"], "status": "shipped"},
        ui_context=dict(UI_CONTEXT),
    )
    assert proposal["ok"] is False
    assert any("cannot move order" in e for e in proposal["errors"]), proposal["errors"]


def test_payment_and_status_proposals_preview_order_state(clean_db):
    pid = _seed_product()
    order = _create_order(pid)
    oid = order["id"]

    pay = actions_mod.create_proposal(
        "propose_record_order_payment", {"order_id": oid, "method": "Cash"}, ui_context=dict(UI_CONTEXT)
    )
    assert pay["ok"] is True, pay.get("errors")
    assert pay["preview"]["amount"] == order["total"]
    assert pay["preview"]["amount_explicit"] is False
    assert pay["preview"]["order_status"] == "pending"

    advance = actions_mod.create_proposal(
        "propose_update_order_status", {"order_id": oid, "status": "paid"}, ui_context=dict(UI_CONTEXT)
    )
    assert advance["ok"] is True, advance.get("errors")
    assert advance["preview"]["status"] == "paid"
    assert "paid" in advance["preview"]["allowed_from_current"]

    # A cancelled order is terminal: payment proposals must refuse it.
    assert execute_action("update_order_status", {"order_id": oid, "status": "cancelled"}, CONFIRMED).ok
    rejected = actions_mod.create_proposal(
        "propose_record_order_payment", {"order_id": oid, "method": "Cash"}, ui_context=dict(UI_CONTEXT)
    )
    assert rejected["ok"] is False
    assert any("does not accept payments" in e for e in rejected["errors"]), rejected["errors"]


# ── execution gated by trusted proofs ──────────────────────────────────────


@pytest.mark.parametrize(
    "ctx",
    [
        ActionContext(source="model", actor="model"),
        ActionContext(source="test", actor="tester", session_id="sess-order-1"),
        ActionContext(source="test", actor="tester", session_id="sess-order-1", enforce_confirmation=True),
    ],
)
def test_create_order_denied_without_confirmation(clean_db, ctx):
    pid = _seed_product()
    before = _order_count()
    out = execute_action("create_order", _order_args(pid), ctx)
    assert out.ok is False, out
    assert out.status == "proof_required", out
    assert out.error is not None and out.error.code == "proof_required"
    assert _order_count() == before


def test_create_order_executes_with_trusted_context(clean_db):
    pid = _seed_product(price=12.5)
    out = execute_action("create_order", _order_args(pid, 2), CONFIRMED)
    assert out.ok, out.error
    order = out.data
    assert order["order_status"] == "pending"
    assert order["order_number"].startswith("WEB-")
    assert order["customer_name"] == "Alice"
    assert len(order["items"]) == 1
    assert order["items"][0]["product_id"] == pid
    assert order["items"][0]["quantity"] == 2
    assert _order_row(order["id"]) is not None
    assert out.effects["order_id"] == order["id"]


def test_pending_action_requires_confirmation_proof(clean_db):
    pid = _seed_product()
    proposal = actions_mod.create_proposal(
        "propose_create_order",
        _order_args(pid),
        ui_context=dict(UI_CONTEXT),
        persist=True,
        idempotency_key="idem-order-no-proof",
    )
    assert proposal["ok"] is True
    before = _order_count()
    res = actions_mod.execute_pending_action(proposal, form_proofs={}, ui_context=dict(UI_CONTEXT))
    assert res["ok"] is False
    assert res["status"] == "proof_required"
    assert _order_count() == before


def test_pending_action_executes_with_confirmation(clean_db):
    pid = _seed_product()
    proposal = actions_mod.create_proposal(
        "propose_create_order",
        _order_args(pid),
        ui_context=dict(UI_CONTEXT),
        persist=True,
        idempotency_key="idem-order-ok",
    )
    res = actions_mod.execute_pending_action(
        proposal, form_proofs={"confirmed": True}, ui_context=dict(UI_CONTEXT)
    )
    assert res["ok"] is True, res
    assert res["status"] == "executed"
    assert res["result"]["order_status"] == "pending"
    verification = res.get("verification") or {}
    assert verification.get("checked") is True, verification
    checks = {c["name"]: c for c in verification.get("checks") or []}
    assert checks["order_exists"]["ok"] is True
    assert checks["order_status_pending"]["ok"] is True
    assert checks["order_items_quantity"]["ok"] is True


# ── lifecycle rules ─────────────────────────────────────────────────────────


def test_record_order_payment_lifecycle(clean_db):
    pid = _seed_product()
    order = _create_order(pid)
    oid = order["id"]

    paid = execute_action("record_order_payment", {"order_id": oid, "method": "Cash"}, CONFIRMED)
    assert paid.ok, paid.error
    row = _order_row(oid)
    assert row["order_status"] == "paid"
    assert row["payment_method"] == "Cash"

    # Retry on an already-paid order is an idempotent no-op.
    again = execute_action("record_order_payment", {"order_id": oid, "method": "Cash"}, CONFIRMED)
    assert again.ok, again.error
    assert _order_row(oid)["order_status"] == "paid"

    # Paid orders can be cancelled; cancelled orders cannot take payments.
    cancelled = execute_action("update_order_status", {"order_id": oid, "status": "cancelled"}, CONFIRMED)
    assert cancelled.ok, cancelled.error
    rejected = execute_action("record_order_payment", {"order_id": oid, "method": "Cash"}, CONFIRMED)
    assert rejected.ok is False
    assert "cannot record payment" in str(rejected.error)

    # Completed orders cannot take payments either.
    order2 = _create_order(pid)
    oid2 = order2["id"]
    assert execute_action("record_order_payment", {"order_id": oid2, "method": "Card"}, CONFIRMED).ok
    for status in ("fulfilled", "completed"):
        assert execute_action("update_order_status", {"order_id": oid2, "status": status}, CONFIRMED).ok
    rejected2 = execute_action("record_order_payment", {"order_id": oid2, "method": "Card"}, CONFIRMED)
    assert rejected2.ok is False
    assert "cannot record payment" in str(rejected2.error)


def test_update_order_status_transitions_enforced(clean_db):
    pid = _seed_product()
    order = _create_order(pid)
    oid = order["id"]

    def _status(new_status: str):
        return execute_action("update_order_status", {"order_id": oid, "status": new_status}, CONFIRMED)

    # pending cannot jump forward or backwards.
    assert _status("fulfilled").ok is False
    assert _status("pending").ok is True  # explicit no-op
    assert _status("bogus").ok is False

    assert _status("paid").ok is True
    assert _status("fulfilled").ok is True
    assert _status("shipped").ok is True
    assert _status("delivered").ok is True
    assert _status("completed").ok is True
    # Terminal state: nothing moves out of completed.
    assert _status("cancelled").ok is False
    assert _status("pending").ok is False
    assert _order_row(oid)["order_status"] == "completed"


# ── idempotency ────────────────────────────────────────────────────────────


def test_same_proposal_executed_twice_does_not_duplicate(clean_db):
    pid = _seed_product()
    proposal = actions_mod.create_proposal(
        "propose_create_order",
        _order_args(pid),
        ui_context=dict(UI_CONTEXT),
        persist=True,
        idempotency_key="idem-order-dup",
    )
    first = actions_mod.execute_pending_action(
        proposal, form_proofs={"confirmed": True}, ui_context=dict(UI_CONTEXT)
    )
    assert first["ok"] is True, first
    assert first.get("replayed") is not True
    after_first = _order_count()

    second = actions_mod.execute_pending_action(
        proposal, form_proofs={"confirmed": True}, ui_context=dict(UI_CONTEXT)
    )
    assert second["ok"] is True, second
    assert second.get("replayed") is True or second.get("idempotent_replay") is True
    assert _order_count() == after_first

    rec = actions_mod.get_execution_by_idempotency("test", "execute_create_order", "idem-order-dup")
    assert rec is not None
    assert rec["status"] in {"executed", "succeeded", "ok"}


# ── strict input validation ────────────────────────────────────────────────


def test_invalid_order_inputs_rejected_without_writes(clean_db):
    pid = _seed_product()
    cases = [
        ({"customer_name": "", "items": [{"product_id": pid, "quantity": 1}]}, "customer_name"),
        ({"customer_name": "A", "items": []}, "items"),
        ({"customer_name": "A", "items": [{"product_id": pid, "quantity": 0}]}, "quantity"),
        ({"customer_name": "A", "items": [{"product_id": 999999, "quantity": 1}]}, None),
        (
            {"customer_name": "A", "items": [{"product_id": pid, "quantity": 1}], "fulfillment_type": "teleport"},
            "fulfillment",
        ),
        (
            {"customer_name": "A", "items": [{"product_id": pid, "quantity": 1}], "fulfillment_type": "delivery"},
            "shipping",
        ),
    ]
    before = _order_count()
    for args, needle in cases:
        out = execute_action("create_order", args, CONFIRMED)
        assert out.ok is False, (args, out)
        if needle:
            assert needle in str(out.error).lower(), (args, out.error)
    assert _order_count() == before

    # The read-only proposal path reports the same problems without writing.
    proposal = actions_mod.create_proposal(
        "propose_create_order",
        {"customer_name": "A", "items": [{"product_id": 999999, "quantity": 1}]},
        ui_context=dict(UI_CONTEXT),
    )
    assert proposal["ok"] is False
    assert any("unknown product" in e for e in proposal["errors"]), proposal["errors"]
    assert _order_count() == before


# ── assistant engine dispatch ──────────────────────────────────────────────


def test_engine_dispatches_order_write_intents(clean_db):
    services.set_setting("assistant_writes_enabled", "true")
    pid = _seed_product()
    order = _create_order(pid)

    created = engine._maybe_propose_action(
        "propose_create_order",
        "create order for Alice",
        {"customer_name": "Alice", "items": [{"product_id": pid, "quantity": 1}]},
        ui_context=dict(UI_CONTEXT),
    )
    assert created is not None
    assert created["intent"] == "propose_create_order"
    assert created["source"] == "action_proposal"
    assert created["proposed_action"]["execute_action_type"] == "execute_create_order"

    paid = engine._maybe_propose_action(
        "propose_record_order_payment",
        "record payment for order 1",
        {"order_id": order["id"], "method": "Cash"},
        ui_context=dict(UI_CONTEXT),
    )
    assert paid is not None
    assert paid["intent"] == "propose_record_order_payment"
    assert paid["source"] == "action_proposal"

    advanced = engine._maybe_propose_action(
        "propose_update_order_status",
        "update order status",
        {"order_id": order["id"], "status": "paid"},
        ui_context=dict(UI_CONTEXT),
    )
    assert advanced is not None
    assert advanced["intent"] == "propose_update_order_status"
    assert advanced["source"] == "action_proposal"


def test_engine_order_intents_ask_for_missing_slots(clean_db):
    created = engine._maybe_propose_action("propose_create_order", "create an order", {})
    assert created is not None
    assert created["intent"] == "action_needs_info"
    assert "customer_name" in created["data"]["missing"]
    assert "items" in created["data"]["missing"]

    paid = engine._maybe_propose_action("propose_record_order_payment", "record payment", {})
    assert paid is not None
    assert paid["intent"] == "action_needs_info"
    assert "order_id" in paid["data"]["missing"]
    assert "method" in paid["data"]["missing"]

    advanced = engine._maybe_propose_action("propose_update_order_status", "update order status", {})
    assert advanced is not None
    assert advanced["intent"] == "action_needs_info"
    assert "order_id" in advanced["data"]["missing"]
    assert "status" in advanced["data"]["missing"]
