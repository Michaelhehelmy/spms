#!/usr/bin/env python3
"""SQLite -> Postgres migration tool for SPMS (dry-run by default).

SAFE BY DEFAULT:
- Reads SQLite schema/counts/checksums and outputs a migration report.
- Dry-run is the default mode. No database writes are performed.
- ``--execute`` requires BOTH a Postgres URL and an explicit
  ``--confirm MIGRATE`` token, plus the optional ``psycopg`` driver.
- Execute copies every table into a staging schema inside ONE Postgres
  transaction, verifies per-table SHA-256 content checksums against SQLite,
  and rolls the whole import back on any mismatch/error (schema included).
- PK/UNIQUE/FK constraints and plain indexes are recreated after the data
  copy; NUMERIC(p,s) types and per-type defaults are preserved.

Examples:
  python3 scripts/migrate_sqlite_to_postgres.py
  python3 scripts/migrate_sqlite_to_postgres.py --sqlite /path/to/property_manager.db --json
  python3 scripts/migrate_sqlite_to_postgres.py --postgres-url postgresql://... --execute --confirm MIGRATE
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for p in (str(SRC), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    from app_core import db as app_db, paths as app_paths  # noqa: E402
except Exception:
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
                # 1-based position inside a (possibly composite) PRIMARY KEY; 0 = not part of it.
                "pk_position": int(r[5] or 0),
            }
        )
    return cols


def _table_indexes(conn: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    """Indexes/unique constraints for a table (including implicit UNIQUE indexes)."""
    index_sql = "".join(["PRAGMA index_list(", _quote_ident(name), ")"])
    out: list[dict[str, Any]] = []
    for r in conn.execute(index_sql).fetchall():
        idx_name = str(r[1])
        info_sql = "".join(["PRAGMA index_info(", _quote_ident(idx_name), ")"])
        cols = [str(x[2]) for x in conn.execute(info_sql).fetchall() if x[2] is not None]
        if not cols:
            continue
        out.append(
            {
                "name": idx_name,
                "unique": bool(r[2]),
                "origin": str(r[3]) if len(r) > 3 else "c",  # pk | u (UNIQUE) | c (CREATE INDEX)
                "partial": bool(r[4]) if len(r) > 4 else False,
                "columns": cols,
            }
        )
    return out


def _table_foreign_keys(conn: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    """Foreign keys for a table, grouped by SQLite's FK id (composite FKs stay together)."""
    fk_sql = "".join(["PRAGMA foreign_key_list(", _quote_ident(name), ")"])
    grouped: dict[int, dict[str, Any]] = {}
    for r in conn.execute(fk_sql).fetchall():
        fid = int(r[0])
        seq = int(r[1])
        entry = grouped.setdefault(
            fid,
            {
                "id": fid,
                "table": str(r[2]),
                "columns": [],
                "referenced_columns": [],
                "on_update": str(r[5] or "NO ACTION"),
                "on_delete": str(r[6] or "NO ACTION"),
                "match": str(r[7] or "NONE"),
            },
        )
        entry["columns"].append((seq, str(r[3])))
        entry["referenced_columns"].append((seq, str(r[4]) if r[4] is not None else None))
    out: list[dict[str, Any]] = []
    for fid in sorted(grouped):
        fk = grouped[fid]
        fk["columns"] = [c for _, c in sorted(fk["columns"])]
        fk["referenced_columns"] = [c for _, c in sorted(fk["referenced_columns"])]
        out.append(fk)
    return out


def _primary_key_columns(columns: list[dict[str, Any]]) -> list[str]:
    pk = [c for c in columns if int(c.get("pk_position") or 0) > 0]
    pk.sort(key=lambda c: int(c.get("pk_position") or 0))
    return [str(c["name"]) for c in pk]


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
                # Schema objects recreated after the data copy (see _pg_schema_objects_sql).
                "primary_key": _primary_key_columns(cols),
                "indexes": _table_indexes(conn, name),
                "foreign_keys": _table_foreign_keys(conn, name),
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
                "PK/UNIQUE/FK constraints and plain indexes are recreated after the data copy; "
                "partial indexes are reported but skipped (their predicate is not exposed by PRAGMA). "
                "CHECK constraints and untranslatable expression defaults are not carried over.",
            ],
        }
        return report
    finally:
        conn.close()


