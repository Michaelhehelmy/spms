from __future__ import annotations

from app_core import services
from app_core.assistant import actions


def test_verify_add_pos_item_missed_branches(monkeypatch):
    # 1179 + 1226: no reservation_id in affected, falls back to raw_args; no pos ids, rid None
    out = actions._best_effort_verification("execute_add_pos_item", {}, {"affected_ids": {}, "result": None})
    assert out["checked"] is True
    assert out["message"] == "No reservation_id or pos ids available for verification"
    names = [u["name"] for u in out["unverified"]]
    assert "pos_charge_present" in names

    # 1207,1210,1219: pos_ids present, no qty and no price/unit_price
    monkeypatch.setattr(actions.services, "list_walkin_pos", lambda limit=50: [{"id": 11, "quantity": 2, "unit_price": 5.0, "voided_at": None}])
    monkeypatch.setattr(actions.services, "get_recent_ledger", lambda limit=500: [{"ref_type": "POS", "ref_id": 11, "entry_type": "CHARGE", "gross": 10.0}])
    out2 = actions._best_effort_verification(
        "execute_add_pos_item",
        {"reservation_id": 0},  # walkin
        {"affected_ids": {"pos_id": 11}, "result": None},
    )
    assert out2["checked"] is True
    unv = {u["name"]: u["detail"] for u in out2["unverified"]}
    assert "pos_quantity" in unv
    assert "pos_unit_price" in unv
    # checks for present/ledger should exist and pass
    checks = {c["name"]: c for c in out2["checks"]}
    assert checks["pos_charge_present"]["ok"] is True
    assert checks["pos_ledger_charge"]["ok"] is True


def test_verify_complete_walkin_sale_missed_branches(monkeypatch):
    # 1230, 1237-1241: pay_id missing in affected, found in result_map; get_payment returns None then recent scan finds it
    monkeypatch.setattr(actions.services, "get_payment", lambda pid: None)
    monkeypatch.setattr(actions.services, "get_recent_payments", lambda limit=50: [{"id": 99, "reservation_id": None, "amount": 50.0, "method": "Cash", "payment_type": "Payment", "voided_at": None}])
    monkeypatch.setattr(actions.services, "get_recent_ledger", lambda limit=500: [{"ref_type": "WALKIN_PAY", "ref_id": 99, "entry_type": "PAYMENT", "gross": 50.0}])
    # no pos_ids, but has pay_id in result_map
    out = actions._best_effort_verification(
        "execute_complete_walkin_sale",
        {"method": "Cash"},
        {"affected_ids": {}, "result": {"payment_id": 99, "total_gross": 50.0}},
    )
    assert out["checked"] is True
    checks = {c["name"]: c for c in out["checks"]}
    assert checks["payment_present"]["ok"] is True
    assert checks["payment_amount"]["ok"] is True
    # 1290-1291? no because pay_id exists. 1322-1323 should appear because no pos_ids
    unv = {u["name"] for u in out["unverified"]}
    assert "walkin_pos_present" in unv
    assert "walkin_pos_ledger" in unv

    # 1258: total_gross missing -> payment_amount unverified (payment exists)
    monkeypatch.setattr(actions.services, "get_payment", lambda pid: {"id": 55, "reservation_id": None, "amount": 10.0, "method": "Cash", "payment_type": "Payment", "voided_at": None})
    out2 = actions._best_effort_verification(
        "execute_complete_walkin_sale",
        {"method": "Cash"},
        {"affected_ids": {"payment_id": 55}, "result": {}},
    )
    unv2 = {u["name"] for u in out2["unverified"]}
    assert "payment_amount" in unv2

    # 1282-1288: payment row not found (get_payment None, recent empty) -> all payment checks false/unverified
    monkeypatch.setattr(actions.services, "get_payment", lambda pid: None)
    monkeypatch.setattr(actions.services, "get_recent_payments", lambda limit=50: [])
    out3 = actions._best_effort_verification(
        "execute_complete_walkin_sale",
        {},
        {"affected_ids": {"payment_id": 77}, "result": {}},
    )
    checks3 = {c["name"]: c["ok"] for c in out3["checks"]}
    assert checks3["payment_present"] is False
    assert checks3["payment_not_voided"] is False
    assert checks3["payment_walkin"] is False
    assert checks3["payment_ledger"] is False
    assert checks3["payment_ledger_gross"] is False
    unv3 = {u["name"] for u in out3["unverified"]}
    assert {"payment_amount", "payment_method", "payment_type"}.issubset(unv3)

    # 1290-1291, 1320, 1322-1323, 1331: pos_ids exist but no pay_id; no receipt_path; no qty info
    monkeypatch.setattr(actions.services, "list_walkin_pos", lambda limit=50: [{"id": 5, "quantity": 1, "voided_at": None}])
    monkeypatch.setattr(actions.services, "get_recent_ledger", lambda limit=500: [{"ref_type": "POS", "ref_id": 5, "entry_type": "CHARGE", "gross": 1.0}])
    out4 = actions._best_effort_verification(
        "execute_complete_walkin_sale",
        {"items": "not-a-list"},  # items not list -> no expected_qty
        {"affected_ids": {"pos_ids": [5]}, "result": {}},
    )
    unv4 = {u["name"] for u in out4["unverified"]}
    assert "payment_present" in unv4
    assert "payment_ledger" in unv4
    assert "walkin_pos_quantity" in unv4
    assert "receipt_file" in unv4
    # receipt_file reason should be "No receipt_path..."
    receipt = [u for u in out4["unverified"] if u["name"] == "receipt_file"][0]
    assert "No receipt_path" in receipt["detail"]

    # 1333-1337: neither pay_id nor pos_ids
    out5 = actions._best_effort_verification("execute_complete_walkin_sale", {}, {"affected_ids": {}, "result": {}})
    assert out5["checked"] is False
    assert out5["message"] == "No payment/pos IDs returned for verification"
    unv5 = {u["name"] for u in out5["unverified"]}
    assert {"payment_present", "walkin_pos_present", "payment_ledger", "walkin_pos_ledger"}.issubset(unv5)


