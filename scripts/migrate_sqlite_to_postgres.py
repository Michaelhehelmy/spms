#!/usr/bin/env python3
"""Dry-run SQLite -> Postgres migration report for SPMS (P3 cloud prep).

SAFE BY DEFAULT:
- Reads SQLite schema/counts/checksums and outputs a migration report.
- Dry-run is the default mode. No database writes are performed.
- `--execute` is an explicit guard: it refuses destructive/real writes unless a
  reviewed Postgres write path is implemented. Currently execute mode is a
  safe refusal/no-op with a clear report.

Examples:
  python3 scripts/migrate_sqlite_to_postgres.py
  python3 scripts/migrate_sqlite_to_postgres.py --sqlite /path/to/property_manager.db --json
  python3 scripts/migrate_sqlite_to_postgres.py --postgres-url postgres://... --execute  # explicit opt-in, still refused until implemented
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


def _quote_ident(identifier: str) -> str:
    """Quote a SQL identifier for SQLite reads; schema names cannot be bound as values."""
    name = str(identifier)
    if not name or "\x00" in name:
        raise ValueError("invalid empty/NUL SQL identifier")
    return '"' + name.replace('"', '""') + '"'


def _table_columns(conn: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    # PRAGMA cannot bind identifiers; quote the schema-derived name safely and
    # build SQL without f-string/concat formatting. The name is never user SQL.
    pragma_sql = "".join(["PRAGMA table_info(", _quote_ident(name), ")"])
    rows = conn.execute(pragma_sql).fetchall()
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
    # No values are interpolated; table name is a safely quoted identifier.
    count_sql = " ".join(["SELECT COUNT(*) FROM", _quote_ident(name)])
    row = conn.execute(count_sql).fetchone()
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

    order_sql = ", ".join(_quote_ident(c) for c in order_cols)
    select_sql = ", ".join(_quote_ident(c) for c in col_names)
    # No values are interpolated; identifiers are safely quoted; no bound values needed.
    checksum_sql = " ".join(["SELECT", select_sql, "FROM", _quote_ident(name), "ORDER BY", order_sql])
    cur = conn.execute(checksum_sql)
    h = hashlib.sha256()
    rows_hashed = 0
    for row in cur:
        obj = {col_names[i]: row[i] for i in range(len(col_names))}
        blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        h.update(blob)
        h.update(b"\n")
        rows_hashed += 1
    return {"algorithm": "sha256", "value": h.hexdigest(), "rows_hashed": rows_hashed}


def validate_sqlite_source(path: Path) -> dict[str, Any]:
    """Validate that the SQLite source exists, is a file, and is readable."""
    result: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "is_file": path.is_file() if path.exists() else False,
        "readable": False,
        "error": None,
    }
    if not path.exists():
        result["error"] = f"SQLite DB not found: {path}"
        return result
    if not path.is_file():
        result["error"] = f"SQLite path is not a file: {path}"
        return result
    try:
        with path.open("rb"):
            pass
    except Exception as e:
        result["error"] = f"SQLite DB is not readable: {e}"
        return result
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        result["readable"] = True
    except Exception as e:
        result["error"] = f"SQLite DB could not be opened/read: {e}"
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    return result


def collect_tenant_readiness(conn: sqlite3.Connection, tables: list[dict[str, Any]]) -> dict[str, Any]:
    """Report tenant_id/schema readiness for SQLite->Postgres migration planning."""
    table_reports = []
    tables_with_tenant_id = 0
    tables_missing_tenant_id = 0
    tables_with_null_tenant_id = 0
    expected_default = "local-default"
    for t in tables:
        name = str(t.get("name"))
        cols = t.get("columns") or []
        tenant_col = next((c for c in cols if c.get("name") == "tenant_id"), None)
        entry: dict[str, Any] = {
            "table": name,
            "has_tenant_id": tenant_col is not None,
            "row_count": int(t.get("row_count") or 0),
        }
        if tenant_col is None:
            tables_missing_tenant_id += 1
            entry["status"] = "missing_tenant_id"
            table_reports.append(entry)
            continue

        tables_with_tenant_id += 1
        default_val = tenant_col.get("default")
        # SQLite default may be quoted in schema metadata; normalize lightly.
        default_norm = str(default_val).strip("'\"") if default_val is not None else None
        null_count = 0
        distinct_count = 0
        top_values: list[dict[str, Any]] = []
        try:
            # No values are interpolated; table name is a safely quoted identifier.
            null_sql = " ".join(["SELECT COUNT(*) FROM", _quote_ident(name), "WHERE tenant_id IS NULL"])
            row = conn.execute(null_sql).fetchone()
            null_count = int(row[0] if row else 0)
            distinct_sql = " ".join(["SELECT COUNT(DISTINCT tenant_id) FROM", _quote_ident(name)])
            row = conn.execute(distinct_sql).fetchone()
            distinct_count = int(row[0] if row else 0)
            top_sql = " ".join([
                "SELECT tenant_id, COUNT(*) AS c FROM", _quote_ident(name),
                "GROUP BY tenant_id ORDER BY c DESC, tenant_id LIMIT 5",
            ])
            rows = conn.execute(top_sql).fetchall()
            for r in rows:
                top_values.append({"tenant_id": r[0], "count": int(r[1])})
        except Exception as e:
            entry["error"] = str(e)

        if null_count > 0:
            tables_with_null_tenant_id += 1
        entry.update(
            {
                "status": "ready" if null_count == 0 else "has_null_tenant_id",
                "column": {
                    "type": tenant_col.get("type"),
                    "notnull": bool(tenant_col.get("notnull")),
                    "default": default_val,
                    "default_normalized": default_norm,
                    "default_is_local_default": default_norm == expected_default,
                },
                "null_tenant_id_rows": null_count,
                "distinct_tenant_ids": distinct_count,
                "top_tenant_ids": top_values,
            }
        )
        table_reports.append(entry)

    return {
        "expected_default_tenant_id": expected_default,
        "tables_checked": len(table_reports),
        "tables_with_tenant_id": tables_with_tenant_id,
        "tables_missing_tenant_id": tables_missing_tenant_id,
        "tables_with_null_tenant_id": tables_with_null_tenant_id,
        "ready": tables_with_null_tenant_id == 0,
        "tables": table_reports,
    }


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

        tenant_readiness = collect_tenant_readiness(conn, tables)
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
                "tenant_readiness_ready": bool(tenant_readiness.get("ready")),
                "tables_with_tenant_id": int(tenant_readiness.get("tables_with_tenant_id") or 0),
                "tables_missing_tenant_id": int(tenant_readiness.get("tables_missing_tenant_id") or 0),
            },
            "tenant_readiness": tenant_readiness,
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
    """Explicitly guarded execute path.

    SAFETY: destructive/real Postgres writes are NOT implemented. This function
    always refuses execution and performs no writes.
    """
    # Strong guard: never perform writes from this scaffold.
    _ = (report, postgres_url)
    raise NotImplementedError(
        "REFUSED: Postgres write execution is not implemented. "
        "This script is a dry-run/reporting scaffold only; no destructive writes were performed. "
        "To proceed, implement a reviewed, tested migration path with explicit confirmations and backups."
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
    validation = validate_sqlite_source(sqlite_path)

    if not validation.get("readable"):
        report = {
            "ok": False,
            "mode": "dry-run",
            "error": validation.get("error") or f"SQLite source is not readable: {sqlite_path}",
            "source": {
                "type": "sqlite",
                "path": str(sqlite_path),
                "exists": bool(validation.get("exists")),
                "is_file": bool(validation.get("is_file")),
                "readable": bool(validation.get("readable")),
            },
            "summary": {},
            "tenant_readiness": {},
            "tables": [],
            "warnings": ["Source validation failed; no migration actions performed."],
            "target": {
                "type": "postgres",
                "configured": bool((args.postgres_url or os.environ.get("SPMS_POSTGRES_URL") or "").strip()),
                "execute_requested": bool(args.execute),
                "write_performed": False,
            },
        }
    else:
        report = collect_report(sqlite_path, include_checksums=not args.no_checksums)
        report["source"]["readable"] = True
        report["source"]["is_file"] = True

    # Hard safety gate: never write unless explicitly requested and implemented.
    postgres_url = (args.postgres_url or os.environ.get("SPMS_POSTGRES_URL") or "").strip()
    report.setdefault("target", {})
    report["target"] = {
        "type": "postgres",
        "configured": bool(postgres_url),
        "execute_requested": bool(args.execute),
        "write_performed": False,
    }

    if args.execute:
        report["warnings"] = list(report.get("warnings") or [])
        report["warnings"].append(
            "EXECUTE GUARD: --execute requested; this scaffold refuses all destructive Postgres writes."
        )
        if not postgres_url:
            report["ok"] = False
            report["error"] = "Refusing to execute: --postgres-url (or SPMS_POSTGRES_URL) is required with --execute. No writes performed."
            report["mode"] = "execute-blocked"
        else:
            try:
                exec_result = _execute_postgres(report, postgres_url)
                # Defensive: even if a future implementation returns, never mark writes without explicit flag.
                report["execution"] = exec_result
                report["target"]["write_performed"] = bool(exec_result.get("write_performed")) if isinstance(exec_result, dict) else False
                if report["target"]["write_performed"]:
                    report["ok"] = False
                    report["mode"] = "execute-blocked"
                    report["error"] = "Refusing to trust execution result: write_performed reported but execute path is not approved."
                else:
                    report["mode"] = "execute"
            except Exception as e:
                report["ok"] = False
                report["error"] = str(e)
                report["mode"] = "execute-blocked"
                report["target"]["write_performed"] = False
    else:
        if postgres_url:
            report.setdefault("warnings", []).append("Postgres URL provided but --execute not set; no writes performed.")

    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        report["output_file"] = str(out_path)

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        src = report.get("source") or {}
        summ = report.get("summary") or {}
        tgt = report.get("target") or {}
        tr = report.get("tenant_readiness") or {}
        print(f"SQLite->Postgres migration report: {'OK' if report.get('ok') else 'FAILED'}")
        print(f"  mode: {report.get('mode')}")
        print(f"  sqlite: {src.get('path')}")
        print(f"  readable: {src.get('readable')}")
        print(f"  schema_version: {src.get('schema_version')}")
        print(f"  tables: {summ.get('table_count')}  rows: {summ.get('total_rows')}")
        print(f"  checksums: {'included' if summ.get('checksums_included') else 'skipped'}")
        print(
            "  tenant_readiness: "
            f"ready={tr.get('ready')} with_tenant_id={tr.get('tables_with_tenant_id')} "
            f"missing={tr.get('tables_missing_tenant_id')} null_rows_tables={tr.get('tables_with_null_tenant_id')}"
        )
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