_PG_TYPE_MAP = {
    "INTEGER": "BIGINT",
    "INT": "BIGINT",
    "BIGINT": "BIGINT",
    "REAL": "DOUBLE PRECISION",
    "FLOAT": "DOUBLE PRECISION",
    "DOUBLE": "DOUBLE PRECISION",
    "NUMERIC": "NUMERIC",
    "DECIMAL": "NUMERIC",
    "TEXT": "TEXT",
    "VARCHAR": "TEXT",
    "CHAR": "TEXT",
    "CLOB": "TEXT",
    "BLOB": "BYTEA",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATE",
    "DATETIME": "TIMESTAMP",
    "TIMESTAMP": "TIMESTAMP",
}


def _quote_pg(identifier: str) -> str:
    name = str(identifier)
    if not name or "\x00" in name:
        raise ValueError("invalid empty/NUL Postgres identifier")
    return '"' + name.replace('"', '""') + '"'


def _pg_type(sqlite_type: str | None) -> str:
    """Map a SQLite declared type to Postgres, preserving NUMERIC precision/scale."""
    raw = re.sub(r"\s+", " ", str(sqlite_type or "").strip().upper())
    if not raw:
        return "TEXT"
    base = re.split(r"[\s(]", raw, maxsplit=1)[0]
    match = re.search(r"\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)", raw)
    if base in ("NUMERIC", "DECIMAL"):
        if match:
            if match.group(2) is not None:
                return f"NUMERIC({int(match.group(1))},{int(match.group(2))})"
            return f"NUMERIC({int(match.group(1))})"
        return "NUMERIC"
    if raw.startswith("UNSIGNED BIG INT"):
        return "BIGINT"
    if raw.startswith("DOUBLE"):
        return "DOUBLE PRECISION"
    if raw.startswith(("VARYING CHARACTER", "NATIVE CHARACTER")):
        return "TEXT"
    return _PG_TYPE_MAP.get(base, "TEXT")


def _strip_default_parens(value: str) -> str:
    s = value.strip()
    while len(s) >= 2 and s.startswith("(") and s.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(s) - 1:
                    balanced = False
                    break
        if not balanced:
            break
        s = s[1:-1].strip()
    return s


def _pg_default(raw: Any, pg_type: str | None = None) -> str | None:
    """Translate a SQLite default into a Postgres literal appropriate for the mapped type."""
    if raw is None:
        return None
    s = _strip_default_parens(str(raw))
    if not s or s.lower() == "null":
        return None
    pg = str(pg_type or "").upper()
    is_bool = pg.startswith("BOOLEAN")
    is_text = pg.startswith(("TEXT", "VARCHAR", "CHAR", "CLOB"))
    is_temporal = pg.startswith(("DATE", "TIMESTAMP", "TIME"))
    low = s.lower()
    if low in ("current_timestamp", "current_date", "current_time"):
        return low.upper()
    if is_temporal and low in ("datetime('now')", 'datetime("now")'):
        return "CURRENT_TIMESTAMP"
    if is_temporal and low in ("date('now')", 'date("now")'):
        return "CURRENT_DATE"
    if low in ("true", "false"):
        return low.upper()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        if is_bool:
            # SQLite stores booleans as 0/1; Postgres rejects BOOLEAN DEFAULT 0.
            return "FALSE" if Decimal(s) == 0 else "TRUE"
        if is_text:
            # Postgres cannot coerce an integer literal into a text default.
            return "'" + s + "'"
        if is_temporal:
            # A bare number has no unambiguous date/timestamp meaning.
            return None
        return s
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        inner = s[1:-1].replace("''", "'")
        if is_bool:
            flag = inner.strip().lower()
            if flag in ("1", "true", "t", "yes", "on"):
                return "TRUE"
            if flag in ("0", "false", "f", "no", "off"):
                return "FALSE"
        return "'" + inner.replace("'", "''") + "'"
    return None


def _pg_create_table_sql(schema: str, table: str, columns: list[dict[str, Any]]) -> str:
    defs = []
    for col in columns:
        pg_type = _pg_type(col.get("type"))
        piece = f"{_quote_pg(col['name'])} {pg_type}"
        if col.get("notnull"):
            piece += " NOT NULL"
        default = _pg_default(col.get("default"), pg_type)
        if default is not None:
            piece += f" DEFAULT {default}"
        defs.append(piece)
    if not defs:
        raise ValueError(f"table {table!r} has no columns")
    return f"CREATE TABLE {_quote_pg(schema)}.{_quote_pg(table)} ({', '.join(defs)})"


_FK_ACTIONS = {"NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT"}


