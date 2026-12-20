import pytest

import db
import services
from tests.helpers import make_reservation


def test_modify_reservation_pricing_snapshot_fallbacks(monkeypatch, clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)

    # inner gm lookup failure is swallowed; pricing still succeeds
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    import app_core.services._monolith as monolith
    monkeypatch.setattr(monolith, "get_reservation_group_membership", boom)

    services.modify_reservation(rid, 110.0, "2026-12-10", "2026-12-12", 1)
    row = db.connect().execute("SELECT pricing_snapshot_json, agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
    assert row["agreed_nightly_rate"] == 110.0
    # pricing snapshot should be valid json (outer path did not fail)
    assert row["pricing_snapshot_json"] != "{}"

    # outer pricing failure falls back to "{}"
    monkeypatch.setattr(monolith, "resolve_reservation_pricing", boom)
    services.modify_reservation(rid, 120.0, "2026-12-10", "2026-12-12", 1)
    row2 = db.connect().execute("SELECT pricing_snapshot_json, agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
    assert row2["agreed_nightly_rate"] == 120.0
    assert row2["pricing_snapshot_json"] == "{}"


def test_modify_reservation_not_found_inside_tx(monkeypatch, clean_db):
    # Precheck passes but row disappears before tx read -> hits "Reservation not found." in tx.
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    real_connect = db.connect
    from contextlib import contextmanager

    @contextmanager
    def fake_tx():
        conn = real_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            class _W:
                def execute(self, sql, params=()):
                    if "SELECT status, room_id, agreed_nightly_rate, tax_amount, check_in_date, check_out_date FROM reservations WHERE id=?" in sql:
                        conn.execute("DELETE FROM reservation_services WHERE reservation_id=?", (params[0],))
                        conn.execute("DELETE FROM general_ledger WHERE ref_type='RES' AND ref_id=?", (params[0],))
                        conn.execute("DELETE FROM reservations WHERE id=?", (params[0],))
                    return conn.execute(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(db, "transaction", fake_tx)
    with pytest.raises(ValueError, match="Reservation not found"):
        services.modify_reservation(rid, 110.0, "2026-12-10", "2026-12-12", 1)


def test_modify_reservation_status_mismatch_inside_tx(monkeypatch, clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    real_connect = db.connect
    from contextlib import contextmanager

    @contextmanager
    def fake_tx():
        conn = real_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            class _W:
                def execute(self, sql, params=()):
                    if "SELECT status, room_id, agreed_nightly_rate, tax_amount, check_in_date, check_out_date FROM reservations WHERE id=?" in sql:
                        conn.execute("UPDATE reservations SET status='Checked Out' WHERE id=?", (params[0],))
                    return conn.execute(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(db, "transaction", fake_tx)
    with pytest.raises(ValueError, match="Cannot modify"):
        services.modify_reservation(rid, 110.0, "2026-12-10", "2026-12-12", 1)


def test_add_reservation_service_validation_errors(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    # qty <= 0 (note: 0 is treated as falsy default in source, so use negative)
    with pytest.raises(ValueError, match="Quantity must be greater than 0"):
        services.add_reservation_service(rid, description="X", quantity=-1, unit_price=10)
    # invalid qty
    with pytest.raises(ValueError, match="Invalid quantity"):
        services.add_reservation_service(rid, description="X", quantity="abc", unit_price=10)

    # cannot add to cancelled reservation
    services.cancel_reservation(rid, "testpass")
    with pytest.raises(ValueError, match="Cannot add services"):
        services.add_reservation_service(rid, description="X", quantity=1, unit_price=10)


def test_add_reservation_service_invalid_unit_price_and_missing(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    with pytest.raises(ValueError, match="Invalid unit price"):
        services.add_reservation_service(rid, description="Svc", quantity=1, unit_price="nope")
    with pytest.raises(ValueError, match="Unit price cannot be negative"):
        services.add_reservation_service(rid, description="Svc", quantity=1, unit_price=-5)


def test_void_reservation_service_package_link_blocks(monkeypatch, clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    sid = services.add_reservation_service(rid, description="Massage", quantity=1, unit_price=50)

    real_tx = db.transaction
    from contextlib import contextmanager

    @contextmanager
    def fake_tx():
        with real_tx() as conn:
            orig_execute = conn.execute
            class _W:
                def execute(self, sql, params=()):
                    if "FROM reservation_package_lines rpl" in sql:
                        class R:
                            def fetchone(self_inner):
                                return {"reservation_package_id": 99, "status": "applied", "voided_at": None}
                        return R()
                    return orig_execute(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()

    monkeypatch.setattr(db, "transaction", fake_tx)
    with pytest.raises(ValueError, match="part of applied package"):
        services.void_reservation_service(sid, password="testpass")


def test_void_reservation_service_package_lookup_exception_is_swallowed(monkeypatch, clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    sid = services.add_reservation_service(rid, description="Massage2", quantity=1, unit_price=30)

    real_tx = db.transaction
    from contextlib import contextmanager

    @contextmanager
    def fake_tx():
        with real_tx() as conn:
            orig_execute = conn.execute
            class _W:
                def execute(self, sql, params=()):
                    if "FROM reservation_package_lines rpl" in sql:
                        raise RuntimeError("no such table")
                    return orig_execute(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()

    monkeypatch.setattr(db, "transaction", fake_tx)
    out = services.void_reservation_service(sid, password="testpass")
    assert out == sid
    row = db.connect().execute("SELECT status, voided_at FROM reservation_services WHERE id=?", (sid,)).fetchone()
    assert row["status"] == "voided"
    assert row["voided_at"] is not None


def test_reverse_reservation_services_and_discounts_helpers(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    # add a service line so _reverse_reservation_services has something to reverse
    sid = services.add_reservation_service(rid, description="Laundry", quantity=2, unit_price=10)

    # create voucher and apply discount so reversal touches voucher decrement
    vid = services.create_discount_voucher("REV10", "amount", 10.0, name="Rev")
    did = services.apply_reservation_discount(rid, voucher_code="REV10", description="Voucher disc")
    # ensure used_count incremented
    vrow = db.connect().execute("SELECT used_count FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    assert vrow["used_count"] == 1

    # call reversal helpers directly inside a transaction
    with db.transaction() as conn:
        cur = conn.cursor()
        nsvc = services._reverse_reservation_services(cur, rid)
        ndisc = services._reverse_reservation_discounts(cur, rid)
    assert nsvc >= 1
    assert ndisc >= 1

    srow = db.connect().execute("SELECT status FROM reservation_services WHERE id=?", (sid,)).fetchone()
    drow = db.connect().execute("SELECT status FROM reservation_discounts WHERE id=?", (did,)).fetchone()
    vrow2 = db.connect().execute("SELECT used_count FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    assert srow["status"] == "voided"
    assert drow["status"] == "voided"
    assert vrow2["used_count"] == 0
