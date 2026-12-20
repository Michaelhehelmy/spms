import pytest
import db
import services
from tests.helpers import make_reservation


def _make_item(name="Item", stock=0, track_batches=0, shelf_life_days=None, unit_cost=1.0, selling_price=2.0):
    return services.add_inventory_item(
        name=name,
        category="Food",
        unit="pcs",
        stock=stock,
        unit_cost=unit_cost,
        selling_price=selling_price,
        low=0,
        over=100,
        password="testpass",
        track_batches=track_batches,
        shelf_life_days=shelf_life_days,
    )


def test_activity_crud_and_stats(clean_db):
    aid = services.create_activity("Kayak", description="River", category="Trip", unit_price=25.0, active=1)
    assert aid
    services.update_activity(aid, "Kayak2", description="River2", category="Trip", unit_price=30.0, active=1)
    row = services.get_activity(aid)
    assert row["name"] == "Kayak2"
    assert float(row["unit_price"]) == 30.0

    services.set_activity_active(aid, False)
    row2 = services.get_activity(aid)
    assert int(row2["active"]) == 0
    services.set_activity_active(aid, True)

    # book activity to create stats
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    res = services.book_activity(rid, aid, quantity=2, scheduled_at="2026-12-11 09:00", notes="morning")
    assert res["pos_id"] is not None

    stats = services.get_activity_stats()
    assert any(s["activity_id"] == aid and int(s["bookings"]) >= 1 for s in stats)
    stats_one = services.get_activity_stats(activity_id=aid)
    assert len(stats_one) == 1
    assert stats_one[0]["activity_name"] == "Kayak2"

    # include inactive/zero-booking activity in overall stats list
    aid2 = services.create_activity("Unused", description="", category="Trip", unit_price=10.0, active=1)
    stats2 = services.get_activity_stats()
    assert any(s["activity_id"] == aid2 and int(s["bookings"]) == 0 for s in stats2)


def test_activity_validation_and_not_found(clean_db):
    with pytest.raises(ValueError):
        services.create_activity("", unit_price=1)
    aid = services.create_activity("Walk", unit_price=0)
    with pytest.raises(ValueError):
        services.update_activity(aid, "", unit_price=1)
    with pytest.raises(ValueError):
        services.set_activity_active(999999, True)
    with pytest.raises(ValueError):
        services.book_activity(1, 999999, quantity=1)


def test_get_balance_breakdown_and_alloc_summary(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    b = services.get_balance_breakdown(rid)
    assert "total_charges" in b
    assert "balance_due" in b
    assert b["total_charges"] >= 0

    # missing reservation returns None
    b2 = services.get_balance_breakdown(999999)
    assert b2 is None


def test_add_pos_item_insufficient_stock_nonbatched(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    item_id = _make_item("Soda", stock=0, track_batches=0)
    # no batches exist; force aggregate stock to 1
    conn = db.connect()
    conn.execute("UPDATE inventory SET stock_qty=1 WHERE id=?", (item_id,))
    conn.commit()
    services.set_setting("allow_negative_stock", "false")
    with pytest.raises(ValueError, match="Insufficient stock"):
        services.add_pos_item(rid, "Soda", 5, 2.0, inv_id=item_id)


def test_select_batches_for_sale_specific_batch_errors(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    item1 = _make_item("MilkA", stock=0, track_batches=1, shelf_life_days=10)
    item2 = _make_item("MilkB", stock=0, track_batches=1, shelf_life_days=10)

    b = services.create_inventory_batch(item_id=item1, quantity=2, unit_cost=1.0,
                                        received_at="2026-01-01 00:00:00", expiry_date="2099-01-01",
                                        lot_code="LOT-A1", password="testpass")
    b2 = services.create_inventory_batch(item_id=item2, quantity=2, unit_cost=1.0,
                                         received_at="2026-01-01 00:00:00", expiry_date="2099-01-01",
                                         lot_code="LOT-B1", password="testpass")
    bid_b2 = b2["id"] if isinstance(b2, dict) else b2

    # specific batch not found for item (4103)
    with pytest.raises(ValueError, match="Selected batch not found"):
        services.add_pos_item(rid, "MilkA", 1, 2.0, inv_id=item1, batch_id=bid_b2)

    # expired batch blocked (4109)
    expired = services.create_inventory_batch(item_id=item1, quantity=2, unit_cost=1.0,
                                              received_at="2020-01-01 00:00:00", expiry_date="2020-01-02",
                                              lot_code="LOT-EXP", password="testpass")
    exp_id = expired["id"] if isinstance(expired, dict) else expired
    services.set_setting("block_sell_expired", "true")
    with pytest.raises(ValueError, match="expired and cannot be sold"):
        services.add_pos_item(rid, "MilkA", 1, 2.0, inv_id=item1, batch_id=exp_id)

    # insufficient quantity in specific batch (4114)
    services.set_setting("block_sell_expired", "false")
    services.set_setting("allow_negative_stock", "false")
    bid_a = b["id"] if isinstance(b, dict) else b
    with pytest.raises(ValueError, match="Insufficient quantity in batch"):
        services.add_pos_item(rid, "MilkA", 5, 2.0, inv_id=item1, batch_id=bid_a)


def test_select_batches_fefo_skips_expired_when_blocked(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    item = _make_item("Juice", stock=0, track_batches=1, shelf_life_days=10)
    services.create_inventory_batch(item_id=item, quantity=2, unit_cost=1.0,
                                    received_at="2020-01-01 00:00:00", expiry_date="2020-01-02",
                                    lot_code="LOT-OLD", password="testpass")
    services.create_inventory_batch(item_id=item, quantity=5, unit_cost=1.0,
                                    received_at="2026-01-01 00:00:00", expiry_date="2099-01-01",
                                    lot_code="LOT-NEW", password="testpass")
    services.set_setting("block_sell_expired", "true")
    services.set_setting("allow_negative_stock", "false")
    # FEFO will skip expired (hits continue 4131) and use fresh batch
    res = services.add_pos_item(rid, "Juice", 2, 3.0, inv_id=item)
    assert res["pos_id"] is not None