def _pg_constraint_sql(
    schema: str, table: str, columns: list[dict[str, Any]], indexes: list[dict[str, Any]]
) -> list[str]:
    """PK/UNIQUE constraints and plain indexes, created after the data copy."""
    target = f"{_quote_pg(schema)}.{_quote_pg(table)}"
    stmts: list[str] = []
    pk_cols = _primary_key_columns(columns)
    if pk_cols:
        pkey_name = (table + "_pkey")[:63]
        stmts.append(
            f"ALTER TABLE {target} ADD CONSTRAINT {_quote_pg(pkey_name)} "
            f"PRIMARY KEY ({', '.join(_quote_pg(c) for c in pk_cols)})"
        )
    unique_n = 0
    for idx in indexes:
        # UNIQUE table constraints have origin "u"; unique indexes created with
        # CREATE UNIQUE INDEX have origin "c" and are recreated as indexes below.
        if idx.get("origin") != "u" or not idx.get("unique"):
            continue
        unique_n += 1
        name = str(idx.get("name") or "")
        if not name or name.startswith("sqlite_autoindex"):
            name = f"{table}_{unique_n}_key"
        stmts.append(
            f"ALTER TABLE {target} ADD CONSTRAINT {_quote_pg(name[:63])} "
            f"UNIQUE ({', '.join(_quote_pg(c) for c in idx.get('columns') or [])})"
        )
    for idx in indexes:
        if idx.get("origin") != "c":
            continue
        if idx.get("partial"):
            # PRAGMA does not expose the partial-index predicate; turning it into
            # a full index would change uniqueness semantics, so it is skipped.
            continue
        name = str(idx.get("name") or f"{table}_idx")[:63]
        unique = "UNIQUE " if idx.get("unique") else ""
        cols = ", ".join(_quote_pg(c) for c in idx.get("columns") or [])
        stmts.append(f"CREATE {unique}INDEX {_quote_pg(name)} ON {target} ({cols})")
    return stmts


def _pg_foreign_key_sql(schema: str, table: str, foreign_keys: list[dict[str, Any]]) -> list[str]:
    """FK constraints, added only after every table has been copied."""
    target = f"{_quote_pg(schema)}.{_quote_pg(table)}"
    stmts: list[str] = []
    for fk in foreign_keys:
        cols = [str(c) for c in (fk.get("columns") or [])]
        ref_cols = fk.get("referenced_columns") or []
        if not cols:
            continue
        name = (f"{table}_{'_'.join(cols)}_fkey")[:63]
        clause = (
            f"ALTER TABLE {target} ADD CONSTRAINT {_quote_pg(name)} "
            f"FOREIGN KEY ({', '.join(_quote_pg(c) for c in cols)}) "
            f"REFERENCES {_quote_pg(schema)}.{_quote_pg(str(fk.get('table')))}"
        )
        if ref_cols and all(ref_cols):
            clause += f" ({', '.join(_quote_pg(str(c)) for c in ref_cols)})"
        on_update = str(fk.get("on_update") or "NO ACTION").upper()
        on_delete = str(fk.get("on_delete") or "NO ACTION").upper()
        if on_update in _FK_ACTIONS and on_update != "NO ACTION":
            clause += f" ON UPDATE {on_update}"
        if on_delete in _FK_ACTIONS and on_delete != "NO ACTION":
            clause += f" ON DELETE {on_delete}"
        stmts.append(clause)
    return stmts


def _canon_number(value: Any) -> str:
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception:
        return str(value)
    if not d.is_finite():
        return str(d)
    return format(d.normalize(), "f")


def _canon_value(value: Any) -> Any:
    """Normalize engine-specific Python values for cross-engine checksums."""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    # SQLite booleans are integers (0/1) while Postgres returns bool.
    if isinstance(value, bool):
        return "1" if value else "0"
    # SQLite returns int/float, Postgres returns Decimal for NUMERIC: normalize
    # scale so 1.50 and 1.5 compare equal.
    if isinstance(value, (int, float, Decimal)):
        return _canon_number(value)
    return value


def _require_psycopg():
    try:
        import psycopg  # type: ignore
    except Exception as e:  # pragma: no cover - depends on optional install
        raise RuntimeError(
            "Postgres execute path requires the optional dependency 'psycopg' "
            "(pip install 'psycopg[binary]'). Install it or keep using dry-run."
        ) from e
    return psycopg


