"""Data-safety backup drills: sidecars, corruption, restore, WAL, schema guard.

These extend ``tests/test_backup_safety.py`` / ``tests/test_restore_drill.py``
with end-to-end drills against an isolated, seeded tmp DB:

1. ``doctor.create_backup`` writes verified ``.sha256``/``.meta.json``
   sidecars and ``verify_backup_file`` vouches for the result.
2. A corrupted backup (truncated or byte-flipped) fails verification and
   ``restore_precheck`` refuses it.
3. Restoring a verified backup to a scratch path through the SQLite backup
   API yields an intact DB with identical rows.
4. A committed-but-uncheckpointed WAL row is included by both the backup API
   and the VACUUM INTO fallback.
5. A meta sidecar claiming a newer schema_version is rejected by
   ``restore_precheck``, while an older one stays restorable.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

import app_core.doctor as doctor
import app_core.paths as paths
from app_core import db

# A representative slice of tables; enough to prove row equality without
# dumping the whole seeded database.
_SNAPSHOT_TABLES = ("settings", "rooms", "rate_plans", "guests", "inventory", "products")


def _use_clean_db_as_doctor_source(tmp_path, monkeypatch) -> Path:
    """Point doctor (which reads paths/db module globals) at clean_db's file."""
    src = tmp_path / "test.db"
    monkeypatch.setattr(paths, "DB_PATH", src, raising=False)
    monkeypatch.setattr(db, "DB_PATH", src, raising=False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    return src


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(path: Path, tables=_SNAPSHOT_TABLES) -> dict[str, list[tuple]]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    try:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()] for t in tables}
    finally:
        conn.close()


def _assert_intact(path: Path) -> None:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    try:
        assert [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()] == ["ok"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def _make_backup(tmp_path: Path, name: str = "drill.backup.db") -> Path:
    backup = tmp_path / "backups" / name
    created = doctor.create_backup(backup)
    assert created.get("ok") is True, created
    assert Path(created["backup_path"]) == backup
    return backup


def test_backup_writes_verified_sidecars(clean_db, tmp_path, monkeypatch):
    src = _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = _make_backup(tmp_path)

    sha_path = Path(str(backup) + ".sha256")
    meta_path = Path(str(backup) + ".meta.json")
    assert sha_path.is_file() and meta_path.is_file()

    digest, filename = sha_path.read_text(encoding="utf-8").strip().split()
    assert filename == backup.name
    assert digest == _sha256(backup)

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["app"] == "spms"
    assert meta["sha256"] == digest
    assert meta["size_bytes"] == backup.stat().st_size
    assert meta["schema_version"] == db.SCHEMA_VERSION
    assert meta["source_path"] == src.name

    verified = doctor.verify_backup_file(backup)
    assert verified.get("ok") is True, verified
    assert verified.get("sha256_match") is True
    assert verified.get("sha256") == digest


@pytest.mark.parametrize("corruption", ["truncate", "flip_bytes"])
def test_corrupted_backup_fails_verify_and_restore_precheck(clean_db, tmp_path, monkeypatch, corruption):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = _make_backup(tmp_path, f"corrupt-{corruption}.db")
    assert doctor.verify_backup_file(backup).get("ok") is True

    data = bytearray(backup.read_bytes())
    if corruption == "truncate":
        backup.write_bytes(bytes(data[: max(512, len(data) // 2)]))
    else:
        data[len(data) // 2] ^= 0xFF
        backup.write_bytes(bytes(data))

    verified = doctor.verify_backup_file(backup)
    assert verified.get("ok") is False, verified
    # The sidecar digest no longer matches the mutated file.
    assert verified.get("sha256_match") is False

    precheck = doctor.restore_precheck(backup)
    assert precheck.get("ok") is False, precheck
    assert precheck.get("safe_to_restore") is False


def test_restore_to_scratch_via_backup_api_preserves_rows(clean_db, tmp_path, monkeypatch):
    src = _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    expected = _snapshot(src)
    backup = _make_backup(tmp_path, "restore-src.db")
    assert doctor.restore_precheck(backup).get("safe_to_restore") is True

    scratch = tmp_path / "scratch-restored.db"
    source_conn = sqlite3.connect(str(backup), timeout=10.0)
    try:
        dest_conn = sqlite3.connect(str(scratch), timeout=10.0)
        try:
            source_conn.backup(dest_conn)
        finally:
            dest_conn.close()
    finally:
        source_conn.close()

    _assert_intact(scratch)
    assert _snapshot(scratch) == expected


@pytest.mark.parametrize("force_vacuum_fallback", [False, True], ids=["backup_api", "vacuum_into"])
def test_backup_includes_uncheckpointed_wal_row(clean_db, tmp_path, monkeypatch, force_vacuum_fallback):
    src = _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    raw = sqlite3.connect(str(src), timeout=10.0)
    try:
        assert str(raw.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower() == "wal"
        raw.execute("INSERT INTO settings(key, value) VALUES('wal_drill_sentinel', 'wal-only')")
        raw.commit()
        wal_file = Path(str(src) + "-wal")
        # Connection stays open and no checkpoint is issued: the row lives
        # only in the WAL frames.
        assert wal_file.is_file() and wal_file.stat().st_size > 0

        if force_vacuum_fallback:

            def _fail_backup_api(source, destination):
                raise RuntimeError("backup API unavailable (simulated)")

            monkeypatch.setattr(doctor, "_backup_via_api", _fail_backup_api)

        backup = tmp_path / "backups" / f"wal-{force_vacuum_fallback}.db"
        created = doctor.create_backup(backup)
        assert created.get("ok") is True, created
        if force_vacuum_fallback:
            assert created.get("fallback") == "vacuum_into"

        conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key='wal_drill_sentinel'").fetchone()
        finally:
            conn.close()
        assert row == ("wal-only",)
    finally:
        raw.close()


def test_restore_precheck_schema_version_guard(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = _make_backup(tmp_path, "meta-guard.db")
    meta_path = Path(str(backup) + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["schema_version"] == db.SCHEMA_VERSION

    # Older backup schema is restorable (the app migrates forward).
    meta["schema_version"] = 1
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    older = doctor.restore_precheck(backup)
    assert older.get("schema_version_rejected") is False
    assert older.get("safe_to_restore") is True, older

    # Newer than supported is refused.
    meta["schema_version"] = db.SCHEMA_VERSION + 1
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    newer = doctor.restore_precheck(backup)
    assert newer.get("ok") is False
    assert newer.get("safe_to_restore") is False
    assert newer.get("schema_version_rejected") is True
    assert newer.get("backup_schema_version") == db.SCHEMA_VERSION + 1
    assert newer.get("supported_schema_version") == db.SCHEMA_VERSION
    assert "newer" in str(newer.get("error"))