def test_verify_record_payment_missed_branches(monkeypatch):
    # 1341,1344,1351-1353,1366,1379,1405: fallback ids from result/raw_args; payment found via reservation scan
    monkeypatch.setattr(actions.services, "get_payment", lambda pid: None)
    monkeypatch.setattr(
        actions.services,
        "get_payments_for_reservation",
        lambda rid: [{"id": 500, "reservation_id": 10, "amount": 30.0, "method": "GCash", "payment_type": "Deposit", "reference": "REF1", "notes": "note1", "shift_id": 7, "idempotency_key": "ik1", "voided_at": None}],
    )
    monkeypatch.setattr(
        actions.services,
        "get_recent_ledger",
        lambda limit=500: [{"ref_type": "PAY", "ref_id": 500, "entry_type": "PAYMENT", "gross": 30.0}],
    )
    out = actions._best_effort_verification(
        "execute_record_payment",
        {
            "reservation_id": 10,
            # no amount on purpose? but we want 1366 to run (rid provided) and 1379 unverified amount
            "method": "GCash",
            "payment_type": "Deposit",
            "reference": "REF1",
            "notes": "note1",
            "shift_id": 7,
            "idempotency_key": "ik1",
        },
        {"affected_ids": {}, "result": {"payment_id": 500}},
    )
    assert out["checked"] is True
    checks = {c["name"]: c["ok"] for c in out["checks"]}
    assert checks["payment_present"] is True
    assert checks["payment_reservation"] is True  # 1366
    assert checks["payment_shift"] is True        # 1405
    unv = {u["name"] for u in out["unverified"]}
    assert "payment_amount" in unv  # 1379

    # 1425-1427: no payment_id
    out2 = actions._best_effort_verification(
        "execute_record_payment",
        {"reservation_id": 10},
        {"affected_ids": {}, "result": {}},
    )
    assert out2["checked"] is False
    assert out2["message"] == "No payment verification source available"
    unv2 = {u["name"] for u in out2["unverified"]}
    assert "payment_present" in unv2
    assert "payment_ledger" in unv2