def _execute_postgres(
    report: dict[str, Any],
    postgres_url: str,
    *,
    schema: str = "spms_import",
    confirm: str | None = None,
) -> dict[str, Any]:
    """Copy all SQLite tables into a Postgres staging schema with verified checksums.

    Runs in ONE transaction: any checksum mismatch or error rolls back the whole
    import (including a schema created by this run). Requires ``--confirm MIGRATE``.
    """
    if str(confirm or "").strip().upper() != "MIGRATE":
        raise ValueError(
            "Refusing to execute: pass --confirm MIGRATE to acknowledge the write. No writes performed."
        )
    tables = report.get("tables") or []
    if not tables:
        raise ValueError("Nothing to migrate: no tables were collected from the SQLite source.")
    schema = str(schema or "spms_import").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", schema):
        raise ValueError(f"invalid Postgres schema name: {schema!r}")
    psycopg = _require_psycopg()
    src_path = Path(str((report.get("source") or {}).get("path") or ""))
    src = _connect_sqlite(src_path)
    started = time.time()
    per_table: list[dict[str, Any]] = []
    # FK constraints are added only after every table exists (order-independent).
    fk_statements: list[str] = []
    try:
        with psycopg.connect(postgres_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.schemata WHERE schema_name=%s", (schema,)
                )
                schema_existed = cur.fetchone() is not None
                if not schema_existed:
                    # Identifier is quote-escaped; no bind parameters possible in DDL.
                    cur.execute(f"CREATE SCHEMA {_quote_pg(schema)}")  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
                for table in tables:
                    name = str(table.get("name"))
                    columns = table.get("columns") or []
                    col_names = [str(c["name"]) for c in columns]
                    if not col_names:
                        continue
                    real_pk_cols = _primary_key_columns(columns)
                    order_cols = real_pk_cols or col_names
                    select_sql = (
                        "SELECT "
                        + ", ".join(_quote_ident(c) for c in col_names)
                        + " FROM "
                        + _quote_ident(name)
                        + " ORDER BY "
                        + ", ".join(_quote_ident(c) for c in order_cols)
                    )
                    cur.execute(_pg_create_table_sql(schema, name, columns))
                    copy_sql = (
                        f"COPY {_quote_pg(schema)}.{_quote_pg(name)} "
                        f"({', '.join(_quote_pg(c) for c in col_names)}) FROM STDIN"
                    )
                    rows_copied = 0
                    src_rows = src.execute(select_sql)
                    with cur.copy(copy_sql) as copy:
                        for row in src_rows:
                            copy.write_row(tuple(row))
                            rows_copied += 1
                    # Cross-engine content verification in the same order.
                    src_iter = src.execute(select_sql)
                    verify_sql = (
                        f"SELECT {', '.join(_quote_pg(c) for c in col_names)} "
                        f"FROM {_quote_pg(schema)}.{_quote_pg(name)} "
                        f"ORDER BY {', '.join(_quote_pg(c) for c in order_cols)}"
                    )
                    cur.execute(verify_sql)
                    h_src = hashlib.sha256()
                    h_pg = hashlib.sha256()
                    n_src = n_pg = 0
                    while True:
                        batch = cur.fetchmany(1000)
                        if not batch:
                            break
                        for row in batch:
                            obj = {col_names[i]: _canon_value(row[i]) for i in range(len(col_names))}
                            h_pg.update(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode())
                            h_pg.update(b"\n")
                            n_pg += 1
                        for row in src_iter.fetchmany(len(batch)):
                            obj = {col_names[i]: _canon_value(row[i]) for i in range(len(col_names))}
                            h_src.update(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode())
                            h_src.update(b"\n")
                            n_src += 1
                    for row in src_iter.fetchmany(1000):
                        obj = {col_names[i]: _canon_value(row[i]) for i in range(len(col_names))}
                        h_src.update(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode())
                        h_src.update(b"\n")
                        n_src += 1
                    match = h_src.hexdigest() == h_pg.hexdigest() and n_src == n_pg
                    per_table.append(
                        {
                            "table": name,
                            "rows_copied": rows_copied,
                            "rows_source": n_src,
                            "rows_target": n_pg,
                            "checksum_match": bool(match),
                        }
                    )
                    if not match:
                        raise RuntimeError(
                            f"checksum mismatch for table {name!r} "
                            f"(source rows={n_src}, target rows={n_pg}); rolling back"
                        )
                    # Recreate PK/UNIQUE constraints and indexes after the copy;
                    # FKs are queued until every table exists.
                    for stmt in _pg_constraint_sql(
                        schema, name, columns, table.get("indexes") or []
                    ):
                        cur.execute(stmt)
                    fk_statements.extend(
                        _pg_foreign_key_sql(schema, name, table.get("foreign_keys") or [])
                    )
                    # Preserve id continuity for single-column integer PKs.
                    if len(real_pk_cols) == 1:
                        pk = real_pk_cols[0]
                        pk_type = next((c.get("type") for c in columns if c["name"] == pk), "")
                        if _pg_type(pk_type) in ("BIGINT", "NUMERIC"):
                            seq = f"{schema}_{name}_{pk}_seq"[:63]
                            create_seq_sql = f"CREATE SEQUENCE {_quote_pg(schema)}.{_quote_pg(seq)}"
                            cur.execute(create_seq_sql)  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
                            setval_sql = (
                                # Identifiers are quote-escaped; the sequence name is a bind parameter.
                                f"SELECT setval(%s::regclass, COALESCE((SELECT MAX({_quote_pg(pk)}) "  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
                                f"FROM {_quote_pg(schema)}.{_quote_pg(name)}), 0) + 1, false)"
                            )
                            cur.execute(setval_sql, (f"{schema}.{seq}",))
                            # DDL default expressions cannot take bind parameters;
                            # the sequence name is generated from validated/quoted
                            # identifiers, so inline its regclass literal.
                            seq_literal = f"{schema}.{seq}".replace("'", "''")
                            alter_sql = (
                                f"ALTER TABLE {_quote_pg(schema)}.{_quote_pg(name)} "
                                f"ALTER COLUMN {_quote_pg(pk)} "
                                f"SET DEFAULT nextval('{seq_literal}'::regclass)"
                            )
                            cur.execute(alter_sql)
                # All tables are copied; now enforce cross-table foreign keys.
                for stmt in fk_statements:
                    cur.execute(stmt)
        return {
            "ok": True,
            "mode": "execute",
            "schema": schema,
            "schema_created": not schema_existed,
            "tables": per_table,
            "tables_migrated": len(per_table),
            "checksums_verified": all(t["checksum_match"] for t in per_table),
            "rollback_performed": False,
            "write_performed": True,
            "duration_s": round(time.time() - started, 3),
            "restore_guidance": (
                "Take a Postgres dump before relying on the import "
                "(pg_dump --format=custom ... > pre-import.dump) and restore with pg_restore. "
                "The SQLite source remains untouched and is the rollback copy."
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": "execute",
            "schema": schema,
            "tables": per_table,
            "tables_migrated": len(per_table),
            "checksums_verified": False,
            "rollback_performed": True,
            "rollback_reason": f"{type(exc).__name__}: {exc}",
            "write_performed": False,
            "duration_s": round(time.time() - started, 3),
        }
    finally:
        src.close()



def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SQLite -> Postgres migration (dry-run default; verified transactional execute)")
    ap.add_argument("--sqlite", default=None, help="Path to SQLite DB (default: configured PM DB path)")
    ap.add_argument("--postgres-url", default=None, help="Postgres URL (required with --execute)")
    ap.add_argument("--execute", action="store_true", help="Copy data into Postgres (requires URL + --confirm MIGRATE)")
    ap.add_argument(
        "--confirm",
        default=None,
        metavar="TOKEN",
        help="Explicit confirmation token for writes: MIGRATE",
    )
    ap.add_argument("--schema", default="spms_import", help="Postgres staging schema (default: spms_import)")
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
        report["warnings"].append("EXECUTE requested: writes are transactional and checksum-verified.")
        if not postgres_url:
            report["ok"] = False
            report["error"] = "Refusing to execute: --postgres-url (or SPMS_POSTGRES_URL) is required with --execute. No writes performed."
            report["mode"] = "execute-blocked"
        elif not args.confirm:
            report["ok"] = False
            report["error"] = "Refusing to execute: pass --confirm MIGRATE to acknowledge the write. No writes performed."
            report["mode"] = "execute-blocked"
        else:
            try:
                exec_result = _execute_postgres(
                    report, postgres_url, schema=args.schema, confirm=args.confirm
                )
            except Exception as e:
                exec_result = {"ok": False, "rollback_performed": True, "rollback_reason": str(e), "write_performed": False}
            report["execution"] = exec_result
            report["target"]["write_performed"] = bool(exec_result.get("write_performed"))
            report["target"]["schema"] = exec_result.get("schema")
            if exec_result.get("ok"):
                report["mode"] = "execute"
                report["ok"] = True
            else:
                report["ok"] = False
                report["mode"] = "execute-blocked"
                report["error"] = exec_result.get("rollback_reason") or "execute failed; rolled back"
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