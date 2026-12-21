from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

import pytest

from app_core import db, paths, services
from app_core.services import _monolith as m


def _today():
    return date.today().isoformat()


def _future(days=2):
    return (date.today() + timedelta(days=days)).isoformat()


def _fresh_db(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    test_db = tmp_path / "fresh.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(paths, "DB_PATH", test_db)
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(paths, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path / "invoices")
    monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(services, "INVOICE_DIR", tmp_path / "invoices")
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    return test_db


def test_seed_defaults_covers_exception_and_skip_branches(tmp_path, monkeypatch):
    # Fresh DB and controlled seed to hit missing branches in _seed_defaults:
    # - activities insert exception (364-365)
    # - ingredient name not found continue (391)
    # - existing meal->inventory update path (411)
    # - inner/outer meal sync exceptions swallowed (440-443)
    _fresh_db(tmp_path, monkeypatch)

    bad_seed = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [
            {"item_name": "Flour", "category": "Food", "stock_qty": 1, "unit": "kg", "unit_cost": 1.0, "selling_price": 2.0},
        ],
        "expense_categories": [],
        "activities": [{"name": object()}],  # triggers exception in activities loop
        "meals": [
            {
                "name": "Bread",
                "selling_price": 5.0,
                "category": "Meals",
                "ingredients": [
                    {"inventory_item_name": "Missing Item", "qty_per_sale": 1},  # continue
                    {"inventory_item_name": "Flour", "qty_per_sale": 2},
                ],
            },
            {
                "name": "Broken Meal",
                "selling_price": "not-a-number",  # causes inner sync/insert issues later? we'll also force outer exception
                "category": "Meals",
                "ingredients": [],
            },
        ],
    }
    monkeypatch.setattr(m, "_SEED", bad_seed)
    # init_db creates schema; then _seed_defaults runs with our seed.
    # First call: activities loop hits exception (364-365), meals processed.
    # To hit 411 (existing inventory update) we need the "Meal: Bread" inventory row to already exist
    # when meal sync runs. We'll pre-create it by running init with a benign seed first.
    # Easier: do manual two-phase.
    # Phase 1: initialize with minimal seed that creates Meal: Bread inventory item.
    good_seed = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [
            {"item_name": "Flour", "category": "Food", "stock_qty": 1, "unit": "kg", "unit_cost": 1.0, "selling_price": 2.0},
        ],
        "expense_categories": [],
        "activities": [],
        "meals": [
            {
                "name": "Bread",
                "selling_price": 5.0,
                "category": "Meals",
                "ingredients": [{"inventory_item_name": "Flour", "qty_per_sale": 1}],
            }
        ],
    }
    monkeypatch.setattr(m, "_SEED", good_seed)
    m.init_db()
    # Now "Meal: Bread" inventory exists. Call _seed_defaults again with seed that includes same meal
    # but also includes bad activity and missing ingredient to hit branches.
    # _seed_defaults will insert rooms/rate_plans/inventory etc again; rooms insert may fail if duplicates.
    # Use a seed that avoids duplicate room/rate_plan/inventory names colliding badly:
    # rooms/rate_plans plain inserts but our seed has empty lists; inventory plain insert but same name may be allowed?
    # inventory has no unique constraint in schema? let's be safe: use different inventory name not needed.
    # But calling _seed_defaults again will try to insert Flour again (plain INSERT) - that's fine (no unique shown).
    # settings use INSERT OR IGNORE so ok.
    # meals insert will create another Bread meal row; sync will find existing "Meal: Bread" inventory -> update path (411).
    # Use empty rooms/rate_plans/inventory to avoid UNIQUE conflicts on second seed pass.
    bad_seed2 = dict(bad_seed)
    bad_seed2["rooms"] = []
    bad_seed2["rate_plans"] = []
    bad_seed2["inventory"] = []
    monkeypatch.setattr(m, "_SEED", bad_seed2)
    # The broken meal (selling_price not-a-number) may cause exception inside meal loop;
    # outer try catches it (442-443). That's fine.
    m._seed_defaults()

    # Verify DB still usable and meal sync happened
    with db.connect() as conn:
        row = conn.execute("SELECT id, selling_price FROM inventory WHERE item_name=?", ("Meal: Bread",)).fetchone()
        assert row is not None


