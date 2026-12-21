"""Backup/restore drill as unit tests (issue #150, Phase 6.3).

Canonical restore path (inspected ``src/app_core/doctor.py``): there is NO
``doctor.restore()`` function. Restore is deliberately manual/offline, per
``doctor._backup_restore_guidance()["restore"]["steps"]``:

1. Stop web/app processes (run web with ``--workers 1``).
2. Create a fresh safety backup of current runtime data if available.
3. Run restore precheck: ``python3 scripts/backup_runtime.py``
   ``--restore-precheck <backup.db>`` (``doctor.restore_precheck`` ->
   ``commands.execute_action("verify_backup", ...)``; read-only).
4. Copy the verified backup over the target DB path (keep
   ``exports/`` and ``invoices/`` alongside).
5. Restart app; it runs safe/idempotent migrations if needed.
6. Verify with ``python3 -m app_core.doctor --json``.

Backup creation IS programmatic: ``doctor.create_backup()`` uses the SQLite
online backup API (consistent even in WAL mode) and verifies the result via
``doctor.verify_backup_file()``.

This drill therefore executes the canonical sequence in miniature:
seed -> ``create_backup`` -> ``verify_backup_file``/``restore_precheck``
-> corrupt copy must fail verification/precheck -> mutate live DB ->
manual restore (stop = ``db.close()``, precheck, drop stale ``-wal``/``-shm``
sidecars, ``shutil.copy2`` backup over target, reopen) -> integrity +
row counts/values match the pre-backup snapshot.
"""

import shutil
import sqlite3
from pathlib import Path

import pytest

from app_core import db, doctor, paths, services

_TABLES = ("settings", "rooms", "guests", "reservations")


