"""P2-1 (database half): reservation room-overlap guard triggers.

Covers the DB-level double-booking guard installed by
``db.ensure_runtime_indexes()``:

- overlapping active INSERTs abort with the exact ``ROOM_OVERLAP`` message
- adjacent ranges are allowed (half-open interval: checkout day is free)
- terminal/inactive statuses never block and are never blocked
- updating the same row (e.g. notes) does not self-conflict
- an UPDATE that moves a row into an overlap aborts
- reactivating a cancelled reservation into an overlap aborts
- pre-existing historical overlaps do not prevent trigger installation
"""

import sqlite3

import pytest

from app_core import db


def _insert_reservation(
    conn,
    *,
    room_id=1,
    check_in="2026-12-01",
    check_out="2026-12-03",
    status="Reserved",
    guest="Test Guest",
    notes="",
):
    cur = conn.execute(
        """INSERT INTO reservations
           (guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date, status, notes)
           VALUES (?, ?, 100.0, ?, ?, ?, ?)""",
        (guest, room_id, check_in, check_out, status, notes),
    )
    return cur.lastrowid


def _rooms(conn, count=2):
    """Return ``count`` room ids, creating extra rooms when the seed has fewer."""
    rows = conn.execute("SELECT id FROM rooms ORDER BY id").fetchall()
    while len(rows) < count:
        n = len(rows) + 1
        conn.execute(
            "INSERT INTO rooms (room_number, room_type, base_price) VALUES (?, 'Standard Room', 100.0)",
            (f"T-{n}",),
        )
        rows = conn.execute("SELECT id FROM rooms ORDER BY id").fetchall()
    return [r["id"] for r in rows[:count]]


def _trigger_names(conn=None):
    conn = conn or db.connect()
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_reservations_room_overlap%'"
    ).fetchall()
    return {r["name"] for r in rows}


def test_overlap_triggers_installed_idempotently(clean_db):
    db.ensure_runtime_indexes()
    db.ensure_runtime_indexes()
    assert _trigger_names() == {
        "trg_reservations_room_overlap_insert",
        "trg_reservations_room_overlap_update",
    }
    # A no-op migrate on a current DB keeps them installed too.
    assert db.migrate() == "current"
    assert len(_trigger_names()) == 2


def test_overlapping_active_insert_aborts_with_room_overlap(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05")
    with pytest.raises(sqlite3.IntegrityError) as excinfo:
        _insert_reservation(conn, room_id=room_id, check_in="2026-12-03", check_out="2026-12-07")
    # Exact contract consumed by the application layer.
    assert str(excinfo.value) == db.ROOM_OVERLAP_MESSAGE == "ROOM_OVERLAP"


def test_full_containment_and_partial_overlaps_abort(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-05", check_out="2026-12-10")
    for ci, co in (
        ("2026-12-01", "2026-12-06"),  # overlaps the start
        ("2026-12-09", "2026-12-12"),  # overlaps the end
        ("2026-12-06", "2026-12-09"),  # fully contained
        ("2026-12-01", "2026-12-31"),  # fully contains
    ):
        with pytest.raises(sqlite3.IntegrityError, match="ROOM_OVERLAP"):
            _insert_reservation(conn, room_id=room_id, check_in=ci, check_out=co)


@pytest.mark.parametrize(
    ("check_in", "check_out"),
    [
        ("2026-12-03", "2026-12-05"),  # check-in on the existing check-out day
        ("2026-11-29", "2026-12-01"),  # check-out on the existing check-in day
    ],
)
def test_adjacent_dates_allowed(clean_db, check_in, check_out):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-03")
    assert _insert_reservation(conn, room_id=room_id, check_in=check_in, check_out=check_out) > 0


def test_same_dates_on_another_room_allowed(clean_db):
    conn = db.connect()
    room_a, room_b = _rooms(conn)
    _insert_reservation(conn, room_id=room_a, check_in="2026-12-01", check_out="2026-12-05")
    assert _insert_reservation(conn, room_id=room_b, check_in="2026-12-01", check_out="2026-12-05") > 0


@pytest.mark.parametrize(
    "status",
    [
        "Cancelled",
        "cancelled",
        "Canceled",
        "No Show",
        "no_show",
        "No-Show",
        "Checked Out",
        "checked_out",
        "checkedout",
    ],
)
def test_terminal_status_overlap_allowed(clean_db, status):
    """An existing terminal reservation never blocks a new active one."""
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05", status=status)
    assert _insert_reservation(conn, room_id=room_id, check_in="2026-12-03", check_out="2026-12-07") > 0


@pytest.mark.parametrize("status", ["Cancelled", "No-Show", "Checked Out"])
def test_new_reservation_in_terminal_status_does_not_block(clean_db, status):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05")
    assert (
        _insert_reservation(conn, room_id=room_id, check_in="2026-12-02", check_out="2026-12-04", status=status) > 0
    )


def test_cancelled_reservation_does_not_block(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05", status="Cancelled")
    rid = _insert_reservation(conn, room_id=room_id, check_in="2026-12-02", check_out="2026-12-04")
    assert rid > 0


def test_update_same_row_does_not_self_conflict(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    rid = _insert_reservation(conn, room_id=room_id)
    conn.execute("UPDATE reservations SET notes='edited', agreed_nightly_rate=120 WHERE id=?", (rid,))
    row = conn.execute("SELECT notes, agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
    assert row["notes"] == "edited"
    assert row["agreed_nightly_rate"] == 120


def test_update_into_overlap_aborts(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-03")
    rid = _insert_reservation(conn, room_id=room_id, check_in="2026-12-05", check_out="2026-12-07")
    with pytest.raises(sqlite3.IntegrityError, match="ROOM_OVERLAP"):
        conn.execute("UPDATE reservations SET check_in_date='2026-12-02' WHERE id=?", (rid,))


def test_reactivating_cancelled_reservation_into_overlap_aborts(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05")
    rid = _insert_reservation(conn, room_id=room_id, check_in="2026-12-03", check_out="2026-12-07", status="Cancelled")
    with pytest.raises(sqlite3.IntegrityError, match="ROOM_OVERLAP"):
        conn.execute("UPDATE reservations SET status='Reserved' WHERE id=?", (rid,))


def test_empty_dates_skip_guard(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05")
    assert _insert_reservation(conn, room_id=room_id, check_in="", check_out="") > 0


def test_existing_historical_overlaps_do_not_block_installation(clean_db):
    conn = db.connect()
    room_id = _rooms(conn)[0]
    conn.execute("DROP TRIGGER IF EXISTS trg_reservations_room_overlap_insert")
    conn.execute("DROP TRIGGER IF EXISTS trg_reservations_room_overlap_update")
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-01", check_out="2026-12-05")
    _insert_reservation(conn, room_id=room_id, check_in="2026-12-02", check_out="2026-12-04")
    db.ensure_runtime_indexes()  # must not fail on legacy overlapping rows
    assert len(_trigger_names(conn)) == 2
    # Historical rows are untouched...
    assert conn.execute("SELECT COUNT(*) FROM reservations WHERE room_id=?", (room_id,)).fetchone()[0] == 2
    # ...but future writes are guarded.
    with pytest.raises(sqlite3.IntegrityError, match="ROOM_OVERLAP"):
        _insert_reservation(conn, room_id=room_id, check_in="2026-12-03", check_out="2026-12-06")