def test_verify_book_activity_missed_branches(monkeypatch):
    # 1498: activity_id present, pos_ids present, no scheduled_at -> unverified scheduled_at
    monkeypatch.setattr(
        actions.services,
        "get_pos_items",
        lambda rid: [{"id": 301, "activity_id": 9, "quantity": 2, "unit_price": 100.0, "item_description": "Surf lesson"}],
    )
    monkeypatch.setattr(
        actions.services,
        "get_recent_ledger",
        lambda limit=500: [{"ref_type": "POS", "ref_id": 301, "entry_type": "CHARGE", "gross": 200.0}],
    )
    monkeypatch.setattr(
        actions.services,
        "list_activity_bookings",
        lambda **kw: [{"pos_id": 301, "reservation_id": 5, "activity_id": 9}],
    )
    monkeypatch.setattr(actions.services, "get_activity", lambda aid: {"id": 9, "unit_price": 100.0})
    out = actions._best_effort_verification(
        "execute_book_activity",
        {"reservation_id": 5, "activity_id": 9, "quantity": 2},  # no scheduled_at
        {"affected_ids": {"reservation_id": 5, "pos_ids": [301], "activity_id": 9}, "result": None},
    )
    unv = {u["name"] for u in out["unverified"]}
    assert "activity_scheduled_at" in unv
    assert "activity_scheduled_at_structured" in unv

    # 1514: no activity_id available
    out2 = actions._best_effort_verification(
        "execute_book_activity",
        {"reservation_id": 5},
        {"affected_ids": {"reservation_id": 5, "pos_ids": [301]}, "result": None},
    )
    unv2 = {u["name"] for u in out2["unverified"]}
    assert "activity_link" in unv2

    # 1516-1519: rid exists but no pos_ids
    out3 = actions._best_effort_verification(
        "execute_book_activity",
        {"reservation_id": 5},
        {"affected_ids": {"reservation_id": 5}, "result": None},
    )
    unv3 = {u["name"] for u in out3["unverified"]}
    assert {"activity_charge_present", "activity_pos_ledger", "activity_link", "activity_quantity"}.issubset(unv3)


def test_verify_create_reservation_missed_branches(monkeypatch):
    # 1555,1561,1572: rate from agreed_nightly_rate fallback, deposit from deposit_amount fallback
    monkeypatch.setattr(
        actions.services,
        "get_reservation",
        lambda rid: {
            "id": 88,
            "status": "Reserved",
            "room_id": 2,
            "check_in_date": "2026-02-01",
            "check_out_date": "2026-02-02",
            "agreed_nightly_rate": 150.0,
            "guest_id": 3,
            "source": "Walk-in",
        },
    )
    monkeypatch.setattr(
        actions.services,
        "get_recent_ledger",
        lambda limit=500: [
            {"ref_type": "RES", "ref_id": 88, "entry_type": "CHARGE", "gross": 150.0},
            {"ref_type": "PAY", "ref_id": 501, "entry_type": "PAYMENT", "gross": 50.0},
        ],
    )
    monkeypatch.setattr(
        actions.services,
        "get_payments_for_reservation",
        lambda rid: [{"id": 501, "payment_type": "deposit", "voided_at": None, "amount": 50.0}],
    )
    out = actions._best_effort_verification(
        "execute_create_reservation",
        {
            "room_id": 2,
            "check_in": "2026-02-01",
            "check_out": "2026-02-02",
            "agreed_nightly_rate": 150.0,
            "deposit_amount": 50.0,
            "guest_id": 3,
            "source": "Walk-in",
        },
        {"affected_ids": {"reservation_id": 88}, "result": 88},
    )
    checks = {c["name"]: c["ok"] for c in out["checks"]}
    assert checks["reservation_rate"] is True
    assert checks["deposit_payment_present"] is True
    assert checks["deposit_payment_ledger"] is True

    # 1593-1595: reservation row not found
    monkeypatch.setattr(actions.services, "get_reservation", lambda rid: None)
    out2 = actions._best_effort_verification(
        "execute_create_reservation",
        {},
        {"affected_ids": {"reservation_id": 999}, "result": 999},
    )
    checks2 = {c["name"]: c["ok"] for c in out2["checks"]}
    assert checks2["reservation_exists"] is False
    assert checks2["reservation_status_present"] is False
    assert checks2["reservation_ledger_charge"] is False
    unv2 = {u["name"] for u in out2["unverified"]}
    assert "reservation_fields" in unv2
