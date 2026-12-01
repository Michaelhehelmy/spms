#!/usr/bin/env python3
"""Dry-run SQLite -> Postgres migration report for SPMS (C1 cloud prep).

SAFE BY DEFAULT:
- Reads SQLite schema/counts/checksums and outputs a migration report.
- Does NOT write to Postgres unless explicitly configured with BOTH
  --postgres-url and --execute.

Examples:
  python3 scripts/migrate_sqlite_to_postgres.py
  python3 scripts/migrate_sqlite_to_postgres.py --sqlite /path/to/property_manager.db --json
  python3 scripts/migrate_sqlite_to_postgres.py --postgres-url postgres://... --execute  # explicit opt-in
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for p in (str(SRC), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    from app_core import db as app_db, paths as app_paths  # noqa: E402
except Exception:  # pragma: no cover - fallback for standalone use
    app_db = None
    app_paths = None


def _default_sqlite_path() -> Path:
    env = os.environ.get("PM_DB_PATH") or os.environ.get("SPMS_DB_PATH")
    if env:
        return Path(env).expanduser()
    if app_paths is not None:
        try:
            return Path(app_paths.DB_PATH)
        except Exception:
            pass
    return ROOT / "data" / "property_manager.db"


def _connect_sqlite(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(f"SQLite DB not found: {path}")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows]


def _table_sql(conn: sqlite3.Connection, name: str) -> str | None:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return str(row[0]) if row and row[0] is not None else None


def _table_columns(conn: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    rows = conn.execute(f"PRAGMA table_info({name})").fetchall()  # nosemgrep - internal sqlite_master name
    cols = []
    for r in rows:
        cols.append(
            {
                "cid": int(r[0]),
                "name": str(r[1]),
                "type": str(r[2] or ""),
                "notnull": bool(r[3]),
                "default": r[4],
                "pk": bool(r[5]),
            }
        )
    return cols


def _row_count(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()  # nosemgrep - internal sqlite_master name
    return int(row[0] if row else 0)


def _table_checksum(conn: sqlite3.Connection, name: str, columns: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic content checksum summary for a table.

    Uses SHA256 over canonical JSON rows ordered by primary key (or all columns).
    Returns checksum and row_count used.
    """
    col_names = [c["name"] for c in columns]
    pk_cols = [c["name"] for c in columns if c.get("pk")]
    order_cols = pk_cols or col_names
    if not col_names:
        return {"algorithm": "sha256", "value": hashlib.sha256(b"").hexdigest(), "rows_hashed": 0}

    order_sql = ", ".join(order_cols)
    select_sql = ", ".join(col_names)
    cur = conn.execute(f"SELECT {select_sql} FROM {name} ORDER BY {order_sql}")  # nosemgrep - internal names
    h = hashlib.sha256()
    rows_hashed = 0
    for row in cur:
        obj = {col_names[i]: row[i] for i in range(len(col_names))}
        blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        h.update(blob)
        h.update(b"\n")
        rows_hashed += 1
    return {"algorithm": "sha256", "value": h.hexdigest(), "rows_hashed": rows_hashed}


def collect_report(sqlite_path: Path, *, include_checksums: bool = True) -> dict[str, Any]:
    conn = _connect_sqlite(sqlite_path)
    try:
        try:
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        except Exception:
            schema_version = None
        try:
            journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        except Exception:
            journal_mode = None

        tables = []
        total_rows = 0
        for name in _table_names(conn):
            cols = _table_columns(conn, name)
            count = _row_count(conn, name)
            total_rows += count
            entry: dict[str, Any] = {
                "name": name,
                "row_count": count,
                "columns": cols,
                "sql": _table_sql(conn, name),
            }
            if include_checksums:
                entry["checksum"] = _table_checksum(conn, name, cols)
            tables.append(entry)

        report = {
            "ok": True,
            "mode": "dry-run",
            "source": {
                "type": "sqlite",
                "path": str(sqlite_path),
                "exists": sqlite_path.exists(),
                "size_bytes": sqlite_path.stat().st_size if sqlite_path.exists() else None,
                "schema_version": schema_version,
                "journal_mode": journal_mode,
            },
            "summary": {
                "table_count": len(tables),
                "total_rows": total_rows,
                "checksums_included": bool(include_checksums),
            },
            "tables": tables,
            "warnings": [
                "Dry-run only. No Postgres writes performed.",
                "Review type mappings, constraints, indexes, and sequences before any real migration.",
            ],
        }
        return report
    finally:
        conn.close()


