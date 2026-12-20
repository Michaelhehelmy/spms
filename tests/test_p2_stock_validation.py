"""P2 stock/money validation regressions: P2-3, P2-10, P2-11, P2-12, P2-13, P2-18."""

import pytest

from app_core import db, services
from app_core.services import _monolith as m
from app_core.services._seed_data import SETTINGS_CATALOG


def _mk_item(name="P2 Item", stock=0.0, track=0, unit_cost=1.0, selling_price=5.0):
    return services.add_inventory_item(
        name, "Test", "pcs", stock, unit_cost, selling_price, 0, 100, "testpass", track_batches=track
    )


def _mk_reservation(status="Checked In"):
    room_id = db.connect().execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()["id"]
    with db.transaction() as conn:
        conn.execute("INSERT INTO guests (canonical_name) VALUES ('P2 Guest')")
        gid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """INSERT INTO reservations (guest_id, guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date, status)
               VALUES (?, 'P2 Guest', ?, 100.0, '2026-01-01', '2026-01-03', ?)""",
            (gid, room_id, status),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _batch_remaining(batch_id):
    row = db.connect().execute("SELECT quantity_remaining FROM inventory_batches WHERE id=?", (batch_id,)).fetchone()
    return float(row[0])


# ── P2-3: fractional batch quantities never drive quantity_remaining negative ──


def test_fractional_batch_sale_never_leaves_negative_remainder(clean_db):
    services.set_setting("allow_negative_stock", "true")
    item_id = _mk_item("FracBatch", track=1)
    batch = services.create_inventory_batch(item_id, 0.6, unit_cost=1.0, password="testpass")
    rid = _mk_reservation()

    # One whole POS unit cannot come out of a 0.6 batch. With negative stock
    # allowed the remainder must go to an unbatched line, never over-deduct.
    services.add_pos_item(rid, "Frac", 1, 5.0, inv_id=item_id, batch_id=batch["id"])

    assert _batch_remaining(batch["id"]) >= 0.0
    assert _batch_remaining(batch["id"]) == pytest.approx(0.6)


def test_fractional_batches_over_allocation_rejected(clean_db):
    services.set_setting("allow_negative_stock", "false")
    item_id = _mk_item("FracTwo", track=1)
    b1 = services.create_inventory_batch(item_id, 0.6, unit_cost=1.0, password="testpass")
    b2 = services.create_inventory_batch(item_id, 0.6, unit_cost=1.0, password="testpass")
    rid = _mk_reservation()

    # Together the batches hold 1.2, but no single batch can cover a whole unit.
    with pytest.raises(ValueError):
        services.add_pos_item(rid, "Frac", 1, 5.0, inv_id=item_id)

    assert db.connect().execute("SELECT COUNT(*) FROM pos_tabs").fetchone()[0] == 0
    assert _batch_remaining(b1["id"]) == pytest.approx(0.6)
    assert _batch_remaining(b2["id"]) == pytest.approx(0.6)


# ── P2-10: allow_negative_stock fallback matches the seeded default ──


def test_allow_negative_stock_fallback_matches_seed(clean_db):
    seed_default = str(SETTINGS_CATALOG["allow_negative_stock"][2]).lower() == "true"
    with db.transaction() as conn:
        conn.execute("DELETE FROM settings WHERE key='allow_negative_stock'")

    item_id = _mk_item("NegStockFallback", stock=0.0, track=0)
    rid = _mk_reservation()
    if seed_default:
        services.add_pos_item(rid, "Negative fallback", 1, 3.0, inv_id=item_id)
        stock = float(db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()[0])
        assert stock == -1.0
    else:
        with pytest.raises(ValueError):
            services.add_pos_item(rid, "Negative fallback", 1, 3.0, inv_id=item_id)
        stock = float(db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()[0])
        assert stock == 0.0


# ── P2-11: batch creation requires a verified password ──


def test_create_inventory_batch_requires_password(clean_db):
    item_id = _mk_item("BatchPw", stock=0.0, track=1)

    for kwargs in ({"password": ""}, {"password": None}, {}):
        with pytest.raises(PermissionError):
            services.create_inventory_batch(item_id, 1, unit_cost=2.0, **kwargs)
    with pytest.raises(PermissionError):
        services.receive_inventory_batch(item_id, 1, unit_cost=2.0)

    # No stock, batch, or ASSET ledger row was written.
    assert float(db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()[0]) == 0.0
    assert db.connect().execute("SELECT COUNT(*) FROM inventory_batches WHERE item_id=?", (item_id,)).fetchone()[0] == 0
    assert db.connect().execute("SELECT COUNT(*) FROM general_ledger WHERE entry_type='ASSET_IN'").fetchone()[0] == 0

    # Backward compatibility: the server-side sentinel works with an unlocked session.
    services.unlock_session("testpass")
    try:
        batch = services.create_inventory_batch(item_id, 1, unit_cost=2.0, password="__session__")
    finally:
        services.lock_session()
    assert batch["id"]
    assert float(db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()[0]) == 1.0


# ── P2-12: negative stock / unit_cost / selling_price rejected ──


def test_add_inventory_item_rejects_negative_values(clean_db):
    for kwargs in ({"stock": -1}, {"unit_cost": -0.01}, {"selling_price": -5}):
        args = {"stock": 1.0, "unit_cost": 1.0, "selling_price": 2.0}
        args.update(kwargs)
        with pytest.raises(ValueError):
            services.add_inventory_item(
                "BadItem", "Test", "pcs", args["stock"], args["unit_cost"], args["selling_price"], 0, 10, "testpass"
            )
    assert db.connect().execute("SELECT COUNT(*) FROM inventory WHERE item_name='BadItem'").fetchone()[0] == 0


def test_update_inventory_item_rejects_negative_selling_price(clean_db):
    item_id = _mk_item("UpdateMe")
    with pytest.raises(ValueError):
        services.update_inventory_item(item_id, "UpdateMe", "Test", "pcs", -1.0, 0, 10, "testpass")
    row = db.connect().execute("SELECT selling_price FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert float(row[0]) == 5.0


# ── P2-13: _nights raises on reversed dates ──


def test_nights_reversed_range_raises():
    with pytest.raises(ValueError):
        m._nights("2026-12-05", "2026-12-01")
    assert m._nights("2026-12-01", "2026-12-03") == 2
    # Same-day stays keep their historical one-night behavior.
    assert m._nights("2026-12-01", "2026-12-01") == 1


# ── P2-18: audit failures are loud and roll back write transactions ──


def test_audit_failure_rolls_back_business_operation(clean_db, monkeypatch):
    item_id = _mk_item("AuditRollback", stock=0.0, track=1)

    def boom(*args, **kwargs):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(m, "_audit_insert", boom)
    with pytest.raises(RuntimeError):
        services.create_inventory_batch(item_id, 2, unit_cost=1.0, password="testpass")

    assert float(db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()[0]) == 0.0
    assert db.connect().execute("SELECT COUNT(*) FROM inventory_batches WHERE item_id=?", (item_id,)).fetchone()[0] == 0


def test_audit_failure_outside_transaction_does_not_break_caller(clean_db, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(m, "_audit_insert", boom)
    # Standalone audit (business write already committed): logged, not raised.
    m._audit("p2_test_action", "test", 1, "details")
