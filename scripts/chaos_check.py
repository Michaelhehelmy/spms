#!/usr/bin/env python3
"""Deterministic resilience checks on throwaway copies of the SPMS SQLite DB.

Every check runs against a *copy* in a temporary work directory. The real
``DATA_DIR`` is never written to: the live database is only ever read (and only
when explicitly allowed) through the SQLite backup API.

Checks
------
A. crash mid-write
   A subprocess opens a copy, starts a write transaction and dies with
   ``os._exit`` before COMMIT. Reopening must pass ``PRAGMA integrity_check``,
   the uncommitted row must be gone, and a *committed* row written just before
   the crash must be replayed from the WAL.
B. WAL loss / corruption
   Committed rows are made to live only in the WAL, then the WAL is truncated
   and corrupted. The loss is detected either by the integrity check or by a
   content comparison (SQLite treats a bad WAL tail as end-of-WAL, so tail loss
   is silent data loss by design - the script reports which mechanism fired).
   A corrupted main database file must additionally be flagged by
   ``app_core.doctor.verify_backup_file``.
C. disk full
   A real ``SQLITE_FULL`` (bounded ``max_page_count``) and an injected
   ``OSError(ENOSPC)`` inside ``app_core.db.transaction`` must both roll back and
   leave the database valid.

Usage::

    python scripts/chaos_check.py               # full run (~seconds)
    python scripts/chaos_check.py --quick       # smaller payloads
    python scripts/chaos_check.py --db /path/to/copy.db --workdir /tmp/x --keep

Exit code 0 means every check passed.
"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
SENTINEL_TABLE = "chaos_sentinel"


class CheckFailure(AssertionError):
    """A chaos check found a real resilience problem."""


def _require(condition: object, message: str) -> None:
    if not condition:
        raise CheckFailure(message)


def _resolve(path: object) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _live_paths() -> tuple[Path, Path]:
    """(DATA_DIR, DB_PATH) the *real* app would use, before any override."""
    data_dir = _resolve(os.environ.get("PM_DATA_DIR") or (REPO_ROOT / "data"))
    return data_dir, data_dir / "property_manager.db"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="chaos_check.py",
        description="Deterministic SQLite resilience checks on throwaway DB copies (never the live DB).",
    )
    parser.add_argument("--quick", action="store_true", help="small payloads for a fast local run")
    parser.add_argument("--db", help="source database to copy (default: build a scratch SPMS DB)")
    parser.add_argument("--workdir", help="temp work directory (default: a fresh mkdtemp)")
    parser.add_argument("--keep", action="store_true", help="keep the work directory for inspection")
    parser.add_argument(
        "--allow-live-source",
        action="store_true",
        help="permit --db to point at the live DB; it is still only copied read-only",
    )
    return parser.parse_args(argv)


def _prepare_workdir(args: argparse.Namespace, live_data: Path) -> Path:
    if args.workdir:
        workdir = _resolve(args.workdir)
    else:
        workdir = Path(tempfile.mkdtemp(prefix="spms-chaos-"))
    if workdir == live_data or _is_within(workdir, live_data):
        raise SystemExit(f"refusing to run inside the live DATA_DIR: {workdir}")
    workdir.mkdir(parents=True, exist_ok=True)
    return workdir


def _bootstrap_app(workdir: Path):
    """Point the app at the throwaway workdir *before* importing it."""
    os.environ["PM_DATA_DIR"] = str(workdir)
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from app_core import db, doctor, paths  # noqa: PLC0415 - deliberate post-env import

    return db, doctor, paths


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _probe(db_path: Path, table: str | None = None) -> dict:
    """Open a copy, run integrity_check and (optionally) count rows.

    Uses a read-write connection on purpose: a copy is disposable and WAL
    recovery must be allowed to run before we judge the database.
    """
    out: dict = {"integrity_ok": False, "integrity": "", "rows": None, "error": None}
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        try:
            values = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
            out["integrity"] = "; ".join(values[:5]) or "(no output)"
            out["integrity_ok"] = len(values) == 1 and values[0].strip().lower() == "ok"
        except sqlite3.Error as exc:
            out["integrity"] = f"integrity_check error: {exc}"
        if table:
            try:
                out["rows"] = int(conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(table)}").fetchone()[0])  # nosec B608 - table identifier quoted/escaped from the DB schema; values are bound  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
            except sqlite3.Error as exc:
                out["error"] = f"count error: {exc}"
    except sqlite3.Error as exc:
        out["integrity"] = f"open error: {exc}"
        out["error"] = str(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return out


def _count_marker(db_path: Path, marker: str) -> int:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        row = conn.execute(
            f"SELECT COUNT(*) FROM {_quote_ident(SENTINEL_TABLE)} WHERE marker = ?", (marker,)  # nosec B608 - table identifier quoted/escaped from the DB schema; values are bound
        ).fetchone()
        return int(row[0])
    finally:
        conn.close()


def _fresh_copy(workdir: Path, name: str, master: Path) -> Path:
    target_dir = workdir / name
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "copy.db"
    shutil.copy2(master, target)
    for suffix in ("-wal", "-shm", "-journal"):
        stale = Path(str(target) + suffix)
        if stale.exists():
            stale.unlink()
    return target


def _build_master(db, workdir: Path, source: Path | None, quick: bool) -> Path:
    """Create the pristine DB all checks copy from (inside the workdir)."""
    master = workdir / "master.db"
    if source is not None:
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=10.0)
        try:
            dst = sqlite3.connect(str(master))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    else:
        # PM_DATA_DIR points at the workdir, so migrate() creates the scratch DB there.
        db.migrate()
        db.close()  # checkpoint the WAL so the copy contains the full schema
        shutil.copy2(str(db.DB_PATH), master)
    rows = 20 if quick else 200
    payload = "x" * (400 if quick else 1200)
    conn = sqlite3.connect(str(master))
    try:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {_quote_ident(SENTINEL_TABLE)} "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, marker TEXT NOT NULL)"
        )
        conn.executemany(
            f"INSERT INTO {_quote_ident(SENTINEL_TABLE)} (marker) VALUES (?)",  # nosec B608 - table identifier quoted/escaped from the DB schema; values are bound
            [(f"seed-{i}-{payload}",) for i in range(rows)],
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return master


# ── Check A: crash mid-write ──────────────────────────────────────────────


def check_crash_mid_write(workdir: Path, master: Path, quick: bool) -> str:
    copy = _fresh_copy(workdir, "crash", master)
    before = _probe(copy, SENTINEL_TABLE)["rows"]
    _require(before is not None and before > 0, "sentinel rows missing from the master copy")

    crash_code = f"""
