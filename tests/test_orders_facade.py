import sqlite3
import pytest
from app_core import db, paths, services
from app_core.services.orders import create_order, order_item_kinds


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(paths, "BASE_DIR", tmp_path)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db")
    monkeypatch.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path / "exports" / "invoices")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "_session", {"unlocked": False, "last_activity": None}, raising=False)
    services.init_db()
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM app_metadata WHERE key IN ('super_password_hash','super_password_salt','failed_attempts','lockout_until','recovery_codes')"
        )
    services.set_super_password("secret123")
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "_conn", None, raising=False)


def _seed():
    room_id = db.connect().execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()["id"]
    inv_id = services.add_inventory_item(
        "Cola", "F&B", "pcs", 10, 1.0, 5.0, 0, 100, "secret123", sku="COLA-1", barcode="8901234"
    )
    if not isinstance(inv_id, int):
        inv_id = db.connect().execute("SELECT id FROM inventory WHERE sku='COLA-1'").fetchone()["id"]
    svc_id = services.create_service_catalog_item("Airport pickup", "Transport", 250.0, "Pickup", True, True)
    act_id = services.create_activity("Boat trip", unit_price=100.0)
    pkg_id = services.create_package("Arrival Pack", "Pickup")
    services.add_package_item(pkg_id, service_id=svc_id, quantity=1)
    return {"room_id": room_id, "inv_id": inv_id, "svc_id": svc_id, "act_id": act_id, "pkg_id": pkg_id}


def test_order_item_kinds_lists_all_kinds():
    assert order_item_kinds() == ["product", "service", "activity", "package", "reservation"]


def test_product_only_walkin_order(temp_db):
    seeded = _seed()
    result = create_order(
        items=[
            {"kind": "product", "inventory_item_id": seeded["inv_id"], "qty": 2},
            {"kind": "product", "sku": "COLA-1", "qty": 1},
        ],
        method="Cash",
    )
    assert result["ok"] is True
    assert result["reservation_id"] is None
    assert result["payment_id"]
    assert result["pos_ids"]
    # 2nd line splits across the seeded opening batch + unbatched remainder.
    assert len(result["pos_ids"]) == 2

    stock = db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (seeded["inv_id"],)).fetchone()
    assert stock["stock_qty"] == pytest.approx(7.0)

    payment = db.connect().execute("SELECT amount, method FROM payments WHERE id=?", (result["payment_id"],)).fetchone()
    assert payment is not None
    assert payment["method"] == "Cash"
    assert payment["amount"] == pytest.approx(result["total_estimate"], abs=0.01)

    db_pos_ids = {r["id"] for r in db.connect().execute("SELECT id FROM pos_tabs")}
    assert set(result["pos_ids"]) <= db_pos_ids


def test_reservation_mixed_order(temp_db):
    seeded = _seed()
    result = create_order(
        customer_name="Jane Doe",
        password="secret123",
        items=[
            {
                "kind": "reservation",
                "room_id": seeded["room_id"],
                "check_in": "2026-02-01",
                "check_out": "2026-02-03",
                "rate": 100.0,
            },
            {"kind": "product", "inventory_item_id": seeded["inv_id"], "qty": 1},
            {"kind": "service", "service_catalog_id": seeded["svc_id"]},
            {"kind": "activity", "activity_id": seeded["act_id"], "qty": 2},
        ],
    )
    assert result["ok"] is True
    rid = result["reservation_id"]
    assert rid
    assert result["payment_id"] is None
    assert [line["kind"] for line in result["lines"]] == ["reservation", "product", "service", "activity"]
    assert all(line["ok"] for line in result["lines"])

    reservation = db.connect().execute("SELECT id FROM reservations WHERE id=?", (rid,)).fetchone()
    assert reservation is not None

    pos_count = (
        db.connect().execute("SELECT COUNT(*) AS c FROM pos_tabs WHERE reservation_id=?", (rid,)).fetchone()["c"]
    )
    assert pos_count == 2

    svc_count = (
        db.connect()
        .execute("SELECT COUNT(*) AS c FROM reservation_services WHERE reservation_id=?", (rid,))
        .fetchone()["c"]
    )
    assert svc_count == 1

    balance = services.calculate_guest_balance(rid)
    assert balance > 0
    assert balance == pytest.approx(result["total_estimate"], abs=0.05)


def test_package_line_applies_to_reservation(temp_db):
    seeded = _seed()
    rid = services.create_reservation(
        guest_name="Pkg Guest",
        source="Direct",
        room_id=seeded["room_id"],
        rate_plan_id=None,
        agreed_nightly_rate=100.0,
        ci="2026-03-01",
        co="2026-03-02",
    )
    result = create_order(
        reservation_id=rid,
        items=[{"kind": "package", "package_id": seeded["pkg_id"]}],
    )
    assert result["ok"] is True
    assert result["reservation_id"] == rid
    assert result["lines"][0]["kind"] == "package"
    assert result["lines"][0]["ref_id"]

    pkg_count = (
        db.connect()
        .execute("SELECT COUNT(*) AS c FROM reservation_packages WHERE reservation_id=?", (rid,))
        .fetchone()["c"]
    )
    assert pkg_count == 1
    assert result["total_estimate"] > 0


def test_unknown_kind_rejected(temp_db):
    _seed()
    with pytest.raises(ValueError, match="Unknown order item kind"):
        create_order(items=[{"kind": "banana"}])


def test_service_activity_package_without_reservation_rejected(temp_db):
    seeded = _seed()
    with pytest.raises(ValueError, match="requires a reservation"):
        create_order(items=[{"kind": "service", "service_catalog_id": seeded["svc_id"]}])
    with pytest.raises(ValueError, match="requires a reservation"):
        create_order(items=[{"kind": "activity", "activity_id": seeded["act_id"]}])
    with pytest.raises(ValueError, match="requires a reservation"):
        create_order(items=[{"kind": "package", "package_id": seeded["pkg_id"]}])


def test_reservation_item_must_be_first_and_unique(temp_db):
    seeded = _seed()
    reservation_item = {
        "kind": "reservation",
        "room_id": seeded["room_id"],
        "check_in": "2026-04-01",
        "check_out": "2026-04-02",
        "rate": 100.0,
    }
    with pytest.raises(ValueError, match="first"):
        create_order(
            customer_name="Late Res",
            items=[{"kind": "product", "inventory_item_id": seeded["inv_id"], "qty": 1}, reservation_item],
        )
    with pytest.raises(ValueError, match="at most one reservation"):
        create_order(customer_name="Double Res", items=[reservation_item, dict(reservation_item)])
