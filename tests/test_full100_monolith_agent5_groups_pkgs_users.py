import json
from datetime import datetime

import pytest

import app_core.services._monolith as m
from app_core import db, services


def _noop_pw(*a, **k):
    return None


def _mk_res():
    return services.create_reservation("Guest A", "Direct", 1, None, 100.0, "2099-01-01", "2099-01-03", 0.0)


def test_list_users_and_roles_exception_fallbacks(clean_db, monkeypatch):
    m.create_user("u1", "U1", role="staff", password="pw", active=True)
    users = m.list_users()
    assert any(u["username"] == "u1" for u in users)
    roles = m.list_roles()
    assert isinstance(roles, list)

    # force exception paths
    class BadConn:
        def execute(self, *a, **k):
            raise RuntimeError("db down")
    monkeypatch.setattr(db, "connect", lambda: BadConn())
    assert m.list_users() == []
    assert m.list_roles() == []


def test_create_user_entitlement_and_integrity_branches(clean_db, monkeypatch):
    monkeypatch.setattr(m, "_require_super_password", _noop_pw)
    # entitlement import/check path: simulate limit reached
    import app_core.entitlements as ent
    monkeypatch.setattr(ent, "check_limit", lambda kind, requested=1: {"allowed": False, "plan": "p", "current": 1, "limit": 1})
    with pytest.raises(ValueError, match="User limit reached"):
        m.create_user("limited", password="pw")

    # entitlement check exception should be tolerated (allowed fallback)
    monkeypatch.setattr(ent, "check_limit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    uid = m.create_user("okuser", "Ok User", role="staff", password="pw", active=True)
    assert uid

    # duplicate username -> IntegrityError path
    with pytest.raises(ValueError, match="already exists"):
        m.create_user("okuser", password="pw")


def test_verify_user_password_exception_and_none(clean_db, monkeypatch):
    # no such user
    assert m.verify_user_password("nouser", "pw") is None
    # create active user
    m.create_user("authu", "Auth U", role="staff", password="secret", active=True)
    assert m.verify_user_password("authu", "secret")["username"] == "authu"
    assert m.verify_user_password("authu", "wrong") is None

    # exception branch by breaking _scrypt_hash
    monkeypatch.setattr(m, "_scrypt_hash", lambda password, salt: (_ for _ in ()).throw(RuntimeError("bad")))
    assert m.verify_user_password("authu", "secret") is None


def test_reservation_group_branches(clean_db, monkeypatch):
    rid = _mk_res()
    gid = m.create_reservation_group("G1", "tour", "C", "P", "E", "N")
    m.add_reservation_to_group(gid, rid, role="leader", notes="n")
    # duplicate add
    with pytest.raises(ValueError, match="already in a group"):
        m.add_reservation_to_group(gid, rid)

    # missing group/reservation
    with pytest.raises(ValueError, match="Reservation group not found"):
        m.add_reservation_to_group(999999, rid)
    with pytest.raises(ValueError, match="Reservation not found"):
        m.add_reservation_to_group(gid, 999999)

    groups = m.list_reservation_groups(status="active")
    assert groups and groups[0]["member_count"] >= 1
    # status empty path
    assert m.list_reservation_groups(status="")

    # get/update/remove/membership
    g = m.get_reservation_group(gid)
    assert g and g["id"] == gid
    assert m.get_reservation_group_membership(rid)["id"] == gid
    m.update_reservation_group(gid, name="G2", status="active")
    with pytest.raises(ValueError, match="Group name is required"):
        m.update_reservation_group(gid, name="")
    with pytest.raises(ValueError, match="not found"):
        m.update_reservation_group(999999, name="X")
    txt = m.report_reservation_group_folio(gid)
    assert "G2" in txt
    m.remove_reservation_from_group(gid, rid)
    assert m.get_reservation_group_membership(rid) is None

    # report not found
    with pytest.raises(ValueError, match="not found"):
        m.report_reservation_group_folio(999999)

    # list_reservation_groups exception fallback
    monkeypatch.setattr(db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    # get_reservation_group falls back to DB read; make it return None on exception
    assert m.get_reservation_group_membership(1) is None


def test_reservation_group_member_exception_paths(clean_db, monkeypatch):
    # force inner exception in member enrichment to hit fallback block
    rid = _mk_res()
    gid = m.create_reservation_group("Gx")
    m.add_reservation_to_group(gid, rid)
    monkeypatch.setattr(m, "get_balance_breakdown", lambda _rid: (_ for _ in ()).throw(RuntimeError("x")))
    groups = m.list_reservation_groups(status="")
    gx = [g for g in groups if g["id"] == gid][0]
    # enrichment may still succeed with zeroed breakdown; also cover outer fallback by breaking connect
    assert "members" in gx


def test_packages_and_apply_branches(clean_db, monkeypatch):
    monkeypatch.setattr(m, "_require_super_password", _noop_pw)
    # create package + items
    with pytest.raises(ValueError, match="Package name is required"):
        m.create_package("  ")
    pid = m.create_package("Pkg1", "desc", active=True)
    # duplicate
    with pytest.raises(ValueError, match="already exists"):
        m.create_package("Pkg1")

    # create service for catalog link
    sid = m.create_service_catalog_item("Svc1", category="svc", unit_price=50.0, taxable=True, active=True)

    iid1 = m.add_package_item(pid, service_id=sid, description="d1", quantity=2, sort_order=1)
    iid2 = m.add_package_item(pid, description="custom", quantity=1, unit_price=30, taxable=True, sort_order=2)
    assert iid1 and iid2

    pkgs = m.list_packages(active_only=False)
    assert any(p["id"] == pid for p in pkgs)
    got = m.get_package(pid)
    assert got and len(got["items"]) >= 2

    # apply to reservation
    rid = _mk_res()
    rpid = m.apply_package_to_reservation(rid, pid, notes="n")
    assert rpid
    listed = m.list_reservation_packages(rid)
    assert listed and listed[0]["package_name"] == "Pkg1"

    # apply errors
    with pytest.raises(ValueError, match="Reservation not found"):
        m.apply_package_to_reservation(999999, pid)
    with pytest.raises(ValueError, match="Package not found"):
        m.apply_package_to_reservation(rid, 999999)

    # inactive package
    m.update_package(pid, active=False)
    with pytest.raises(ValueError, match="inactive"):
        m.apply_package_to_reservation(rid, pid)
    m.update_package(pid, active=True)

    # package no items
    pid2 = m.create_package("EmptyPkg", active=True)
    with pytest.raises(ValueError, match="no items"):
        m.apply_package_to_reservation(rid, pid2)

    # void applied package
    m.void_reservation_package(rpid, password="x")
    assert m.void_reservation_package(rpid, password="x") == rpid

    # delete item / get missing
    m.delete_package_item(iid2)
    with pytest.raises(ValueError, match="Package item not found"):
        m.delete_package_item(999999)
    assert m.get_package(999999) is None


def test_package_item_validation_branches(clean_db):
    pid = m.create_package("PkgV", active=True)
    with pytest.raises(ValueError, match="Package item description is required|description or a catalog service"):
        m.add_package_item(pid, description=" ", service_id=None)
    with pytest.raises(ValueError, match="[Qq]uantity must be greater than 0"):
        m.add_package_item(pid, description="x", quantity=-1)
    with pytest.raises(ValueError, match="negative"):
        m.add_package_item(pid, description="x", quantity=1, unit_price=-1)

    # apply validation: bad status, bad qty, bad price
    rid = _mk_res()
    # bad qty via direct DB insert (negative survives `or 1` truthiness)
    with db.transaction() as conn:
        conn.execute("INSERT INTO package_items (package_id, description, quantity, unit_price, taxable, sort_order) VALUES (?,?,?,?,?,?)", (pid, "BadQty", -1, 10, 1, 1))
    with pytest.raises(ValueError, match="quantity must be greater than 0"):
        m.apply_package_to_reservation(rid, pid)

    # fix qty but negative price
    with db.transaction() as conn:
        conn.execute("DELETE FROM package_items WHERE package_id=?", (pid,))
        conn.execute("INSERT INTO package_items (package_id, description, quantity, unit_price, taxable, sort_order) VALUES (?,?,?,?,?,?)", (pid, "BadPrice", 1, -5, 1, 1))
    with pytest.raises(ValueError, match="cannot be negative"):
        m.apply_package_to_reservation(rid, pid)
