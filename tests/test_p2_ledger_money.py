"""P2-4/P2-5/P2-6/P2-9 regressions: ledger idempotency, linked refunds, POS voids, Decimal money.

Each test runs on the isolated ``clean_db`` fixture (tmp DB seeded, password=testpass).
No conftest helpers are imported so the file also runs with ``--import-mode=importlib``.
"""

from decimal import Decimal

import pytest

from app_core import db, services
from app_core.domain.money import quantize_money
from app_core.services import _monolith as m


# ── helpers ────────────────────────────────────────────────────────────────


def _reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0, room_id=1):
    return services.create_reservation("P2 Guest", "Direct", room_id, None, rate, ci, co, deposit)


def _payments(rid, payment_type=None):
    q = "SELECT * FROM payments WHERE reservation_id=?"
    p = [rid]
    if payment_type:
        q += " AND payment_type=?"
        p.append(payment_type)
    return db.connect().execute(q + " ORDER BY id", p).fetchall()


def _ledger(ref_type=None, ref_id=None, entry_type=None, category=None):
    q = "SELECT * FROM general_ledger WHERE 1=1"
    p = []
    if ref_type is not None:
        q += " AND ref_type=?"
        p.append(ref_type)
    if ref_id is not None:
        q += " AND ref_id=?"
        p.append(ref_id)
    if entry_type is not None:
        q += " AND entry_type=?"
        p.append(entry_type)
    if category is not None:
        q += " AND category=?"
        p.append(category)
    return db.connect().execute(q + " ORDER BY id", p).fetchall()


# ── P2-4: idempotent reversal, no double refund ────────────────────────────


def test_reverse_same_ref_twice_posts_one_reversal(clean_db):
    rid = _reservation()
    with db.transaction() as conn:
        cur = conn.cursor()
        first = m._reverse(cur, "RES", rid, ("CHARGE",))
        second = m._reverse(cur, "RES", rid, ("CHARGE",))
    assert first == 1
    # Already reversed: the existing reversal is reported, no new row.
    assert second == 1
    reversals = _ledger("RES", rid, "VOID_CHARGE")
    assert len(reversals) == 1
    assert reversals[0]["reverses_id"] is not None


def test_double_cancel_does_not_double_refund(clean_db):
    services.set_setting("cancel_policy", "full_refund")
    rid = _reservation(deposit=100.0)
    services.cancel_reservation(rid, "testpass")
    with pytest.raises(ValueError):
        services.cancel_reservation(rid, "testpass")
    refunds = _payments(rid, "Refund")
    assert len(refunds) == 1
    assert abs(refunds[0]["amount"]) == 100.0
    # One accommodation charge and exactly one reversal of it.
    assert len(_ledger("RES", rid, "VOID_CHARGE")) == 1


def test_no_show_after_cancel_rejected_without_side_effects(clean_db):
    rid = _reservation(deposit=50.0)
    services.cancel_reservation(rid, "testpass")
    refunds_before = db.connect().execute("SELECT COUNT(*) FROM payments").fetchone()[0]
    with pytest.raises(ValueError):
        services.mark_no_show(rid, "testpass")
    assert db.connect().execute("SELECT COUNT(*) FROM payments").fetchone()[0] == refunds_before


# ── P2-5: refunds linked to originals; cancellation refunds keep method/shift ──


def test_payments_refund_link_column_migrated_idempotently(clean_db):
    import sqlite3

    assert db.connect().execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    # Idempotent on the current schema.
    db._migrate_to_38(db.connect())
    db._migrate_to_38(db.connect())
    assert [r[1] for r in db.connect().execute("PRAGMA table_info(payments)")].count("refund_of_payment_id") == 1

    # Upgrade path: a legacy payments table without the column gains it, data kept.
    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    legacy.execute("CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT, amount REAL NOT NULL, method TEXT NOT NULL)")
    legacy.execute("INSERT INTO payments (amount, method) VALUES (10, 'Cash')")
    db._migrate_to_38(legacy)
    db._migrate_to_38(legacy)
    assert "refund_of_payment_id" in [r[1] for r in legacy.execute("PRAGMA table_info(payments)")]
    assert legacy.execute("SELECT amount FROM payments").fetchone()[0] == 10.0
    legacy.close()


