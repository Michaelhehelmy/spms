import json
from pathlib import Path

import pytest

from app_core import db, services
from app_core.services import _monolith as m


def _mk_room(number, rtype="Std", price=100.0):
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status) VALUES (?,?,?,?)",
            (number, rtype, float(price), "Clean"),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _mk_res(room_id, guest="G", ci="2026-12-01", co="2026-12-03", rate=100.0):
    return services.create_reservation(guest, "Direct", room_id, None, rate, ci, co, 0.0)


def test_export_analytics_preset_mirror_failure(clean_db, monkeypatch):
    # create minimal data so export works
    room = _mk_room("B801")
    _mk_res(room)
    # make mirror raise to hit 8277-8278
    import app_core.storage as storage

    def boom(*a, **k):
        raise RuntimeError("mirror fail")
    monkeypatch.setattr(storage, "mirror_local_file_to_storage", boom)
    out = m.export_analytics_preset("management_pack", "2026-12-01", "2026-12-31", formats=["json"])
    assert "outputs" in out
    assert "metadata" in out


def test_apply_demo_data_preset_activities_fail_and_exceptions(clean_db, monkeypatch):
    # Ensure no operational data; apply_demo_data_preset checks has_operational_data()
    # make activities query fail (8370-8371)
    real_connect = db.connect

    class ConnWrap:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, *a, **k):
            if "FROM activities WHERE active=1" in str(sql):
                raise RuntimeError("no activities table")
            return self._inner.execute(sql, *a, **k)
        def __getattr__(self, n):
            return getattr(self._inner, n)

    monkeypatch.setattr(db, "connect", lambda: ConnWrap(real_connect()))

    # also force some inner operations to fail to hit exception handlers
    calls = {"create": 0}
    real_create_res = m.create_reservation
    def flaky_create(*a, **k):
        calls["create"] += 1
        # fail first attempt to trigger fallback path (8441-8452) but succeed on fallback
        if calls["create"] == 1:
            raise RuntimeError("nope")
        return real_create_res(*a, **k)
    monkeypatch.setattr(m, "create_reservation", flaky_create)

    real_add_pos = m.add_pos_item
    def flaky_pos(*a, **k):
        raise RuntimeError("pos fail")
    monkeypatch.setattr(m, "add_pos_item", flaky_pos)

    def flaky_book(*a, **k):
        raise RuntimeError("book fail")
    monkeypatch.setattr(m, "book_activity", flaky_book)

    def flaky_pay(*a, **k):
        raise RuntimeError("pay fail")
    monkeypatch.setattr(m, "record_payment", flaky_pay)

    def flaky_status(*a, **k):
        raise RuntimeError("status fail")
    monkeypatch.setattr(m, "update_reservation_status", flaky_status)

    real_record_exp = m.record_operational_expense
    def flaky_exp(*a, **k):
        raise RuntimeError("exp fail")
    monkeypatch.setattr(m, "record_operational_expense", flaky_exp)

    # has_operational_data must be false; clean_db gives fresh db
    res = m.apply_demo_data_preset("analysis_small", "testpass", "APPLY DEMO DATA", allow_existing=False)
    assert res["preset"] == "analysis_small"
    assert "created" in res


def test_apply_demo_data_preset_fallback_exhausted(clean_db, monkeypatch):
    # make all create_reservation attempts fail so 8441-8452 including 'continue' at 8452 is hit
    def always_fail(*a, **k):
        raise RuntimeError("no room")
    monkeypatch.setattr(m, "create_reservation", always_fail)
    res = m.apply_demo_data_preset("analysis_small", "testpass", "APPLY DEMO DATA", allow_existing=False)
    assert res["created"]["reservations"] == 0


def test_export_seed_config_path_guard_and_collect_activities_fail(clean_db, monkeypatch):
    # hit 8647-8648 by making activities query fail inside _collect_seed_config_data
    real_connect = db.connect
    class ConnWrap:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, *a, **k):
            if "FROM activities ORDER BY name" in str(sql):
                raise RuntimeError("nope")
            return self._inner.execute(sql, *a, **k)
        def __getattr__(self, n):
            return getattr(self._inner, n)
    monkeypatch.setattr(db, "connect", lambda: ConnWrap(real_connect()))
    data = m._collect_seed_config_data()
    assert data["activities"] == []

    # hit 8669 by monkeypatching EXPORT_DIR to a dir that makes path escape? 
    # easier: monkeypatch Path.resolve to make the check fail for the target
    # Instead, monkeypatch EXPORT_DIR to '/tmp/opencode/exports_test' and also make the resolved path appear outside.
    # Simpler: set EXPORT_DIR to a path and monkeypatch the computed path's parents check by making resolve return odd path.
    # We'll monkeypatch services.EXPORT_DIR to a tmp path and also monkeypatch Path.relative_to via check? No.
    # Another approach: monkeypatch EXPORT_DIR to Path('/tmp/opencode/exp1') but create file under different root by monkeypatching datetime strftime? No.
    # Pragmatic: monkeypatch m.EXPORT_DIR to a path whose resolve() is not a parent by using a symlink trick.
    # Use monkeypatch on the module-level EXPORT_DIR name.
    export_dir = Path('/tmp/opencode/exp_outside')
    export_dir.mkdir(parents=True, exist_ok=True)
    # Point EXPORT_DIR to a different dir so (EXPORT_DIR / fname).resolve() is not under EXPORT_DIR.resolve() if we symlink? 
    # Easier: monkeypatch m.EXPORT_DIR to a fake object where resolve() returns /tmp/opencode/other
    class FakeDir:
        def mkdir(self, *a, **k): return None
        def __truediv__(self, other):
            # return a path outside /tmp/opencode/other
            return Path('/tmp/opencode/real_seed.json')
        def resolve(self):
            return Path('/tmp/opencode/other_export')
    monkeypatch.setattr(m, 'EXPORT_DIR', FakeDir())
    # also monkeypatch paths.ensure_data_dirs to no-op
    monkeypatch.setattr(m.paths, 'ensure_data_dirs', lambda: None)
    with pytest.raises(ValueError, match="outside export directory"):
        m.export_seed_config()


def test_export_inventory_seed_csv_path_guard(clean_db, monkeypatch):
    # hit 8739
    class FakeDir:
        def mkdir(self, *a, **k): return None
        def __truediv__(self, other):
            return Path('/tmp/opencode/real_inv.csv')
        def resolve(self):
            return Path('/tmp/opencode/other_export2')
    monkeypatch.setattr(m, 'EXPORT_DIR', FakeDir())
    monkeypatch.setattr(m.paths, 'ensure_data_dirs', lambda: None)
    with pytest.raises(ValueError, match="outside export directory"):
        m.export_inventory_seed_csv(template=True)
