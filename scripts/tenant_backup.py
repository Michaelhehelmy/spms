#!/usr/bin/env python3
"""Per-tenant SQLite backup/restore via the sqlite3 online backup API.

Backup creates an online-safe snapshot (``sqlite3`` backup API reads a
consistent page image even while the app is running) at
``<DATA_DIR>/backups/<slug>/backup-<UTC timestamp>.db`` (or under ``--out``)
and verifies it with ``PRAGMA integrity_check`` (+ foreign-key check).

``--all-tenants`` backs up every *active* tenant from the control-DB registry
plus the control DB itself (``local-default``), writing one snapshot per tenant
and a JSON manifest with sha256 digests + per-table row counts (used by
``scripts/restore_drill.py``). It exits non-zero when any tenant fails.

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
  python scripts/tenant_backup.py sunrise-camp --upload --retain 14
  python scripts/tenant_backup.py sunrise-camp --list-storage
  python scripts/tenant_backup.py --all-tenants --upload --retain 14
  python scripts/tenant_backup.py sunrise-camp --restore <DATA_DIR>/backups/sunrise-camp/backup-....db
  python scripts/tenant_backup.py sunrise-camp --restore-from-storage backups/sunrise-camp/backup-....db
"""

from __future__ import annotations

import argparse
import hashlib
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

