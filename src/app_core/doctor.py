"""Operational health/doctor checks for SPMS.

Provides a read-only snapshot of runtime paths, DB/schema/integrity status,
data directories, update/config/printer readiness, and backup/restore guidance.
Safe to run as: `python -m app_core.doctor`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import db, paths

_EXPECTED_TABLES = [
    "settings",
    "rooms",
    "rate_plans",
    "guests",
    "reservations",
    "inventory",
    "inventory_batches",
    "inventory_logs",
    "recipe_components",
    "meals",
    "meal_ingredients",
    "activities",
    "pos_tabs",
    "expense_categories",
    "operational_expenses",
    "payments",
    "general_ledger",
    "audit_log",
    "app_metadata",
    "assistant_feedback",
    "revenue_entries",
    "commission_invoices",
    "payouts",
    "tenant_payment_settings",
    "tenant_payout_settings",
    "tenant_subscriptions",
]


def _exists_info(p: Path) -> dict[str, Any]:
    try:
        return {
            "path": str(p),
            "exists": p.exists(),
            "is_dir": p.is_dir() if p.exists() else False,
            "is_file": p.is_file() if p.exists() else False,
            "writable": os.access(str(p), os.W_OK) if p.exists() else os.access(str(p.parent), os.W_OK),
        }
    except Exception as e:
        return {"path": str(p), "exists": False, "error": str(e)}


def _db_integrity_summary(conn: sqlite3.Connection, *, max_details: int = 10) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "integrity_check": None, "foreign_key_violations": None}
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        vals = [r[0] for r in rows] if rows else []
        out["integrity_check"] = vals[:max_details] if vals else []
        out["ok_integrity"] = len(vals) == 1 and str(vals[0]).lower() == "ok"
    except Exception as e:
        out["integrity_error"] = str(e)
        out["ok_integrity"] = False
    try:
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        out["foreign_key_violations"] = [tuple(r) for r in fk[:20]]
        out["ok_foreign_keys"] = len(fk) == 0
    except Exception as e:
        out["foreign_key_error"] = str(e)
        out["ok_foreign_keys"] = False
    out["ok"] = bool(out.get("ok_integrity")) and bool(out.get("ok_foreign_keys"))
    return out


def _inspect_db_conn(conn: sqlite3.Connection) -> dict[str, Any]:
    schema = {"user_version": conn.execute("PRAGMA user_version").fetchone()[0], "tables": _schema_table_checks(conn)}
    integrity = {"sqlite": _db_integrity_summary(conn)}
    consistency = {"batch_stock": _batch_stock_consistency(conn)}
    return {"schema": schema, "integrity": integrity, "consistency": consistency}


def _expected_tables() -> list[str]:
    """Tables a current-schema DB must contain.

    Derived from the live ``db._SCHEMA`` DDL (plus migration-only tables
    such as ``room_types`` from _migrate_to_42) instead of the historical
    hand list, so newly added tables are checked automatically — the old
    static list predated room_types and reported a stale tenant DB healthy.
    """
    names = set(_EXPECTED_TABLES)
    schema_sql = str(getattr(db, "_SCHEMA", "") or "")
    names.update(re.findall(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+\"?([A-Za-z_][A-Za-z0-9_]*)", schema_sql))
    names.add("room_types")
    return sorted(names)


def _schema_table_checks(conn: sqlite3.Connection) -> dict[str, Any]:
    expected = _expected_tables()
    try:
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        missing = [t for t in expected if t not in present]
        return {"ok": len(missing) == 0, "missing_tables": missing, "present_count": len(present)}
    except Exception as e:
        return {"ok": False, "error": str(e), "missing_tables": expected[:], "present_count": 0}


def _batch_stock_consistency(conn: sqlite3.Connection) -> dict[str, Any]:
    """Best-effort hook: compare tracked inventory totals vs batch remaining totals."""
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "inventory" not in tables or "inventory_batches" not in tables:
            return {"ok": True, "checked": False, "reason": "tables_missing"}
        q = """
        SELECT i.id, i.item_name, COALESCE(i.stock_qty,0) AS stock_qty,
               COALESCE(SUM(CASE WHEN b.status='active' THEN b.quantity_remaining ELSE 0 END),0) AS batch_remaining,
               COALESCE(i.track_batches,0) AS track_batches
        FROM inventory i
        LEFT JOIN inventory_batches b ON b.item_id = i.id
        GROUP BY i.id
        """
        rows = conn.execute(q).fetchall()
        mismatches = []
        for r in rows:
            stock = float(r["stock_qty"] or 0)
            br = float(r["batch_remaining"] or 0)
            if abs(stock - br) > 1e-6:
                mismatches.append(
                    {
                        "item_id": r["id"],
                        "item_name": r["item_name"],
                        "stock_qty": stock,
                        "batch_remaining_active": br,
                        "track_batches": int(r["track_batches"] or 0),
                    }
                )
        return {
            "ok": len(mismatches) == 0,
            "checked": True,
            "mismatch_count": len(mismatches),
            "mismatches": mismatches[:20],
            "note": "Mismatches can occur for non-batch-tracked items or legacy data; review before corrective action.",
        }
    except Exception as e:
        return {"ok": False, "checked": False, "error": str(e)}


def _printer_readiness() -> dict[str, Any]:
    """Best-effort printer/config readiness (no device writes)."""
    out: dict[str, Any] = {"ok": True, "configured": False, "checks": []}
    mode = target = ""
    try:
        if getattr(db, "_conn", None) is not None:
            from . import services

            mode = (services.get_setting("printer_mode", "file") or "file").strip().lower()
            target = (services.get_setting("printer_target", "") or "").strip()
            out["configured"] = bool(mode)
            out["mode"] = mode
            out["target_set"] = bool(target)
            if mode in ("tcp", "network", "raw"):
                if not target or ":" not in target:
                    out["checks"].append(
                        {
                            "severity": "warn",
                            "code": "printer_target_invalid",
                            "message": "TCP printer target should be host:port",
                        }
                    )
                    out["ok"] = False
            elif mode in ("file", ""):
                out["checks"].append(
                    {
                        "severity": "info",
                        "code": "printer_file_mode",
                        "message": "Printer mode is file/offline; raw device not required",
                    }
                )
        else:
            out["checks"].append(
                {
                    "severity": "info",
                    "code": "printer_check_skipped",
                    "message": "Printer settings check skipped (app DB not initialized in this process)",
                }
            )
    except Exception as e:
        out["checks"].append(
            {"severity": "warn", "code": "printer_check_error", "message": paths.redact_sensitive(e, 300)}
        )
    return out


def _ensure_parent_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _backup_sha256_path(backup_path: str | Path) -> Path:
    return Path(str(backup_path) + ".sha256")


def _backup_meta_path(backup_path: str | Path) -> Path:
    return Path(str(backup_path) + ".meta.json")


def _read_backup_meta(backup_path: str | Path) -> tuple[dict[str, Any] | None, str | None]:
    meta_path = _backup_meta_path(backup_path)
    if not meta_path.is_file():
        return None, None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as e:
        return None, paths.redact_sensitive(f"unreadable backup meta sidecar: {e}", 300)
    if not isinstance(data, dict):
        return None, "backup meta sidecar is not a JSON object"
    return data, None


def _expected_backup_sha256(backup_path: str | Path, meta: dict[str, Any] | None) -> tuple[str | None, bool]:
    """Return (expected digest, sidecar_present) for a backup file."""
    sha_path = _backup_sha256_path(backup_path)
    if sha_path.is_file():
        try:
            tokens = sha_path.read_text(encoding="utf-8").strip().split()
            if tokens:
                return tokens[0].strip().lower(), True
        except Exception:
            return None, True
        return None, True
    if meta and meta.get("sha256"):
        return str(meta["sha256"]).strip().lower(), True
    return None, False


def _apply_backup_sidecar_check(p: Path, out: dict[str, Any]) -> None:
    try:
        actual = _sha256_file(p)
        out["sha256"] = actual
    except Exception:
        actual = None
    meta, meta_error = _read_backup_meta(p)
    if meta is not None:
        out["meta"] = meta
        schema_version = meta.get("schema_version")
        if isinstance(schema_version, int) and not isinstance(schema_version, bool):
            out["meta_schema_version"] = schema_version
    if meta_error:
        out["meta_error"] = meta_error
    expected, sidecar_present = _expected_backup_sha256(p, meta)
    if not sidecar_present:
        out["sha256_match"] = None
        return
    if expected:
        out["sidecar_sha256"] = expected
    match = bool(actual and expected and actual.lower() == expected.lower())
    out["sha256_match"] = match
    if not match:
        out["ok"] = False
        out["sha256_mismatch"] = True
        msg = "backup sha256 mismatch: sidecar digest does not match file content"
        out["sha256_error"] = msg
        out.setdefault("error", msg)


def _read_user_version(path: Path) -> int | None:
    for uri in (True, False):
        conn: sqlite3.Connection | None = None
        try:
            if uri:
                conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
            else:
                conn = sqlite3.connect(str(path), timeout=5.0)
            row = conn.execute("PRAGMA user_version").fetchone()
            return int(row[0]) if row else None
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None


def _write_backup_sidecars(dst: Path, src: Path) -> dict[str, Any]:
    """Write <backup>.sha256 and <backup>.meta.json sidecars for a verified backup."""
    digest = _sha256_file(dst)
    schema_version = _read_user_version(src)
    if schema_version is None:
        schema_version = _read_user_version(dst)
    meta: dict[str, Any] = {
        "schema_version": schema_version,
        "source_path": src.name,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "sha256": digest,
        "size_bytes": dst.stat().st_size,
        "app": "spms",
    }
    _backup_sha256_path(dst).write_text(f"{digest}  {dst.name}\n", encoding="utf-8")
    _backup_meta_path(dst).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def _backup_via_api(src: Path, dst: Path) -> None:
    src_conn = sqlite3.connect(str(src), timeout=10.0)
    try:
        dst_conn = sqlite3.connect(str(dst), timeout=10.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _resolved(p: Path) -> Path:
    try:
        return p.resolve(strict=False)
    except Exception:
        return p.absolute()


def _sqlite_sidecar_paths(db_path: Path) -> set[Path]:
    """Resolved WAL/SHM/rollback-journal sidecar paths for a SQLite DB file."""
    base = _resolved(db_path)
    return {_resolved(Path(str(base) + suffix)) for suffix in ("-wal", "-shm", "-journal")}


def _unsafe_backup_target(src: Path, dst: Path) -> str | None:
    """Return an error message when dst would clobber the live DB or a sidecar."""
    src_r = _resolved(src)
    dst_r = _resolved(dst)
    if dst_r == src_r:
        return f"refusing to back up onto the live database path: {dst_r}"
    if dst_r in _sqlite_sidecar_paths(src_r):
        return f"refusing to back up onto a live SQLite WAL/SHM/journal sidecar: {dst_r}"
    if dst.exists() and src.exists():
        try:
            if os.path.samefile(dst, src):
                return f"refusing to back up onto the live database (same file/inode): {dst_r}"
        except OSError:
            pass
    return None


def _vacuum_into_backup(src: Path, dst: Path) -> None:
    """Fallback backup via VACUUM INTO a temp file, then atomically replace dst.

    VACUUM INTO produces a compact single-file copy that includes committed
    WAL content, unlike shutil.copy2 of the live .db which can silently drop
    uncheckpointed WAL rows. Raises if the copy cannot be made.

    The copy is always written to a temp path next to dst and renamed onto
    dst; src (or any of its sidecars) is never a write target.
    """
    unsafe = _unsafe_backup_target(src, dst)
    if unsafe:
        raise ValueError(unsafe)
    tmp_dst = Path(str(dst) + ".tmp-vacuum")
    if _resolved(tmp_dst) == _resolved(src) or _resolved(tmp_dst) in _sqlite_sidecar_paths(src):
        raise ValueError(f"refusing to VACUUM INTO a temp path that aliases the live database: {tmp_dst}")

    def _cleanup_tmp() -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            stale = Path(str(tmp_dst) + suffix)
            try:
                if stale.is_file():
                    stale.unlink()
            except Exception:
                pass

    _cleanup_tmp()
    try:
        conn = sqlite3.connect(str(src), timeout=10.0)
        try:
            conn.execute("VACUUM INTO ?", (str(tmp_dst),))
        finally:
            conn.close()
        if not tmp_dst.is_file():
            raise RuntimeError("VACUUM INTO did not create backup file")
        with open(tmp_dst, "rb") as fh:
            os.fsync(fh.fileno())
        tmp_dst.replace(dst)
    except Exception:
        _cleanup_tmp()
        raise
    _cleanup_tmp()


def verify_backup_file(backup_path: str | Path) -> dict[str, Any]:
    """Read-only verification of a SQLite backup/candidate DB file."""
    p = Path(backup_path).expanduser()
    out: dict[str, Any] = {"ok": False, "path": str(p), "exists": p.exists(), "sha256_match": None}
    if not p.exists() or not p.is_file():
        out["error"] = "backup file not found"
        return out
    try:
        out["size_bytes"] = p.stat().st_size
    except Exception:
        pass
    conn = None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        out.update(_inspect_db_conn(conn))
        out["ok"] = bool(((out.get("integrity") or {}).get("sqlite") or {}).get("ok")) and bool(
            (((out.get("schema") or {}).get("tables") or {}).get("ok", True))
        )
    except Exception as e:
        out["error"] = paths.redact_sensitive(e, 300)
        out["ok"] = False
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    _apply_backup_sidecar_check(p, out)
    return out


def restore_precheck(backup_path: str | Path) -> dict[str, Any]:
    """Read-only restore precheck: verify candidate backup and report target readiness (no writes)."""
    from .commands import execute_action

    verify = execute_action("verify_backup", {"path": str(backup_path)}).unwrap()
    target_db = Path(paths.DB_PATH)
    try:
        perm = paths.check_runtime_permissions() if hasattr(paths, "check_runtime_permissions") else {}
    except Exception:
        perm = {}
    data_writable = bool((perm.get("data_dir") or {}).get("writable", False))
    db_parent_writable = os.access(str(target_db.parent), os.W_OK) if target_db.parent.exists() else False
    target_writable = bool((perm.get("db_path") or {}).get("writable", db_parent_writable))
    guidance = _backup_restore_guidance()
    meta, meta_error = _read_backup_meta(backup_path)
    if meta is None and isinstance(verify, dict) and isinstance(verify.get("meta"), dict):
        meta = verify["meta"]
    meta_schema_version: int | None = None
    if meta is not None:
        raw_schema_version = meta.get("schema_version")
        if isinstance(raw_schema_version, int) and not isinstance(raw_schema_version, bool):
            meta_schema_version = raw_schema_version
        elif isinstance(raw_schema_version, str) and raw_schema_version.strip().isdigit():
            meta_schema_version = int(raw_schema_version.strip())
    supported_schema_version = getattr(db, "SCHEMA_VERSION", None)
    schema_rejected = (
        meta_schema_version is not None
        and isinstance(supported_schema_version, int)
        and meta_schema_version > supported_schema_version
    )
    schema_error = None
    if schema_rejected:
        schema_error = (
            f"backup schema_version {meta_schema_version} is newer than supported "
            f"SCHEMA_VERSION {supported_schema_version}; refusing restore precheck "
            "(backup was created by a newer app version)"
        )
    ok = bool(verify.get("ok")) and (data_writable or db_parent_writable) and not schema_rejected
    notes = [
        "Restore is manual/offline only; this check does not modify files.",
        "Create a safety backup of current runtime data before replacing the DB.",
        "Preserve exports/ and invoices/ alongside DB restore.",
    ]
    if schema_rejected:
        notes.append(
            "Backup meta sidecar reports a newer schema_version than this app supports; do not restore it here."
        )
    result: dict[str, Any] = {
        "ok": ok,
        "safe_to_restore": bool(verify.get("ok")) and not schema_rejected,
        "backup": verify,
        "backup_schema_version": meta_schema_version,
        "supported_schema_version": supported_schema_version,
        "schema_version_rejected": schema_rejected,
        "target": {
            "db_path": str(target_db),
            "db_exists": target_db.exists(),
            "data_dir": str(paths.DATA_DIR),
            "data_dir_writable": data_writable,
            "db_target_writable": target_writable,
            "stop_app_required": True,
        },
        "permissions": perm,
        "notes": notes,
        "restore_steps": ((guidance.get("restore") or {}).get("steps") or []),
    }
    if schema_error:
        result["error"] = schema_error
    if meta_error:
        result["meta_error"] = meta_error
    return result


def create_backup(backup_to: str | Path | None = None) -> dict[str, Any]:
    """Create a safe SQLite backup copy (no runtime data deletion).

    Backs up the *effective* DB for the current tenant context (file-per-tenant
    routing, ADR-001), falling back to the configured DB path.
    """
    # A tenant-resolution failure must fail the backup loudly (never silently
    # back up the default database for a hosted tenant).
    from . import db as _db

    src = Path(_db.effective_db_path())
    if not src.exists():
        return {"ok": False, "error": f"source DB not found: {src}", "source": str(src)}
    if backup_to:
        dst = Path(backup_to).expanduser()
    else:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = Path(paths.DATA_DIR) / f"property_manager.backup.{ts}.db"
    try:
        dst = dst if dst.is_absolute() else (Path.cwd() / dst)
        if dst.exists() and dst.is_dir():
            return {"ok": False, "error": f"backup destination is a directory: {dst}", "source": str(src)}
        # Never let a backup clobber the live DB (same path, symlink/hardlink
        # alias, or a WAL/SHM/journal sidecar of it).
        unsafe = _unsafe_backup_target(src, dst)
        if unsafe:
            return {"ok": False, "error": unsafe, "source": str(src), "backup_path": str(dst)}
        _ensure_parent_dir(dst)
        # Prefer SQLite online backup API for consistency when possible. On
        # failure, fall back to VACUUM INTO (a compact single-file copy that
        # includes committed WAL content) -- never a raw copy of the live .db,
        # which would silently drop uncheckpointed WAL rows.
        fallback: str | None = None
        primary_error: Exception | None = None
        try:
            _backup_via_api(src, dst)
        except Exception as e:
            primary_error = e
            _vacuum_into_backup(src, dst)
            fallback = "vacuum_into"
        verify = verify_backup_file(dst)
        sidecar_meta: dict[str, Any] | None = None
        sidecar_error: str | None = None
        if verify.get("ok"):
            try:
                sidecar_meta = _write_backup_sidecars(dst, src)
                verify = verify_backup_file(dst)
            except Exception as se:
                sidecar_error = paths.redact_sensitive(se, 300)
        result: dict[str, Any] = {
            "ok": bool(verify.get("ok", False)) and sidecar_error is None,
            "source": str(src),
            "backup_path": str(dst),
            "verified": verify,
            "retention_guidance": "Retain multiple verified backups off-host and prune per policy (e.g. PM_BACKUP_RETENTION_DAYS).",
            "note": "Backup created without deleting runtime data. Keep exports/ and invoices/ alongside DB backups.",
        }
        if sidecar_meta is not None:
            result["sha256"] = sidecar_meta.get("sha256")
            result["sha256_path"] = str(_backup_sha256_path(dst))
            result["meta_path"] = str(_backup_meta_path(dst))
            result["meta"] = sidecar_meta
        if sidecar_error:
            result["sidecar_error"] = sidecar_error
            result["warning"] = paths.redact_sensitive(f"backup sidecar writing failed: {sidecar_error}", 300)
        if fallback:
            result["fallback"] = fallback
            result["warning"] = paths.redact_sensitive(
                f"sqlite backup API failed, used VACUUM INTO fallback: {primary_error}", 300
            )
        return result
    except Exception as e:
        return {
            "ok": False,
            "error": f"backup failed: {paths.redact_sensitive(e, 300)}",
            "source": str(src),
            "backup_path": str(dst),
        }


def pre_migration_snapshot(dest_dir: str | Path | None = None) -> dict[str, Any]:
    """Create a timestamped pre-migration backup snapshot. NEVER raises.

    Intended for central wiring in db.migrate(): callers get
    {"ok": bool, "path": ..., "error": ...} plus the full create_backup result
    under "backup". Default destination is <data>/pre-migration/.
    """
    dst: Path | None = None
    try:
        base = Path(dest_dir).expanduser() if dest_dir else Path(paths.DATA_DIR) / "pre-migration"
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        dst = base / f"property_manager.pre-migration.{ts}.db"
        result = create_backup(dst)
        if result.get("ok"):
            return {"ok": True, "path": result.get("backup_path") or str(dst), "error": None, "backup": result}
        error = result.get("error")
        if not error and isinstance(result.get("verified"), dict):
            error = result["verified"].get("error")
        if not error:
            error = "pre-migration backup verification failed"
        return {
            "ok": False,
            "path": result.get("backup_path") or str(dst),
            "error": str(error),
            "backup": result,
        }
    except Exception as e:
        return {
            "ok": False,
            "path": str(dst) if dst is not None else None,
            "error": paths.redact_sensitive(e, 300),
        }


def _detect_backup_files() -> dict[str, Any]:
    """Best-effort scan for recent backup files in DATA_DIR (read-only, no secrets).

    Covers both the classic flat layout (``property_manager.backup.*.db`` in the
    DATA_DIR root) and the hosted layout (``backups/<tenant>/backup-*.db`` plus
    ``pre-migration/*.db``), so backup-recency warnings stay meaningful on a
    multi-tenant host.
    """
    try:
        data_dir = Path(paths.DATA_DIR)
        if not data_dir.exists() or not data_dir.is_dir():
            return {"found": 0, "recent_backups": []}
        candidates: list[Path] = []
        for pat in ("*.db", "*.sqlite", "*.sqlite3", "*.bak", "*.backup", "*.zip"):
            try:
                candidates.extend(list(data_dir.glob(pat)))
            except Exception:
                pass
        for sub, pat in ((data_dir / "backups", "backup-*.db"), (data_dir / "pre-migration", "*.db")):
            try:
                if sub.is_dir():
                    candidates.extend(list(sub.rglob(pat)))
            except Exception:
                pass
        seen: set[Path] = set()
        backups = []
        for p in candidates:
            try:
                resolved = p.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                name = p.name.lower()
                if "property_manager" not in name and "backup" not in name and not name.endswith(".bak"):
                    continue
                st = p.stat()
                backups.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "size_bytes": st.st_size,
                        "modified_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        "age_hours": round(max(0.0, (time.time() - st.st_mtime) / 3600.0), 2),
                    }
                )
            except Exception:
                continue
        backups.sort(key=lambda x: x.get("age_hours", 1e12))
        return {
            "found": len(backups),
            "recent_backups": backups[:5],
            "latest_age_hours": (backups[0]["age_hours"] if backups else None),
        }
    except Exception as e:
        return {"found": 0, "error": paths.redact_sensitive(e, 200)}


def _backup_restore_guidance() -> dict[str, Any]:
    db_path = Path(paths.DB_PATH)
    data_dir = Path(paths.DATA_DIR)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_name = f"property_manager.backup.{ts}.db"
    wal = Path(str(db_path) + "-wal")
    shm = Path(str(db_path) + "-shm")
    return {
        "runtime_data_preserved": ["DB", "exports", "invoices", "configured data dir (PM_DATA_DIR/DATA_DIR)"],
        "backup": {
            "stop_app_first": True,
            "copy_db_file": str(db_path),
            "suggested_backup_path": str(data_dir / backup_name),
            "cli_helper": "python3 -m app_core.doctor --backup  (or --backup-to <path>)",
            "verify_helper": "python3 -m app_core.doctor --verify-backup <path>",
            "wal_exists": wal.exists(),
            "shm_exists": shm.exists(),
            "note": "Prefer backups while app is stopped. CLI --backup uses SQLite backup API when possible; verify the backup after creation. Preserve exports/ and invoices/ alongside DB backups.",
            "retention_guidance": "Keep multiple recent backups off-device/off-host (e.g. daily+weekly) and prune old copies according to your policy. Use PM_BACKUP_RETENTION_DAYS as an operator hint where supported by your scheduler.",
        },
        "restore": {
            "stop_app_first": True,
            "replace_db_file": str(db_path),
            "verify_helper": "python3 -m app_core.doctor --verify-backup <path>",
            "precheck_helper": "python3 scripts/backup_runtime.py --restore-precheck <path>",
            "steps": [
                "Stop web/app processes (run web with --workers 1).",
                "Create a fresh safety backup of current runtime data if available.",
                "Run restore precheck on candidate: python3 scripts/backup_runtime.py --restore-precheck <backup.db>",
                "Copy verified backup over the target DB path (and keep exports/invoices/data dir).",
                "Restart app; it will run safe/idempotent migrations if needed.",
                "Run: python3 -m app_core.doctor --json",
            ],
        },
        "readiness": {
            "db_exists": db_path.exists(),
            "data_dir_exists": data_dir.exists(),
            "data_dir_writable": os.access(str(data_dir), os.W_OK)
            if data_dir.exists()
            else os.access(str(data_dir.parent), os.W_OK),
            "detected_backups": _detect_backup_files(),
            "recommendation": "Verify backups before restore and never delete runtime data during update/backup/restore operations.",
        },
    }


def _registry_tenant_rows(data_dir: Path) -> tuple[list[dict[str, str]], str | None]:
    """(rows, error) from the control-DB tenant registry (direct read, no tenant context)."""
    control = Path(data_dir) / "property_manager.db"
    if not control.is_file():
        return [], None
    conn = None
    try:
        conn = sqlite3.connect(str(control), timeout=5.0)
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='saas_tenants' LIMIT 1"
        ).fetchone()
        if not has_table:
            return [], None
        rows = conn.execute("SELECT tenant_key, status FROM saas_tenants ORDER BY id ASC").fetchall()
        return (
            [{"tenant_key": str(r[0] or ""), "status": str(r[1] or "")} for r in rows if str(r[0] or "").strip()],
            None,
        )
    except sqlite3.Error as exc:
        return [], f"tenant registry unreadable: {exc}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _tenant_db_file(data_dir: Path, slug: str) -> Path:
    """Tenant DB path (control DB for the default tenant, tenants/<slug>/ otherwise)."""
    if slug == "local-default":
        return Path(data_dir) / "property_manager.db"
    return Path(data_dir) / "tenants" / slug / "property_manager.db"


def _tenant_backup_files(data_dir: Path, slug: str) -> list[Path]:
    """Local snapshots for a tenant (backups/<slug>/backup-*.db; root backups for default)."""
    files: list[Path] = []
    backup_dir = Path(data_dir) / "backups" / slug
    if backup_dir.is_dir():
        files.extend(backup_dir.glob("backup-*.db"))
    if slug == "local-default":
        files.extend(Path(data_dir).glob("property_manager.backup.*.db"))
    return sorted(f for f in files if f.is_file())


def all_tenants_status(*, data_dir: str | Path | None = None, deep: bool = True) -> dict[str, Any]:
    """Read-only registry-wide DB/backup readiness check for hosted installs.

    Iterates the control-DB registry (every status) and checks each tenant DB
    plus its local backup recency. ``deep`` additionally runs
    ``PRAGMA quick_check`` on every tenant DB. Never writes anything.
    """
    base = Path(data_dir).expanduser().resolve() if data_dir else Path(paths.DATA_DIR)
    rows, registry_error = _registry_tenant_rows(base)
    ordered: list[dict[str, str]] = [{"tenant_key": "local-default", "status": "active"}]
    ordered.extend(r for r in rows if r.get("tenant_key") != "local-default")

    now = time.time()
    tenants: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in ordered:
        slug = str(row.get("tenant_key") or "")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        db_file = _tenant_db_file(base, slug)
        entry: dict[str, Any] = {
            "slug": slug,
            "registry_status": row.get("status") or "active",
            "db_path": str(db_file),
            "db_exists": db_file.is_file(),
            "issues": [],
        }
        issues: list[dict[str, str]] = entry["issues"]
        if db_file.is_file():
            try:
                entry["size_bytes"] = db_file.stat().st_size
                conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5.0)
                try:
                    entry["user_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
                    if deep:
                        quick = conn.execute("PRAGMA quick_check").fetchall()
                        values = [str(r[0]) for r in quick]
                        entry["quick_check"] = values[:5]
                        entry["quick_check_ok"] = len(values) == 1 and values[0].strip().lower() == "ok"
                        if not entry["quick_check_ok"]:
                            issues.append(
                                {
                                    "severity": "error",
                                    "code": "quick_check_failed",
                                    "message": f"PRAGMA quick_check reported: {values[:3]}",
                                }
                            )
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                issues.append({"severity": "error", "code": "db_unreadable", "message": str(exc)})
        else:
            issues.append(
                {"severity": "error", "code": "db_missing", "message": "tenant database file is missing"}
            )
        backups = _tenant_backup_files(base, slug)
        entry["backup_count"] = len(backups)
        latest_age: float | None = None
        if backups:
            try:
                latest = max(backups, key=lambda p: p.stat().st_mtime)
                latest_age = round(max(0.0, (now - latest.stat().st_mtime) / 3600.0), 2)
                entry["latest_backup"] = str(latest)
            except OSError:
                latest_age = None
        entry["latest_backup_age_hours"] = latest_age
        status_active = str(row.get("status") or "active").strip().lower() == "active"
        backup_severity = "warn" if status_active else "info"
        if not backups:
            issues.append(
                {
                    "severity": backup_severity,
                    "code": "backup_missing",
                    "message": "no local backup snapshots found",
                }
            )
        elif latest_age is not None and latest_age > 48:
            issues.append(
                {
                    "severity": backup_severity,
                    "code": "backup_stale",
                    "message": f"latest local backup is ~{latest_age:.1f}h old",
                }
            )
        entry["ok"] = not any(i.get("severity") in ("error", "warn") for i in issues)
        tenants.append(entry)

    registered = {t["slug"] for t in tenants}
    unregistered: list[str] = []
    tenants_root = base / "tenants"
    try:
        if tenants_root.is_dir():
            for child in sorted(tenants_root.iterdir()):
                if child.is_dir() and child.name not in registered:
                    unregistered.append(child.name)
    except OSError:
        pass

    pre_migration = _exists_info(base / "pre-migration")
    try:
        snapshots = sorted((base / "pre-migration").glob("*.db")) if pre_migration.get("is_dir") else []
        if snapshots:
            pre_migration["latest_snapshot"] = str(snapshots[-1])
            pre_migration["latest_age_hours"] = round(
                max(0.0, (now - snapshots[-1].stat().st_mtime) / 3600.0), 2
            )
        pre_migration["snapshot_count"] = len(snapshots)
    except OSError:
        pass

    failed = [t["slug"] for t in tenants if not t["ok"]]
    return {
        "ok": not failed and registry_error is None,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir": str(base),
        "deep": bool(deep),
        "registry_error": registry_error,
        "tenant_count": len(tenants),
        "failed": failed,
        "tenants": tenants,
        "unregistered_tenant_dirs": unregistered,
        "pre_migration_dir": pre_migration,
        "backup_root": _exists_info(base / "backups"),
    }


def format_all_tenants_status(report: dict[str, Any]) -> str:
    lines = [
        f"SPMS tenants DB/backup check — {report.get('checked_at', '')}",
        f"Data dir: {report.get('data_dir', '')}",
        f"Overall: {'OK' if report.get('ok') else 'ISSUES DETECTED'} "
        f"(tenants={report.get('tenant_count', 0)}, failed={report.get('failed') or []})",
    ]
    if report.get("registry_error"):
        lines.append(f"  - registry_error: {report.get('registry_error')}")
    for t in report.get("tenants") or []:
        state = "OK" if t.get("ok") else "ISSUES"
        lines.append(
            f"\n- {t.get('slug')} [{state}] status={t.get('registry_status')} db_exists={t.get('db_exists')} "
            f"schema={t.get('user_version')} backups={t.get('backup_count')} "
            f"latest_backup_age_hours={t.get('latest_backup_age_hours')}"
        )
        if "quick_check_ok" in t:
            lines.append(f"    quick_check_ok: {t.get('quick_check_ok')}")
        for issue in t.get("issues") or []:
            lines.append(f"    [{issue.get('severity')}] {issue.get('code')}: {issue.get('message')}")
    unregistered = report.get("unregistered_tenant_dirs") or []
    if unregistered:
        lines.append(f"\nTenant dirs without a registry row: {unregistered}")
    pm = report.get("pre_migration_dir") or {}
    if pm:
        lines.append(
            f"\nPre-migration dir: exists={pm.get('exists')} writable={pm.get('writable')} "
            f"snapshots={pm.get('snapshot_count', 0)} latest_age_hours={pm.get('latest_age_hours')}"
        )
    return "\n".join(lines)


def _config_issues() -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    try:
        if getattr(db, "_conn", None):
            try:
                from . import services

                allow_neg = (services.get_setting("allow_negative_stock", "false") or "false").lower() == "true"
                if allow_neg:
                    issues.append(
                        {
                            "severity": "info",
                            "code": "negative_stock_allowed",
                            "message": "Negative stock is allowed by configuration.",
                        }
                    )
            except Exception:
                pass
        else:
            issues.append(
                {
                    "severity": "info",
                    "code": "db_not_open",
                    "message": "DB connection not open in this process; config/printer/ledger checks limited.",
                }
            )
    except Exception as e:
        issues.append(
            {
                "severity": "warn",
                "code": "config_check_error",
                "message": paths.redact_sensitive(f"Could not evaluate some config checks: {e}", 300),
            }
        )
    # Path/permission checks
    try:
        perm = paths.check_runtime_permissions() if hasattr(paths, "check_runtime_permissions") else {}
        for label, key in [("data_dir", "data_dir"), ("export_dir", "export_dir"), ("invoice_dir", "invoice_dir")]:
            info = perm.get(key) or {}
            if info.get("exists") and not info.get("writable", True):
                issues.append(
                    {
                        "severity": "error",
                        "code": "path_not_writable",
                        "message": f"{label} is not writable: {info.get('path', '')}",
                    }
                )
        if perm.get("data_dir_world_writable"):
            issues.append(
                {
                    "severity": "warn",
                    "code": "data_dir_world_writable",
                    "message": "Runtime data directory is world-writable; restrict permissions for shared hosts.",
                }
            )
        dbi = perm.get("db_path") or {}
        if dbi.get("exists") and not dbi.get("writable", True):
            issues.append(
                {
                    "severity": "error",
                    "code": "db_not_writable",
                    "message": f"Database file is not writable: {dbi.get('path', '')}",
                }
            )
    except Exception as e:
        issues.append(
            {
                "severity": "warn",
                "code": "path_check_error",
                "message": paths.redact_sensitive(f"Path checks failed: {e}", 300),
            }
        )
    # Web/runtime secret and cookie warnings (detectable env only; no values exposed)
    try:
        secret = os.environ.get("PM_WEB_SECRET_KEY")
        host_hint = os.environ.get("HOST") or os.environ.get("PM_WEB_HOST") or "127.0.0.1"
        non_local = host_hint not in ("127.0.0.1", "localhost", "::1")
        if not secret:
            sev = "error" if non_local else "warn"
            issues.append(
                {
                    "severity": sev,
                    "code": "web_secret_missing",
                    "message": "PM_WEB_SECRET_KEY is not set; set a strong random secret for web deployments (required for non-local).",
                }
            )
        elif len(secret) < 32:
            issues.append(
                {
                    "severity": "warn",
                    "code": "web_secret_weak",
                    "message": "PM_WEB_SECRET_KEY appears short (<32 chars); use a strong random secret.",
                }
            )
        cookie_secure = os.environ.get("PM_WEB_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")
        if non_local and not cookie_secure:
            issues.append(
                {
                    "severity": "warn",
                    "code": "cookie_secure_disabled",
                    "message": "PM_WEB_COOKIE_SECURE is not enabled for a non-local host hint; enable Secure cookies behind HTTPS.",
                }
            )
        if os.environ.get("PM_WEB_ALLOW_INSECURE_DEV") == "1":
            issues.append(
                {
                    "severity": "warn",
                    "code": "insecure_dev_override",
                    "message": "PM_WEB_ALLOW_INSECURE_DEV=1 is set; do not use in production.",
                }
            )
    except Exception:
        pass
    # Backup recency warning (best-effort)
    try:
        detected = _detect_backup_files()
        latest_age = detected.get("latest_age_hours")
        if not detected.get("found"):
            issues.append(
                {
                    "severity": "warn",
                    "code": "backup_missing",
                    "message": "No backup files detected in runtime data dir; create and verify a backup.",
                }
            )
        elif latest_age is not None:
            try:
                if float(latest_age) > 168:  # 7 days
                    issues.append(
                        {
                            "severity": "warn",
                            "code": "backup_stale",
                            "message": f"Latest detected backup is ~{float(latest_age):.1f}h old; verify backup recency/retention.",
                        }
                    )
            except Exception:
                pass
    except Exception:
        pass
    return issues


def collect_health(check_updates: bool = False) -> dict[str, Any]:
    """Collect a read-only health snapshot. Does not delete runtime data."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report: dict[str, Any] = {
        "ok": True,
        "checked_at": now,
        "mode": {},
        "paths": {
            "project_root": str(getattr(paths, "PROJECT_ROOT", "")),
            "data_dir": str(getattr(paths, "DATA_DIR", "")),
            "db_path": str(getattr(paths, "DB_PATH", "")),
            "export_dir": str(getattr(paths, "EXPORT_DIR", "")),
            "invoice_dir": str(getattr(paths, "INVOICE_DIR", "")),
        },
        "data_dirs": {},
        "db": {},
        "schema": {},
        "integrity": {},
        "consistency": {},
        "readiness": {},
        "backup_restore": _backup_restore_guidance(),
        "update": {},
        "config_issues": [],
        "notes": [],
    }

    try:
        from . import mode as mode_mod

        report["mode"] = mode_mod.mode_diagnostics()
    except Exception as e:
        report["mode"] = {"error": str(e)}
        report["notes"].append(f"Could not collect mode diagnostics: {e}")

    try:
        from . import paymob as _paymob_mod

        report["paymob"] = {"configured": bool(_paymob_mod.get_paymob_config().is_configured())}
    except Exception as e:
        report["paymob"] = {"error": str(e)}

    try:
        paths.ensure_data_dirs()
    except Exception as e:
        report["notes"].append(f"Could not ensure data dirs: {e}")

    for key, p in [
        ("data_dir", Path(paths.DATA_DIR)),
        ("export_dir", Path(paths.EXPORT_DIR)),
        ("invoice_dir", Path(paths.INVOICE_DIR)),
        ("db_path", Path(paths.DB_PATH)),
    ]:
        report["data_dirs"][key] = _exists_info(p)
    # SQLite sidecars are informational; safe backups are preferred when stopped or via SQLite backup API.
    try:
        dbp = Path(paths.DB_PATH)
        for key, p in [("db_wal", Path(str(dbp) + "-wal")), ("db_shm", Path(str(dbp) + "-shm"))]:
            if p.exists():
                report["data_dirs"][key] = _exists_info(p)
    except Exception:
        pass

    # Inspect the EFFECTIVE database (the request tenant's DB), not the
    # static control/default path: a stale tenant DB must show up here as
    # missing tables / version mismatch instead of being masked by the
    # healthy control DB. CLI runs without a tenant context resolve to the
    # default DB either way.
    try:
        db_path = Path(db.effective_db_path())
    except Exception:
        db_path = Path(paths.DB_PATH)
    report["db"]["path"] = str(db_path)
    report["db"]["is_control_db"] = db_path == Path(paths.DB_PATH)
    try:
        from . import tenant as _tenant_mod

        report["db"]["tenant_id"] = _tenant_mod.get_current_tenant_id()
    except Exception:
        pass
    report["db"]["exists"] = db_path.exists()
    if db_path.exists():
        try:
            try:
                report["db"]["size_bytes"] = db_path.stat().st_size
            except Exception:
                pass
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                conn.row_factory = sqlite3.Row
                inspected = _inspect_db_conn(conn)
                report["schema"].update(inspected.get("schema") or {})
                report["schema"]["expected_version"] = getattr(db, "SCHEMA_VERSION", None)
                report["schema"]["matches_expected"] = (
                    report["schema"]["expected_version"] is None
                    or report["schema"].get("user_version") == report["schema"]["expected_version"]
                )
                report["integrity"].update(inspected.get("integrity") or {})
                report["consistency"].update(inspected.get("consistency") or {})
                try:
                    report["db"]["table_count"] = len(
                        [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    )
                except Exception:
                    pass
                try:
                    report["db"]["journal_mode"] = conn.execute("PRAGMA journal_mode").fetchone()[0]
                    report["db"]["foreign_keys"] = conn.execute("PRAGMA foreign_keys").fetchone()[0]
                    report["db"]["busy_timeout"] = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                except Exception:
                    pass
            finally:
                conn.close()
        except Exception as e:
            report["db"]["error"] = str(e)
            report["ok"] = False
    else:
        report["notes"].append("Database file does not exist yet (fresh install or data dir not initialized).")

    try:
        if db_path.exists() and getattr(db, "_conn", None) is not None:
            try:
                from . import services

                if hasattr(services, "verify_ledger_integrity"):
                    report["integrity"]["ledger"] = services.verify_ledger_integrity()
            except Exception as e:
                report["integrity"]["ledger_error"] = str(e)
        elif db_path.exists():
            report["notes"].append(
                "Ledger integrity check skipped (app DB not initialized in this process). Run from app context for ledger-level checks."
            )
    except Exception as e:
        report["notes"].append(f"Ledger integrity check unavailable: {e}")

    try:
        from . import updater

        report["update"]["local"] = updater.get_local_state()
        if check_updates:
            try:
                report["update"]["remote"] = updater.check_for_updates()
            except Exception as e:
                report["update"]["remote_error"] = str(e)
        else:
            report["notes"].append("Remote update check skipped (use --check-updates to query GitHub).")
    except Exception as e:
        report["update"]["error"] = str(e)

    report["readiness"]["printer"] = _printer_readiness()
    report["config_issues"] = _config_issues()

    sqlite_ok = ((report.get("integrity") or {}).get("sqlite") or {}).get("ok", True)
    schema_ok = (report.get("schema") or {}).get("matches_expected", True)
    tables_ok = ((report.get("schema") or {}).get("tables") or {}).get("ok", True)
    severe = [i for i in report["config_issues"] if i.get("severity") == "error"]
    if (db_path.exists() and (not sqlite_ok or not schema_ok or not tables_ok)) or severe:
        report["ok"] = False
    # operator guidance notes
    report["notes"].append(
        "Web/server ops: always run uvicorn with --workers 1; runtime data (DB/exports/invoices/PM_DATA_DIR) must be preserved across updates/backups/restores."
    )
    return report


def format_health_report(report: dict[str, Any]) -> str:
    lines = []
    lines.append(f"SPMS Doctor — {report.get('checked_at', '')}")
    lines.append(f"Overall: {'OK' if report.get('ok') else 'ISSUES DETECTED'}")
    mode_info = report.get("mode") or {}
    if mode_info:
        lines.append(
            f"Mode: {mode_info.get('mode', 'unknown')} (source={mode_info.get('source', 'unknown')}, default={mode_info.get('default', 'unknown')})"
        )
    p = report.get("paths", {})
    lines.append("\nPaths:")
    for k in ("project_root", "data_dir", "db_path", "export_dir", "invoice_dir"):
        if k in p:
            lines.append(f"  - {k}: {p[k]}")
    ddirs = report.get("data_dirs", {})
    if ddirs:
        lines.append("\nData dirs/files:")
        for k, v in ddirs.items():
            state = "exists" if v.get("exists") else "missing"
            extra = []
            if v.get("is_dir"):
                extra.append("dir")
            if v.get("is_file"):
                extra.append("file")
            if "writable" in v:
                extra.append("writable" if v["writable"] else "not-writable")
            lines.append(f"  - {k}: {state}" + (f" ({', '.join(extra)})" if extra else "") + f" — {v.get('path', '')}")
    sch = report.get("schema", {})
    lines.append("\nSchema:")
    lines.append(f"  - user_version: {sch.get('user_version')}")
    lines.append(f"  - expected_version: {sch.get('expected_version')}")
    lines.append(f"  - matches_expected: {sch.get('matches_expected')}")
    t = sch.get("tables") or {}
    if t:
        lines.append(
            f"  - tables_ok: {t.get('ok')} (present={t.get('present_count')}, missing={len(t.get('missing_tables') or [])})"
        )
        if t.get("missing_tables"):
            lines.append(f"  - missing_tables: {t.get('missing_tables')}")
    integ = (report.get("integrity") or {}).get("sqlite") or {}
    if integ:
        lines.append("\nSQLite integrity:")
        lines.append(f"  - integrity_check: {integ.get('integrity_check')}")
        lines.append(f"  - foreign_key_violations: {len(integ.get('foreign_key_violations') or [])}")
        for k in ("integrity_error", "foreign_key_error"):
            if integ.get(k):
                lines.append(f"  - {k}: {integ.get(k)}")
    dbi = report.get("db") or {}
    if dbi.get("journal_mode") is not None or dbi.get("busy_timeout") is not None:
        lines.append(
            f"  - db: journal_mode={dbi.get('journal_mode')} foreign_keys={dbi.get('foreign_keys')} busy_timeout={dbi.get('busy_timeout')}"
        )
    ledger = (report.get("integrity") or {}).get("ledger")
    if ledger is not None:
        lines.append(f"  - ledger_integrity: {ledger}")
    cons = (report.get("consistency") or {}).get("batch_stock") or {}
    if cons:
        lines.append("\nBatch/stock consistency:")
        lines.append(
            f"  - ok: {cons.get('ok')} checked={cons.get('checked')} mismatches={cons.get('mismatch_count', 0)}"
        )
        if cons.get("error"):
            lines.append(f"  - error: {cons.get('error')}")
        if cons.get("mismatches"):
            for m in (cons.get("mismatches") or [])[:5]:
                lines.append(
                    f"  - item {m.get('item_id')} {m.get('item_name')}: stock={m.get('stock_qty')} active_batch_remaining={m.get('batch_remaining_active')}"
                )
    pr = (report.get("readiness") or {}).get("printer") or {}
    if pr:
        lines.append("\nPrinter readiness:")
        lines.append(
            f"  - configured: {pr.get('configured')} mode={pr.get('mode', '')} target_set={pr.get('target_set', False)}"
        )
        for c in pr.get("checks") or []:
            lines.append(f"  - [{c.get('severity', 'info')}] {c.get('code')}: {c.get('message')}")
    upd = report.get("update") or {}
    local = upd.get("local") or {}
    if local:
        lines.append("\nUpdate status (local):")
        for k in ("app_version", "branch", "commit_short", "dirty", "is_git_repo"):
            if k in local:
                lines.append(f"  - {k}: {local.get(k)}")
        if local.get("remote"):
            try:
                from . import paths as _paths

                lines.append(f"  - remote: {_paths.redact_sensitive(local.get('remote'), 200)}")
            except Exception:
                pass
    remote = upd.get("remote")
    if isinstance(remote, dict):
        lines.append("  - remote_update_available: " + str(remote.get("update_available")))
        if remote.get("error"):
            lines.append(f"  - remote_error: {remote.get('error')}")
    issues = report.get("config_issues") or []
    lines.append(f"\nConfig issues: {len(issues)}")
    for iss in issues:
        lines.append(f"  - [{iss.get('severity', 'info')}] {iss.get('code')}: {iss.get('message')}")
    br = report.get("backup_restore") or {}
    if br:
        lines.append("\nBackup/restore guidance:")
        lines.append("  - Runtime data preserved: " + ", ".join(br.get("runtime_data_preserved") or []))
        b = br.get("backup") or {}
        if b:
            lines.append(
                f"  - Backup: stop_app={b.get('stop_app_first')} db={b.get('copy_db_file')} suggested={b.get('suggested_backup_path')}"
            )
            if b.get("wal_exists") or b.get("shm_exists"):
                lines.append(
                    f"  - WAL/SHM present: wal={bool(b.get('wal_exists'))} shm={bool(b.get('shm_exists'))} (prefer consistent backup/stop app)"
                )
        r = br.get("restore") or {}
        if r:
            lines.append(
                f"  - Restore: stop_app={r.get('stop_app_first')} replace_db={r.get('replace_db_file')} verify={r.get('verify_helper')}"
            )
        rd = br.get("readiness") or {}
        if rd:
            lines.append(
                f"  - Readiness: db_exists={rd.get('db_exists')} data_dir_writable={rd.get('data_dir_writable')}"
            )
    notes = report.get("notes") or []
    if notes:
        lines.append("\nNotes:")
        for n in notes:
            lines.append(f"  - {n}")
    return "\n".join(lines)


def _cli_context(*, action: str):
    """Trusted canonical context for the local CLI adapter.

    The CLI runs in-process for the local operator; it asserts confirmation +
    unlock + permission explicitly here so canonical policy in
    app_core.commands.execute_action evaluates exactly once.  No model-supplied
    data is involved; CLI arguments are local-operator input, not proofs.
    """
    from .commands import ActionContext

    perms = frozenset({"*"})
    return ActionContext(
        source="cli",
        actor="cli",
        actor_role="admin",
        session_id="cli",
        unlocked=True,
        confirmed=True,
        proofs={"ui_confirmation": True, "session_or_auth_context": True},
        permissions=perms,
        request_id=f"cli:{action}",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m app_core.doctor", description="SPMS health/doctor checks and safe backup helpers"
    )
    ap.add_argument("--json", action="store_true", help="Output JSON report/result")
    ap.add_argument("--check-updates", action="store_true", help="Also query GitHub for update status (network)")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero on warnings-level risks in batch consistency/printer checks where applicable",
    )
    ap.add_argument(
        "--backup", action="store_true", help="Create a safe backup copy of the SQLite DB (no runtime data deletion)"
    )
    ap.add_argument("--backup-to", help="Destination path for --backup/backup creation")
    ap.add_argument("--verify-backup", help="Verify a SQLite backup/candidate DB file (integrity/schema checks)")
    ap.add_argument(
        "--all-tenants",
        dest="all_tenants",
        action="store_true",
        help="Read-only registry-wide DB/backup readiness check for hosted (multi-tenant) installs",
    )
    ap.add_argument(
        "--migrate-tenants",
        dest="migrate_tenants",
        action="store_true",
        help="Migrate every tenant DB to the current schema (hosted installs); prints per-tenant results",
    )
    args = ap.parse_args(argv)

    if args.migrate_tenants:
        if args.backup or args.backup_to or args.verify_backup or args.all_tenants:
            ap.error("--migrate-tenants cannot be combined with --backup/--verify-backup/--all-tenants")
        from . import tenant as _tenant_mod

        results = _tenant_mod.migrate_all_tenants()
        if args.json:
            print(json.dumps({"tenants": results}, indent=2, default=str))
        else:
            for row in results:
                detail = row.get("error") or ""
                print(
                    f"{row.get('tenant_key')}: {row.get('status')}"
                    f" ({row.get('from_version')} -> {row.get('to_version')}) {detail}".rstrip()
                )
            print(f"{len(results)} tenant(s) processed")
        return 1 if any(r.get("status") == "error" for r in results) else 0

    if args.all_tenants:
        if args.backup or args.backup_to or args.verify_backup:
            ap.error("--all-tenants cannot be combined with --backup/--backup-to/--verify-backup")
        status = all_tenants_status()
        if args.json:
            print(json.dumps(status, indent=2, default=str))
        else:
            print(format_all_tenants_status(status))
        return 0 if status.get("ok") else 1

    if args.verify_backup:
        from .commands import execute_action

        result = execute_action(
            "verify_backup", {"path": args.verify_backup}, _cli_context(action="verify_backup")
        ).unwrap()
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(f"Backup verify: {'OK' if result.get('ok') else 'ISSUES/ERROR'}")
            print(f"  - path: {result.get('path')}")
            if result.get("error"):
                print(f"  - error: {result.get('error')}")
            integ = (result.get("integrity") or {}).get("sqlite") or {}
            if integ:
                print(f"  - integrity_check: {integ.get('integrity_check')}")
                print(f"  - foreign_key_violations: {len(integ.get('foreign_key_violations') or [])}")
            sch = result.get("schema") or {}
            if sch:
                print(f"  - user_version: {sch.get('user_version')}")
            if "sha256_match" in result:
                print(f"  - sha256_match: {result.get('sha256_match')}")
            if result.get("sha256_mismatch"):
                print("  - sha256 mismatch: backup file content does not match sidecar digest.")
        return 0 if result.get("ok") else 1

    if args.backup or args.backup_to:
        from .commands import execute_action

        result = execute_action(
            "create_backup",
            {"backup_to": args.backup_to},
            _cli_context(action="create_backup"),
        ).unwrap()
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(f"Backup: {'OK' if result.get('ok') else 'FAILED'}")
            print(f"  - source: {result.get('source')}")
            print(f"  - backup_path: {result.get('backup_path')}")
            if result.get("error"):
                print(f"  - error: {result.get('error')}")
            if result.get("warning"):
                print(f"  - warning: {result.get('warning')}")
            v = result.get("verified") or {}
            if v:
                print(f"  - verified_ok: {v.get('ok')}")
        return 0 if result.get("ok") else 1

    from .commands import execute_action

    report = execute_action(
        "get_health_diagnostics",
        {"check_updates": bool(args.check_updates)},
        _cli_context(action="get_health_diagnostics"),
    ).unwrap()
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(format_health_report(report))
    ok = bool(report.get("ok"))
    if args.strict and ok:
        cons = (report.get("consistency") or {}).get("batch_stock") or {}
        if cons.get("checked") and not cons.get("ok"):
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
