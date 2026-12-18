"""Phase 0 data-safety backup tests: VACUUM INTO fallback, sha256/meta sidecars,
newer-schema restore rejection, and the never-raises pre-migration snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import app_core.doctor as doctor
import app_core.paths as paths
from app_core import db


def _use_clean_db_as_doctor_source(tmp_path, monkeypatch):
    # clean_db creates <tmp>/test.db; doctor defaults to property_manager.db.
    src = tmp_path / "test.db"
    monkeypatch.setattr(paths, "DB_PATH", src, raising=False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    return src


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sidecar(digest_path: Path) -> tuple[str, str]:
    tokens = digest_path.read_text(encoding="utf-8").strip().split()
    assert len(tokens) == 2
    return tokens[0], tokens[1]


def test_backup_writes_sha256_and_meta_sidecars(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = tmp_path / "my-backup.db"
    created = doctor.create_backup(backup)
    assert created.get("ok") is True, created
    assert backup.exists()

    sha_path = Path(str(backup) + ".sha256")
    meta_path = Path(str(backup) + ".meta.json")
    assert sha_path.is_file()
    assert meta_path.is_file()

    digest, filename = _sidecar(sha_path)
    assert filename == backup.name
    # sha256sum-compatible: exactly "<hex><two spaces><filename>".
    assert sha_path.read_text(encoding="utf-8") == f"{digest}  {backup.name}\n"
    assert digest == _sha256(backup)

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["app"] == "spms"
    assert meta["sha256"] == digest
    assert meta["size_bytes"] == backup.stat().st_size
    source_user_version = sqlite3.connect(str(paths.DB_PATH)).execute("PRAGMA user_version").fetchone()[0]
    assert meta["schema_version"] == source_user_version == db.SCHEMA_VERSION
    assert meta["source_path"] == Path(paths.DB_PATH).name
    timestamp = datetime.fromisoformat(str(meta["timestamp"]).replace("Z", "+00:00"))
    assert timestamp.tzinfo is not None

    verified = doctor.verify_backup_file(backup)
    assert verified.get("ok") is True, verified
    assert verified.get("sha256_match") is True
    assert verified.get("sha256") == digest
    assert created.get("verified", {}).get("sha256_match") is True

    # No sidecars next to the live DB: match is reported as None, verify still works.
    source_verified = doctor.verify_backup_file(Path(paths.DB_PATH))
    assert source_verified.get("sha256_match") is None


def test_tampered_backup_reports_sha_mismatch(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = tmp_path / "tampered.db"
    created = doctor.create_backup(backup)
    assert created.get("ok") is True, created

    with backup.open("ab") as fh:
        fh.write(b"tampered-bytes")

    verified = doctor.verify_backup_file(backup)
    assert verified.get("sha256_match") is False
    assert verified.get("sha256_mismatch") is True
    assert verified.get("ok") is False


def test_vacuum_fallback_captures_uncheckpointed_wal_rows(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    # Dedicated WAL connection on the doctor-canonical source path; keep it
    # open (no checkpoint) so the row lives only in the WAL frames.
    src = Path(paths.DB_PATH)
    conn = sqlite3.connect(str(src), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS wal_marker(note TEXT)")
    conn.execute("INSERT INTO wal_marker(note) VALUES (?)", ("wal-row-123",))
    conn.commit()
    wal_path = Path(str(src) + "-wal")
    assert wal_path.is_file() and wal_path.stat().st_size > 0, wal_path

    # sqlite3.Connection.backup cannot be monkeypatched (immutable type), so
    # simulate backup-API failure at doctor's internal call site.
    def _fail_backup_api(src, dst):
        raise RuntimeError("backup API unavailable (simulated)")

    monkeypatch.setattr(doctor, "_backup_via_api", _fail_backup_api)

    backup = tmp_path / "wal-backup.db"
    created = doctor.create_backup(backup)
    assert created.get("ok") is True, created
    assert created.get("fallback") == "vacuum_into"

    check = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        notes = [row[0] for row in check.execute("SELECT note FROM wal_marker").fetchall()]
    finally:
        check.close()
    conn.close()
    assert notes == ["wal-row-123"]

    verified = doctor.verify_backup_file(backup)
    assert verified.get("ok") is True, verified
    assert verified.get("sha256_match") is True
    assert Path(str(backup) + ".sha256").is_file()
    assert Path(str(backup) + ".meta.json").is_file()


def test_restore_precheck_rejects_newer_schema_sidecar(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    backup = tmp_path / "precheck.db"
    created = doctor.create_backup(backup)
    assert created.get("ok") is True, created

    ok_precheck = doctor.restore_precheck(backup)
    assert ok_precheck.get("ok") is True, ok_precheck
    assert ok_precheck.get("safe_to_restore") is True
    assert ok_precheck.get("schema_version_rejected") is False

    meta_path = Path(str(backup) + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["schema_version"] = db.SCHEMA_VERSION + 1
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    rejected = doctor.restore_precheck(backup)
    assert rejected.get("ok") is False
    assert rejected.get("safe_to_restore") is False
    assert rejected.get("schema_version_rejected") is True
    assert rejected.get("backup_schema_version") == db.SCHEMA_VERSION + 1
    assert rejected.get("supported_schema_version") == db.SCHEMA_VERSION
    assert "newer" in str(rejected.get("error"))


def test_pre_migration_snapshot_ok_and_never_raises(clean_db, tmp_path, monkeypatch):
    _use_clean_db_as_doctor_source(tmp_path, monkeypatch)
    dest_dir = tmp_path / "pre-migration"
    snap = doctor.pre_migration_snapshot(dest_dir)
    assert snap.get("ok") is True, snap
    assert snap.get("error") is None
    snapshot_path = Path(str(snap.get("path")))
    assert snapshot_path.is_file()
    assert snapshot_path.parent == dest_dir
    assert Path(str(snapshot_path) + ".sha256").is_file()
    assert Path(str(snapshot_path) + ".meta.json").is_file()
    assert doctor.verify_backup_file(snapshot_path).get("sha256_match") is True

    # Bad destination (an existing file where a directory is required): no raise.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    bad_dest = doctor.pre_migration_snapshot(blocker)
    assert bad_dest.get("ok") is False
    assert bad_dest.get("error")

    # Missing source DB: still no raise.
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "missing-source.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "missing-source.db")
    missing = doctor.pre_migration_snapshot(dest_dir)
    assert missing.get("ok") is False
    assert missing.get("error")
