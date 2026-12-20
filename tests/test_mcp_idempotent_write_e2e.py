"""Seeded E2E: idempotent MCP write execution for add_pos_item (issue #94)."""

from __future__ import annotations

import app_core.mcp_server as mcp_server
from app_core import db, services
from app_core.assistant import actions


def _seed_reservation_and_item(clean_db):
    # clean_db fixture provides initialized DB; ensure unlocked for service operations.
    try:
        services.unlock_session("testpass")
    except Exception:
        pass

    conn = db.connect()
    # Seed inventory item
    services.add_inventory_item("MCPWater", "F&B", "bottle", 10, 5, 12.0, 0, 0, "testpass")
    item = conn.execute("SELECT id, item_name, selling_price, stock_qty FROM inventory WHERE item_name='MCPWater'").fetchone()
    assert item is not None
    inv_id = int(item["id"])

    # Seed reservation (room 1 exists in clean_db seed)
    rid = services.create_reservation("MCP Guest", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03", 0)
    rid = int(rid)
    return {"reservation_id": rid, "inv_id": inv_id, "item": dict(item)}


def _pos_line_count(reservation_id: int) -> int:
    conn = db.connect()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL",
        (reservation_id,),
    ).fetchone()
    return int(row["c"] if isinstance(row, dict) or hasattr(row, "keys") else row[0])


def test_mcp_idempotent_add_pos_item_write_e2e(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MCP_ALLOW_WRITES", "true")
    server = mcp_server.MCPServer()
    seed = _seed_reservation_and_item(clean_db)
    rid = seed["reservation_id"]
    inv_id = seed["inv_id"]

    before = _pos_line_count(rid)
    idem = "idem-mcp-add-pos-1"

    propose = server.call_tool(
        "propose_action",
        {
            "action_type": "propose_add_pos_item",
            "args": {
                "reservation_id": rid,
                "item_id": inv_id,
                "inv_id": inv_id,
                "desc": "MCPWater",
                "qty": 2,
                "price": 12.0,
            },
            "idempotency_key": idem,
        },
        ctx={"source": "mcp_test", "actor": "tester", "session_id": "sess-mcp-e2e"},
    )
    assert propose.get("tool") == "propose_action"
    action = propose.get("action") if isinstance(propose.get("action"), dict) else {}
    action_id = str(propose.get("action_id") or action.get("action_id") or "")
    assert action_id, f"missing action_id: {propose}"
    assert propose.get("ok", True) is True

    confirm1 = server.call_tool(
        "confirm_action",
        {"action_id": action_id, "idempotency_key": idem, "confirm": True},
        ctx={"source": "mcp_test", "actor": "tester", "session_id": "sess-mcp-e2e"},
    )
    assert confirm1["ok"] is True, confirm1
    res1 = confirm1.get("result") if isinstance(confirm1.get("result"), dict) else {}
    assert res1.get("ok") is True, confirm1
    assert res1.get("status") in {"executed", "ok", "success"}, confirm1
    assert res1.get("replayed") is not True

    after_first = _pos_line_count(rid)
    assert after_first == before + 1, f"expected one POS line created, before={before} after_first={after_first}"

    # Replay same action with same idempotency key - must not create duplicate POS line
    confirm2 = server.call_tool(
        "confirm_action",
        {"action_id": action_id, "idempotency_key": idem, "confirm": True},
        ctx={"source": "mcp_test", "actor": "tester", "session_id": "sess-mcp-e2e"},
    )
    assert confirm2["ok"] is True, confirm2
    res2 = confirm2.get("result") if isinstance(confirm2.get("result"), dict) else {}
    assert res2.get("ok") is True, confirm2
    assert res2.get("status") in {"executed", "ok", "success"}, confirm2
    assert res2.get("replayed") is True or res2.get("idempotent_replay") is True, confirm2

    after_second = _pos_line_count(rid)
    assert after_second == after_first, (
        f"duplicate POS line created on replay: before={before} after_first={after_first} after_second={after_second}"
    )

    # Prior result/affected ids should be returned
    affected1 = res1.get("affected_ids") or {}
    affected2 = res2.get("affected_ids") or {}
    assert affected2, confirm2
    if affected1:
        # Same business effect/ids should be returned on replay
        for k in ("pos_id", "reservation_id", "inventory_item_id"):
            if k in affected1:
                assert affected2.get(k) == affected1.get(k)

    rec = actions.get_execution_by_idempotency("mcp", "execute_add_pos_item", idem)
    assert rec is not None
    assert rec.get("idempotency_key") == idem
