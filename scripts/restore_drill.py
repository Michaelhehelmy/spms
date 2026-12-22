#!/usr/bin/env python3
"""Restore drill: restore a backup into scratch space, verify it, and measure RTO.

A drill takes a backup (local path or storage/R2 key), restores it through the
SQLite backup API into a fresh SCRATCH directory, runs ``PRAGMA integrity_check``,
optionally verifies expected tables/row counts against a manifest, and emits a
JSON report with per-step timings. ``rto_seconds`` in the report is the measured
restore-to-verified time and is the input for the documented RTO target.

Safety: the drill NEVER writes to live data. The scratch directory must be
outside the live DATA_DIR (checked on resolved paths); the restored copy is
written to a fresh unique subdirectory, never over an existing DB file.

Manifest shapes accepted by --manifest:
  - ``{"tables": {"rooms": 3, ...}}`` or ``{"row_counts": {...}}``
  - an ``--all-tenants`` manifest from ``scripts/tenant_backup.py``
    (``{"tenants": [{"slug": ..., "tables": {...}, "sha256": ...}]}``; select an
    entry with --tenant-slug, or by matching the backup sha256)
  - a doctor backup ``.meta.json`` sidecar (sha256/schema only - verified when it
    matches the source backup)

Examples:
  python scripts/restore_drill.py --backup /var/lib/spms/backups/sunrise-camp/backup-20261222T021500Z.db
  python scripts/restore_drill.py --backup backups/sunrise-camp/backup-20261222T021500Z.db --from-storage
  python scripts/restore_drill.py --backup <db> --manifest /var/lib/spms/backups/manifest-latest.json --tenant-slug sunrise-camp
  python scripts/restore_drill.py --backup <db> --report /var/log/spms/restore-drill.json --cleanup
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _is_within(path: Path, root: Path) -> bool:
    """True when path == root or lives under root (resolved, no symlink tricks)."""
    try:
        p = Path(path).expanduser().resolve(strict=False)
        r = Path(root).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    return p == r or r in p.parents


def _live_data_dir() -> Path:
    from app_core import paths

    return Path(paths.DATA_DIR).expanduser().resolve(strict=False)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_db(src_path: Path, dst_path: Path) -> None:
    """Restore-copy via the sqlite3 backup API (dst is a scratch file)."""
    src = sqlite3.connect(str(src_path))
    try:
        dst = sqlite3.connect(str(dst_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _fetch_from_storage(key: str, dest_dir: Path) -> Path:
    """Download a backup object from the configured storage backend.

    Verifies the ``<key>.sha256`` sidecar when present (same contract as
    ``scripts/tenant_backup.py --restore-from-storage``).
    """
    from app_core import storage as storage_mod

    backend = storage_mod.get_storage()
    data = backend.get_bytes(key)
    dest_dir.mkdir(parents=True, exist_ok=True)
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


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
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


def _expected_from_manifest(
    manifest: dict, *, tenant_slug: str | None = None, sha256: str | None = None
) -> dict:
    """Normalize a supported manifest shape to {tenant, tables, sha256}."""
    if not isinstance(manifest, dict):
        raise ValueError("manifest is not a JSON object")
    out: dict = {"tenant": None, "tables": None, "sha256": None}
    entries = manifest.get("tenants")
    if isinstance(entries, list) and entries:
        entry = None
        if tenant_slug:
            entry = next((e for e in entries if isinstance(e, dict) and e.get("slug") == tenant_slug), None)
            if entry is None:
                raise ValueError(f"tenant {tenant_slug!r} not found in manifest")
        elif sha256:
            entry = next((e for e in entries if isinstance(e, dict) and e.get("sha256") == sha256), None)
        if entry is None and len(entries) == 1 and isinstance(entries[0], dict):
            entry = entries[0]
        if entry is None:
            raise ValueError("manifest has multiple tenants; pass --tenant-slug (or match the backup sha256)")
        out["tenant"] = entry.get("slug")
        out["sha256"] = entry.get("sha256")
        tables = entry.get("tables") or entry.get("row_counts")
    else:
        out["sha256"] = manifest.get("sha256")
        tables = manifest.get("tables") or manifest.get("row_counts")
    if isinstance(tables, dict):
        normalized: dict[str, int] = {}
        for name, value in tables.items():
            try:
                normalized[str(name)] = int(value)
            except (TypeError, ValueError):
                continue
        out["tables"] = normalized
    return out


def _verify_against_manifest(target: Path, manifest_path: Path, *, tenant_slug: str | None, source_sha: str | None) -> dict:
    """Compare restored tables/row counts (and sha256) with a manifest."""
    section: dict = {"path": str(manifest_path), "tenant": None, "checked": False, "ok": False}
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        expected = _expected_from_manifest(manifest, tenant_slug=tenant_slug, sha256=source_sha)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        section["error"] = str(exc)
        return section
    section["tenant"] = expected.get("tenant")
    expected_tables = expected.get("tables")
    expected_sha = expected.get("sha256")
    if expected_sha and source_sha:
        section["sha256_expected"] = expected_sha
        section["sha256_match"] = bool(expected_sha == source_sha)
    elif expected_sha:
        section["sha256_expected"] = expected_sha
        section["sha256_match"] = None
    sha_ok = section.get("sha256_match") is not False
    if not expected_tables:
        section["ok"] = bool(sha_ok and expected_sha)
        if not expected_sha:
            section["error"] = "manifest has no table row counts or sha256 to verify"
        return section

    conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=10.0)
    try:
        actual = _table_counts(conn)
    finally:
        conn.close()
    expected_names = set(expected_tables)
    actual_names = set(actual)
    missing = sorted(expected_names - actual_names)
    extra = sorted(actual_names - expected_names)
    mismatches = [
        {"table": name, "expected": expected_tables[name], "actual": actual[name]}
        for name in sorted(expected_names & actual_names)
        if expected_tables[name] != actual[name]
    ]
    section.update(
        checked=True,
        tables_expected=len(expected_tables),
        tables_verified=len(expected_names & actual_names),
        tables_missing=missing,
        tables_extra=extra,
        row_count_mismatches=mismatches,
    )
    section["ok"] = bool(not missing and not mismatches and sha_ok)
    return section


def run_drill(
    backup: str,
    *,
    from_storage: bool = False,
    scratch_dir: str | Path | None = None,
    manifest: str | Path | None = None,
    tenant_slug: str | None = None,
    write_manifest: str | Path | None = None,
    cleanup: bool = False,
) -> dict:
    """Run one restore drill and return the JSON report (never touches live data)."""
    started = _now_iso()
    t0 = time.perf_counter()
    timings: dict[str, float] = {}
    live = _live_data_dir()

    if scratch_dir is not None:
        scratch = Path(scratch_dir).expanduser().resolve(strict=False)
    else:
        scratch = Path(tempfile.gettempdir()).resolve(strict=False) / f"spms-restore-drill-{_stamp()}-{os.getpid()}"

    report: dict = {
        "ok": False,
        "mode": "restore-drill",
        "started_at": started,
        "source": {"kind": "storage" if from_storage else "local", "value": str(backup)},
        "live_data_dir": str(live),
        "scratch_dir": str(scratch),
        "refused": False,
    }

    # ── Never target live data ───────────────────────────────────────────
    if _is_within(scratch, live):
        report.update(
            refused=True,
            error=f"refusing to use a scratch directory inside the live DATA_DIR: {scratch}",
        )
        report.update(finished_at=_now_iso(), timings=timings, rto_seconds=0.0)
        return report

    drill_dir = scratch / f"drill-{_stamp()}-{os.getpid()}"
    counter = 2
    while drill_dir.exists():
        drill_dir = scratch / f"drill-{_stamp()}-{os.getpid()}-{counter}"
        counter += 1
    target = drill_dir / "property_manager.db"
    if _is_within(target, live):  # defense in depth after path joins
        report.update(refused=True, error=f"refusing to restore over live data: {target}")
        report.update(finished_at=_now_iso(), timings=timings, rto_seconds=0.0)
        return report

    try:
        # ── 1) Resolve the backup (local path or storage key) ───────────
        t = time.perf_counter()
        try:
            if from_storage:
                source = _fetch_from_storage(str(backup), drill_dir / "download")
            else:
                source = Path(backup).expanduser().resolve()
                if not source.is_file():
                    raise FileNotFoundError(f"backup not found: {source}")
        except Exception as exc:
            report["error"] = f"could not resolve backup: {exc}"
            return report
        source_sha = _sha256_file(source)
        report["source"].update(path=str(source), bytes=source.stat().st_size, sha256=source_sha)
        timings["resolve_s"] = round(time.perf_counter() - t, 3)

        # ── 2) Restore into scratch ──────────────────────────────────────
        t = time.perf_counter()
        drill_dir.mkdir(parents=True, exist_ok=True)
        try:
            _copy_db(source, target)
        except (OSError, sqlite3.Error) as exc:
            report["error"] = f"restore into scratch failed: {exc}"
            return report
        report["restored_path"] = str(target)
        report["restored_bytes"] = target.stat().st_size if target.exists() else 0
        timings["restore_s"] = round(time.perf_counter() - t, 3)

        # ── 3) Integrity ────────────────────────────────────────────────
        t = time.perf_counter()
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=10.0)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            integrity_values = [str(r[0]) for r in rows]
            fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            table_count = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
        finally:
            conn.close()
        integrity_ok = len(integrity_values) == 1 and integrity_values[0].strip().lower() == "ok"
        report["integrity"] = {
            "ok": integrity_ok,
            "integrity_check": integrity_values[:10],
            "foreign_key_violations": len(fk),
            "user_version": user_version,
            "table_count": table_count,
        }
        timings["integrity_s"] = round(time.perf_counter() - t, 3)

        # ── 4) Optional baseline manifest write ─────────────────────────
        if write_manifest:
            t = time.perf_counter()
            conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=10.0)
            try:
                counts = _table_counts(conn)
            finally:
                conn.close()
            baseline = {
                "app": "spms",
                "kind": "restore-drill-manifest",
                "generated_at": _now_iso(),
                "source": str(source),
                "sha256": source_sha,
                "user_version": user_version,
                "tables": counts,
            }
            out = Path(write_manifest).expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
            report["manifest_written"] = str(out)
            timings["manifest_write_s"] = round(time.perf_counter() - t, 3)

        # ── 5) Manifest verification ────────────────────────────────────
        if manifest:
            t = time.perf_counter()
            report["manifest"] = _verify_against_manifest(
                target, Path(manifest), tenant_slug=tenant_slug, source_sha=source_sha
            )
            timings["manifest_s"] = round(time.perf_counter() - t, 3)

        manifest_ok = (report.get("manifest") or {}).get("ok", True)
        report["ok"] = bool(integrity_ok and manifest_ok)
        return report
    except Exception as exc:  # noqa: BLE001 - drill reports, never tracebacks
        report["ok"] = False
        report["error"] = f"drill failed: {exc}"
        return report
    finally:
        timings["total_s"] = round(time.perf_counter() - t0, 3)
        report["rto_seconds"] = timings["total_s"]
        report["finished_at"] = _now_iso()
        report["timings"] = timings
        if cleanup and report.get("ok"):
            shutil.rmtree(drill_dir, ignore_errors=True)
            report["cleanup"] = "removed"
        else:
            report["cleanup"] = "kept"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Restore a backup into scratch, verify integrity/manifest, and report RTO (never touches live data).",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "Scratch must be outside the live DATA_DIR; the drill refuses otherwise.\n"
            "Exit codes: 0 ok, 1 drill failed, 2 refused/invalid input."
        ),
    )
    ap.add_argument("--backup", required=True, help="Backup file path, or storage key with --from-storage")
    ap.add_argument("--from-storage", dest="from_storage", action="store_true", help="Treat --backup as a storage key")
    ap.add_argument(
        "--scratch-dir",
        dest="scratch_dir",
        default=None,
        help="Scratch root (default: a fresh dir under the system temp dir; must be outside DATA_DIR)",
    )
    ap.add_argument("--manifest", default=None, help="Manifest JSON to verify restored tables/row counts against")
    ap.add_argument("--tenant-slug", dest="tenant_slug", default=None, help="Tenant entry to select from a multi-tenant manifest")
    ap.add_argument("--write-manifest", dest="write_manifest", default=None, help="Write a baseline manifest from the restored DB")
    ap.add_argument("--report", default=None, help="Also write the JSON report to this path")
    ap.add_argument("--cleanup", action="store_true", help="Remove the scratch copy after a successful drill")
    args = ap.parse_args(argv)

    if args.manifest and args.write_manifest:
        ap.error("--manifest and --write-manifest are mutually exclusive")

    report = run_drill(
        args.backup,
        from_storage=bool(args.from_storage),
        scratch_dir=args.scratch_dir,
        manifest=args.manifest,
        tenant_slug=args.tenant_slug,
        write_manifest=args.write_manifest,
        cleanup=bool(args.cleanup),
    )
    if args.report:
        try:
            out = Path(args.report).expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"could not write report: {exc}", file=sys.stderr)
    print(json.dumps(report, indent=2, default=str))
    if report.get("refused"):
        return 2
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
