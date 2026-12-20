"""P1 data-integrity regressions: backup never clobbers the live DB (P1-4)
and demo reset is WAL-safe/durable (P1-3)."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import types
from pathlib import Path

import pytest

import app_core
import app_core.doctor as doctor
import app_core.paths as paths
from app_core import db, demo, mode


# ---------------------------------------------------------------------------
# P1-4: backup must never clobber the live DB
# ---------------------------------------------------------------------------


def test_create_backup_refuses_source_path(clean_db, tmp_path):
    src = Path(db.DB_PATH)
    result = doctor.create_backup(src)
    assert result.get("ok") is False
    assert "refus" in str(result.get("error", "")).lower()
    assert result.get("backup_path") == str(src)
    # The live DB is untouched.
    assert src.exists()


def test_create_backup_refuses_hardlink_alias_of_source(clean_db, tmp_path):
    src = Path(db.DB_PATH)
    alias = tmp_path / "hardlink-alias.db"
    os.link(src, alias)
    try:
        result = doctor.create_backup(alias)
    finally:
        alias.unlink(missing_ok=True)
    assert result.get("ok") is False
    assert "refus" in str(result.get("error", "")).lower()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_create_backup_refuses_sqlite_sidecar_destination(clean_db, suffix):
    src = Path(db.DB_PATH)
    result = doctor.create_backup(str(src) + suffix)
    assert result.get("ok") is False
    assert "refus" in str(result.get("error", "")).lower()


def test_create_backup_passes_integrity_check(clean_db, tmp_path):
    src = Path(db.DB_PATH)
    src_inode = src.stat().st_ino
    dst = tmp_path / "verified-backup.db"

    result = doctor.create_backup(dst)

    assert result.get("ok") is True, result
    verified = result.get("verified") or {}
    assert verified.get("ok") is True, verified
    assert (verified.get("integrity") or {}).get("sqlite", {}).get("integrity_check") == ["ok"]

    check = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()
    # Backing up never replaces/re-creates the live DB inode.
    assert src.exists()
    assert src.stat().st_ino == src_inode


def test_vacuum_fallback_writes_temp_file_then_renames(clean_db, tmp_path, monkeypatch):
    src = Path(db.DB_PATH)
    dst = tmp_path / "fallback-backup.db"

    def _fail_backup_api(src_path, dst_path):
        raise RuntimeError("backup API unavailable (simulated)")

    monkeypatch.setattr(doctor, "_backup_via_api", _fail_backup_api)

    replacements: list[tuple[Path, Path]] = []
    real_replace = Path.replace

    def _spy_replace(self, target):
        replacements.append((Path(self), Path(target)))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _spy_replace)

    result = doctor.create_backup(dst)

    assert result.get("ok") is True, result
    assert result.get("fallback") == "vacuum_into"
    assert replacements, "expected the fallback to rename a temp file onto dst"
    assert all(str(replaced_from).endswith(".tmp-vacuum") for replaced_from, _ in replacements)
    assert all(Path(target) == dst for _, target in replacements)
    assert all(Path(target).resolve() != src.resolve() for _, target in replacements)
    assert not Path(str(dst) + ".tmp-vacuum").exists()


def test_vacuum_fallback_refuses_source_and_sidecar(clean_db):
    src = Path(db.DB_PATH)
    with pytest.raises(ValueError):
        doctor._vacuum_into_backup(src, src)
    with pytest.raises(ValueError):
        doctor._vacuum_into_backup(src, Path(str(src) + "-wal"))


# ---------------------------------------------------------------------------
# P1-3: safe demo reset (WAL checkpoint, sidecar cleanup, fsync)
# ---------------------------------------------------------------------------


def _setup_demo_paths(monkeypatch, tmp_path) -> tuple[Path, Path]:
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "app.db"
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", db_path)
    monkeypatch.setattr(paths, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    return data_dir, db_path


def _make_seed(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE seed_data(x INTEGER)")
        conn.execute("INSERT INTO seed_data VALUES (42)")
        conn.commit()
    finally:
        conn.close()
    return path


def test_demo_reset_leaves_no_wal_shm_and_db_consistent(monkeypatch, tmp_path):
    _data_dir, db_path = _setup_demo_paths(monkeypatch, tmp_path)
    seed = _make_seed(tmp_path / "seed.db")

    # Live DB in WAL mode with committed frames still in the WAL. Snapshot the
    # three files while the connection is open, then restore them after close:
    # this reproduces the stale-WAL state that must not be replayed over the seed.
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE live_only(x INTEGER)")
        conn.execute("INSERT INTO live_only VALUES (7)")
        conn.commit()
        wal = Path(str(db_path) + "-wal")
        shm = Path(str(db_path) + "-shm")
        assert wal.is_file() and wal.stat().st_size > 0
        snapshots = {}
        for p in (db_path, wal, shm):
            if p.exists():
                snap = tmp_path / ("snapshot-" + p.name)
                shutil.copy2(p, snap)
                snapshots[p] = snap
    finally:
        conn.close()
    for original, snap in snapshots.items():
        shutil.copy2(snap, original)
    assert wal.is_file() and wal.stat().st_size > 0

    result = demo.reset_demo_db(seed)

    assert result.get("ok") is True, result
    assert not wal.exists(), "orphan -wal left after demo reset"
    assert not shm.exists(), "orphan -shm left after demo reset"

    check = sqlite3.connect(str(db_path))
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert check.execute("SELECT x FROM seed_data").fetchone()[0] == 42
        tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "live_only" not in tables  # stale WAL was not replayed over the seed
    finally:
        check.close()


def test_demo_reset_refuses_path_outside_data_dir(monkeypatch, tmp_path):
    _setup_demo_paths(monkeypatch, tmp_path)
    seed = _make_seed(tmp_path / "seed.db")
    outside = tmp_path / "outside" / "app.db"
    monkeypatch.setattr(paths, "DB_PATH", outside)
    with pytest.raises(PermissionError):
        demo.reset_demo_db(seed)
    assert not outside.exists()


def test_demo_reset_refuses_seed_equal_to_db(monkeypatch, tmp_path):
    _data_dir, db_path = _setup_demo_paths(monkeypatch, tmp_path)
    _make_seed(db_path)
    before = db_path.read_bytes()
    with pytest.raises(ValueError):
        demo.reset_demo_db(db_path)
    assert db_path.read_bytes() == before


def test_demo_reset_sweeps_cached_connections_without_close_helper(monkeypatch, tmp_path):
    _data_dir, db_path = _setup_demo_paths(monkeypatch, tmp_path)
    seed = _make_seed(tmp_path / "seed.db")
    db_path.write_bytes(seed.read_bytes())

    closed: list[str] = []

    class FakeConn:
        def __init__(self, name: str):
            self.name = name

        def close(self):
            closed.append(self.name)

    fake_db = types.ModuleType("app_core.db")
    fake_db._conns = {("1", "x"): FakeConn("thread-1"), ("2", "x"): FakeConn("thread-2")}
    fake_db._conn = FakeConn("legacy")
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db)
    monkeypatch.setattr(app_core, "db", fake_db, raising=False)

    result = demo.reset_demo_db(seed)

    assert result.get("ok") is True, result
    assert set(closed) == {"thread-1", "thread-2"}
    assert fake_db._conn is None