import os, sqlite3
conn = sqlite3.connect({str(copy)!r})
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA synchronous=NORMAL")
conn.execute("BEGIN IMMEDIATE")
conn.execute("INSERT INTO {SENTINEL_TABLE}(marker) VALUES ('crash-uncommitted')")
os._exit(9)  # hard crash: no COMMIT, no close, no cleanup
"""
    proc = subprocess.run([sys.executable, "-c", crash_code], capture_output=True, text=True, timeout=120)
    _require(proc.returncode == 9, f"crash subprocess exited {proc.returncode}: {proc.stderr[-400:]}")
    probed = _probe(copy, SENTINEL_TABLE)
    _require(probed["integrity_ok"], f"reopen after crash is not clean: {probed['integrity']}")
    _require(_count_marker(copy, "crash-uncommitted") == 0, "uncommitted write survived the crash")
    _require(probed["rows"] == before, f"row count changed after crash: {probed['rows']} != {before}")

    commit_code = f"""
import os, sqlite3
conn = sqlite3.connect({str(copy)!r})
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA synchronous=NORMAL")
conn.execute("BEGIN IMMEDIATE")
conn.execute("INSERT INTO {SENTINEL_TABLE}(marker) VALUES ('crash-committed')")
conn.execute("COMMIT")
os._exit(0)  # die before close/checkpoint: the commit lives only in the WAL
"""
    proc = subprocess.run([sys.executable, "-c", commit_code], capture_output=True, text=True, timeout=120)
    _require(proc.returncode == 0, f"commit subprocess exited {proc.returncode}: {proc.stderr[-400:]}")
    probed = _probe(copy, SENTINEL_TABLE)
    _require(probed["integrity_ok"], f"integrity after WAL replay: {probed['integrity']}")
    _require(_count_marker(copy, "crash-committed") == 1, "committed row lost after crash (WAL replay failed)")
    return "uncommitted write rolled back, committed write replayed, integrity ok"


# ── Check B: WAL truncation/corruption ────────────────────────────────────


def _make_wal_snapshot(workdir: Path, master: Path, quick: bool) -> tuple[Path, int]:
    """Copy db+WAL while a writer holds committed-but-uncheckpointed frames."""
    base = workdir / "wal"
    base.mkdir(parents=True, exist_ok=True)
    live = base / "live.db"
    shutil.copy2(master, live)
    conn = sqlite3.connect(str(live))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("CREATE TABLE IF NOT EXISTS chaos_wal (id INTEGER PRIMARY KEY AUTOINCREMENT, marker TEXT NOT NULL)")
        rows = 10 if quick else 50
        conn.execute("BEGIN")
        for i in range(rows):
            conn.execute("INSERT INTO chaos_wal (marker) VALUES (?)", (f"wal-{i}-{'y' * 1200}",))
        conn.execute("COMMIT")
        snapshot = base / "snapshot"
        snapshot.mkdir(exist_ok=True)
        shutil.copy2(live, snapshot / "wal.db")
        shutil.copy2(str(live) + "-wal", snapshot / "wal.db-wal")
    finally:
        conn.close()  # checkpoints the *live* copy, never the snapshot
    return base / "snapshot" / "wal.db", rows


def check_wal_loss(workdir: Path, master: Path, quick: bool, doctor) -> str:
    snapshot, expected = _make_wal_snapshot(workdir, master, quick)
    snapshot_dir = snapshot.parent

    # Sanity: an untouched copy of the snapshot recovers every row.
    intact_dir = snapshot_dir.parent / "intact"
    intact_dir.mkdir(exist_ok=True)
    intact = intact_dir / "wal.db"
    shutil.copy2(snapshot, intact)
    shutil.copy2(str(snapshot) + "-wal", str(intact) + "-wal")
    probed = _probe(intact, "chaos_wal")
    _require(probed["rows"] == expected, f"snapshot does not recover all WAL rows: {probed['rows']} != {expected}")

    # Corrupt/truncate the WAL of a second copy.
    corrupt_dir = snapshot_dir.parent / "corrupt"
    corrupt_dir.mkdir(exist_ok=True)
    corrupt = corrupt_dir / "wal.db"
    shutil.copy2(snapshot, corrupt)
    shutil.copy2(str(snapshot) + "-wal", str(corrupt) + "-wal")
    wal = Path(str(corrupt) + "-wal")
    raw = wal.read_bytes()
    keep = max(32, int(len(raw) * 0.5))
    wal.write_bytes(raw[:keep] + b"\x00" * min(256, len(raw) - keep))
    probed = _probe(corrupt, "chaos_wal")
    lost = expected - int(probed["rows"] or 0)
    detected_by_integrity = not probed["integrity_ok"]
    detected = detected_by_integrity or lost > 0
    _require(
        detected,
        "WAL truncation went completely unnoticed (integrity ok and all rows recovered)",
    )
    mechanism = "integrity_check" if detected_by_integrity else "content comparison"
    note = ""
    if lost > 0 and not detected_by_integrity:
        note = " (integrity_check is blind to WAL tail loss by design - silent data loss)"

    # Main-file corruption must be caught by the app's own doctor verifier.
    corrupt_main = _fresh_copy(workdir, "wal-main-corrupt", master)
    conn = sqlite3.connect(str(corrupt_main))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        row = conn.execute(
            "SELECT rootpage FROM sqlite_master WHERE type='table' AND name=?", (SENTINEL_TABLE,)
        ).fetchone()
        _require(row is not None, "sentinel table missing in master")
        rootpage = int(row[0])
    finally:
        conn.close()
    with open(corrupt_main, "r+b") as fh:
        # Clobber the btree page header of the sentinel table's root page:
        # integrity_check then fails deterministically ("malformed").
        fh.seek((rootpage - 1) * page_size)
        fh.write(b"\xff" * 16)
    verdict = doctor.verify_backup_file(corrupt_main)
    _require(
        verdict.get("ok") is False,
        "doctor.verify_backup_file did not flag a corrupted main database",
    )

    return (
        f"WAL loss detected via {mechanism} ({lost}/{expected} rows lost){note}; "
        "doctor flags main-file corruption"
    )


# ── Check C: disk full ───────────────────────────────────────────────────


def check_disk_full(workdir: Path, master: Path, quick: bool, db, paths) -> str:
    base = workdir / "diskfull"
    base.mkdir(parents=True, exist_ok=True)

    # C1: a real SQLITE_FULL from SQLite itself (bounded page count).
    bounded = base / "bounded.db"
    shutil.copy2(master, bounded)
    conn = sqlite3.connect(str(bounded), timeout=10.0)
    conn.isolation_level = None
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS chaos_full (id INTEGER PRIMARY KEY AUTOINCREMENT, blob BLOB)")
        conn.execute("INSERT INTO chaos_full (blob) VALUES (zeroblob(?))", (50000 if quick else 100000,))
        pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
        before = int(conn.execute("SELECT COUNT(*) FROM chaos_full").fetchone()[0])
        conn.execute(f"PRAGMA max_page_count = {pages}")  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
        full_error = False
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO chaos_full (blob) VALUES (zeroblob(?))", (200000,))
            conn.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            full_error = "full" in str(exc).lower()
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        _require(full_error, "expected SQLITE_FULL from the bounded database")
        _require(
            int(conn.execute("SELECT COUNT(*) FROM chaos_full").fetchone()[0]) == before,
            "SQLITE_FULL left a partial row behind",
        )
    finally:
        conn.close()
    probed = _probe(bounded)
    _require(probed["integrity_ok"], f"integrity after SQLITE_FULL: {probed['integrity']}")

    # C2: ENOSPC injected into os.write() inside app_core.db.transaction().
    txn_copy = base / "txn.db"
    shutil.copy2(master, txn_copy)
    db.close()
    old_db_path = db.DB_PATH
    old_paths_db_path = paths.DB_PATH
    db.DB_PATH = txn_copy
    paths.DB_PATH = txn_copy
    fd = os.open(str(base / "export.bin"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        with mock.patch("os.write", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            try:
                with db.transaction() as tx:
                    tx.execute(f"INSERT INTO {_quote_ident(SENTINEL_TABLE)} (marker) VALUES ('enospc')")  # nosec B608 - table identifier quoted/escaped from the DB schema; values are bound  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
                    os.write(fd, b"export payload that cannot be written")
            except OSError as exc:
                _require(exc.errno == errno.ENOSPC, f"unexpected OSError: {exc!r}")
            else:
                raise CheckFailure("injected ENOSPC did not propagate out of the transaction")
        _require(_count_marker(txn_copy, "enospc") == 0, "ENOSPC transaction was not rolled back")
        probed = _probe(txn_copy)
        _require(probed["integrity_ok"], f"integrity after ENOSPC rollback: {probed['integrity']}")
    finally:
        os.close(fd)
        db.close()
        db.DB_PATH = old_db_path
        paths.DB_PATH = old_paths_db_path
    return "SQLITE_FULL and injected ENOSPC both rolled back; integrity ok"


# ── main ─────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    live_data, live_db = _live_paths()
    source = _resolve(args.db) if args.db else None
    if source is not None:
        if not source.is_file():
            raise SystemExit(f"--db is not a file: {source}")
        if source == live_db or source in {Path(str(live_db) + s) for s in ("-wal", "-shm", "-journal")}:
            if not args.allow_live_source:
                raise SystemExit(
                    f"refusing to run against the live DB path: {source}\n"
                    "Point --db at a copy, or pass --allow-live-source (it is still copied read-only)."
                )
    workdir = _prepare_workdir(args, live_data)
    db, doctor, paths = _bootstrap_app(workdir)
    print(f"chaos_check: workdir={workdir} quick={bool(args.quick)}")
    print(f"chaos_check: live DATA_DIR is untouched ({live_data})")
    master = _build_master(db, workdir, source, bool(args.quick))
    print(f"chaos_check: master copy ready ({master.stat().st_size} bytes)")

    results: list[tuple[str, bool, str]] = []
    checks = (
        ("A crash mid-write", lambda: check_crash_mid_write(workdir, master, bool(args.quick))),
        ("B WAL loss", lambda: check_wal_loss(workdir, master, bool(args.quick), doctor)),
        ("C disk full", lambda: check_disk_full(workdir, master, bool(args.quick), db, paths)),
    )
    failed = 0
    for label, fn in checks:
        try:
            detail = fn()
        except CheckFailure as exc:
            failed += 1
            results.append((label, False, str(exc)))
            print(f"[FAIL] {label}: {exc}")
        except Exception as exc:  # noqa: BLE001 - a check crash is a failure, not a traceback
            failed += 1
            results.append((label, False, f"{type(exc).__name__}: {exc}"))
            print(f"[FAIL] {label}: {type(exc).__name__}: {exc}")
        else:
            results.append((label, True, detail))
            print(f"[PASS] {label}: {detail}")

    if args.keep:
        print(f"chaos_check: workdir kept at {workdir}")
    else:
        shutil.rmtree(workdir, ignore_errors=True)
    passed = len(results) - failed
    print(f"chaos_check: {passed}/{len(results)} checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
