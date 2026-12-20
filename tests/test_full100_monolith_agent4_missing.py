"""Targeted coverage for missed lines in src/app_core/services/_monolith.py.

Real service/DB tests only (no source/test mutation, no coverage pragmas).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app_core import db, paths, services
from tests.conftest import make_reservation


def _insert_guest(name: str, phone: str = "") -> int:
    conn = db.connect()
    cur = conn.execute(
        "INSERT INTO guests (canonical_name, phone, email, notes) VALUES (?, ?, '', '')",
        (name, phone),
    )
    conn.commit()
    return int(cur.lastrowid)


def _mk_inventory_item(name: str, **kw) -> int:
    defaults = dict(
        category="General",
        unit="pcs",
        stock=0,
        unit_cost=0.0,
        selling_price=10.0,
        low=0,
        over=9999,
        password="testpass",
        track_batches=0,
    )
    defaults.update(kw)
    return int(services.add_inventory_item(name, **defaults))


def _insert_batch(item_id: int, lot: str, qty: float, expiry_date: str, *, status: str = "active", received_at: str | None = None) -> int:
    conn = db.connect()
    recv = received_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """
        INSERT INTO inventory_batches
        (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining, unit_cost,
         received_at, expiry_date, supplier, reference, notes, status, payload_json)
        VALUES (?, ?, ?, 'code128', ?, ?, 1.0, ?, ?, '', 'test', '', ?, '{}')
        """,
        (item_id, lot, lot, float(qty), float(qty), recv, expiry_date, status),
    )
    conn.commit()
    return int(cur.lastrowid)


class TestGuestDuplicateSuggestions:
    def test_duplicate_suggestions_same_phone_and_singleton_bucket(self, clean_db):
        # bucket with <2 entries exercises the continue branch
        _insert_guest("Alice Solo", "0000")
        # same normalized phone tail + similar names => score boosted to 1.0
        _insert_guest("Bob Smith", "+20 111 222 3333")
        _insert_guest("Bob Smyth", "01112223333")
        # different bucket, only one member (ensures continue path is hit)
        _insert_guest("Zed Unique", "9999")

        suggestions = services.get_duplicate_suggestions()

        pairs = {(s["name_a"], s["name_b"]) for s in suggestions}
        assert ("Bob Smith", "Bob Smyth") in pairs or ("Bob Smyth", "Bob Smith") in pairs
        # same-phone pair should be scored as a strong duplicate
        match = [s for s in suggestions if {s["name_a"], s["name_b"]} == {"Bob Smith", "Bob Smyth"}][0]
        assert match["score"] == 1.0


class TestReservationDiscountVoid:
    def test_void_reservation_discount_not_found_and_already_voided(self, unlocked):
        with pytest.raises(ValueError, match="Discount not found"):
            services.void_reservation_discount(999999, password="testpass")

        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        did = services.apply_reservation_discount(rid, "Special", "fixed", 50.0, password="testpass")
        # Manually mark voided to exercise the early-return branch without hitting the
        # source's sqlite3.Row.get bug in the happy-path tail.
        conn = db.connect()
        conn.execute("UPDATE reservation_discounts SET status='voided', voided_at=datetime('now','localtime') WHERE id=?", (did,))
        conn.commit()
        out = services.void_reservation_discount(did, password="testpass")
        assert out == did


class TestExpiringBatches:
    def test_get_expiring_batches_includes_old_expired_not_in_window(self, clean_db):
        item_id = _mk_inventory_item("Milk", track_batches=1)
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        bid = _insert_batch(item_id, "LOT-OLD-1", 3, yesterday, status="active")

        # negative window means the first query (<= now + (-999 days)) won't include yesterday,
        # but the second "include expired active" query will.
        rows = services.get_expiring_batches(within_days=-999, include_expired=True)

        assert any(int(r["id"]) == bid for r in rows)
        found = [r for r in rows if int(r["id"]) == bid][0]
        assert found["expiry_state"] == "expired"
        assert float(found["quantity_remaining"]) == 3.0


class TestInventoryLabelAndBarcodeHelpers:
    def test_print_text_label_writes_and_reports_no_default_printer(self, clean_db, monkeypatch, tmp_path):
        monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports")
        monkeypatch.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
        # ensure no printer configured so print_to_printer returns clean failure/skip
        services.set_setting("default_printer", "")
        ok, msg, out_path = services._print_text_label("HELLO-LABEL", "my_label", printer="raw:127.0.0.1:1")
        # We don't require actual printer success; we require file written and a truthful message.
        assert Path(out_path).exists()
        assert Path(out_path).read_text(encoding="utf-8") == "HELLO-LABEL"
        assert isinstance(ok, bool)
        assert isinstance(msg, str) and msg


class TestPOSBatchAndNegativePaths:
    def test_post_pos_sale_tracked_item_no_batches_negative_stock_allowed(self, unlocked, monkeypatch):
        # tracked item with no batches + allow_negative_stock => aggregate fallback branch
        item_id = _mk_inventory_item("NegTracked", stock=0, unit_cost=2.5, selling_price=5.0, track_batches=1)
        services.set_setting("allow_negative_stock", "true")

        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        res = services.add_pos_item(rid, "NegTracked sale", 2, 5.0, inv_id=item_id)

        assert res["batch_tracked"] is False
        assert res["gross"] > 0
        row = db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()
        assert float(row["stock_qty"]) == -2.0
        logs = db.connect().execute("SELECT change_type, quantity FROM inventory_logs WHERE item_id=? ORDER BY id", (item_id,)).fetchall()
        assert any(r["change_type"] == "OUT" and float(r["quantity"]) == 2.0 for r in logs)

    def test_post_pos_sale_specific_batch_insufficient_raises(self, unlocked):
        item_id = _mk_inventory_item("BatchItem", stock=0, unit_cost=1.0, selling_price=3.0, track_batches=1)
        bid = int(services.create_inventory_batch(item_id=item_id, quantity=1, unit_cost=1.0, reference="seed", password="testpass")["id"])
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        services.set_setting("allow_negative_stock", "false")

        with pytest.raises(ValueError, match="Insufficient quantity in batch"):
            services.add_pos_item(rid, "too much", 2, 3.0, inv_id=item_id, batch_id=bid)

    def test_post_pos_sale_recipe_missing_ingredient_stock_raises(self, unlocked):
        # Ingredient with no stock and no batches -> missing ingredient path
        ing_id = _mk_inventory_item("Flour", stock=0, unit_cost=1.0, selling_price=0.0, track_batches=0)
        meal = services.create_meal(
            name="Bread",
            description="",
            preparation="",
            selling_price=5.0,
            ingredients=[{"inventory_item_id": ing_id, "qty_per_sale": 2}],
            password="testpass",
            category="Meals",
        )
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        services.set_setting("allow_negative_stock", "false")

        with pytest.raises(ValueError, match="Insufficient ingredient stock"):
            services.add_pos_item(rid, "Bread", 1, 5.0, inv_id=int(meal["linked_inventory_id"]))


class TestMealsAndRestockValidation:
    def test_create_meal_validation_and_conflict_paths(self, unlocked):
        with pytest.raises(ValueError, match="Meal name is required"):
            services.create_meal("", "", "", 1.0, [], password="testpass")
        with pytest.raises(ValueError, match="Selling price must be a number"):
            services.create_meal("X", "", "", "nope", [], password="testpass")

        ing_id = _mk_inventory_item("Tomato", stock=10, unit_cost=1.0, selling_price=0.0)
        services.create_meal("Soup", "", "", 5.0, [{"inventory_item_id": ing_id, "qty_per_sale": 1}], password="testpass")
        # duplicate name
        with pytest.raises(ValueError, match="already exists"):
            services.create_meal("Soup", "", "", 5.0, [{"inventory_item_id": ing_id, "qty_per_sale": 1}], password="testpass")

    def test_update_meal_not_found_and_restock_validation(self, unlocked):
        with pytest.raises(ValueError, match="Meal not found"):
            services.update_meal(999999, "Nope", "", "", 1.0, [], password="testpass")

        item_id = _mk_inventory_item("Sugar", stock=1, unit_cost=1.0, selling_price=2.0)
        with pytest.raises(ValueError, match="Quantity must be positive"):
            services.restock_inventory(item_id, 0, unit_cost=1.0, password="__session__")

        # negative/invalid qty also rejected
        with pytest.raises(ValueError, match="Quantity must be positive"):
            services.restock_inventory(item_id, -1, unit_cost=1.0, password="__session__")

    def test_restock_inventory_with_session_and_bad_cost_defaults(self, unlocked):
        item_id = _mk_inventory_item("Rice", stock=0, unit_cost=2.0, selling_price=3.0, track_batches=0)
        # bad unit_cost should be tolerated as 0.0 per implementation
        batch = services.restock_inventory(item_id, 2, unit_cost="bad", password="__session__")
        assert isinstance(batch, dict)
        assert float(batch.get("quantity_received", 0)) == 2.0
        # unit_cost fallback to 0.0 on parse failure
        assert float(batch.get("unit_cost", 0)) == 0.0


class TestAddInventoryEntitlementAndReturn:
    def test_add_inventory_item_returns_id_and_handles_entitlement_check_exception(self, unlocked, monkeypatch):
        # Force entitlement check to throw to exercise defensive branch
        import app_core.entitlements as ent

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(ent, "check_limit", boom)
        item_id = services.add_inventory_item(
            "EntItem",
            category="General",
            unit="pcs",
            stock=0,
            unit_cost=1.0,
            selling_price=2.0,
            low=0,
            over=10,
            password="testpass",
        )
        assert isinstance(item_id, int)
        row = db.connect().execute("SELECT item_name FROM inventory WHERE id=?", (item_id,)).fetchone()
        assert row["item_name"] == "EntItem"

    def test_add_inventory_item_raises_when_entitlement_denied(self, unlocked, monkeypatch):
        import app_core.entitlements as ent

        monkeypatch.setattr(ent, "check_limit", lambda *a, **k: {"allowed": False, "plan": "free", "current": 10, "limit": 10})
        with pytest.raises(ValueError, match="Inventory item limit reached"):
            services.add_inventory_item(
                "Blocked",
                category="General",
                unit="pcs",
                stock=0,
                unit_cost=1.0,
                selling_price=2.0,
                low=0,
                over=10,
                password="testpass",
            )


class TestPaymentHelperBranches:
    def test_record_payment_idempotency_replay_and_shift_link(self, unlocked):
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        # open a cash shift so auto-link path can resolve it
        services.open_cash_shift(name="AM", opening_float=100.0, notes="test", opened_by="tester")
        shift = services.get_open_cash_shift()
        assert shift is not None

        with db.transaction() as conn:
            pid1, created1 = services._record_payment_tx(
                conn,
                rid,
                50.0,
                "Cash",
                notes="first",
                idempotency_key="idem-1",
                allocation_json="{}",
                shift_id=None,
                auto_link_cash_shift=True,
            )
            assert created1 is True
            pid2, created2 = services._record_payment_tx(
                conn,
                rid,
                50.0,
                "Cash",
                notes="dup",
                idempotency_key="idem-1",
                allocation_json="{}",
                shift_id=None,
                auto_link_cash_shift=True,
            )
        assert pid1 == pid2
        assert created2 is False

        row = db.connect().execute("SELECT shift_id, idempotency_key FROM payments WHERE id=?", (pid1,)).fetchone()
        assert row["idempotency_key"] == "idem-1"
        # shift_id linked (auto) when cash method and open shift exists
        assert row["shift_id"] == int(shift["id"])


class TestMealSyncConflictReuse:
    def test_meal_sync_reuses_unlinked_conflicting_inventory_item(self, unlocked):
        # Pre-create inventory item with same name (unlinked) to hit conflict reuse branch.
        inv_id = _mk_inventory_item("SharedName", stock=0, unit_cost=0.0, selling_price=1.0, track_batches=0)
        # Create meal with same name; should reuse the existing inventory row.
        meal = services.create_meal(
            name="SharedName",
            description="d",
            preparation="p",
            selling_price=9.0,
            ingredients=[],
            password="testpass",
            category="Meals",
        )
        assert int(meal["linked_inventory_id"]) == inv_id
        inv = db.connect().execute("SELECT item_name, selling_price, active, category FROM inventory WHERE id=?", (inv_id,)).fetchone()
        assert inv["item_name"] == "SharedName"
        assert float(inv["selling_price"]) == 9.0
        assert int(inv["active"]) == 1
        assert inv["category"] == "Meals"


class TestMorePOSAndMealBranches:
    def test_post_pos_sale_recipe_batch_tracked_insufficient_raises(self, unlocked, monkeypatch):
        # Ingredient is batch-tracked and has a batch but not enough qty -> overflow branch (4274)
        ing_id = _mk_inventory_item("Cheese", stock=0, unit_cost=1.0, selling_price=0.0, track_batches=1)
        services.create_inventory_batch(item_id=ing_id, quantity=1, unit_cost=1.0, reference="seed", password="testpass")
        meal = services.create_meal(
            name="Pizza",
            description="",
            preparation="",
            selling_price=10.0,
            ingredients=[{"inventory_item_id": ing_id, "qty_per_sale": 2}],
            password="testpass",
            category="Meals",
        )
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        monkeypatch.setattr(services, "get_setting", lambda k, d="": "false" if k == "allow_negative_stock" else d)

        with pytest.raises(ValueError, match="Insufficient batch stock for ingredient"):
            services.add_pos_item(rid, "Pizza", 1, 10.0, inv_id=int(meal["linked_inventory_id"]))

    def test_post_pos_sale_specific_batch_id_invalid_string_still_uses_batches(self, unlocked, monkeypatch):
        # invalid batch_id string hits spec parse exception (4389-4390) then falls back to FEFO
        item_id = _mk_inventory_item("Juice", stock=0, unit_cost=1.0, selling_price=3.0, track_batches=1)
        services.create_inventory_batch(item_id=item_id, quantity=5, unit_cost=1.0, reference="seed", password="testpass")
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        monkeypatch.setattr(services, "get_setting", lambda k, d="": "false" if k == "allow_negative_stock" else d)

        # batch_id is garbage -> int() fails -> spec becomes None -> FEFO allocation used
        res = services.add_pos_item(rid, "Juice", 2, 3.0, inv_id=item_id, batch_id="not-an-int")
        assert res["batch_tracked"] is True
        assert res["gross"] > 0

    def test_create_meal_rejects_own_linked_item_as_ingredient_on_update(self, unlocked):
        # create a meal with no ingredients, then try to set its linked inventory as ingredient
        ing_id = _mk_inventory_item("Egg", stock=10, unit_cost=1.0, selling_price=0.0)
        meal = services.create_meal(
            name="Omelette",
            description="",
            preparation="",
            selling_price=7.0,
            ingredients=[{"inventory_item_id": ing_id, "qty_per_sale": 1}],
            password="testpass",
            category="Meals",
        )
        linked = int(meal["linked_inventory_id"])
        # trying to include own linked item as ingredient should fail
        with pytest.raises(ValueError, match="own linked item"):
            services.update_meal(
                meal["id"],
                "Omelette",
                "",
                "",
                7.0,
                [{"inventory_item_id": linked, "qty_per_sale": 1}],
                password="testpass",
            )

    def test_delete_meal_then_delete_missing_raises(self, unlocked):
        ing_id = _mk_inventory_item("Bean", stock=10, unit_cost=1.0, selling_price=0.0)
        meal = services.create_meal(
            name="Beans",
            description="",
            preparation="",
            selling_price=4.0,
            ingredients=[{"inventory_item_id": ing_id, "qty_per_sale": 1}],
            password="testpass",
            category="Meals",
        )
        assert services.delete_meal(meal["id"], "testpass") is True
        with pytest.raises(ValueError, match="Meal not found"):
            services.delete_meal(meal["id"], "testpass")

    def test_update_meal_validation_bad_price(self, unlocked):
        ing_id = _mk_inventory_item("Onion", stock=10, unit_cost=1.0, selling_price=0.0)
        meal = services.create_meal(
            name="OnionSoup",
            description="",
            preparation="",
            selling_price=4.0,
            ingredients=[{"inventory_item_id": ing_id, "qty_per_sale": 1}],
            password="testpass",
            category="Meals",
        )
        with pytest.raises(ValueError, match="Selling price must be a number"):
            services.update_meal(meal["id"], "OnionSoup", "", "", "bad", [{"inventory_item_id": ing_id, "qty_per_sale": 1}], password="testpass")


class TestRefundAndPaymentShiftHelpers:
    def test_record_refund_tx_replay_and_shift_id_normalization(self, unlocked):
        rid = make_reservation(rate=100.0, ci="2026-12-01", co="2026-12-03", deposit=0.0)
        # create a real payment so refund has paid amount
        with db.transaction() as conn:
            services._record_payment_tx(conn, rid, 80.0, "Cash", notes="seed")

        with db.transaction() as conn:
            pid1, created1 = services._record_refund_tx(
                conn,
                rid,
                20.0,
                "Cash",
                notes="refund1",
                idempotency_key="rf-1",
                shift_id="",   # triggers normalization branch
            )
            assert created1 is True
            pid2, created2 = services._record_refund_tx(
                conn,
                rid,
                20.0,
                "Cash",
                notes="refund1-dup",
                idempotency_key="rf-1",
                shift_id=0,
            )
        assert pid2 == pid1
        assert created2 is False

        row = db.connect().execute("SELECT amount, shift_id FROM payments WHERE id=?", (pid1,)).fetchone()
        assert float(row["amount"]) == -20.0
        assert row["shift_id"] is None

    def test_payment_shift_id_exception_fallback(self, clean_db, monkeypatch):
        # force get_open_cash_shift to blow up to cover exception fallback
        monkeypatch.setattr(services, "get_open_cash_shift", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        assert services._payment_shift_id("Cash", None, auto_link_cash_shift=True) is None
        # non-cash should not attempt lookup
        assert services._payment_shift_id("Card", "", auto_link_cash_shift=True) is None