def test_is_session_unlocked_bad_timeout_defaults_to_zero(clean_db, monkeypatch):
    m._session["unlocked"] = True
    m._session["last_activity"] = None
    monkeypatch.setattr(m, "get_setting", lambda key, default="": "not-an-int")
    assert m.is_session_unlocked() is True


def test_get_all_guests_balance_exceptions(clean_db, monkeypatch):
    gid = m.find_or_create_guest("Balance Error Guest", "555", "b@example.com")[0]
    rid = m.create_reservation("Balance Error Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)

    def boom(_rid):
        raise RuntimeError("boom")

    monkeypatch.setattr(m, "calculate_guest_balance", boom)
    rows = m.get_all_guests("Balance Error")
    assert len(rows) == 1
    assert rows[0]["outstanding"] == 0.0

    # outer exception path: make db.connect().execute blow up for reservation ids query
    real_connect = db.connect

    class _ConnWrap:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            if "SELECT id FROM reservations WHERE guest_id" in sql:
                raise RuntimeError("db fail")
            return self._inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(db, "connect", lambda: _ConnWrap(real_connect()))
    rows2 = m.get_all_guests("Balance Error")
    assert rows2[0]["outstanding"] == 0.0

def test_seed_defaults_inner_meal_sync_exception_hits_inner_except(tmp_path, monkeypatch):
    # Hit lines 440-441: exception inside inner meal->inventory sync try.
    _fresh_db(tmp_path, monkeypatch)
    seed = {
        "rooms": [],
        "rate_plans": [],
        "inventory": [
            {"item_name": "Egg", "category": "Food", "stock_qty": 1, "unit": "pc", "unit_cost": 1.0, "selling_price": 2.0},
        ],
        "expense_categories": [],
        "activities": [],
        "meals": [
            {
                "name": "Omelette",
                "selling_price": 5.0,
                "category": "Meals",
                "ingredients": [{"inventory_item_name": "Egg", "qty_per_sale": 1}],
            }
        ],
    }
    monkeypatch.setattr(m, "_SEED", seed)
    m.init_db()

    # Now run _seed_defaults again but make the inner sync fail at DELETE FROM recipe_components
    # Avoid reinserting inventory (UNIQUE) by emptying those lists; meal lookup uses DB.
    seed2 = dict(seed)
    seed2["inventory"] = []
    seed2["rooms"] = []
    seed2["rate_plans"] = []
    seed2["expense_categories"] = []
    seed2["activities"] = []
    monkeypatch.setattr(m, "_SEED", seed2)
    real_transaction = db.transaction

    class WrapConn:
        def __init__(self, conn):
            self._c = conn

        def execute(self, sql, params=()):
            if "DELETE FROM recipe_components" in str(sql):
                raise RuntimeError("forced sync failure")
            return self._c.execute(sql, params)

        def __getattr__(self, n):
            return getattr(self._c, n)

    from contextlib import contextmanager

    @contextmanager
    def wrapped_tx():
        with real_transaction() as conn:
            yield WrapConn(conn)

    monkeypatch.setattr(db, "transaction", wrapped_tx)
    # Should not raise; inner except swallows
    m._seed_defaults()


def test_guest_portfolio_covers_missing_lines(clean_db, monkeypatch):
    # Build a real checked-out stay with POS and payment so portfolio loops execute.
    gid = m.find_or_create_guest("Portfolio Guest", "123", "p@example.com")[0]
    rid = m.create_reservation("Portfolio Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    m.update_reservation_status(rid, "Checked In")
    # add POS item
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO pos_tabs (reservation_id, item_description, quantity, unit_price, tax_amount, voided_at, created_at)
               VALUES (?, 'Coffee', 2, 3.0, 0.5, NULL, datetime('now','localtime'))""",
            (rid,),
        )
        conn.execute(
            """INSERT INTO payments (reservation_id, amount, method, payment_type, notes, voided_at, at)
               VALUES (?, 50.0, 'Cash', 'deposit', 'ok', NULL, datetime('now','localtime'))""",
            (rid,),
        )
    m.update_reservation_status(rid, "Checked Out")

    portfolio = m.get_guest_portfolio(gid)
    assert portfolio is not None
    assert portfolio["stats"]["completed_stays"] >= 1
    assert portfolio["all_pos"]
    assert portfolio["all_payments"]
    assert portfolio["top_items_overall"][0]["item"] == "Coffee"

    # Hit nights exception branch (1472-1473) by making _nights raise once
    real_nights = m._nights

    def flaky_nights(ci, co):
        if str(ci) == _today():
            raise RuntimeError("bad dates")
        return real_nights(ci, co)

    monkeypatch.setattr(m, "_nights", flaky_nights)
    portfolio2 = m.get_guest_portfolio(gid)
    assert portfolio2 is not None
    # nights fell back to 0 but function still returned
    assert any(t["nights"] == 0 for t in portfolio2["trips"])


def test_update_housekeeping_status_clean_and_inspected_updates_tasks(clean_db):
    # create room and a pending housekeeping task
    room_id = m.add_room("991", "Standard", 100.0, "Dirty")
    tid = m.create_housekeeping_task(room_id, task_type="cleaning", priority="normal")
    assert tid

    # Clean path (1643-1647,1652-1653)
    m.update_housekeeping_status(room_id, "Clean")
    row = db.connect().execute("SELECT status, completed_at, inspected_at FROM housekeeping_tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "done"
    assert row["completed_at"] is not None

    # Inspected path (1649-1651,1652-1653) - create another pending task
    room2 = m.add_room("992", "Standard", 100.0, "Dirty")
    tid2 = m.create_housekeeping_task(room2, task_type="cleaning")
    m.update_housekeeping_status(room2, "Inspected")
    row2 = db.connect().execute("SELECT status, completed_at, inspected_at FROM housekeeping_tasks WHERE id=?", (tid2,)).fetchone()
    assert row2["status"] == "inspected"
    assert row2["inspected_at"] is not None


def test_quote_reservation_pricing_error_and_rate_fallback(clean_db, monkeypatch):
    # invalid room (1970-1971)
    with pytest.raises(ValueError):
        m.quote_reservation_pricing("abc", None, _today(), _future(1))

    # bad rate string fallback (1981-1982) -> rate_val becomes None, uses suggested
    snap = m.quote_reservation_pricing(1, None, _today(), _future(2), rate="not-a-number")
    assert snap["quote"]["quoted_nightly"] >= 0
    assert snap["pricing"]["quoted_nightly_rate"] >= 0


def test_create_room_block_invalid_type_defaults_to_ooo(clean_db):
    room_id = m.add_room("993", "Standard", 100.0, "Clean")
    bid = m.create_room_block(room_id, "WEIRD", "reason", _today(), _future(2), notes="")
    row = db.connect().execute("SELECT block_type FROM room_blocks WHERE id=?", (bid,)).fetchone()
    assert row["block_type"] == "OOO"


def test_room_has_active_block_exception_returns_false(clean_db, monkeypatch):
    # Force execute to raise to hit 2109-2111
    real_connect = db.connect

    class BadConn:
        def execute(self, *a, **k):
            raise RuntimeError("nope")

    assert m._room_has_active_block(1, _today(), _future(1), conn=BadConn()) is False


def test_create_housekeeping_task_room_update_exception_swallowed(clean_db, monkeypatch):
    room_id = m.add_room("994", "Standard", 100.0, "Clean")
    real_transaction = db.transaction

    from contextlib import contextmanager

    @contextmanager
    def wrapped_tx():
        with real_transaction() as conn:
            class WrapConn:
                def execute(self, sql, params=()):
                    if "UPDATE rooms SET housekeeping_status='Dirty'" in str(sql):
                        raise RuntimeError("forced")
                    return conn.execute(sql, params)

                def __getattr__(self, n):
                    return getattr(conn, n)

            yield WrapConn()

    monkeypatch.setattr(db, "transaction", wrapped_tx)
    tid = m.create_housekeeping_task(room_id, task_type="cleaning")
    assert tid


def test_update_housekeeping_task_validation_and_update(clean_db):
    room_id = m.add_room("995", "Standard", 100.0, "Clean")
    tid = m.create_housekeeping_task(room_id, task_type="cleaning")
    # missing reservation -> error (2262-2264)
    with pytest.raises(ValueError, match="Reservation not found"):
        m.update_housekeeping_task(tid, reservation_id=999999)
    # clear reservation_id (2260 path via empty/0) and set other fields
    rid = m.create_reservation("HK Guest", "Direct", room_id, None, 100.0, _today(), _future(2), 0.0)
    m.update_housekeeping_task(tid, task_type="turnover", priority="high", assignee="A", due_at=_today(), notes="n", reservation_id=rid)
    row = db.connect().execute("SELECT task_type, priority, assignee, reservation_id FROM housekeeping_tasks WHERE id=?", (tid,)).fetchone()
    assert row["task_type"] == "turnover"
    assert row["priority"] == "high"
    assert row["reservation_id"] == rid
    # clear reservation
    m.update_housekeeping_task(tid, reservation_id="")
    row2 = db.connect().execute("SELECT reservation_id FROM housekeeping_tasks WHERE id=?", (tid,)).fetchone()
    assert row2["reservation_id"] is None
    # no updates returns tid (2268)
    assert m.update_housekeeping_task(tid) == tid

def test_create_reservation_pricing_snapshot_exception_fallback(clean_db, monkeypatch):
    monkeypatch.setattr(m, "resolve_reservation_pricing", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    rid = m.create_reservation("Snap Fail", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    row = db.connect().execute("SELECT pricing_snapshot_json FROM reservations WHERE id=?", (rid,)).fetchone()
    assert row["pricing_snapshot_json"] == "{}"


def test_ensure_checkout_housekeeping_task_exception_returns_none(clean_db, monkeypatch):
    monkeypatch.setattr(db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    assert m._ensure_checkout_housekeeping_task(1, 1) is None


def test_update_reservation_status_post_hook_exception_swallowed(clean_db, monkeypatch):
    rid = m.create_reservation("Hook Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    monkeypatch.setattr(m, "_ensure_checkout_housekeeping_task", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("hook fail")))
    # Should not raise even if hook fails
    m.update_reservation_status(rid, "Checked In")
    m.update_reservation_status(rid, "Checked Out")
    row = db.connect().execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
    assert row["status"] == "Checked Out"


def test_get_reservation_edit_policy_not_found_and_balance_exception(clean_db, monkeypatch):
    assert m.get_reservation_edit_policy(999999)["found"] is False

    rid = m.create_reservation("Policy Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    monkeypatch.setattr(m, "calculate_guest_balance", lambda _rid: (_ for _ in ()).throw(RuntimeError("boom")))
    pol = m.get_reservation_edit_policy(rid)
    assert pol["found"] is True
    assert pol["balance_due"] == 0.0


def test_preview_reservation_modification_error_paths(clean_db, monkeypatch):
    # not found
    res = m.preview_reservation_modification(999999, 100.0, _today(), _future(2), 1)
    assert res["ok"] is False
    assert "not found" in res["error"].lower()

    # not editable
    rid = m.create_reservation("Prev Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    m.update_reservation_status(rid, "Cancelled")
    res2 = m.preview_reservation_modification(rid, 100.0, _today(), _future(2), 1)
    assert res2["ok"] is False

    # old nights calc exception (2817-2818) and source_detail/booking_notes change tracking (2832,2836)
    rid2 = m.create_reservation("Prev2 Guest", "Direct", 2, None, 100.0, _today(), _future(2), 0.0)
    # force _nights to fail only for the old-date calculation by making old dates invalid-ish via monkeypatch on row read is hard;
    # easier: monkeypatch _nights to raise when called with the reservation's old dates (today/future2) on second call path.
    real_nights = m._nights
    calls = {"n": 0}

    def flaky(ci, co):
        calls["n"] += 1
        # first call is validation for new dates; second is old nights
        if calls["n"] == 2:
            raise RuntimeError("bad old dates")
        return real_nights(ci, co)

    monkeypatch.setattr(m, "_nights", flaky)
    res3 = m.preview_reservation_modification(
        rid2,
        120.0,
        _today(),
        _future(3),
        2,
        source="Walk-in",
        source_detail="desk",
        market_segment="corp",
        booking_notes="note",
    )
    assert res3["ok"] is True
    assert res3["nights"]["before"] == 0
    assert "source_detail" in res3["changes"]
    assert "booking_notes" in res3["changes"]


def test_modify_reservation_validation_and_group_snapshot(clean_db, monkeypatch):
    rid = m.create_reservation("Mod Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)

    # 2869
    with pytest.raises(ValueError, match="Check-out must be after check-in"):
        m.modify_reservation(rid, 100.0, _today(), _today(), 1)
    # 2874
    monkeypatch.setattr(m, "get_setting", lambda k, d="": "5" if k == "min_nights" else ("365" if k == "max_nights" else ("false" if k == "allow_overbooking" else d)))
    with pytest.raises(ValueError, match="Below min nights"):
        m.modify_reservation(rid, 100.0, _today(), _future(1), 1)

    # 2876
    monkeypatch.setattr(m, "get_setting", lambda k, d="": "1" if k == "min_nights" else ("1" if k == "max_nights" else ("false" if k == "allow_overbooking" else d)))
    with pytest.raises(ValueError, match="Above max nights"):
        m.modify_reservation(rid, 100.0, _today(), _future(3), 1)

    # group membership enrichment (2909-2918) and pricing snapshot exception fallback (2928?) via normal path
    monkeypatch.setattr(m, "get_setting", lambda k, d="": "1" if k == "min_nights" else ("365" if k == "max_nights" else ("false" if k == "allow_overbooking" else d)))
    monkeypatch.setattr(
        m,
        "get_reservation_group_membership",
        lambda _rid: {"id": 7, "name": "G", "group_type": "tour", "role": "member"},
    )
    m.modify_reservation(rid, 120.0, _today(), _future(2), 1, source="Walk-in", booking_notes="bn")
    row = db.connect().execute("SELECT pricing_snapshot_json, booking_notes FROM reservations WHERE id=?", (rid,)).fetchone()
    snap = json.loads(row["pricing_snapshot_json"])
    assert snap["inputs"]["group_id"] == 7
    assert row["booking_notes"] == "bn"


def test_delete_reservation_blocks_for_services_and_discounts(clean_db):
    rid = m.create_reservation("Del Guest", "Direct", 1, None, 100.0, _today(), _future(2), 0.0)
    # add posted service
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO reservation_services (reservation_id, description, quantity, unit_price, tax_amount, gross_amount, status, voided_at)
               VALUES (?, 'Spa', 1, 10, 0, 10, 'posted', NULL)""",
            (rid,),
        )
    with pytest.raises(ValueError, match="extra services"):
        m.delete_reservation(rid)

    # remove service, add discount
    with db.transaction() as conn:
        conn.execute("DELETE FROM reservation_services WHERE reservation_id=?", (rid,))
        conn.execute(
            """INSERT INTO reservation_discounts (reservation_id, description, discount_type, value, amount, status, voided_at)
               VALUES (?, 'Disc', 'amount', 5, 5, 'applied', NULL)""",
            (rid,),
        )
    with pytest.raises(ValueError, match="discounts/adjustments"):
        m.delete_reservation(rid)

def test_update_rate_rule_invalid_adjustment_type_falls_back(clean_db):
    # create a rule then force invalid adjustment_type through update
    rule_id = m.add_rate_rule("R1", "amount", 10.0, active=True)
    # Directly pass invalid adjustment_type
    m.update_rate_rule(rule_id, adjustment_type="bogus")
    row = db.connect().execute("SELECT adjustment_type FROM rate_rules WHERE id=?", (rule_id,)).fetchone()
    assert row["adjustment_type"] == "amount"


def test_create_and_update_service_catalog_item_reraise_non_unique(clean_db, monkeypatch):
    # create_service_catalog_item re-raises non-UNIQUE errors (line 3097)
    real_transaction = db.transaction
    from contextlib import contextmanager

    @contextmanager
    def boom_tx():
        with real_transaction() as conn:
            class W:
                def execute(self, sql, params=()):
                    if "INSERT INTO service_catalog" in str(sql):
                        raise RuntimeError("db broken")
                    return conn.execute(sql, params)

                def __getattr__(self, n):
                    return getattr(conn, n)

            yield W()

    monkeypatch.setattr(db, "transaction", boom_tx)
    with pytest.raises(RuntimeError, match="db broken"):
        m.create_service_catalog_item("SvcX", "Service", 10.0)

    # update_service_catalog_item re-raises non-UNIQUE errors (line 3144)
    monkeypatch.setattr(db, "transaction", real_transaction)
    sid = m.create_service_catalog_item("SvcY", "Service", 10.0)

    @contextmanager
    def boom_tx2():
        with real_transaction() as conn:
            class W:
                def execute(self, sql, params=()):
                    if sql.strip().upper().startswith("UPDATE SERVICE_CATALOG SET"):
                        raise RuntimeError("update broken")
                    return conn.execute(sql, params)

                def __getattr__(self, n):
                    return getattr(conn, n)

            yield W()

    monkeypatch.setattr(db, "transaction", boom_tx2)
    with pytest.raises(RuntimeError, match="update broken"):
        m.update_service_catalog_item(sid, name="SvcY2")
