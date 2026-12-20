import pytest
import db
import services
from tests.helpers import make_reservation


def test_create_discount_voucher_normalizes_type_and_handles_errors(monkeypatch, clean_db):
    # bad type -> normalized to amount (hits line 3343)
    vid = services.create_discount_voucher("NORM1", discount_type="weird", value=5)
    row = db.connect().execute("SELECT discount_type FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    assert row["discount_type"] == "amount"

    # unique conflict
    with pytest.raises(ValueError, match="already exists"):
        services.create_discount_voucher("NORM1", discount_type="amount", value=5)

    # generic DB error path (hits 'raise' after UNIQUE check)
    real_tx = db.transaction
    from contextlib import contextmanager

    @contextmanager
    def fake_tx():
        with real_tx() as conn:
            orig = conn.execute
            def wrapped(sql, params=()):
                if sql.strip().upper().startswith("INSERT INTO DISCOUNT_VOUCHERS"):
                    raise RuntimeError("db broken")
                return orig(sql, params)
            class _W:
                def execute(self, sql, params=()):
                    return wrapped(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()
    monkeypatch.setattr(db, "transaction", fake_tx)
    with pytest.raises(RuntimeError, match="db broken"):
        services.create_discount_voucher("ERRX", discount_type="amount", value=5)


def test_update_discount_voucher_edge_cases(monkeypatch, clean_db):
    vid = services.create_discount_voucher("UPD1", "amount", 10.0, name="Orig")
    services.create_discount_voucher("OTHER", "amount", 5.0)

    # invalid type normalizes (3410)
    services.update_discount_voucher(vid, discount_type="strange")
    row = db.connect().execute("SELECT discount_type FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    assert row["discount_type"] == "amount"

    # invalid value (3413-3414)
    with pytest.raises(ValueError, match="Invalid discount value"):
        services.update_discount_voucher(vid, value="nope")

    # unique conflict on update (3447-3449)
    with pytest.raises(ValueError, match="already exists"):
        services.update_discount_voucher(vid, code="OTHER")

    # generic error on update (3450)
    real_tx = db.transaction
    from contextlib import contextmanager
    @contextmanager
    def fake_tx():
        with real_tx() as conn:
            orig = conn.execute
            class _W:
                def execute(self, sql, params=()):
                    if sql.strip().upper().startswith("UPDATE DISCOUNT_VOUCHERS"):
                        raise RuntimeError("upd broken")
                    return orig(sql, params)
                def cursor(self):
                    return conn.cursor()
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield _W()
    monkeypatch.setattr(db, "transaction", fake_tx)
    with pytest.raises(RuntimeError, match="upd broken"):
        services.update_discount_voucher(vid, name="X")


def test_apply_discount_normalizes_type_and_zero_amount(clean_db):
    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    # bad type normalizes to amount (3512)
    did = services.apply_reservation_discount(rid, discount_type="WEIRD", value=5, description="normalized")
    row = db.connect().execute("SELECT discount_type, amount FROM reservation_discounts WHERE id=?", (did,)).fetchone()
    assert row["discount_type"] == "amount"
    assert row["amount"] == 5.0

    # percent that rounds to 0 hits "Discount amount resolves to 0." (3534)
    rid2 = make_reservation(rate=1.0, ci="2026-12-15", co="2026-12-16", room_id=2)
    with pytest.raises(ValueError, match="Discount amount resolves to 0"):
        services.apply_reservation_discount(rid2, discount_type="percent", value=0.1, description="tiny")


def test_void_reservation_discount_not_found_and_already_voided(clean_db):
    with pytest.raises(ValueError, match="Discount not found"):
        services.void_reservation_discount(99999, password="testpass")

    rid = make_reservation(rate=100.0, ci="2026-12-10", co="2026-12-12", room_id=1)
    did = services.apply_reservation_discount(rid, discount_type="amount", value=5.0, description="v")
    # mark voided directly to exercise the early-return branch (3563) without depending on
    # source's row.get() behavior in the live void path.
    db.connect().execute("UPDATE reservation_discounts SET status='voided', voided_at=datetime('now','localtime') WHERE id=?", (did,))
    db.connect().commit()
    out2 = services.void_reservation_discount(did, password="testpass")
    assert out2 == did
