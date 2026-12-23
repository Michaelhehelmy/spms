#!/usr/bin/env python3
"""Split the root/default tenant into a normal tenant and a clean platform DB.

The root database (``PM_DATA_DIR/property_manager.db``) currently doubles as
the default tenant and as the platform/control database. This maintenance
script turns it into a pure platform database (used only by the platform admin,
e.g. admin.spmsos.com) and lifts the existing business data into a normal
file-per-tenant database at ``tenants/<tenant-key>/property_manager.db``.

Safety model
------------
- Refuses while the app may be running (``BEGIN EXCLUSIVE`` with timeout=0).
- Takes a verified pre-split backup before touching anything.
- Copies the database with the SQLite backup API (WAL-safe), then verifies
  ``PRAGMA integrity_check`` and per-table row counts against the source.
- Moves the old root DB aside (never deletes it) and builds a fresh platform DB
  through the normal ``app_core.db.migrate`` path.
- Only platform tables are copied into the new platform DB (``audit_log`` stays
  in the archive unless ``--keep-audit`` is passed).
- Registers the tenant through ``tenant.provision_tenant_data`` and verifies
  the registry row plus the tenant's original business row counts.

Dry-run is the default; nothing is written without ``--confirm``.

Exit codes: 0 ok, 1 failure, 2 refused (preconditions not met).

Examples
--------
  python scripts/split_platform_tenant.py --tenant-key acacia-camp --name "Acacia Camp"
  python scripts/split_platform_tenant.py --tenant-key acacia-camp --name "Acacia Camp" \
      --hostnames booking.acaciacamp.com --confirm
  python scripts/split_platform_tenant.py --tenant-key acacia-camp --platform-password '...' --confirm
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import sqlite3
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_REFUSED = 2

# Tables that belong to the platform/control plane and are copied into the
# fresh platform DB. Everything else stays in the tenant database.
PLATFORM_TABLES = ("saas_tenants", "saas_usage_counters")
AUDIT_TABLE = "audit_log"
BUSINESS_TABLES = ("rooms", "guests", "reservations", "payments")
PLATFORM_DISPLAY_NAME = "SPMS Admin"
PLATFORM_TAGLINE = "Platform administration"
# Tables a normal app open may legitimately rewrite while registering a tenant
# (branding/metadata helpers); they are reported but never treated as data loss.
MUTABLE_METADATA_TABLES = frozenset({"settings", "app_metadata", "roles"})


class _SplitError(RuntimeError):
    """Base error carrying an optional partial report for the JSON output."""

    def __init__(self, message: str, report: dict[str, Any] | None = None):
        super().__init__(message)
        self.report: dict[str, Any] = dict(report or {})


class Refused(_SplitError):
    """Precondition not met; nothing was changed (exit 2)."""


class Failed(_SplitError):
    """The operation started but could not complete (exit 1)."""


# ── CLI ──────────────────────────────────────────────────────────────────


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="split_platform_tenant.py",
        description=(
            "Split the root/default tenant into a normal tenant DB and a clean platform DB.\n"
            "Dry-run by default; pass --confirm to execute."
        ),
        formatter_class=argparse.RawTextHelpFormatter,
    )
    ap.add_argument("--tenant-key", required=True, help="Canonical tenant slug for the split tenant (e.g. acacia-camp)")
    ap.add_argument("--data-dir", default=None, help="DATA_DIR root (default: PM_DATA_DIR / app default)")
    ap.add_argument("--name", default=None, help="Display name registered for the tenant (default: slug)")
    ap.add_argument("--plan", default=None, help="Plan name registered for the tenant (default: local_free)")
    ap.add_argument(
        "--hostnames",
        default=None,
        help="Comma-separated CUSTOM domains for the tenant (never <tenant>.<platform-base-domain>)",
    )
    ap.add_argument(
        "--platform-password",
        default=None,
        help="Super password for the new platform DB (default: generate a strong one and print it once)",
    )
    ap.add_argument(
        "--keep-audit",
        action="store_true",
        help="Copy audit_log into the platform DB (default: it stays in the archived pre-split DB)",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan only (default)")
    mode.add_argument("--confirm", action="store_true", help="Execute the split (writes files)")
    return ap.parse_args(argv)


def _apply_data_dir(data_dir: Path) -> None:
    """Point already-imported app_core path globals at ``data_dir``.

    Subprocess runs set ``PM_DATA_DIR`` before importing app_core, so this is a
    no-op there; it only matters when ``main()`` is called more than once in a
    single interpreter with different ``--data-dir`` values.
    """
    try:
        from app_core import db as _db
        from app_core import paths as _paths

        if Path(_paths.DATA_DIR).resolve() == data_dir:
            return
        _paths.DATA_DIR = data_dir
        _paths.DB_PATH = data_dir / "property_manager.db"
        _paths.EXPORT_DIR = data_dir / "exports"
        _paths.INVOICE_DIR = data_dir / "invoices"
        _paths.BASE_DIR = data_dir
        _db.DATA_DIR = data_dir
        _db.BASE_DIR = data_dir
        _db.DB_PATH = _paths.DB_PATH
        try:
            _db.close()
        except Exception:
            pass
    except Exception:
        pass


# ── Small SQLite helpers ─────────────────────────────────────────────────


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _connect(path: Path, *, timeout: float = 30.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str, schema: str = "main") -> bool:
    # schema is an internal constant ('main'/'old'), never user input.
    sql = f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=? LIMIT 1"
    return bool(conn.execute(sql, (table,)).fetchone())


def _table_columns(conn: sqlite3.Connection, table: str, schema: str = "main") -> list[str]:
    # Identifier quoted/escaped, schema is an internal constant.
    pragma_sql = f"PRAGMA {schema}.table_info({_quote_ident(table)})"
    rows = conn.execute(pragma_sql).fetchall()  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - internal schema constant, identifier quoted/escaped
    return [str(r[1]) for r in rows]


def _table_names(conn: sqlite3.Connection, schema: str = "main") -> list[str]:
    # Schema is an internal constant; no user input is interpolated.
    names_sql = f"SELECT name FROM {schema}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    rows = conn.execute(names_sql).fetchall()  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - internal schema constant, identifier quoted/escaped
    return [str(r[0]) for r in rows]


def _table_counts(conn: sqlite3.Connection, schema: str = "main") -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in _table_names(conn, schema):
        ident = _quote_ident(table)
        try:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {schema}.{ident}").fetchone()[0])  # nosec B608 - identifiers quoted/escaped, schema is a constant; values bound; nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
        except sqlite3.Error:
            continue
    return counts


def _counts_for_path(path: Path) -> dict[str, int]:
    conn = _connect(path)
    try:
        return _table_counts(conn)
    finally:
        conn.close()


def _user_version(path: Path) -> int | None:
    try:
        conn = _connect(path)
        try:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _integrity(path: Path) -> tuple[bool, dict[str, Any]]:
    conn = _connect(path)
    try:
        rows = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
        try:
            fk = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        except sqlite3.Error:
            fk = -1
    finally:
        conn.close()
    return rows == ["ok"], {"sqlite": rows[:20], "foreign_key_violations": fk}


def _snapshot_db(src: Path, dst: Path) -> None:
    """Consistent copy of a (possibly live) SQLite DB via the online backup API."""
    src_conn = sqlite3.connect(str(src), timeout=30.0)
    try:
        dst_conn = sqlite3.connect(str(dst), timeout=30.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _tenant_db_state(path: Path) -> dict[str, Any]:
    """Inspect a would-be tenant DB: exists / bytes / non-empty row counts."""
    state: dict[str, Any] = {"path": str(path), "exists": path.is_file(), "bytes": 0, "has_data": False, "row_counts": {}}
    if not path.is_file():
        return state
    try:
        state["bytes"] = path.stat().st_size
    except OSError:
        pass
    if state["bytes"] == 0:
        return state
    try:
        counts = _counts_for_path(path)
    except sqlite3.Error as exc:
        # An unreadable/foreign file must never be overwritten silently.
        state.update({"has_data": True, "error": f"cannot inspect existing tenant DB: {exc}"})
        return state
    state["row_counts"] = counts
    state["has_data"] = any(int(n) > 0 for n in counts.values())
    return state


# ── App-running guard ────────────────────────────────────────────────────


def _acquire_exclusive(db_path: Path) -> str | None:
    """Try BEGIN EXCLUSIVE with timeout=0, release immediately. Error text or None."""
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 0")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("ROLLBACK")
        return None
    except sqlite3.Error as exc:
        return str(exc)
    finally:
        if conn is not None:
            conn.close()


def _assert_app_stopped(db_path: Path) -> None:
    err = _acquire_exclusive(db_path)
    if err:
        raise Refused(f"database is in use ({err}); stop spms-web first")


def _checkpoint(db_path: Path) -> dict[str, Any]:
    """TRUNCATE-checkpoint the WAL so the DB file can be moved atomically."""
    conn = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        conn.close()
    busy, log_frames, checkpointed = (int(row[0]), int(row[1]), int(row[2])) if row else (0, -1, -1)
    if busy:
        raise Refused("could not checkpoint the WAL (database busy); stop spms-web first")
    return {"busy": busy, "log_frames": log_frames, "checkpointed_frames": checkpointed}


def _move_sidecars(db_path: Path, archive: Path) -> dict[str, str]:
    moved: dict[str, str] = {}
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(db_path) + suffix)
        if side.exists():
            target = Path(str(archive) + suffix)
            os.replace(side, target)
            moved[suffix] = str(target)
    return moved


# ── Artifact copy / platform table copy ──────────────────────────────────


def _copy_artifacts(src_dir: Path, dst_dir: Path, *, dry_run: bool) -> dict[str, Any]:
    """Copy files from one artifact dir into another (copy only, never move)."""
    result: dict[str, Any] = {
        "source": str(src_dir),
        "destination": str(dst_dir),
        "planned": 0,
        "copied": 0,
        "skipped_existing": 0,
        "conflicts": [],
        "copied_files": [],
    }
    if not src_dir.is_dir():
        result["note"] = "source directory missing"
        return result
    for src in sorted(src_dir.rglob("*")):
        if not src.is_file() or src.is_symlink():
            continue
        rel = src.relative_to(src_dir)
        dst = dst_dir / rel
        if dst.exists():
            result["skipped_existing"] += 1
            try:
                if dst.stat().st_size != src.stat().st_size:
                    result["conflicts"].append(str(rel))
            except OSError:
                pass
            continue
        if dry_run:
            result["planned"] += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        result["copied"] += 1
        if len(result["copied_files"]) < 50:
            result["copied_files"].append(str(rel))
    return result


def _copy_platform_tables(new_db: Path, archive: Path, *, keep_audit: bool) -> dict[str, Any]:
    """Copy platform tables from the archived DB into the fresh platform DB.

    Column lists are resolved from both schemas (destination order, source
    presence), so older archives with fewer columns still copy cleanly.
    """
    tables = list(PLATFORM_TABLES) + ([AUDIT_TABLE] if keep_audit else [])
    report: dict[str, Any] = {"tables": {}, "skipped": {}, "archive": str(archive)}
    conn = sqlite3.connect(str(new_db), timeout=30.0, isolation_level=None)
    try:
        conn.execute("ATTACH DATABASE ? AS old", (str(archive),))
        try:
            for table in tables:
                if not _table_exists(conn, table, "main"):
                    report["skipped"][table] = "table missing in new platform DB"
                    continue
                if not _table_exists(conn, table, "old"):
                    report["skipped"][table] = "table missing in archived DB"
                    continue
                dest_cols = _table_columns(conn, table, "main")
                src_cols = set(_table_columns(conn, table, "old"))
                cols = [c for c in dest_cols if c in src_cols]
                if not cols:
                    report["skipped"][table] = "no shared columns"
                    continue
                col_sql = ", ".join(_quote_ident(c) for c in cols)
                cur = conn.execute(
                    f"INSERT INTO main.{_quote_ident(table)} ({col_sql}) "  # nosec B608 - identifiers quoted/escaped, schema is a constant; values bound; nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
                    f"SELECT {col_sql} FROM old.{_quote_ident(table)}"
                )
                report["tables"][table] = int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)
        finally:
            conn.execute("DETACH DATABASE old")
    finally:
        conn.close()
    return report


# ── Hostname / registry helpers ──────────────────────────────────────────


def _parse_hostnames(raw: Any, tenant: Any) -> list[str] | None:
    if raw is None:
        return None
    base = str(tenant.tenant_base_domain() or "").strip().lower()
    out: list[str] = []
    for part in str(raw).split(","):
        host = str(part or "").strip().lower().split(":", 1)[0].rstrip(".")
        if not host:
            continue
        if base and (host == base or host.endswith("." + base)):
            raise Refused(
                f"hostname {host!r} is part of the platform domain {base!r}; "
                f"--hostnames takes CUSTOM domains only (never <tenant>.{base})"
            )
        if "." not in host or ".." in host or len(host) > 253:
            raise Refused(f"invalid hostname: {host!r}")
        out.append(host)
    return sorted(set(out))


def _claimed_hostnames(root_db: Path, *, exclude_key: str) -> dict[str, str]:
    """hostname -> tenant_key claims from the current platform registry."""
    claims: dict[str, str] = {}
    conn = sqlite3.connect(str(root_db), timeout=10.0)
    try:
        if not _table_exists(conn, "saas_tenants"):
            return {}
        rows = conn.execute("SELECT tenant_key, metadata_json FROM saas_tenants ORDER BY id ASC").fetchall()
    finally:
        conn.close()
    for key, metadata_json in rows:
        owner = str(key or "").strip()
        if not owner or owner == exclude_key:
            continue
        try:
            meta = json.loads(str(metadata_json or "{}"))
        except Exception:
            continue
        hosts = meta.get("hostnames") if isinstance(meta, dict) else None
        if not isinstance(hosts, (list, tuple)):
            continue
        for raw in hosts:
            host = str(raw or "").strip().lower().split(":", 1)[0].rstrip(".")
            if host and host not in claims:
                claims[host] = owner
    return claims


# ── Report helpers ──────────────────────────────────────────────────────


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _unique_path(path: Path) -> Path:
    candidate = path
    n = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def _generate_password() -> str:
    return secrets.token_urlsafe(24)


def _verify_copy(src: Path, dst: Path, source_counts: dict[str, int]) -> dict[str, Any]:
    src_ok, src_integrity = _integrity(src)
    dst_ok, dst_integrity = _integrity(dst)
    try:
        dst_counts = _counts_for_path(dst)
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "error": f"cannot read tenant copy: {exc}",
            "source_integrity": src_integrity,
            "copy_integrity": dst_integrity,
        }
    mismatches = {
        table: {"source": count, "copy": dst_counts.get(table)}
        for table, count in source_counts.items()
        if dst_counts.get(table) != count
    }
    extra = {t: n for t, n in dst_counts.items() if t not in source_counts}
    return {
        "ok": bool(src_ok and dst_ok and not mismatches and not extra),
        "source_integrity": src_integrity,
        "copy_integrity": dst_integrity,
        "source_tables": len(source_counts),
        "copy_tables": len(dst_counts),
        "source_user_version": _user_version(src),
        "copy_user_version": _user_version(dst),
        "row_count_mismatches": mismatches,
        "extra_tables_in_copy": extra,
    }


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, default=str))


def _summary(payload: dict[str, Any]) -> None:
    lines = ["", "SPMS platform/tenant split"]
    if payload.get("ok"):
        lines.append(f"  mode:   {payload.get('mode')}")
        lines.append(f"  tenant: {payload.get('tenant_key')}")
        paths = payload.get("paths") or payload.get("planned") or {}
        if isinstance(paths, dict):
            for key in ("tenant_db", "backup", "pre_split_archive"):
                if paths.get(key):
                    lines.append(f"  {key}: {paths[key]}")
        if payload.get("platform_password_generated"):
            lines.append("  platform password: generated (printed once in the JSON output above)")
        if payload.get("rollback"):
            lines.append(f"  rollback: {payload['rollback']}")
    else:
        lines.append(f"  {'REFUSED' if payload.get('refused') else 'FAILED'}: {payload.get('error')}")
        if payload.get("rollback"):
            lines.append(f"  rollback: {payload['rollback']}")
    print("\n".join(lines), file=sys.stderr)


# ── Main flow ───────────────────────────────────────────────────────────


def _execute(args: argparse.Namespace) -> dict[str, Any]:
    from app_core import db as app_db
    from app_core import doctor, paths, services, tenant

    data_dir = Path(paths.DATA_DIR)
    root_db = Path(paths.DB_PATH)
    slug = str(args.tenant_key or "").strip()

    if not tenant.is_valid_tenant_slug(slug):
        raise Refused(
            f"invalid or reserved --tenant-key {slug!r}: use a canonical slug like 'acacia-camp' "
            "(not the default tenant, not a reserved name)"
        )
    if not root_db.is_file() or root_db.stat().st_size == 0:
        raise Refused(f"root database not found or empty: {root_db}")

    tenant_dir = Path(paths.tenant_data_dir(slug))
    tenant_db = tenant_dir / "property_manager.db"
    tenant_exports = Path(paths.tenant_export_dir(slug))
    tenant_invoices = Path(paths.tenant_invoice_dir(slug))

    tenant_state = _tenant_db_state(tenant_db)
    if tenant_state.get("has_data"):
        raise Refused(
            f"tenant database already exists with data: {tenant_db} "
            f"(row_counts={tenant_state.get('row_counts') or tenant_state.get('error')}); refusing to overwrite it"
        )

    # Safety: app must not be holding the root DB.
    _assert_app_stopped(root_db)

    root_ok, root_integrity = _integrity(root_db)
    if not root_ok:
        raise Refused(f"root database failed PRAGMA integrity_check: {root_integrity}")

    hostnames = _parse_hostnames(args.hostnames, tenant)
    if hostnames:
        claimed = _claimed_hostnames(root_db, exclude_key=slug)
        conflicts = {h: claimed[h] for h in hostnames if h in claimed}
        if conflicts:
            raise Refused(
                "hostname(s) already claimed by another tenant in the platform registry: "
                + ", ".join(f"{h} ({owner})" for h, owner in sorted(conflicts.items()))
                + "; clear them from that tenant (admin UI or SQL) or omit --hostnames"
            )

    provided_password = str(args.platform_password or "")
    if provided_password and len(provided_password) < 6:
        raise Refused("--platform-password must be at least 6 characters")

    source_counts = _counts_for_path(root_db)
    root_exports = Path(paths.EXPORT_DIR)
    root_invoices = Path(paths.INVOICE_DIR)
    planned_exports = _copy_artifacts(root_exports, tenant_exports, dry_run=True)
    planned_invoices = _copy_artifacts(root_invoices, tenant_invoices, dry_run=True)

    stamp = _stamp()
    archive = _unique_path(data_dir / f"property_manager.pre-split-{stamp}.db")
    backup_path = _unique_path(data_dir / f"property_manager.pre-split-backup-{stamp}.db")

    report: dict[str, Any] = {
        "ok": False,
        "report_version": 1,
        "tenant_key": slug,
        "data_dir": str(data_dir),
        "root_db": str(root_db),
        "tenant_db": str(tenant_db),
        "root_user_version": _user_version(root_db),
        "source_tables": len(source_counts),
        "source_rows_total": sum(source_counts.values()),
        "source_row_counts": source_counts,
        "audit_log": (
            "copied into the platform DB (--keep-audit)"
            if args.keep_audit
            else f"left in the archived DB ({archive}); pass --keep-audit to copy it"
        ),
    }

    if not args.confirm:
        report["mode"] = "dry-run"
        report["planned"] = {
            "tenant_dir": str(tenant_dir),
            "tenant_db": str(tenant_db),
            "tenant_exports": str(tenant_exports),
            "tenant_invoices": str(tenant_invoices),
            "backup": str(backup_path),
            "pre_split_archive": str(archive),
            "exports_files": planned_exports,
            "invoices_files": planned_invoices,
            "platform_tables": list(PLATFORM_TABLES) + ([AUDIT_TABLE] if args.keep_audit else []),
            "platform_password": (
                "generated on --confirm (printed once)" if not provided_password else "provided (never printed)"
            ),
        }
        report["planned_actions"] = [
            f"take a verified backup of {root_db} -> {backup_path}",
            f"copy {root_db} -> {tenant_db} with the SQLite backup API (WAL-safe) and verify integrity + row counts",
            f"copy {planned_exports['planned']} export file(s) -> {tenant_exports} (copy only, never move)",
            f"copy {planned_invoices['planned']} invoice file(s) -> {tenant_invoices} (copy only, never move)",
            f"checkpoint the WAL and move {root_db} -> {archive} (never deleted)",
            f"create and migrate a fresh platform DB at {root_db}",
            "copy platform tables into it: "
            + ", ".join(list(PLATFORM_TABLES) + ([AUDIT_TABLE] if args.keep_audit else [])),
            "set the platform super password "
            + ("(generated, printed once)" if not provided_password else "(provided)"),
            f"reset platform branding to {PLATFORM_DISPLAY_NAME!r}",
            f"register tenant {slug!r} via tenant.provision_tenant_data(...)",
            "verify the registry row, the tenant row counts and that the platform DB has no business rows",
        ]
        report["ok"] = True
        report["rollback"] = "dry-run made no changes; nothing to roll back."
        return report

    report["mode"] = "confirm"

    # ── Verified pre-split backup ───────────────────────────────────────
    backup = doctor.create_backup(backup_path)
    if not backup.get("ok") or not (backup.get("verified") or {}).get("ok"):
        detail = backup.get("error") or (backup.get("verified") or {}).get("error") or "unknown error"
        raise Failed(f"verified pre-split backup failed: {detail}")
    report["backup"] = {
        "path": str(backup.get("backup_path") or backup_path),
        "ok": True,
        "verified": True,
        "sha256": backup.get("sha256"),
        "sha256_path": backup.get("sha256_path"),
        "meta_path": backup.get("meta_path"),
    }

    # ── Step 1: copy the root DB into the tenant slot and verify ───────
    tenant_dir.mkdir(parents=True, exist_ok=True)
    tenant_exports.mkdir(parents=True, exist_ok=True)
    tenant_invoices.mkdir(parents=True, exist_ok=True)
    _snapshot_db(root_db, tenant_db)
    verification = _verify_copy(root_db, tenant_db, source_counts)
    report["step1_verify"] = verification
    if not verification.get("ok"):
        raise Failed(
            f"tenant copy verification failed ({tenant_db}); the root DB was NOT modified. "
            f"mismatches={verification.get('row_count_mismatches')} "
            f"integrity={verification.get('copy_integrity')}",
            report=report,
        )
    report["artifacts"] = {
        "exports": _copy_artifacts(root_exports, tenant_exports, dry_run=False),
        "invoices": _copy_artifacts(root_invoices, tenant_invoices, dry_run=False),
    }

    # ── Step 2: archive the old root DB, build a fresh platform DB ─────
    app_db.close()
    try:
        _assert_app_stopped(root_db)
        report["wal_checkpoint"] = _checkpoint(root_db)
        _assert_app_stopped(root_db)
        os.replace(root_db, archive)
        report["pre_split_archive"] = str(archive)
        report["sidecars_moved"] = _move_sidecars(root_db, archive)

        with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
            migrate_action = app_db.migrate()
        report["platform_db_migrate_action"] = migrate_action
        report["platform_tables_copied"] = _copy_platform_tables(
            root_db, archive, keep_audit=bool(args.keep_audit)
        )

        # ── Step 3: platform admin + tenant registration ───────────────
        password = provided_password or _generate_password()
        generated = not provided_password
        with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
            services.set_setting("app_display_name", PLATFORM_DISPLAY_NAME)
            services.set_setting("property_name", PLATFORM_DISPLAY_NAME)
            services.set_setting("app_tagline", PLATFORM_TAGLINE)
            services.set_setting("branding_configured", "true")
            if services.has_super_password():
                services.reset_super_password(password, reason="platform-split")
            else:
                services.set_super_password(password)
            report["platform_password_verified"] = bool(services.verify_password(password))
            report["platform_branding"] = {
                "app_display_name": services.get_app_display_name(),
                "app_tagline": services.get_app_tagline(),
                "branding_configured": services.is_branding_configured(),
            }
            tenant_row = tenant.provision_tenant_data(
                slug,
                name=args.name or None,
                plan_name=args.plan or None,
                hostnames=hostnames,
            )
            registry_row = tenant.get_tenant(slug)

        if generated:
            report["platform_password_generated"] = password
        report["platform_password_source"] = "generated" if generated else "provided"
        if not report.get("platform_password_verified"):
            raise Failed("platform super password did not verify after being set", report=report)
        if not registry_row:
            raise Failed(f"tenant registry row for {slug!r} is missing after provisioning", report=report)

        report["registry"] = {
            key: registry_row.get(key) for key in ("tenant_key", "name", "plan_name", "status")
        }
        report["registry_hostnames"] = list((registry_row.get("metadata") or {}).get("hostnames") or [])
        report["provision_result"] = {
            key: tenant_row.get(key) for key in ("tenant_key", "name", "plan_name", "status")
        } if isinstance(tenant_row, dict) else {}

        # ── Final verification ─────────────────────────────────────────
        platform_counts = _counts_for_path(root_db)
        tenant_counts = _counts_for_path(tenant_db)
        business_expected = {t: source_counts.get(t, 0) for t in BUSINESS_TABLES}
        business_actual = {t: tenant_counts.get(t, 0) for t in BUSINESS_TABLES}
        mismatched_business = {
            t: {"source": expected, "tenant": business_actual[t]}
            for t, expected in business_expected.items()
            if business_actual[t] != expected
        }
        lost_tables = {
            t: {"source": count, "tenant": tenant_counts.get(t, 0)}
            for t, count in source_counts.items()
            if t not in MUTABLE_METADATA_TABLES and tenant_counts.get(t, 0) < count
        }
        platform_business_rows = {t: platform_counts.get(t, 0) for t in BUSINESS_TABLES}
        report["row_counts"] = {
            "source": source_counts,
            "tenant_after": tenant_counts,
            "platform_after": platform_counts,
        }
        report["business_row_counts"] = {"source": business_expected, "tenant_after": business_actual}
        report["tenant_row_counts_match"] = not mismatched_business
        report["tenant_lost_rows"] = lost_tables
        report["platform_business_rows"] = platform_business_rows
        if mismatched_business:
            raise Failed(f"tenant business row counts changed: {mismatched_business}", report=report)
        if lost_tables:
            raise Failed(f"tenant tables lost rows during registration: {lost_tables}", report=report)
        if any(int(n) > 0 for n in platform_business_rows.values()):
            raise Failed(
                f"new platform DB is not clean (business rows present): {platform_business_rows}",
                report=report,
            )

        report["paths"] = {
            "root_db": str(root_db),
            "tenant_dir": str(tenant_dir),
            "tenant_db": str(tenant_db),
            "tenant_exports": str(tenant_exports),
            "tenant_invoices": str(tenant_invoices),
            "backup": str(report.get("backup", {}).get("path") or backup_path),
            "pre_split_archive": str(archive),
        }
        report["ok"] = True
        report["rollback"] = (
            f"Stop spms-web. To roll back: move {archive} back to {root_db} "
            f"(and {archive}-wal/-shm back to {root_db}-wal/-shm if present), then restart. "
            f"The split tenant DB at {tenant_db} is kept; remove it only after the platform DB is restored."
        )
        return report
    except _SplitError as exc:
        partial = dict(report)
        partial.setdefault(
            "rollback",
            f"Stop spms-web, then move {archive} back to {root_db} "
            f"(and {archive}-wal/-shm back to {root_db}-wal/-shm if present). "
            f"The tenant copy at {tenant_db} is kept; remove it only after the platform DB is restored.",
        )
        exc.report = {**partial, **exc.report}
        raise
    except Exception as exc:  # noqa: BLE001 - reported as a structured failure
        partial = dict(report)
        partial["rollback"] = (
            f"Stop spms-web, then move {archive} back to {root_db} "
            f"(and {archive}-wal/-shm back to {root_db}-wal/-shm if present). "
            f"The tenant copy at {tenant_db} is kept; remove it only after the platform DB is restored."
        )
        raise Failed(f"{type(exc).__name__}: {exc}", report=partial) from exc


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    # PM_DATA_DIR (and the control-plane context) must be in place before
    # app_core is first imported.
    if args.data_dir:
        os.environ["PM_DATA_DIR"] = str(Path(args.data_dir).expanduser())
    os.environ.pop("SPMS_TENANT_ID", None)

    from app_core import paths

    if args.data_dir:
        _apply_data_dir(Path(args.data_dir).expanduser().resolve())

    try:
        payload = _execute(args)
    except Refused as exc:
        payload = dict(exc.report)
        payload.update({"ok": False, "refused": True, "tenant_key": args.tenant_key, "error": str(exc)})
        _emit(payload)
        _summary(payload)
        return EXIT_REFUSED
    except Failed as exc:
        payload = dict(exc.report)
        payload.update({"ok": False, "refused": False, "tenant_key": args.tenant_key, "error": str(exc)})
        _emit(payload)
        _summary(payload)
        return EXIT_FAILURE
    except Exception as exc:  # noqa: BLE001 - CLI boundary: structured failure, never a bare traceback on stdout
        traceback.print_exc(file=sys.stderr)
        payload = {
            "ok": False,
            "refused": False,
            "tenant_key": args.tenant_key,
            "error": f"{type(exc).__name__}: {paths.redact_sensitive(exc, 500)}",
        }
        _emit(payload)
        _summary(payload)
        return EXIT_FAILURE

    _emit(payload)
    _summary(payload)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