def test_refund_links_to_original_payment(clean_db):
    rid = _reservation(deposit=100.0)
    original = _payments(rid, "Deposit")[0]
    refund_id = services.record_refund(rid, 40.0, "Cash", "partial", "testpass")
    refund = db.connect().execute("SELECT * FROM payments WHERE id=?", (refund_id,)).fetchone()
    assert refund["payment_type"] == "Refund"
    assert refund["amount"] == -40.0
    assert refund["refund_of_payment_id"] == original["id"]


def test_refund_cannot_exceed_original_remaining(clean_db):
    rid = _reservation(deposit=100.0)
    original_id = _payments(rid, "Deposit")[0]["id"]
    services.record_refund(rid, 60.0, "Cash", "", "testpass")
    with pytest.raises(ValueError, match="remaining refundable"):
        services.record_refund(rid, 60.0, "Cash", "", "testpass", refund_of_payment_id=original_id)


def test_refund_of_voided_payment_rejected(clean_db):
    rid = _reservation(deposit=100.0)
    original_id = _payments(rid, "Deposit")[0]["id"]
    services.void_payment(original_id, "testpass")
    with pytest.raises(ValueError, match="voided"):
        services.record_refund(rid, 10.0, "Cash", "", "testpass", refund_of_payment_id=original_id)


def test_cancel_refund_keeps_method_and_open_cash_shift(clean_db):
    services.set_setting("cancel_policy", "full_refund")
    rid = _reservation(deposit=100.0)  # deposit made before any shift exists
    shift_id = services.open_cash_shift("P2 shift", 0.0)
    services.cancel_reservation(rid, "testpass")
    refund = _payments(rid, "Refund")[0]
    assert refund["method"] == "Cash"
    assert refund["shift_id"] == shift_id
    assert refund["refund_of_payment_id"] is not None


def test_cancel_refund_uses_original_non_cash_method(clean_db):
    services.set_setting("cancel_policy", "full_refund")
    rid = _reservation()
    services.record_payment(rid, 50.0, "Card")
    services.cancel_reservation(rid, "testpass")
    refund = _payments(rid, "Refund")[0]
    assert refund["method"] == "Card"
    assert refund["shift_id"] is None


def test_kept_deposit_becomes_cancellation_fee_revenue(clean_db):
    services.set_setting("cancel_policy", "keep_deposit")
    rid = _reservation(deposit=100.0)
    services.cancel_reservation(rid, "testpass")
    fee = _ledger("RES", rid, "CHARGE", "Cancellation Fee")
    assert len(fee) == 1
    assert fee[0]["net"] == 100.0
    assert fee[0]["gross"] == 100.0
    # The kept payment is now matched by the fee charge (no orphan PAYMENT row).
    kept_paid = db.connect().execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)
    ).fetchone()[0]
    assert kept_paid == 100.0
    assert services.get_general_ledger_summary()["billed_revenue"] == 100.0


# ── P2-6: voiding a walk-in POS line compensates the walk-in payment ───────


def _walkin_sale_total(pos_ids, payment_ids):
    ph = ",".join("?" * len(pos_ids))
    pph = ",".join("?" * len(payment_ids))
    sql = (
        "SELECT COALESCE(SUM(gross), 0) FROM general_ledger WHERE "
        f"(ref_type='POS' AND ref_id IN ({ph})) OR (ref_type IN ('WALKIN_PAY','PAY') AND ref_id IN ({pph}))"
    )  # nosec B608 - placeholders only
    return db.connect().execute(sql, (*pos_ids, *payment_ids)).fetchone()[0]


