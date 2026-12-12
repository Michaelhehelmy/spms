#!/usr/bin/env python3
"""Per-tenant SQLite backup/restore via the sqlite3 online backup API.

Backup creates an online-safe snapshot (``sqlite3`` backup API reads a
consistent page image even while the app is running) at
``<DATA_DIR>/backups/<slug>/backup-<UTC timestamp>.db`` (or under ``--out``)
and verifies it with ``PRAGMA integrity_check`` (+ foreign-key check).

Restore is STOP-THE-WORLD: copy the snapshot back over the tenant DB through
the backup API into a temp file, verify it, then ``os.replace`` it into place.
The app should be stopped (or writes paused) first — restoring under a running
single-worker SQLite app can lose writes that land between the copy and the
replace, and stale ``-wal``/``-shm`` sidecars are removed after a successful
restore for the same reason. Refuses (exit 2, tenant DB untouched) when the
snapshot is missing or fails its integrity check.

Prints exactly one JSON object to stdout.

Examples:
  python scripts/tenant_backup.py sunrise-camp
  python scripts/tenant_backup.py sunrise-camp --out /var/backups/spms
  python scripts/tenant_backup.py sunrise-camp --restore <DATA_DIR>/backups/sunrise-camp/backup-....db
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _emit(payload: dict) -> None:
    print(json.dumps(payload))


def _base_data_dir(args: argparse.Namespace) -> Path:
    """DATA_DIR root from --data-dir, else PM_DATA_DIR, else app_core's default."""
    if args.data_dir:
        return Path(args.data_dir).expanduser().resolve()
    env = str(os.environ.get("PM_DATA_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    from app_core import paths

    return Path(paths.DATA_DIR)


def _tenant_db_path(data_dir: Path, slug: str) -> Path:
    """Host tenant DB path: tenants/<slug>/property_manager.db (default tenant: DATA_DIR root)."""
    if slug == "local-default":
        return data_dir / "property_manager.db"
    return data_dir / "tenants" / slug / "property_manager.db"


def _integrity_ok(path: Path) -> bool:
    """True when the file is a non-empty SQLite DB passing integrity/FK checks with tables."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        conn = sqlite3.connect(str(path))
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            if len(rows) != 1 or str(rows[0][0]).strip().lower() != "ok":
                return False
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                return False
            count = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()
            return bool(count and int(count[0]) >= 1)
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _copy_db(src_path: Path, dst_path: Path) -> None:
    """Online-safe copy via the sqlite3 backup API (src -> dst)."""
    src = sqlite3.connect(str(src_path))
    try:
        dst = sqlite3.connect(str(dst_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _fresh_snapshot_path(out_dir: Path) -> Path:
    candidate = out_dir / f"backup-{_timestamp()}.db"
    counter = 2
    while candidate.exists():
        candidate = out_dir / f"backup-{_timestamp()}-{counter}.db"
        counter += 1
    return candidate


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Backup or restore one tenant's SQLite DB (online-safe backup; stop-the-world restore).",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "Restore replaces the tenant DB file: stop the app (or pause writes) first.\n"
            "Refuses missing/corrupt snapshots without touching the tenant DB."
        ),
    )
    ap.add_argument("slug", help="Tenant slug (canonical, e.g. sunrise-camp)")
    ap.add_argument("--out", default=None, help="Backup directory (default: <DATA_DIR>/backups/<slug>/)")
    ap.add_argument(
        "--data-dir", dest="data_dir", default=None, help="DATA_DIR root (default: PM_DATA_DIR / app default)"
    )
    ap.add_argument(
        "--restore",
        dest="restore",
        default=None,
        metavar="SNAPSHOT",
        help="Restore this snapshot file instead of backing up",
    )
    args = ap.parse_args(argv)

    slug = str(args.slug or "")

    from app_core import tenant

    def fail(message: str, code: int = 2, **extra: object) -> int:
        payload: dict[str, object] = {"ok": False, "slug": slug, "error": message}
        payload.update(extra)
        _emit(payload)
        return code

    if not tenant.is_valid_tenant_slug(slug):
        return fail("invalid or reserved tenant slug")

    data_dir = _base_data_dir(args)
    db_path = _tenant_db_path(data_dir, slug)

    # ── Restore ──────────────────────────────────────────────────────────
    if args.restore:
        snapshot = Path(args.restore).expanduser().resolve()
        if not snapshot.is_file():
            return fail("snapshot not found", snapshot=str(snapshot), db_path=str(db_path))
        if not _integrity_ok(snapshot):
            return fail(
                "snapshot failed integrity check; refusing to restore",
                snapshot=str(snapshot),
                db_path=str(db_path),
                integrity_ok=False,
            )
        tmp_path: Path | None = None
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{db_path.name}.restore-", suffix=".tmp", dir=str(db_path.parent))
            os.close(fd)
            tmp_path = Path(tmp_name)
            _copy_db(snapshot, tmp_path)
            if not _integrity_ok(tmp_path):
                return fail(
                    "restored copy failed integrity check; refusing to replace tenant DB",
                    snapshot=str(snapshot),
                    db_path=str(db_path),
                    integrity_ok=False,
                )
            os.replace(tmp_path, db_path)
            tmp_path = None
            # The app is expected stopped; drop stale sidecars so the new file
            # is never replayed against an old WAL.
            for suffix in ("-wal", "-shm", "-journal"):
                try:
                    Path(str(db_path) + suffix).unlink()
                except OSError:
                    pass
        except OSError as exc:
            return fail(str(exc), code=1, snapshot=str(snapshot), db_path=str(db_path))
        except sqlite3.Error as exc:
            return fail(str(exc), code=1, snapshot=str(snapshot), db_path=str(db_path))
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        _emit(
            {
                "ok": True,
                "slug": slug,
                "snapshot": str(snapshot),
                "db_path": str(db_path),
                "bytes": db_path.stat().st_size if db_path.exists() else 0,
                "integrity_ok": True,
                "restored": True,
            }
        )
        return 0

    # ── Backup ───────────────────────────────────────────────────────────
    if not db_path.is_file():
        return fail("tenant database not found", db_path=str(db_path))

    out_dir = Path(args.out).expanduser().resolve() if args.out else data_dir / "backups" / slug
    snapshot = _fresh_snapshot_path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        _copy_db(db_path, snapshot)
    except (OSError, sqlite3.Error) as exc:
        try:
            snapshot.unlink()
        except OSError:
            pass
        return fail(str(exc), code=1, db_path=str(db_path))

    integrity_ok = _integrity_ok(snapshot)
    _emit(
        {
            "ok": integrity_ok,
            "slug": slug,
            "snapshot": str(snapshot),
            "bytes": snapshot.stat().st_size if snapshot.exists() else 0,
            "integrity_ok": integrity_ok,
        }
    )
    return 0 if integrity_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