DEFAULT_SLUG = "local-default"
BACKUP_PREFIX = "backups"
MANIFEST_LATEST_KEY = f"{BACKUP_PREFIX}/manifest-latest.json"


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
    if slug == DEFAULT_SLUG:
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
    # Microseconds keep snapshot names strictly chronological, which matters
    # because retention prunes by name (backup-<ts>.db) within one second.
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _fresh_snapshot_path(out_dir: Path) -> Path:
    candidate = out_dir / f"backup-{_timestamp()}.db"
    counter = 2
    while candidate.exists():
        candidate = out_dir / f"backup-{_timestamp()}-{counter}.db"
        counter += 1
    return candidate


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_row_counts(path: Path) -> dict[str, int] | None:
    """Per-table row counts of a snapshot (manifest input for restore drills)."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    except sqlite3.Error:
        return None
    try:
        names = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        counts: dict[str, int] = {}
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])  # nosec B608 - table identifier quoted/escaped from the DB schema; values are bound  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
        return counts
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _storage_prefix(slug: str) -> str:
    return f"{BACKUP_PREFIX}/{slug}"


def _storage_upload(snapshot: Path, slug: str) -> dict:
    """Upload a verified snapshot + sha256 sidecar to the configured storage backend."""
    from app_core import storage as storage_mod

    backend = storage_mod.get_storage()
    prefix = _storage_prefix(slug)
    key = f"{prefix}/{snapshot.name}"
    digest = _sha256_file(snapshot)
    backend.put_bytes(key, snapshot.read_bytes())
    backend.put_bytes(f"{key}.sha256", f"{digest}  {snapshot.name}\n".encode())
    return {"uploaded": True, "key": key, "sha256": digest, "backend": type(backend).__name__}


def _storage_download(key: str, dest_dir: Path) -> Path:
    """Fetch one backup object (and verify its .sha256 sidecar when present)."""
    from app_core import storage as storage_mod

    backend = storage_mod.get_storage()
    data = backend.get_bytes(key)
    target = dest_dir / Path(key).name
    target.write_bytes(data)
    try:
        sidecar = backend.get_bytes(f"{key}.sha256").decode(errors="replace").split()
        expected = sidecar[0] if sidecar else ""
    except Exception:
        expected = ""
    actual = _sha256_file(target)
    if expected and expected != actual:
        target.unlink(missing_ok=True)
        raise ValueError(f"checksum mismatch for {key}: expected {expected}, got {actual}")
    return target


def _storage_list(slug: str) -> list[str]:
    from app_core import storage as storage_mod

    keys = storage_mod.get_storage().list(_storage_prefix(slug))
    return sorted(k for k in keys if k.endswith(".db"))


def _prune_local(prefix_dir: Path, keep: int) -> list[str]:
    if keep <= 0 or not prefix_dir.is_dir():
        return []
    snapshots = sorted(prefix_dir.glob("backup-*.db"), reverse=True)
    removed = []
    for old in snapshots[keep:]:
        try:
            old.unlink()
            for suffix in (".sha256", ".meta.json"):
                Path(str(old) + suffix).unlink(missing_ok=True)
            removed.append(str(old))
        except OSError:
            continue
    return removed


def _prune_remote(slug: str, keep: int) -> list[str]:
    from app_core import storage as storage_mod

    backend = storage_mod.get_storage()
    keys = _storage_list(slug)
    removed = []
    for key in sorted(keys, reverse=True)[keep:]:
        try:
            backend.delete(key)
            backend.delete(f"{key}.sha256")
            removed.append(key)
        except Exception:
            continue
    return removed


def _registry_rows(control_db: Path) -> list[tuple[str, str]]:
    """(tenant_key, status) rows from the control-DB registry.

    Read directly from the control DB file so the result is independent of
    any tenant context in the caller's process (e.g. ``SPMS_TENANT_ID`` set
    in a cron environment). Raises ``sqlite3.Error`` when the registry is
    unreadable so ``--all-tenants`` can fail loudly instead of backing up
    only the control DB.
    """
    if not control_db.is_file():
        return []
    conn = sqlite3.connect(str(control_db), timeout=10.0)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='saas_tenants' LIMIT 1"
        ).fetchone()
        if not has_table:
            return []
        rows = conn.execute("SELECT tenant_key, status FROM saas_tenants ORDER BY id ASC").fetchall()
        return [(str(r[0] or ""), str(r[1] or "")) for r in rows]
    finally:
        conn.close()


def _backup_one(
    slug: str,
    data_dir: Path,
    out_dir: Path,
    *,
    upload: bool,
    retain: int,
    include_tables: bool = False,
) -> tuple[dict, int]:
    """Back up one tenant DB. Returns (JSON payload, process exit code)."""
    from app_core import tenant as tenant_mod

    payload: dict[str, object] = {"slug": slug}
    if not tenant_mod.is_valid_tenant_slug(slug):
        payload.update(ok=False, error="invalid or reserved tenant slug")
        return payload, 2
    db_path = _tenant_db_path(data_dir, slug)
    payload["db_path"] = str(db_path)
    if not db_path.is_file():
        payload.update(ok=False, error="tenant database not found")
        return payload, 2

    snapshot = _fresh_snapshot_path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        _copy_db(db_path, snapshot)
    except (OSError, sqlite3.Error) as exc:
        try:
            snapshot.unlink()
        except OSError:
            pass
        payload.update(ok=False, error=str(exc))
        return payload, 1

    integrity_ok = _integrity_ok(snapshot)
    payload.update(
        ok=integrity_ok,
        snapshot=str(snapshot),
        bytes=snapshot.stat().st_size if snapshot.exists() else 0,
        integrity_ok=integrity_ok,
    )
    if not integrity_ok:
        payload["error"] = "snapshot failed integrity check"
    try:
        payload["sha256"] = _sha256_file(snapshot)
    except OSError:
        pass
    if include_tables and integrity_ok:
        payload["tables"] = _table_row_counts(snapshot)
    if integrity_ok and upload:
        try:
            payload["remote"] = _storage_upload(snapshot, slug)
        except Exception as exc:
            payload["ok"] = False
            payload["remote_error"] = str(exc)
    if retain > 0:
        payload["pruned_local"] = _prune_local(out_dir, retain)
        if upload:
            try:
                payload["pruned_remote"] = _prune_remote(slug, retain)
            except Exception as exc:
                payload["prune_remote_error"] = str(exc)
    code = 0 if payload.get("ok") else 1
    return payload, code


def _run_all_tenants(args: argparse.Namespace, data_dir: Path) -> int:
    """Back up every active tenant + the control DB, write/upload a manifest."""
    upload = bool(args.upload)
    retain = int(args.retain or 0)
    control_db = data_dir / "property_manager.db"

    registry_error: str | None = None
    rows: list[tuple[str, str]] = []
    try:
        rows = _registry_rows(control_db)
    except sqlite3.Error as exc:
        registry_error = f"tenant registry unreadable: {exc}"

    active: list[str] = []
    skipped: list[dict[str, str]] = []
    for key, status in rows:
        if not key:
            continue
        if str(status).strip().lower() == "active":
            active.append(key)
        else:
            skipped.append({"slug": key, "status": str(status)})

    # The control DB is the default tenant's DB and is always backed up,
    # whether or not the registry lists local-default as active.
    slugs: list[str] = [DEFAULT_SLUG]
    for key in active:
        if key not in slugs:
            slugs.append(key)

    base_out = Path(args.out).expanduser().resolve() if args.out else None
    entries: list[dict] = []
    failed: list[str] = []
    for slug in slugs:
        out_dir = (base_out / slug) if base_out else (data_dir / BACKUP_PREFIX / slug)
        entry, _code = _backup_one(
            slug, data_dir, out_dir, upload=upload, retain=retain, include_tables=True
        )
        entries.append(entry)
        if not entry.get("ok"):
            failed.append(slug)

    stamp = _timestamp()
    manifest_local = data_dir / BACKUP_PREFIX / f"manifest-{stamp}.json"
    manifest_key = f"{BACKUP_PREFIX}/manifest-{stamp}.json"
    manifest: dict[str, object] = {
        "ok": not failed and registry_error is None,
        "mode": "all-tenants",
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "data_dir": str(data_dir),
        "upload": upload,
        "retain": retain,
        "storage_backend": None,
        "tenant_count": len(slugs),
        "skipped_inactive": skipped,
        "registry_error": registry_error,
        "failed": failed,
        "tenants": entries,
        "manifest_path": str(manifest_local),
        "manifest_key": manifest_key if upload else None,
        "manifest_latest_key": MANIFEST_LATEST_KEY if upload else None,
    }

    if upload:
        try:
            from app_core import storage as storage_mod

            backend = storage_mod.get_storage()
            manifest["storage_backend"] = type(backend).__name__
            data = json.dumps(manifest, default=str).encode()
            backend.put_bytes(manifest_key, data)
            backend.put_bytes(MANIFEST_LATEST_KEY, data)
        except Exception as exc:
            manifest["ok"] = False
            manifest["manifest_upload_error"] = str(exc)
            if "manifest" not in manifest["failed"]:
                failed.append("manifest")  # type: ignore[union-attr]
    try:
        manifest_local.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(manifest, indent=2, default=str) + "\n"
        manifest_local.write_text(body, encoding="utf-8")
        # Local "latest" pointer so restore drills can run with
        # --manifest <DATA_DIR>/backups/manifest-latest.json.
        (manifest_local.parent / Path(MANIFEST_LATEST_KEY).name).write_text(body, encoding="utf-8")
    except OSError as exc:
        manifest["ok"] = False
        manifest["manifest_write_error"] = str(exc)

    _emit(manifest)
    return 0 if manifest.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Backup or restore tenant SQLite DBs (online-safe backup; stop-the-world restore).",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "Restore replaces the tenant DB file: stop the app (or pause writes) first.\n"
            "Refuses missing/corrupt snapshots without touching the tenant DB.\n"
            "--all-tenants backs up every active tenant + the control DB and exits\n"
            "non-zero when any of them fails."
        ),
    )
    ap.add_argument("slug", nargs="?", default=None, help="Tenant slug (canonical, e.g. sunrise-camp)")
    ap.add_argument("--out", default=None, help="Backup directory (default: <DATA_DIR>/backups/<slug>/)")
    ap.add_argument(
        "--data-dir", dest="data_dir", default=None, help="DATA_DIR root (default: PM_DATA_DIR / app default)"
    )
    ap.add_argument(
        "--all-tenants",
        dest="all_tenants",
        action="store_true",
        help="Back up every active tenant from the registry + the control DB (writes a manifest)",
    )
    ap.add_argument(
        "--restore",
        dest="restore",
        default=None,
        metavar="SNAPSHOT",
        help="Restore this snapshot file instead of backing up",
    )
    ap.add_argument(
        "--upload",
        action="store_true",
        help="Upload the verified snapshot (+ .sha256) to the configured storage backend",
    )
    ap.add_argument(
        "--restore-from-storage",
        dest="restore_from_storage",
        default=None,
        metavar="KEY",
        help="Download KEY from the storage backend (verifying .sha256) and restore it",
    )
    ap.add_argument("--list-storage", action="store_true", help="List remote snapshots for this tenant and exit")
    ap.add_argument(
        "--retain",
        type=int,
        default=0,
        metavar="N",
        help="Keep only the N newest snapshots locally (and remotely with --upload)",
    )
    args = ap.parse_args(argv)

    slug = str(args.slug or "")

    if args.all_tenants:
        if args.restore or args.restore_from_storage or args.list_storage:
            ap.error("--all-tenants cannot be combined with --restore/--restore-from-storage/--list-storage")
        if slug:
            ap.error("slug is not allowed with --all-tenants")
        return _run_all_tenants(args, _base_data_dir(args))
    if not slug:
        ap.error("slug is required unless --all-tenants is used")

    from app_core import tenant

    def fail(message: str, code: int = 2, **extra: object) -> int:
        payload: dict[str, object] = {"ok": False, "slug": slug, "error": message}
        payload.update(extra)
        _emit(payload)
        return code

    if not tenant.is_valid_tenant_slug(slug):
        return fail("invalid or reserved tenant slug")

    data_dir = _base_data_dir(args)

    if args.list_storage:
        try:
            keys = _storage_list(slug)
        except Exception as exc:
            return fail(f"storage list failed: {exc}", code=1)
        _emit({"ok": True, "slug": slug, "storage_keys": keys, "count": len(keys)})
        return 0

    db_path = _tenant_db_path(data_dir, slug)

    if args.restore_from_storage and not args.restore:
        try:
            download_dir = data_dir / "backups" / slug / "downloads"
            download_dir.mkdir(parents=True, exist_ok=True)
            args.restore = str(_storage_download(str(args.restore_from_storage), download_dir))
        except Exception as exc:
            return fail(f"storage download failed: {exc}", code=1)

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
    out_dir = Path(args.out).expanduser().resolve() if args.out else data_dir / "backups" / slug
    payload, code = _backup_one(slug, data_dir, out_dir, upload=bool(args.upload), retain=int(args.retain or 0))
    _emit(payload)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