@pytest.fixture
def drill_db(tmp_path, monkeypatch):
    """Isolated tmp data dir with a fresh, fully migrated DB (app stopped)."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    data_dir = tmp_path / "data"
    db_path = data_dir / "property_manager.db"
    monkeypatch.setattr(paths, "DATA_DIR", data_dir, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", db_path, raising=False)
    monkeypatch.setattr(paths, "EXPORT_DIR", data_dir / "exports", raising=False)
    monkeypatch.setattr(paths, "INVOICE_DIR", data_dir / "invoices", raising=False)
    monkeypatch.setattr(db, "DB_PATH", db_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    services.init_db()
    yield db_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _seed() -> None:
    conn = db.connect()
    conn.execute("INSERT INTO settings(key, value) VALUES('drill_key', 'drill_value')")
    conn.execute(
        "INSERT INTO rooms(room_number, room_type, base_price, housekeeping_status)"
        " VALUES('DRILL-1', 'Double', 120.0, 'Clean')"
    )
    room_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO guests(canonical_name, phone, email, notes)"
        " VALUES('Drill Guest', '555-0100', 'guest@example.com', 'drill row')"
    )
    guest_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations(guest_id, guest_name, room_id, agreed_nightly_rate,"
        " check_in_date, check_out_date, status)"
        " VALUES(?, 'Drill Guest', ?, 120.0, '2026-12-10', '2026-12-12', 'Reserved')",
        (guest_id, room_id),
    )
    conn.commit()


def _snapshot(db_file: Path) -> dict:
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _TABLES
        }
        settings = {
            r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings").fetchall()
        }
        rooms = [
            r[0]
            for r in conn.execute(
                "SELECT room_number FROM rooms ORDER BY room_number"
            ).fetchall()
        ]
        guests = [
            r[0]
            for r in conn.execute(
                "SELECT canonical_name FROM guests ORDER BY canonical_name"
            ).fetchall()
        ]
        reservations = [
            r[0]
            for r in conn.execute(
                "SELECT guest_name FROM reservations ORDER BY id"
            ).fetchall()
        ]
        return {
            "counts": counts,
            "settings": settings,
            "rooms": rooms,
            "guests": guests,
            "reservations": reservations,
        }
    finally:
        conn.close()


def _mutate_live(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file), timeout=10.0)
    try:
        conn.execute("DELETE FROM reservations WHERE guest_name = 'Drill Guest'")
        conn.execute("DELETE FROM guests WHERE canonical_name = 'Drill Guest'")
        conn.execute("DELETE FROM settings WHERE key = 'drill_key'")
        conn.execute("UPDATE rooms SET room_number = 'MUTATED-9' WHERE room_number = 'DRILL-1'")
        conn.commit()
    finally:
        conn.close()


def _corrupt_copy(src: Path, dst: Path) -> None:
    shutil.copy2(src, dst)
    data = bytearray(dst.read_bytes())
    assert len(data) > 16
    # Break the "SQLite format 3\0" magic so every read fails as not-a-database.
    data[:16] = b"corrupt-header!!"
    dst.write_bytes(bytes(data))


def _manual_restore(backup: Path, target: Path) -> None:
    """Canonical manual restore (doctor guidance steps 1-5, in-process).

    The caller must already have confirmed ``restore_precheck`` passes and
    closed app connections (app stopped). Stale WAL/SHM sidecars are removed
    so a pre-restore WAL can never be replayed onto the restored file.
    """
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    shutil.copy2(backup, target)


def test_backup_mutate_restore_drill_roundtrip(drill_db, tmp_path):
    _seed()
    before = _snapshot(drill_db)
    assert before["settings"]["drill_key"] == "drill_value"
    assert before["counts"]["guests"] >= 1

    # App stopped, then backup via the canonical online-backup path.
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "backups" / "drill.backup.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created
    assert Path(created["backup_path"]) == backup
    assert _snapshot(backup) == before

    precheck = doctor.restore_precheck(backup)
    assert precheck["ok"] is True, precheck
    assert precheck["safe_to_restore"] is True
    assert precheck["backup"]["ok"] is True

    # A damaged candidate must fail verification and precheck.
    corrupt = tmp_path / "corrupt.db"
    _corrupt_copy(backup, corrupt)
    bad_verify = doctor.verify_backup_file(corrupt)
    assert bad_verify["ok"] is False
    bad_precheck = doctor.restore_precheck(corrupt)
    assert bad_precheck["safe_to_restore"] is False
    assert bad_precheck["ok"] is False

    # Mutate the live DB: seeded rows deleted/renamed.
    _mutate_live(drill_db)
    mutated = _snapshot(drill_db)
    assert mutated != before
    assert "drill_key" not in mutated["settings"]
    assert "DRILL-1" not in mutated["rooms"]
    assert "Drill Guest" not in mutated["guests"]
    assert mutated["counts"]["guests"] == before["counts"]["guests"] - 1

    # Canonical manual restore, then integrity + data must match snapshot.
    _manual_restore(backup, drill_db)
    assert _snapshot(drill_db) == before
    verified = doctor.verify_backup_file(drill_db)
    assert verified["ok"] is True, verified


def test_restore_precheck_rejects_corrupt_backup(drill_db, tmp_path):
    _seed()
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "good.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created

    corrupt = tmp_path / "corrupt.db"
    _corrupt_copy(backup, corrupt)
    assert doctor.verify_backup_file(corrupt)["ok"] is False
    precheck = doctor.restore_precheck(corrupt)
    assert precheck["safe_to_restore"] is False
    assert precheck["ok"] is False


def test_wal_uncheckpointed_write_included_in_backup(drill_db, tmp_path):
    """WAL mode: a committed-but-uncheckpointed row survives online backup."""
    _seed()
    raw = sqlite3.connect(str(drill_db), timeout=10.0)
    raw.row_factory = sqlite3.Row
    wal_file = Path(str(drill_db) + "-wal")
    try:
        mode = raw.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        assert str(mode).lower() == "wal"
        raw.execute(
            "INSERT INTO settings(key, value) VALUES('wal_sentinel', 'wal-value')"
        )
        raw.commit()
        # Connection stays open and no wal_checkpoint is issued: the row
        # lives only in the WAL until the last connection closes.
        assert wal_file.exists()

        backup = tmp_path / "wal.backup.db"
        created = doctor.create_backup(backup)
        assert created["ok"] is True, created
        snap = _snapshot(backup)
        assert snap["settings"]["wal_sentinel"] == "wal-value"
        assert snap["settings"]["drill_key"] == "drill_value"
    finally:
        raw.close()


def test_restore_preserves_exports_and_invoices(drill_db, tmp_path):
    """Restore replaces only the DB file; exports/invoices stay intact."""
    _seed()
    before = _snapshot(drill_db)
    export_file = drill_db.parent / "exports" / "drill-export.txt"
    invoice_file = drill_db.parent / "invoices" / "drill-invoice.txt"
    export_file.parent.mkdir(parents=True, exist_ok=True)
    invoice_file.parent.mkdir(parents=True, exist_ok=True)
    export_file.write_text("keep-export", encoding="utf-8")
    invoice_file.write_text("keep-invoice", encoding="utf-8")

    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "sidecars.backup.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created
    assert doctor.restore_precheck(backup)["safe_to_restore"] is True

    _mutate_live(drill_db)
    _manual_restore(backup, drill_db)

    assert _snapshot(drill_db) == before
    assert export_file.read_text(encoding="utf-8") == "keep-export"
    assert invoice_file.read_text(encoding="utf-8") == "keep-invoice"
