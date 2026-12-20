import pytest
import db
import services


def _make_item(name="Milk", track_batches=1, shelf_life_days=2):
    return services.add_inventory_item(
        name=name,
        category="Food",
        unit="pcs",
        stock=0,
        unit_cost=1.0,
        selling_price=2.0,
        low=0,
        over=100,
        password="testpass",
        track_batches=track_batches,
        shelf_life_days=shelf_life_days,
    )


def test_get_expiring_batches_includes_expired_active(clean_db):
    item_id = _make_item("Yogurt", track_batches=1, shelf_life_days=1)
    # Create an expired batch (expiry in past)
    b1 = services.create_inventory_batch(
        item_id=item_id,
        quantity=5,
        unit_cost=1.0,
        received_at="2020-01-01 00:00:00",
        expiry_date="2020-01-02",
        supplier="S",
        reference="R",
        notes="expired",
        lot_code="LOT-EXP-1",
        password="testpass",
    )
    bid = b1["id"] if isinstance(b1, dict) else b1
    # Another batch that is not expired (far future) so list may not include it as expiring
    services.create_inventory_batch(
        item_id=item_id,
        quantity=3,
        unit_cost=1.0,
        received_at="2026-01-01 00:00:00",
        expiry_date="2099-01-01",
        supplier="S",
        reference="R2",
        notes="fresh",
        lot_code="LOT-FRESH-1",
        password="testpass",
    )

    rows = services.get_expiring_batches(within_days=7, include_expired=True)
    ids = {r["id"] for r in rows}
    assert bid in ids
    expired = [r for r in rows if r["id"] == bid][0]
    assert "expiry_state" in expired
    assert "days_to_expiry" in expired


def test_create_inventory_batch_bad_quantity_and_cost(clean_db):
    item_id = _make_item("Beans", track_batches=0, shelf_life_days=None)
    with pytest.raises(ValueError, match="Quantity must be a number"):
        services.create_inventory_batch(item_id=item_id, quantity="nope", unit_cost=1.0, password="testpass")
    with pytest.raises(ValueError, match="Quantity must be positive"):
        services.create_inventory_batch(item_id=item_id, quantity=0, unit_cost=1.0, password="testpass")
    with pytest.raises(ValueError, match="Unit cost cannot be negative"):
        services.create_inventory_batch(item_id=item_id, quantity=1, unit_cost=-1, password="testpass")

    # ucost parse fallback (3866-3867) - bad unit_cost becomes 0.0
    b = services.create_inventory_batch(
        item_id=item_id,
        quantity=2,
        unit_cost="bad",  # triggers except -> 0.0
        received_at="2026-01-01 00:00:00",
        expiry_date="2099-01-01",
        lot_code="LOT-BAD-COST", password="testpass")
    bid = b["id"] if isinstance(b, dict) else b
    row = db.connect().execute("SELECT unit_cost FROM inventory_batches WHERE id=?", (bid,)).fetchone()
    assert float(row["unit_cost"]) == 0.0


def test_add_inventory_item_fallbacks(monkeypatch, clean_db):
    # track_batches / shelf_life parse fallbacks (4930-4931, 4934-4935)
    item_id = services.add_inventory_item(
        name="Weird",
        category="Food",
        unit="pcs",
        stock=0,
        unit_cost=1.0,
        selling_price=2.0,
        low=0,
        over=10,
        password="testpass",
        track_batches="bad",
        shelf_life_days="bad",
    )
    row = db.connect().execute("SELECT track_batches, shelf_life_days FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert int(row["track_batches"]) == 0
    assert row["shelf_life_days"] is None

    # entitlement import failure (4915-4916) and check_limit exception (4920-4921)
    import builtins
    real_import = builtins.__import__
    def fake_import(name, *a, **k):
        if name == "app_core.entitlements":
            raise ImportError("nope")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    item2 = services.add_inventory_item(
        name="NoEnt",
        category="Food",
        unit="pcs",
        stock=0,
        unit_cost=1.0,
        selling_price=2.0,
        low=0,
        over=10,
        password="testpass",
    )
    assert item2 is not None

    # fallback insert without tenant_id (4969-4970) by making first insert fail
    real_tx = db.transaction
    from contextlib import contextmanager
    @contextmanager
    def fake_tx():
        with real_tx() as conn:
            real_cursor = conn.cursor
            class CurProxy:
                def __init__(self):
                    self._c = real_cursor()
                    self.calls = 0
                def execute(self, sql, params=()):
                    self.calls += 1
                    # fail the first INSERT INTO inventory that includes tenant_id
                    if self.calls == 1 and "INSERT INTO inventory" in sql and "tenant_id" in sql:
                        raise RuntimeError("no tenant_id col")
                    return self._c.execute(sql, params)
                @property
                def lastrowid(self):
                    return self._c.lastrowid
                def fetchone(self):
                    return self._c.fetchone()
                def fetchall(self):
                    return self._c.fetchall()
            class ConnProxy:
                def cursor(self):
                    return CurProxy()
                def execute(self, sql, params=()):
                    return conn.execute(sql, params)
                def __getattr__(self, name):
                    return getattr(conn, name)
            yield ConnProxy()
    monkeypatch.setattr(db, "transaction", fake_tx)
    # also make tenant lookup fail to hit 4941-4942
    def fake_import2(name, *a, **k):
        if name == "app_core.tenant":
            raise ImportError("no tenant")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake_import2)
    item3 = services.add_inventory_item(
        name="FallbackInsert",
        category="Food",
        unit="pcs",
        stock=0,
        unit_cost=1.0,
        selling_price=2.0,
        low=0,
        over=10,
        password="testpass",
    )
    assert item3 is not None


def test_update_inventory_item_parse_fallbacks(clean_db):
    item_id = _make_item("Upd", track_batches=0, shelf_life_days=None)
    # bad track_batches/shelf_life should fall back (5067-5068, 5074-5075)
    services.update_inventory_item(
        item_id=item_id,
        name="Upd2",
        category="Food",
        unit="pcs",
        selling_price=3.0,
        low=1,
        over=5,
        password="testpass",
        track_batches="bad",
        shelf_life_days="bad",
    )
    row = db.connect().execute("SELECT track_batches, shelf_life_days, item_name FROM inventory WHERE id=?", (item_id,)).fetchone()
    assert row["item_name"] == "Upd2"
    # shelf_life bad -> None
    assert row["shelf_life_days"] is None
