from __future__ import annotations

from datetime import date, timedelta

import pytest

from app_core.services import _monolith as m


def _today():
    return date.today().isoformat()


def _future(days=2):
    return (date.today() + timedelta(days=days)).isoformat()


def test_room_delete_and_block_availability(clean_db):
    room_id = m.add_room("901", "Standard", 100.0, "Clean")
    # block makes room unavailable
    m.create_room_block(room_id, "OOO", "maint", _today(), _future(2), notes="")
    assert m.check_room_availability(room_id, _today(), _future(1)) is False
    # delete room with block/reservation refs? create reservation in another room and ensure delete works on free room
    room2 = m.add_room("902", "Standard", 100.0, "Clean")
    assert m.delete_room(room2) is True
    with pytest.raises(Exception):
        m.delete_room(999999)


def test_night_audit_run_and_list(clean_db):
    run = m.run_night_audit(_today(), notes="test", run_by="tester")
    assert run is not None
    runs = m.list_night_audit_runs(10)
    assert isinstance(runs, list)
    assert len(runs) >= 1


def test_packages_and_reservation_package_listing(clean_db):
    pkgs = m.list_packages()
    assert isinstance(pkgs, list)
    # create reservation then list packages for reservation (empty ok)
    room_id = m.add_room("903", "Standard", 100.0, "Clean")
    rid = m.create_reservation("Pkg Guest", "Booking", room_id, None, 100.0, _today(), _future(2), 0.0)
    rpkgs = m.list_reservation_packages(rid)
    assert isinstance(rpkgs, list)