def _execute_postgres(report: dict[str, Any], postgres_url: str) -> dict[str, Any]:
    """Explicitly opt-in execution path. Not implemented in C1 scaffold."""
    # Safety: this function is only called when --execute is passed.
    try:
        import psycopg  # type: ignore  # noqa: F401
    except Exception:
        try:
            import psycopg2  # type: ignore  # noqa: F401
        except Exception as e:
            raise RuntimeError(
                "Postgres execution requested but no Postgres driver is installed. "
                "Install 'psycopg' (or 'psycopg2') and re-run with --execute."
            ) from e
    raise NotImplementedError(
        "Postgres write execution is intentionally not implemented in C1 scaffold. "
        "This script currently provides dry-run schema/count/checksum reporting only. "
        "Use the report to plan a reviewed migration; do not auto-apply."
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Dry-run SQLite -> Postgres migration report (safe by default)")
    ap.add_argument("--sqlite", default=None, help="Path to SQLite DB (default: configured PM DB path)")
    ap.add_argument("--postgres-url", default=None, help="Postgres URL (NOT used unless --execute is set)")
    ap.add_argument("--execute", action="store_true", help="EXPLICIT opt-in: attempt Postgres write path (scaffold blocks writes)")
    ap.add_argument("--no-checksums", action="store_true", help="Skip per-table content checksums (faster)")
    ap.add_argument("--json", action="store_true", help="Emit JSON report")
    ap.add_argument("--out", default=None, help="Write JSON report to file (also prints summary unless --json)")
    args = ap.parse_args(argv)

    sqlite_path = Path(args.sqlite).expanduser().resolve() if args.sqlite else _default_sqlite_path().resolve()
    report = collect_report(sqlite_path, include_checksums=not args.no_checksums)

    # Hard safety gate: never write unless explicitly requested.
    postgres_url = (args.postgres_url or os.environ.get("SPMS_POSTGRES_URL") or "").strip()
    report["target"] = {
        "type": "postgres",
        "configured": bool(postgres_url),
        "execute_requested": bool(args.execute),
        "write_performed": False,
    }

    if args.execute:
        if not postgres_url:
            report["ok"] = False
            report["error"] = "Refusing to execute: --postgres-url (or SPMS_POSTGRES_URL) is required with --execute."
        else:
            try:
                exec_result = _execute_postgres(report, postgres_url)
                report["execution"] = exec_result
                report["target"]["write_performed"] = bool(exec_result.get("write_performed"))
                report["mode"] = "execute"
            except Exception as e:
                report["ok"] = False
                report["error"] = str(e)
                report["mode"] = "execute-blocked"
    else:
        if postgres_url:
            report["warnings"].append("Postgres URL provided but --execute not set; no writes performed.")

    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        report["output_file"] = str(out_path)

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        src = report["source"]
        summ = report["summary"]
        tgt = report["target"]
        print(f"SQLite->Postgres migration report: {'OK' if report.get('ok') else 'FAILED'}")
        print(f"  mode: {report.get('mode')}")
        print(f"  sqlite: {src.get('path')}")
        print(f"  schema_version: {src.get('schema_version')}")
        print(f"  tables: {summ.get('table_count')}  rows: {summ.get('total_rows')}")
        print(f"  checksums: {'included' if summ.get('checksums_included') else 'skipped'}")
        print(f"  postgres_configured: {tgt.get('configured')}  execute_requested: {tgt.get('execute_requested')}  write_performed: {tgt.get('write_performed')}")
        if report.get("output_file"):
            print(f"  output_file: {report['output_file']}")
        if report.get("error"):
            print(f"  error: {report['error']}")
        for w in report.get("warnings", []):
            print(f"  warning: {w}")
        # Small table summary
        for t in report.get("tables", [])[:20]:
            ck = (t.get("checksum") or {}).get("value")
            ck_short = (ck[:12] + "...") if isinstance(ck, str) and len(ck) > 12 else (ck or "-")
            print(f"    - {t['name']}: rows={t['row_count']} checksum={ck_short}")
        if len(report.get("tables", [])) > 20:
            print(f"    ... ({len(report['tables']) - 20} more tables)")

    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())