def test_void_single_walkin_line_voids_its_payment(clean_db):
    sale = services.complete_walkin_sale([{"desc": "Tea", "qty": 1, "price": 20.0}], "Cash")
    services.void_pos_item(sale["pos_ids"][0], "testpass")
    pay = db.connect().execute("SELECT * FROM payments WHERE id=?", (sale["payment_id"],)).fetchone()
    assert pay["voided_at"] is not None
    refunds = db.connect().execute("SELECT COUNT(*) FROM payments WHERE refund_of_payment_id=?", (pay["id"],)).fetchone()[0]
    assert refunds == 0  # whole payment voided, no separate refund
    assert round(_walkin_sale_total(sale["pos_ids"], [sale["payment_id"]]), 2) == 0.0


def test_void_one_of_two_walkin_lines_posts_linked_refund(clean_db):
    sale = services.complete_walkin_sale(
        [{"desc": "Tea", "qty": 1, "price": 20.0}, {"desc": "Cake", "qty": 1, "price": 30.0}], "Cash"
    )
    assert len(sale["pos_ids"]) == 2
    services.void_pos_item(sale["pos_ids"][0], "testpass")
    pay = db.connect().execute("SELECT * FROM payments WHERE id=?", (sale["payment_id"],)).fetchone()
    assert pay["voided_at"] is None  # original payment kept
    refund = db.connect().execute(
        "SELECT * FROM payments WHERE refund_of_payment_id=? AND payment_type='Refund'", (pay["id"],)
    ).fetchone()
    assert refund is not None and refund["amount"] < 0

    # Voiding the remaining line leaves the sale fully compensated.
    services.void_pos_item(sale["pos_ids"][1], "testpass")
    payment_ids = [r["id"] for r in db.connect().execute(
        "SELECT id FROM payments WHERE id=? OR refund_of_payment_id=?", (pay["id"], pay["id"])
    ).fetchall()]
    assert round(_walkin_sale_total(sale["pos_ids"], payment_ids), 2) == 0.0


def test_void_walkin_line_without_payment_still_works(clean_db):
    # A walk-in POS line added without a sale/payment must keep the old behavior.
    res = services.add_pos_item(None, "Water", 1, 5.0)
    services.void_pos_item(res["pos_id"], "testpass")
    row = db.connect().execute("SELECT voided_at FROM pos_tabs WHERE id=?", (res["pos_id"],)).fetchone()
    assert row["voided_at"] is not None
    assert db.connect().execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0


# ── P2-9: Decimal HALF_UP tax math; gross == sum of stored components ─────


def test_tax_rounding_is_decimal_half_up(clean_db):
    # 10% of 10.05 is 1.005: HALF_UP -> 1.01, banker's float round -> 1.00.
    tax = m.calculate_tax(10.05, 1)
    assert tax["service"] == 1.01
    assert tax["service"] == float(quantize_money(Decimal("1.005")))
    assert tax["gross"] == float(quantize_money(Decimal(str(tax["net"])) + Decimal(str(tax["service"])) + Decimal(str(tax["vat"])) + Decimal(str(tax["city_tax"]))))

    # VAT-only branch: 14% of 1.25 is 0.175 -> HALF_UP 0.18 (float round gives 0.17).
    svc = m.calculate_charge_tax("service", 1.25, nights=0, taxable=True)
    assert svc["vat"] == 0.18


def test_stored_ledger_gross_equals_sum_of_components(clean_db):
    rid = _reservation(rate=10.05, ci="2026-12-01", co="2026-12-02")
    row = _ledger("RES", rid, "CHARGE")[0]
    components = sum(
        (quantize_money(row[k]) for k in ("net", "service", "vat", "city_tax")), Decimal("0")
    )
    assert quantize_money(row["gross"]) == quantize_money(components)
    assert row["service"] == 1.01


def test_post_quantizes_components_and_gross(clean_db):
    with db.transaction() as conn:
        cur = conn.cursor()
        lid = m._post(cur, "RES", 999, "CHARGE", "Test", 0.125, 0.005, 0, 0, "", "half cents")
    row = db.connect().execute("SELECT * FROM general_ledger WHERE id=?", (lid,)).fetchone()
    assert row["net"] == 0.13
    assert row["service"] == 0.01
    assert row["gross"] == 0.14
    assert quantize_money(row["gross"]) == quantize_money(row["net"] + row["service"] + row["vat"] + row["city_tax"])
