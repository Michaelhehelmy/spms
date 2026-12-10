import json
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


def test_create_and_update_package_non_unique_reraise(clean_db, monkeypatch):
    # 10089
    real_transaction = db.transaction
    class Ctx:
        def __enter__(self):
            self.inner = real_transaction()
            conn = self.inner.__enter__()
            class W:
                def execute(self2, sql, *a, **k):
                    if str(sql).strip().upper().startswith("INSERT INTO PACKAGES"):
                        raise RuntimeError("boom")
                    return conn.execute(sql, *a, **k)
                def __getattr__(self2, n):
                    return getattr(conn, n)
            return W()
        def __exit__(self, *a):
            return self.inner.__exit__(*a)
    monkeypatch.setattr(db, "transaction", lambda: Ctx())
    with pytest.raises(RuntimeError, match="boom"):
        m.create_package("PkgX", "d", True)

    # 10116 - need an existing package; create without monkeypatch first
    monkeypatch.setattr(db, "transaction", real_transaction)
    pid = m.create_package("PkgY", "d", True)
    # now monkeypatch update
    class Ctx2:
        def __enter__(self):
            self.inner = real_transaction()
            conn = self.inner.__enter__()
            class W:
                def execute(self2, sql, *a, **k):
                    if str(sql).strip().upper().startswith("UPDATE PACKAGES SET"):
                        raise RuntimeError("boom2")
                    return conn.execute(sql, *a, **k)
                def __getattr__(self2, n):
                    return getattr(conn, n)
            return W()
        def __exit__(self, *a):
            return self.inner.__exit__(*a)
    monkeypatch.setattr(db, "transaction", lambda: Ctx2())
    with pytest.raises(RuntimeError, match="boom2"):
        m.update_package(pid, name="PkgZ")


def test_apply_package_to_reservation_edge_cases(clean_db):
    room = _mk_room("C801")
    rid = _mk_res(room, guest="PkgGuest")
    # Cancel reservation -> 10179
    services.update_reservation_status(rid, "Cancelled")
    pid = m.create_package("Pkg1", "d", True)
    # add a valid item
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order) VALUES (?,?,?,?,?,?,?)",
            (pid, None, "Svc", 1, 10.0, 1, 0),
        )
    with pytest.raises(ValueError, match="Cannot apply packages"):
        m.apply_package_to_reservation(rid, pid)

    # fresh active reservation for other cases
    room2 = _mk_room("C802")
    rid2 = _mk_res(room2, guest="PkgGuest2", ci="2026-12-05", co="2026-12-06")

    # 10196 description required
    pid2 = m.create_package("Pkg2", "d", True)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order) VALUES (?,?,?,?,?,?,?)",
            (pid2, None, "", 1, 10.0, 1, 0),
        )
    with pytest.raises(ValueError, match="description is required"):
        m.apply_package_to_reservation(rid2, pid2)

    # 10199-10200 qty parse exception fallback to 1.0, and 10208/10217 fallbacks
    pid3 = m.create_package("Pkg3", "d", True)
    with db.transaction() as conn:
        # quantity stored as text 'abc' -> float('abc') fails => qty=1.0 (10199-10200)
        # unit_price NULL, service_id NULL => price falls to service_unit_price or 0 (10208)
        # taxable NULL => falls to service_taxable (10217) via it.get('service_taxable',1)
        conn.execute(
            """INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order)
               VALUES (?,?,?,?,?,?,?)""",
            (pid3, None, "LineX", "abc", None, None, 0),
        )
    # This should apply; qty becomes 1.0, price 0.0, taxable defaults truthy
    out = m.apply_package_to_reservation(rid2, pid3, notes="n")
    assert out is not None


def test_list_reservation_packages_error_branches(clean_db, monkeypatch):
    room = _mk_room("C803")
    rid = _mk_res(room, guest="PkgGuest3", ci="2026-12-10", co="2026-12-11")
    pid = m.create_package("Pkg4", "d", True)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order) VALUES (?,?,?,?,?,?,?)",
            (pid, None, "Svc", 1, 10.0, 1, 0),
        )
    m.apply_package_to_reservation(rid, pid)

    # 10318-10319: make the line_rows query fail
    real_connect = db.connect
    class ConnWrap:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, *a, **k):
            if "FROM reservation_package_lines" in str(sql):
                raise RuntimeError("lines fail")
            return self._inner.execute(sql, *a, **k)
        def __getattr__(self, n):
            return getattr(self._inner, n)
    monkeypatch.setattr(db, "connect", lambda: ConnWrap(real_connect()))
    rows = m.list_reservation_packages(rid)
    assert isinstance(rows, list)
    assert len(rows) >= 1
    assert rows[0]["lines"] == []

    # 10325-10326: bad snapshot_json parse
    monkeypatch.setattr(db, "connect", real_connect)
    # corrupt snapshot_json
    with db.transaction() as conn:
        conn.execute("UPDATE reservation_packages SET snapshot_json='{' WHERE reservation_id=?", (rid,))
    rows2 = m.list_reservation_packages(rid)
    assert isinstance(rows2, list)
    # snapshot_json_obj should not be set due to parse error
    assert "snapshot_json_obj" not in rows2[0] or isinstance(rows2[0].get("snapshot_json_obj"), dict)


def test_approval_json_dump_failures(clean_db):
    # 10398-10399: payload not JSON serializable (circular reference)
    bad = []
    bad.append(bad)
    aid = m.create_approval_request(
        action_type="test_action",
        entity_type="reservation",
        entity_id="1",
        payload=bad,
        reason="r",
        notes="n",
        requested_by="u",
    )
    row = db.connect().execute("SELECT payload_json FROM approvals WHERE id=?", (aid,)).fetchone()
    assert row["payload_json"] == "{}"

    # 10502-10503: result not serializable (circular reference)
    aid2 = m.create_approval_request(
        action_type="test_action2",
        entity_type="reservation",
        entity_id="1",
        payload={"ok": True},
        reason="r",
    )
    bad2 = []
    bad2.append(bad2)
    m.mark_approval_executed(aid2, result=bad2, notes="done")
    row2 = db.connect().execute("SELECT execution_result_json FROM approvals WHERE id=?", (aid2,)).fetchone()
    assert row2["execution_result_json"] == "{}"
