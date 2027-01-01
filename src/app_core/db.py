"""Property manager — database layer. Per-thread connections with WAL.

Safety notes:
- One connection per thread (main thread uses the legacy _conn global); writers
  are serialized process-wide by transaction()/_lock to preserve --workers 1 /
  single-process correctness. Raw reads on a thread's own connection are safe
  to run concurrently (WAL + busy_timeout).
- WAL + foreign_keys + busy_timeout are enforced on every (re)connect.
- Migrations are idempotent and guarded by PRAGMA user_version and provenance markers.
- Runtime data (DB/exports/invoices under paths.DATA_DIR) is never deleted by this module.
"""

import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any

from . import paths

logger = logging.getLogger(__name__)

DATA_DIR = paths.DATA_DIR
BASE_DIR = paths.BASE_DIR
DB_PATH = paths.DB_PATH
SCHEMA_VERSION = 44


class TenantResolutionError(RuntimeError):
    """Raised when tenant resolution fails in strict mode (SPMS_STRICT_TENANT=1)."""


_conn: sqlite3.Connection | None = None
_lock = threading.RLock()
# Per-thread connections for non-main threads (uvicorn worker threads): sharing
# one connection across threads without serialization caused intermittent
# partial-transaction/cursor errors (HTTP 500s) under load. WAL + busy_timeout
# make concurrent connections to the same file safe; transaction() still
# serializes writers process-wide via _lock. The main thread keeps the legacy
# _conn global semantics (existing tests reset it to force reconnect).
# Connections are keyed by (thread ident, effective DB path) so tenant routing
# (file-per-tenant, see effective_db_path) never returns another tenant's conn.
_conns: dict[tuple[int, str], sqlite3.Connection] = {}
_conn_paths: dict[int, Any] = {}
# Last-use timestamps (time.monotonic) mirroring _conns keys, used to evict
# connections of dead/idle worker threads instead of leaking fds until restart.
_conn_last_used: dict[tuple[int, str], float] = {}
_CONN_IDLE_TTL_SECONDS = 300.0
_main_ident = threading.main_thread().ident


def _apply_pragmas(conn):
    # Safety/performance defaults for single-process app usage.
    for sql in (
        "PRAGMA foreign_keys = ON",
        "PRAGMA journal_mode = WAL",
        "PRAGMA synchronous = NORMAL",
        "PRAGMA busy_timeout = 30000",
    ):
        conn.execute(sql)
    try:
        conn.execute("PRAGMA trusted_schema = OFF")
    except Exception:
        # Older SQLite builds may not support trusted_schema; ignore safely.
        pass


def _tenant_data_root_scaffolded(tenant_path: Any) -> bool:
    """True when the tenant dir was prepared for provisioning (exports+invoices).

    ``tenant.provision_tenant_data`` creates the tenant data root
    (``<DATA_DIR>/tenants/<slug>`` plus ``exports``/``invoices``) and only then
    calls ``init_db``. ``effective_db_path`` intentionally treats that as
    unprovisioned for routing (P1-6), but the provisioning connection itself
    must target the tenant file it is about to create -- otherwise the tenant
    schema/data would be written into the default database. Used only by
    ``connect``.
    """
    parent = tenant_path.parent
    return (parent / "exports").is_dir() and (parent / "invoices").is_dir()


def _connection_db_path() -> Any:
    """Path to open a connection on: effective path + provisioning compatibility.

    During provisioning the tenant directory scaffold exists before the DB file;
    effective_db_path() reports that as unprovisioned, so connect() would write
    into the default DB. Once the first connection creates the tenant file this
    shim no longer applies. A proper fix belongs in tenant provisioning (create
    or target the tenant DB explicitly), see the P1-6 report.
    """
    try:
        from . import tenant as _tenant

        key = _tenant.normalize_tenant_key(_tenant.get_current_tenant_id(), default=_tenant.DEFAULT_TENANT_ID)
        if key != _tenant.DEFAULT_TENANT_ID:
            tenant_path = paths.tenant_db_path(key)
            if not tenant_path.is_file() and _tenant_data_root_scaffolded(tenant_path):
                return tenant_path
    except Exception:
        pass
    return effective_db_path()


def effective_db_path() -> Any:
    """DB file for the current tenant context (default tenant: DB_PATH as-is).

    Non-default tenants live at <DATA_DIR>/tenants/<slug>/property_manager.db,
    but only once provisioned (the tenant DB file itself exists and is a file).
    A tenant directory alone is NOT enough: treating it as provisioned would
    route requests to a missing database. Unprovisioned tenant keys fall back
    to DB_PATH (legacy scaffold behavior for header-resolved tenants); host
    routing additionally 404s unprovisioned tenants at the web edge.

    In cloud mode (or with SPMS_TENANT_STRICT=1) the fallback is refused with
    RuntimeError instead: silently serving the default tenant's data to an
    unprovisioned tenant would be a cross-tenant leak. Set
    SPMS_TENANT_STRICT=0 to restore the legacy fallback explicitly.
    """
    try:
        from . import tenant as _tenant

        key = _tenant.normalize_tenant_key(_tenant.get_current_tenant_id(), default=_tenant.DEFAULT_TENANT_ID)
        if key == _tenant.DEFAULT_TENANT_ID:
            return DB_PATH
        tenant_path = paths.tenant_db_path(key)
    except Exception as exc:
        if _tenant_fallback_strict():
            # A resolution failure must never silently select the default DB
            # for a hosted request/job (cross-tenant leak).
            raise RuntimeError(
                "Tenant resolution failed; refusing to fall back to the default database "
                f"(cross-tenant safety): {exc}"
            ) from exc
        return DB_PATH
    if tenant_path.is_file():
        return tenant_path
    if _tenant_fallback_strict():
        raise RuntimeError(
            f"Tenant {key!r} is not provisioned; refusing to fall back to the default database "
            "(cross-tenant safety). Set SPMS_TENANT_STRICT=0 to allow the legacy fallback."
        )
    return DB_PATH


def _tenant_fallback_strict() -> bool:
    """True when an unprovisioned tenant must not silently use the default DB."""
    raw = os.environ.get("SPMS_TENANT_STRICT")
    if raw is None or not str(raw).strip():
        # Historical second spelling used by tenant resolution.
        raw = os.environ.get("SPMS_STRICT_TENANT")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    try:
        from . import mode

        return mode.get_mode() == "cloud"
    except Exception:
        return False


def _exec_script_atomic(conn: sqlite3.Connection, sql: str) -> None:
    """Execute a multi-statement DDL script *inside* the caller's open
    transaction, avoiding the implicit COMMIT that sqlite3
    Connection.executescript() issues before running. Every statement runs
    inside the caller's transaction so DDL + user_version bump stay atomic."""
    for stmt in sql.split(";"):
        stmt = stmt.strip()
        if stmt:
            conn.execute(stmt)


def _open_new(db_path: Any = None) -> sqlite3.Connection:
    paths.ensure_data_dirs()
    target = db_path if db_path is not None else DB_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    conn = sqlite3.connect(str(target), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    # Keep default autocommit mode for explicit transaction control.
    try:
        conn.isolation_level = None
    except Exception:
        pass
    _apply_pragmas(conn)
    return conn


def _touch_conn(key: tuple[int, str]) -> None:
    """Record last-use time for a cached connection (caller holds _lock)."""
    _conn_last_used[key] = time.monotonic()


def close_idle_connections(max_idle_seconds: float | None = None, _exclude: tuple[int, str] | None = None) -> int:
    """Close cached per-thread connections that are idle or orphaned.

    Invoked opportunistically from :func:`connect` so fds from finished worker
    threads do not accumulate until process restart. Connections owned by
    threads that no longer exist are evicted immediately; live connections are
    evicted once idle beyond the TTL. Connections with an open transaction are
    never closed. Returns the number of connections evicted.

    ``max_idle_seconds`` defaults to ``_CONN_IDLE_TTL_SECONDS``; pass 0 to evict
    anything idle (tests/administrative use).
    """
    global _conn
    ttl = _CONN_IDLE_TTL_SECONDS if max_idle_seconds is None else max(0.0, float(max_idle_seconds))
    now = time.monotonic()
    evicted = 0
    with _lock:
        # Drop bookkeeping for connections removed elsewhere (e.g. demo reset).
        for stale_key in [k for k in _conn_last_used if k not in _conns]:
            _conn_last_used.pop(stale_key, None)
        # Connections owned by threads that no longer exist are dead weight:
        # evict them regardless of TTL (an ident may be reused by a live thread,
        # in which case the TTL/idle path still applies).
        try:
            alive_idents = {t.ident for t in threading.enumerate() if t.ident is not None}
        except Exception:
            alive_idents = None
        for key, conn_obj in list(_conns.items()):
            if key == _exclude:
                continue
            owner_dead = alive_idents is not None and key[0] not in alive_idents
            last_used = _conn_last_used.get(key)
            if last_used is None:
                last_used = now
                _conn_last_used[key] = last_used
            if not owner_dead and now - last_used < ttl:
                continue
            if not owner_dead:
                try:
                    if getattr(conn_obj, "in_transaction", False):
                        continue
                except Exception:
                    continue
            try:
                conn_obj.close()
            except Exception:
                # Leave it tracked so a later sweep can retry the close.
                continue
            _conns.pop(key, None)
            _conn_last_used.pop(key, None)
            ident, path_key = key
            if _conn_paths.get(ident) is not None and str(_conn_paths.get(ident)) == path_key:
                _conn_paths.pop(ident, None)
            if _conn is conn_obj:
                _conn = None
            evicted += 1
    return evicted


def connect() -> sqlite3.Connection:
    global _conn
    ident = threading.get_ident()
    eff_path = _connection_db_path()
    eff_key = str(eff_path)
    key = (ident, eff_key)
    # Opportunistic fd hygiene: evict other connections idle beyond the TTL.
    close_idle_connections(_exclude=key)
    if ident == _main_ident:
        # Legacy fast path: a connection swapped in via _conn by callers/tests
        # (not opened by us, hence absent from the cache) is returned as-is.
        if _conn is not None and all(_conn is not c for c in _conns.values()):
            return _conn
        with _lock:
            cached_main = _conns.get(key)
            if cached_main is not None:
                _conn = cached_main
                _touch_conn(key)
                return cached_main
            if _conn is not None and (
                _conn_paths.get(ident) == eff_path or all(_conn is not c for c in _conns.values())
            ):
                # Opened for this path, or swapped in by a caller while waiting.
                return _conn
            _conn = _open_new(eff_path)
            _conns[key] = _conn
            _conn_paths[ident] = eff_path
            _touch_conn(key)
            return _conn
    with _lock:
        cached = _conns.get(key)
        if cached is not None:
            _touch_conn(key)
            return cached
        conn = _open_new(eff_path)
        _conns[key] = conn
        _conn_paths[ident] = eff_path
        _touch_conn(key)
        return conn


def close():
    global _conn
    with _lock:
        conns = list(_conns.values())
        # Legacy _conn may be a connection not registered in _conns (e.g. swapped
        # in by callers/tests); close it too, exactly once.
        if _conn is not None and all(_conn is not c for c in conns):
            conns.append(_conn)
        _conns.clear()
        _conn_paths.clear()
        _conn_last_used.clear()
        _conn = None
    first_exc: BaseException | None = None
    for conn in conns:
        try:
            # Best-effort: do not mask app errors on shutdown, but avoid leaving txn open.
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except Exception:
            pass
        try:
            conn.close()
        except BaseException as exc:  # legacy behavior: close errors propagate after cleanup
            if first_exc is None:
                first_exc = exc
    if first_exc is not None:
        raise first_exc


def is_initialized() -> bool:
    """Public readiness helper: whether any DB connection is currently open."""
    return _conn is not None or bool(_conns)


@contextmanager
def transaction():
    """Serialized write transaction (BEGIN IMMEDIATE) on the shared connection.

    Uses explicit BEGIN/COMMIT/ROLLBACK to avoid implicit-transaction edge cases.
    """
    conn = connect()
    with _lock:
        if getattr(conn, "in_transaction", False):
            raise RuntimeError("Nested/active transaction detected on shared DB connection")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise


def execute(sql, params=()):
    conn = connect()
    with _lock:
        return conn.execute(sql, params)


def executemany(sql, seq_of_params):
    conn = connect()
    with _lock:
        return conn.executemany(sql, seq_of_params)


def query(sql, params=()):
    """Read helper (returns cursor rows)."""
    conn = connect()
    with _lock:
        return conn.execute(sql, params)


def _fetch_cursor(cur, one: bool):
    try:
        return cur.fetchone() if one else cur.fetchall()
    finally:
        try:
            cur.close()
        except Exception:
            pass


def query_all(sql, params=()):
    return _fetch_cursor(query(sql, params), one=False)


def query_one(sql, params=()):
    return _fetch_cursor(query(sql, params), one=True)


def user_version():
    conn = connect()
    with _lock:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def is_fresh():
    return user_version() == 0


def integrity_check(max_errors=20):
    """Return (ok, details) from PRAGMA integrity_check/foreign_key_check."""
    try:
        max_errors = max(1, min(int(max_errors or 20), 200))
    except Exception:
        max_errors = 20
    conn = connect()
    with _lock:
        try:
            ic = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        except Exception as e:
            return False, [f"integrity_check error: {e}"]
        try:
            fk = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        except Exception as e:
            return False, ic[:max_errors] + [f"foreign_key_check error: {e}"]
    ok = len(ic) == 1 and str(ic[0]).lower() == "ok" and len(fk) == 0
    details = list(ic[:max_errors])
    if fk:
        details.append(f"foreign_key_violations={len(fk)}")
        details.extend([str(x) for x in fk[:max_errors]])
    return ok, details


def _table_exists(conn, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _table_columns(conn, name: str) -> list[str]:
    # PRAGMA cannot bind identifiers; quote the schema-derived name safely and
    # build SQL without f-string/concat formatting. The name is never user SQL.
    pragma_sql = "".join(["PRAGMA table_info(", _quote_sqlite_ident(str(name)), ")"])
    return [r[1] for r in conn.execute(pragma_sql).fetchall()]


def _ensure_column(conn, table: str, col: str, decl: str, cols: list[str] | None = None):
    if cols is None:
        cols = _table_columns(conn, table)
    if col not in cols:
        # Identifiers are quoted safely; `decl` is an internal column-definition
        # constant (e.g. "INTEGER REFERENCES x(id)") and cannot be bound/quoted.
        alter_sql = " ".join(["ALTER TABLE", _quote_sqlite_ident(str(table)), "ADD COLUMN", _quote_sqlite_ident(str(col)), str(decl)])
        conn.execute(alter_sql)
        cols.append(col)
    return cols


def _record_migration_meta(conn, status: str, from_version: int | None = None, to_version: int | None = None):
    """Best-effort provenance marker in app_metadata (idempotent/safe if table absent)."""
    try:
        if not _table_exists(conn, "app_metadata"):
            return
        now = conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
        current_ver = conn.execute("PRAGMA user_version").fetchone()[0]
        pairs = [
            ("schema_version", str(to_version if to_version is not None else current_ver)),
            ("schema_migration_status", str(status)),
            ("schema_migration_at", str(now)),
        ]
        if from_version is not None:
            pairs.append(("schema_migration_from", str(from_version)))
        for k, v in pairs:
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata(key,value,hash_signature) VALUES(?,?,COALESCE((SELECT hash_signature FROM app_metadata WHERE key=?), ''))",
                (k, v, k),
            )
    except Exception:
        # never block migrations for provenance bookkeeping
        pass


def _ensure_payments_idempotency_unique(conn: sqlite3.Connection) -> None:
    """Dedupe payment idempotency keys, then enforce a UNIQUE partial index.

    Older schemas created a non-unique ``idx_payments_idempotency``. Duplicate
    non-empty keys would make the unique index fail, so keep the earliest row
    (lowest id) per key and clear the key on later duplicates before swapping
    the index. Empty/NULL keys are excluded by the partial index and stay
    untouched. Runs inside the caller's transaction when one is active.
    """
    if not _table_exists(conn, "payments"):
        return
    if "idempotency_key" not in _table_columns(conn, "payments"):
        return
    started = False
    if not getattr(conn, "in_transaction", False):
        conn.execute("BEGIN IMMEDIATE")
        started = True
    try:
        duplicates = conn.execute(
            "SELECT idempotency_key, MIN(id) FROM payments "
            "WHERE idempotency_key IS NOT NULL AND idempotency_key <> '' "
            "GROUP BY idempotency_key HAVING COUNT(*) > 1"
        ).fetchall()
        for idem_key, keep_id in duplicates:
            conn.execute(
                "UPDATE payments SET idempotency_key = '' WHERE idempotency_key = ? AND id <> ?",
                (idem_key, keep_id),
            )
        existing = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_payments_idempotency'"
        ).fetchone()
        existing_sql = ((existing[0] or "") if existing is not None else "").upper()
        if existing is not None and "UNIQUE" not in existing_sql:
            conn.execute("DROP INDEX idx_payments_idempotency")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_idempotency ON payments(idempotency_key) "
            "WHERE idempotency_key IS NOT NULL AND idempotency_key <> ''"
        )
        if started:
            conn.execute("COMMIT")
    except Exception:
        if started and getattr(conn, "in_transaction", False):
            conn.execute("ROLLBACK")
        raise


# Reservation statuses that never block a room (P2-1). Values are normalised
# before comparison: lower-cased, trimmed, and spaces/underscores/hyphens
# removed, so 'No Show', 'No-Show' and 'no_show' all match, as do 'Checked Out',
# 'checked_out' and 'checkedout'. 'Deleted' is the app's soft-delete status
# (delete_reservation keeps the row), so it must not block re-booking either.
_RES_TERMINAL_STATUS_NORMALIZED = ("cancelled", "canceled", "noshow", "checkedout", "deleted")
_RESERVATION_OVERLAP_COLUMNS = ("id", "room_id", "check_in_date", "check_out_date", "status")
ROOM_OVERLAP_MESSAGE = "ROOM_OVERLAP"


def _reservation_status_active_sql(prefix: str) -> str:
    """SQL predicate: the reservation row in ``prefix`` is not terminal.

    ``prefix`` is an internal constant ('NEW'/'r'), never user input.
    """
    values = ", ".join(f"'{v}'" for v in _RES_TERMINAL_STATUS_NORMALIZED)
    return (
        f"lower(replace(replace(replace(trim(COALESCE({prefix}.status, '')), ' ', ''), '_', ''), '-', '')) "
        f"NOT IN ({values})"
    )


def _reservation_overlap_trigger_sql() -> tuple[str, str]:
    """DDL for the P2-1 room double-booking guard triggers.

    Both triggers ``RAISE(ABORT, 'ROOM_OVERLAP')`` -- the exact message the
    application layer translates from ``sqlite3.IntegrityError`` into a friendly
    "Room is already booked for these dates." message.

    Overlap is half-open: ``NEW.check_in < existing.check_out AND
    existing.check_in < NEW.check_out`` (the check-out day is free for the next
    arrival). NULL/empty dates skip the check. Rows in terminal statuses never
    block and are never blocked. The UPDATE trigger excludes the row being
    updated (by ``OLD.id``) and only checks when room/dates/status actually
    change, so unrelated edits (notes, rate) neither self-conflict nor trip over
    historical overlaps already present in a legacy database.

    Note: ``allow_overbooking`` is intentionally NOT honoured here. Triggers
    cannot reliably read the settings table, so the DB guard stays strict and
    overrides that setting; the application-level check remains the friendly
    path (and the only place the setting can have effect).
    """
    new_active = _reservation_status_active_sql("NEW")
    row_active = _reservation_status_active_sql("r")
    insert_sql = f"""
CREATE TRIGGER IF NOT EXISTS trg_reservations_room_overlap_insert
BEFORE INSERT ON reservations
FOR EACH ROW
WHEN NEW.room_id IS NOT NULL
 AND NEW.check_in_date IS NOT NULL AND NEW.check_in_date <> ''
 AND NEW.check_out_date IS NOT NULL AND NEW.check_out_date <> ''
 AND {new_active}
 AND EXISTS (
     SELECT 1 FROM reservations r
     WHERE r.room_id = NEW.room_id
       AND r.id IS NOT NEW.id
       AND r.check_in_date IS NOT NULL AND r.check_in_date <> ''
       AND r.check_out_date IS NOT NULL AND r.check_out_date <> ''
       AND {row_active}
       AND NEW.check_in_date < r.check_out_date
       AND r.check_in_date < NEW.check_out_date
 )
BEGIN
    SELECT RAISE(ABORT, '{ROOM_OVERLAP_MESSAGE}');
END
"""
    update_sql = f"""
CREATE TRIGGER IF NOT EXISTS trg_reservations_room_overlap_update
BEFORE UPDATE ON reservations
FOR EACH ROW
WHEN NEW.room_id IS NOT NULL
 AND NEW.check_in_date IS NOT NULL AND NEW.check_in_date <> ''
 AND NEW.check_out_date IS NOT NULL AND NEW.check_out_date <> ''
 AND {new_active}
 AND (NEW.room_id IS NOT OLD.room_id
      OR NEW.check_in_date IS NOT OLD.check_in_date
      OR NEW.check_out_date IS NOT OLD.check_out_date
      OR NEW.status IS NOT OLD.status)
 AND EXISTS (
     SELECT 1 FROM reservations r
     WHERE r.room_id = NEW.room_id
       AND r.id IS NOT OLD.id
       AND r.check_in_date IS NOT NULL AND r.check_in_date <> ''
       AND r.check_out_date IS NOT NULL AND r.check_out_date <> ''
       AND {row_active}
       AND NEW.check_in_date < r.check_out_date
       AND r.check_in_date < NEW.check_out_date
 )
BEGIN
    SELECT RAISE(ABORT, '{ROOM_OVERLAP_MESSAGE}');
END
"""
    return insert_sql, update_sql


def _ensure_reservation_overlap_triggers(conn: sqlite3.Connection) -> None:
    """Install the P2-1 room overlap guard triggers (idempotent).

    Existing databases may already contain overlapping reservations: triggers
    only guard future writes, so historical rows are left untouched and
    creation never fails because of them.
    """
    if not _table_exists(conn, "reservations"):
        return
    cols = set(_table_columns(conn, "reservations"))
    missing = set(_RESERVATION_OVERLAP_COLUMNS) - cols
    if missing:
        logger.warning(
            "Skipping reservation overlap guard triggers; reservations is missing columns: %s",
            ", ".join(sorted(missing)),
        )
        return
    for sql in _reservation_overlap_trigger_sql():
        conn.execute(sql)


def ensure_runtime_indexes(conn=None):
    """Create/ensure safe performance indexes and the reservation overlap guard (idempotent)."""
    own = conn is None
    if own:
        conn = connect()
    stmts = [
        "CREATE INDEX IF NOT EXISTS idx_batches_item_status ON inventory_batches(item_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_batches_item_expiry ON inventory_batches(item_id, expiry_date)",
        "CREATE INDEX IF NOT EXISTS idx_batches_barcode_item ON inventory_batches(barcode_value, item_id)",
        "CREATE INDEX IF NOT EXISTS idx_invlogs_item_at ON inventory_logs(item_id, at)",
        "CREATE INDEX IF NOT EXISTS idx_invlogs_batch_at ON inventory_logs(batch_id, at)",
        "CREATE INDEX IF NOT EXISTS idx_pos_item_created ON pos_tabs(inventory_item_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_pos_batch_created ON pos_tabs(batch_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_res_guest_status ON reservations(guest_id, status)",
    ]
    with _lock:
        for sql in stmts:
            try:
                conn.execute(sql)
            except Exception:
                # keep safe/idempotent: ignore index creation errors on partial/legacy states
                pass
        # P2-1: database-level double-booking guard on reservations. Installed
        # here (not in _SCHEMA) so existing databases pick it up without a
        # schema-version bump. Errors are not swallowed: a missing guard would
        # silently re-open the double-booking hole.
        _ensure_reservation_overlap_triggers(conn)
        # Payments idempotency must be UNIQUE: dedupe legacy duplicates and
        # replace the old non-unique index. Errors here are real and surface.
        _ensure_payments_idempotency_unique(conn)


_SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_number TEXT NOT NULL UNIQUE,
    room_type TEXT NOT NULL,
    base_price REAL NOT NULL,
    housekeeping_status TEXT NOT NULL DEFAULT 'Clean',
    tenant_id TEXT NOT NULL DEFAULT 'local-default'
);

CREATE TABLE rate_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    price_modifier REAL NOT NULL DEFAULT 0
);

CREATE TABLE rate_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    rate_plan_id INTEGER,
    room_type TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    market_segment TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL DEFAULT '',
    end_date TEXT NOT NULL DEFAULT '',
    min_nights INTEGER,
    max_nights INTEGER,
    adjustment_type TEXT NOT NULL DEFAULT 'amount',
    adjustment_value REAL NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 100,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (rate_plan_id) REFERENCES rate_plans(id)
);
CREATE INDEX idx_rate_rules_active ON rate_rules(active, priority);

CREATE TABLE guests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    tenant_id TEXT NOT NULL DEFAULT 'local-default'
);
CREATE INDEX idx_guests_name ON guests(canonical_name);
CREATE INDEX idx_guests_phone ON guests(phone);

CREATE TABLE reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_id INTEGER,
    guest_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'Direct',
    source_detail TEXT NOT NULL DEFAULT '',
    market_segment TEXT NOT NULL DEFAULT '',
    room_id INTEGER NOT NULL,
    rate_plan_id INTEGER,
    agreed_nightly_rate REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    check_in_date TEXT NOT NULL,
    check_out_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Reserved',
    notes TEXT NOT NULL DEFAULT '',
    booking_notes TEXT NOT NULL DEFAULT '',
    pricing_snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    FOREIGN KEY (guest_id) REFERENCES guests(id),
    FOREIGN KEY (room_id) REFERENCES rooms(id),
    FOREIGN KEY (rate_plan_id) REFERENCES rate_plans(id)
);
CREATE INDEX idx_res_guest ON reservations(guest_id);
CREATE INDEX idx_res_status ON reservations(status);
CREATE INDEX idx_res_dates ON reservations(check_in_date, check_out_date);
CREATE INDEX idx_res_room ON reservations(room_id);
CREATE INDEX idx_res_source_segment ON reservations(source, market_segment);

CREATE TABLE inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    stock_qty REAL NOT NULL DEFAULT 0,
    unit TEXT NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    selling_price REAL NOT NULL DEFAULT 0,
    low_stock_threshold REAL,
    overstock_threshold REAL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    sku TEXT,
    barcode TEXT,
    barcode_type TEXT NOT NULL DEFAULT 'code128',
    track_batches INTEGER NOT NULL DEFAULT 0,
    shelf_life_days INTEGER,
    default_supplier TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX idx_inventory_sku ON inventory(sku) WHERE sku IS NOT NULL AND sku <> '';
CREATE UNIQUE INDEX idx_inventory_barcode ON inventory(barcode) WHERE barcode IS NOT NULL AND barcode <> '';

CREATE TABLE inventory_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    lot_code TEXT NOT NULL UNIQUE,
    barcode_value TEXT,
    barcode_type TEXT NOT NULL DEFAULT 'code128',
    quantity_received REAL NOT NULL,
    quantity_remaining REAL NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    expiry_date TEXT,
    supplier TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (item_id) REFERENCES inventory(id)
);
CREATE INDEX idx_batches_item ON inventory_batches(item_id);
CREATE INDEX idx_batches_expiry ON inventory_batches(expiry_date);
CREATE INDEX idx_batches_status ON inventory_batches(status);
CREATE INDEX idx_batches_barcode ON inventory_batches(barcode_value);

CREATE TABLE inventory_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    change_type TEXT NOT NULL,
    quantity REAL NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    batch_id INTEGER,
    unit_cost REAL,
    balance_after REAL,
    FOREIGN KEY (item_id) REFERENCES inventory(id),
    FOREIGN KEY (batch_id) REFERENCES inventory_batches(id)
);
CREATE INDEX idx_invlogs_item ON inventory_logs(item_id);
CREATE INDEX idx_invlogs_batch ON inventory_logs(batch_id);

CREATE TABLE recipe_components (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    menu_item_id INTEGER NOT NULL,
    ingredient_item_id INTEGER NOT NULL,
    qty_per_sale REAL NOT NULL,
    FOREIGN KEY (menu_item_id) REFERENCES inventory(id) ON DELETE CASCADE,
    FOREIGN KEY (ingredient_item_id) REFERENCES inventory(id),
    UNIQUE(menu_item_id, ingredient_item_id)
);
CREATE INDEX idx_recipe_menu ON recipe_components(menu_item_id);
CREATE INDEX idx_recipe_ing ON recipe_components(ingredient_item_id);

CREATE TABLE meals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    preparation TEXT NOT NULL DEFAULT '',
    selling_price REAL NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT 'Meals',
    active INTEGER NOT NULL DEFAULT 1,
    linked_inventory_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (linked_inventory_id) REFERENCES inventory(id)
);
CREATE INDEX idx_meals_active ON meals(active);

CREATE TABLE meal_ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meal_id INTEGER NOT NULL,
    inventory_item_id INTEGER NOT NULL,
    qty_per_sale REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (meal_id) REFERENCES meals(id) ON DELETE CASCADE,
    FOREIGN KEY (inventory_item_id) REFERENCES inventory(id),
    UNIQUE(meal_id, inventory_item_id)
);
CREATE INDEX idx_meal_ing_meal ON meal_ingredients(meal_id);

CREATE TABLE activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Trip',
    unit_price REAL NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_activities_active ON activities(active);

CREATE TABLE pos_tabs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER,
    inventory_item_id INTEGER,
    item_description TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    unit_price REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    cost_at_sale REAL NOT NULL DEFAULT 0,
    voided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    activity_id INTEGER,
    batch_id INTEGER,
    lot_code TEXT,
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (inventory_item_id) REFERENCES inventory(id),
    FOREIGN KEY (activity_id) REFERENCES activities(id),
    FOREIGN KEY (batch_id) REFERENCES inventory_batches(id)
);
CREATE INDEX idx_pos_res ON pos_tabs(reservation_id);
CREATE INDEX idx_pos_activity ON pos_tabs(activity_id);
CREATE INDEX idx_pos_batch ON pos_tabs(batch_id);


CREATE TABLE service_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Service',
    unit_price REAL NOT NULL DEFAULT 0,
    taxable INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_service_catalog_active ON service_catalog(active);

CREATE TABLE reservation_services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL,
    service_id INTEGER,
    description TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1,
    unit_price REAL NOT NULL DEFAULT 0,
    tax_amount REAL NOT NULL DEFAULT 0,
    gross_amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'posted',
    voided_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    posted_at TEXT,
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (service_id) REFERENCES service_catalog(id)
);
CREATE INDEX idx_res_services_res ON reservation_services(reservation_id);
CREATE INDEX idx_res_services_status ON reservation_services(status);

CREATE TABLE expense_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_name TEXT NOT NULL UNIQUE
);


CREATE TABLE discount_vouchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    discount_type TEXT NOT NULL DEFAULT 'amount',
    value REAL NOT NULL DEFAULT 0,
    max_uses INTEGER,
    used_count INTEGER NOT NULL DEFAULT 0,
    valid_from TEXT NOT NULL DEFAULT '',
    valid_to TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_discount_vouchers_active ON discount_vouchers(active);

CREATE TABLE reservation_discounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL,
    voucher_id INTEGER,
    description TEXT NOT NULL,
    discount_type TEXT NOT NULL DEFAULT 'amount',
    value REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'applied',
    voided_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    applied_at TEXT,
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (voucher_id) REFERENCES discount_vouchers(id)
);
CREATE INDEX idx_res_discounts_res ON reservation_discounts(reservation_id);


CREATE TABLE room_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL,
    block_type TEXT NOT NULL DEFAULT 'OOO',
    reason TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    resolved_at TEXT,
    FOREIGN KEY (room_id) REFERENCES rooms(id)
);
CREATE INDEX idx_room_blocks_room_dates ON room_blocks(room_id, start_date, end_date, status);


CREATE TABLE housekeeping_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL,
    reservation_id INTEGER,
    task_type TEXT NOT NULL DEFAULT 'cleaning',
    priority TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    assignee TEXT NOT NULL DEFAULT '',
    due_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    started_at TEXT,
    completed_at TEXT,
    inspected_at TEXT,
    FOREIGN KEY (room_id) REFERENCES rooms(id),
    FOREIGN KEY (reservation_id) REFERENCES reservations(id)
);
CREATE INDEX idx_housekeeping_tasks_room_status ON housekeeping_tasks(room_id, status);
CREATE INDEX idx_housekeeping_tasks_due ON housekeeping_tasks(status, due_at);


CREATE TABLE cash_shifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    opened_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    closed_at TEXT,
    opening_float REAL NOT NULL DEFAULT 0,
    expected_cash REAL NOT NULL DEFAULT 0,
    counted_cash REAL,
    variance REAL,
    notes TEXT NOT NULL DEFAULT '',
    opened_by TEXT NOT NULL DEFAULT '',
    closed_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_cash_shifts_status ON cash_shifts(status, opened_at);

CREATE TABLE cash_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shift_id INTEGER NOT NULL,
    movement_type TEXT NOT NULL,
    amount REAL NOT NULL DEFAULT 0,
    method TEXT NOT NULL DEFAULT 'Cash',
    reference TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (shift_id) REFERENCES cash_shifts(id)
);
CREATE INDEX idx_cash_movements_shift ON cash_movements(shift_id, at);

CREATE TABLE night_audit_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    completed_at TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}',
    exceptions_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    run_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_night_audit_date ON night_audit_runs(business_date, status);


CREATE TABLE reservation_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    group_type TEXT NOT NULL DEFAULT 'group',
    contact_name TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_reservation_groups_status ON reservation_groups(status);

CREATE TABLE reservation_group_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    reservation_id INTEGER NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member',
    notes TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (group_id) REFERENCES reservation_groups(id),
    FOREIGN KEY (reservation_id) REFERENCES reservations(id)
);
CREATE INDEX idx_res_group_members_group ON reservation_group_members(group_id);


CREATE TABLE packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_packages_active ON packages(active);

CREATE TABLE package_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL,
    service_id INTEGER,
    description TEXT NOT NULL DEFAULT '',
    quantity REAL NOT NULL DEFAULT 1,
    unit_price REAL,
    taxable INTEGER,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (package_id) REFERENCES packages(id),
    FOREIGN KEY (service_id) REFERENCES service_catalog(id)
);
CREATE INDEX idx_package_items_pkg ON package_items(package_id);

CREATE TABLE reservation_packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL,
    package_id INTEGER,
    package_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'applied',
    total_net REAL NOT NULL DEFAULT 0,
    total_tax REAL NOT NULL DEFAULT 0,
    total_gross REAL NOT NULL DEFAULT 0,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    voided_at TEXT,
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (package_id) REFERENCES packages(id)
);
CREATE INDEX idx_res_packages_res ON reservation_packages(reservation_id);

CREATE TABLE reservation_package_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_package_id INTEGER NOT NULL,
    reservation_service_id INTEGER NOT NULL,
    item_snapshot_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (reservation_package_id) REFERENCES reservation_packages(id),
    FOREIGN KEY (reservation_service_id) REFERENCES reservation_services(id)
);
CREATE INDEX idx_res_pkg_lines_pkg ON reservation_package_lines(reservation_package_id);

CREATE TABLE operational_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id INTEGER NOT NULL,
    parameter_name TEXT NOT NULL,
    net_amount REAL NOT NULL,
    vat_amount REAL NOT NULL DEFAULT 0,
    method TEXT NOT NULL DEFAULT 'Cash',
    notes TEXT NOT NULL DEFAULT '',
    voided_at TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (category_id) REFERENCES expense_categories(id)
);

CREATE TABLE payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER,
    amount REAL NOT NULL,
    method TEXT NOT NULL,
    payment_type TEXT NOT NULL DEFAULT 'Payment',
    notes TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL DEFAULT '',
    allocation_json TEXT NOT NULL DEFAULT '{}',
    reference TEXT NOT NULL DEFAULT '',
    shift_id INTEGER,
    voided_at TEXT,
    refund_of_payment_id INTEGER,
    provider TEXT NOT NULL DEFAULT '',
    provider_order_id TEXT NOT NULL DEFAULT '',
    provider_transaction_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (shift_id) REFERENCES cash_shifts(id),
    FOREIGN KEY (refund_of_payment_id) REFERENCES payments(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_idempotency ON payments(idempotency_key) WHERE idempotency_key IS NOT NULL AND idempotency_key <> '';
CREATE INDEX idx_payments_res ON payments(reservation_id);
CREATE INDEX idx_payments_shift ON payments(shift_id);

CREATE TABLE general_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    ref_type TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    entry_type TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    net REAL NOT NULL DEFAULT 0,
    service REAL NOT NULL DEFAULT 0,
    vat REAL NOT NULL DEFAULT 0,
    city_tax REAL NOT NULL DEFAULT 0,
    gross REAL NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,
    reverses_id INTEGER,
    actor TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (reverses_id) REFERENCES general_ledger(id)
);
CREATE INDEX idx_ledger_at ON general_ledger(at);
CREATE INDEX idx_ledger_ref ON general_ledger(ref_type, ref_id);
CREATE INDEX idx_ledger_type ON general_ledger(entry_type);
CREATE INDEX idx_ledger_cat ON general_ledger(entry_type, category);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    actor TEXT NOT NULL DEFAULT 'manager',
    actor_user_id INTEGER,
    actor_role TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT ''
);

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'staff',
    active INTEGER NOT NULL DEFAULT 1,
    password_salt TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_users_active ON users(active, role);

CREATE TABLE roles (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    permissions_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    hash_signature TEXT NOT NULL DEFAULT ''
);

CREATE TABLE assistant_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    message TEXT NOT NULL,
    predicted_intent TEXT NOT NULL DEFAULT '',
    corrected_intent TEXT NOT NULL DEFAULT '',
    confidence REAL,
    slots_json TEXT NOT NULL DEFAULT '{}',
    corrected_slots_json TEXT NOT NULL DEFAULT '{}',
    tools_used_json TEXT NOT NULL DEFAULT '[]',
    answer_preview TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    user_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_assist_fb_created ON assistant_feedback(created_at);
CREATE INDEX idx_assist_fb_intent ON assistant_feedback(corrected_intent);

CREATE TABLE assistant_policy_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    session_id TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    actor_user_id INTEGER,
    actor_role TEXT NOT NULL DEFAULT '',
    message_preview TEXT NOT NULL DEFAULT '',
    intent TEXT NOT NULL DEFAULT '',
    action_type TEXT NOT NULL DEFAULT '',
    effect TEXT NOT NULL DEFAULT '',
    matched_rule_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    args_summary_json TEXT NOT NULL DEFAULT '{}',
    outcome TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_asst_policy_audit_at ON assistant_policy_audit(at);
CREATE INDEX idx_asst_policy_audit_effect ON assistant_policy_audit(effect, at);
CREATE INDEX idx_asst_policy_audit_session ON assistant_policy_audit(session_id, at);

CREATE TABLE assistant_session_memory (
    session_id TEXT PRIMARY KEY,
    actor_user_id INTEGER,
    memory_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    expires_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_asst_mem_expires ON assistant_session_memory(expires_at);

CREATE TABLE assistant_model_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    job_type TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    model_id TEXT NOT NULL DEFAULT '',
    bundle_id TEXT NOT NULL DEFAULT '',
    dataset_ref TEXT NOT NULL DEFAULT '',
    dataset_fingerprint TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    artifact_path TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_asst_jobs_status ON assistant_model_jobs(status, created_at);
CREATE INDEX idx_asst_jobs_model ON assistant_model_jobs(model_id, created_at);

CREATE TABLE assistant_model_evals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    job_id INTEGER,
    model_id TEXT NOT NULL DEFAULT '',
    dataset_ref TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    passed INTEGER NOT NULL DEFAULT 0,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    details_json TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_asst_evals_model ON assistant_model_evals(model_id, created_at);

CREATE TABLE assistant_pending_actions (
    action_id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL DEFAULT '',
    execute_action_type TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    actor TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    payload_hash TEXT NOT NULL DEFAULT '',
    precheck_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL DEFAULT '',
    requires_confirmation INTEGER NOT NULL DEFAULT 1,
    requires_unlock INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    executed_at TEXT
);
CREATE INDEX idx_asst_pending_status ON assistant_pending_actions(status, updated_at);
CREATE INDEX idx_asst_pending_session ON assistant_pending_actions(session_id, updated_at);
CREATE INDEX idx_asst_pending_idemp ON assistant_pending_actions(source, action_type, idempotency_key);

CREATE TABLE assistant_action_executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT '',
    action_type TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL DEFAULT '',
    action_id TEXT NOT NULL DEFAULT '',
    payload_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'reserved',
    result_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX idx_asst_exec_idemp_uq
    ON assistant_action_executions(source, action_type, idempotency_key)
    WHERE idempotency_key <> '';
CREATE INDEX idx_asst_exec_action ON assistant_action_executions(action_id, updated_at);


CREATE TABLE approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    requested_by TEXT NOT NULL DEFAULT '',
    requested_by_user_id INTEGER,
    requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    decided_by TEXT NOT NULL DEFAULT '',
    decided_by_user_id INTEGER,
    decided_at TEXT,
    executed_at TEXT,
    execution_result_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_approvals_status ON approvals(status, requested_at);
CREATE INDEX idx_approvals_entity ON approvals(entity_type, entity_id);

CREATE TABLE saas_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    limits_json TEXT NOT NULL DEFAULT '{}',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE saas_tenants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    plan_name TEXT NOT NULL DEFAULT 'local_free',
    status TEXT NOT NULL DEFAULT 'active',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_saas_tenants_status ON saas_tenants(status);

CREATE TABLE tenant_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hostname TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    surface TEXT NOT NULL DEFAULT 'public',
    type TEXT NOT NULL DEFAULT 'alias',
    verified_at TEXT,
    cf_hostname_id TEXT,
    provision_mode TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX idx_tenant_aliases_hostname ON tenant_aliases(hostname);

CREATE TABLE saas_usage_counters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_key TEXT NOT NULL DEFAULT 'local',
    resource TEXT NOT NULL,
    count_value INTEGER NOT NULL DEFAULT 0,
    period_key TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(tenant_key, resource, period_key)
);
CREATE INDEX idx_saas_usage_tenant_resource ON saas_usage_counters(tenant_key, resource);

CREATE TABLE saas_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    idempotency_key TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX idx_saas_jobs_status_created ON saas_jobs(status, created_at);
CREATE INDEX idx_saas_jobs_tenant_status ON saas_jobs(tenant_id, status, created_at);
CREATE UNIQUE INDEX idx_saas_jobs_idempotency_uq
    ON saas_jobs(tenant_id, idempotency_key)
    WHERE idempotency_key <> '';

CREATE TABLE revenue_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    source_type TEXT NOT NULL DEFAULT '',
    source_id INTEGER,
    reservation_id INTEGER,
    payment_id INTEGER,
    amount REAL NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'EGP',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'posted',
    at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (reservation_id) REFERENCES reservations(id),
    FOREIGN KEY (payment_id) REFERENCES payments(id)
);
CREATE INDEX idx_revenue_entries_tenant ON revenue_entries(tenant_id, created_at);
CREATE INDEX idx_revenue_entries_payment ON revenue_entries(payment_id);

CREATE TABLE commission_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    invoice_number TEXT NOT NULL DEFAULT '',
    subscription_id INTEGER,
    period_start TEXT NOT NULL DEFAULT '',
    period_end TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'EGP',
    status TEXT NOT NULL DEFAULT 'draft',
    issued_at TEXT,
    due_at TEXT,
    paid_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    provider_invoice_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (subscription_id) REFERENCES tenant_subscriptions(id)
);
CREATE INDEX idx_commission_invoices_tenant ON commission_invoices(tenant_id, status);
CREATE INDEX idx_commission_invoices_subscription ON commission_invoices(subscription_id);

CREATE TABLE payouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'local-default',
    payout_type TEXT NOT NULL DEFAULT 'commission',
    amount REAL NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'EGP',
    status TEXT NOT NULL DEFAULT 'pending',
    method TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT '',
    provider_payout_id TEXT NOT NULL DEFAULT '',
    requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    processed_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_payouts_tenant ON payouts(tenant_id, status);
CREATE INDEX idx_payouts_status ON payouts(status, requested_at);

CREATE TABLE tenant_payment_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL DEFAULT 'paymob',
    merchant_id TEXT NOT NULL DEFAULT '',
    integration_id TEXT NOT NULL DEFAULT '',
    iframe_id TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL DEFAULT '',
    hmac_secret TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'EGP',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_tenant_payment_settings_provider ON tenant_payment_settings(provider, active);

CREATE TABLE tenant_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    plan_name TEXT NOT NULL DEFAULT 'local_free',
    status TEXT NOT NULL DEFAULT 'active',
    billing_email TEXT NOT NULL DEFAULT '',
    trial_ends_at TEXT,
    current_period_start TEXT,
    current_period_end TEXT,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_tenant_subscriptions_tenant ON tenant_subscriptions(tenant_id, status);

"""


def _migrate_to_5(conn):
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS recipe_components (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        menu_item_id INTEGER NOT NULL,
        ingredient_item_id INTEGER NOT NULL,
        qty_per_sale REAL NOT NULL,
        FOREIGN KEY (menu_item_id) REFERENCES inventory(id) ON DELETE CASCADE,
        FOREIGN KEY (ingredient_item_id) REFERENCES inventory(id),
        UNIQUE(menu_item_id, ingredient_item_id)
    );
    CREATE INDEX IF NOT EXISTS idx_recipe_menu ON recipe_components(menu_item_id);
    CREATE INDEX IF NOT EXISTS idx_recipe_ing ON recipe_components(ingredient_item_id);
    """)


def _migrate_to_6(conn):
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS meals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL DEFAULT '',
        preparation TEXT NOT NULL DEFAULT '',
        selling_price REAL NOT NULL DEFAULT 0,
        category TEXT NOT NULL DEFAULT 'Meals',
        active INTEGER NOT NULL DEFAULT 1,
        linked_inventory_id INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        FOREIGN KEY (linked_inventory_id) REFERENCES inventory(id)
    );
    CREATE INDEX IF NOT EXISTS idx_meals_active ON meals(active);
    CREATE TABLE IF NOT EXISTS meal_ingredients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        meal_id INTEGER NOT NULL,
        inventory_item_id INTEGER NOT NULL,
        qty_per_sale REAL NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (meal_id) REFERENCES meals(id) ON DELETE CASCADE,
        FOREIGN KEY (inventory_item_id) REFERENCES inventory(id),
        UNIQUE(meal_id, inventory_item_id)
    );
    CREATE INDEX IF NOT EXISTS idx_meal_ing_meal ON meal_ingredients(meal_id);
    """)


def _migrate_to_7(conn):
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS assistant_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        message TEXT NOT NULL,
        predicted_intent TEXT NOT NULL DEFAULT '',
        corrected_intent TEXT NOT NULL DEFAULT '',
        confidence REAL,
        slots_json TEXT NOT NULL DEFAULT '{}',
        corrected_slots_json TEXT NOT NULL DEFAULT '{}',
        tools_used_json TEXT NOT NULL DEFAULT '[]',
        answer_preview TEXT NOT NULL DEFAULT '',
        rating INTEGER NOT NULL DEFAULT 0,
        user_note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new',
        source TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_assist_fb_created ON assistant_feedback(created_at);
    CREATE INDEX IF NOT EXISTS idx_assist_fb_intent ON assistant_feedback(corrected_intent);
    """)


def _migrate_to_8(conn):
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS activities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT 'Trip',
        unit_price REAL NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_activities_active ON activities(active);
    """)
    if _table_exists(conn, "pos_tabs"):
        _ensure_column(conn, "pos_tabs", "activity_id", "INTEGER REFERENCES activities(id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pos_activity ON pos_tabs(activity_id)")


def _migrate_to_9(conn):
    # inventory identity/barcode/batch tracking columns
    if _table_exists(conn, "inventory"):
        inv_cols = _table_columns(conn, "inventory")
        for col, decl in (
            ("sku", "TEXT"),
            ("barcode", "TEXT"),
            ("barcode_type", "TEXT NOT NULL DEFAULT 'code128'"),
            ("track_batches", "INTEGER NOT NULL DEFAULT 0"),
            ("shelf_life_days", "INTEGER"),
            ("default_supplier", "TEXT NOT NULL DEFAULT ''"),
        ):
            _ensure_column(conn, "inventory", col, decl, inv_cols)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_inventory_sku ON inventory(sku) WHERE sku IS NOT NULL AND sku <> ''"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_inventory_barcode ON inventory(barcode) WHERE barcode IS NOT NULL AND barcode <> ''"
        )


def _migrate_to_10(conn):
    # Phase 1 additive fields for reservation source/segment/notes (front-desk & reporting)
    if _table_exists(conn, "reservations"):
        cols = _table_columns(conn, "reservations")
        for col, decl in (
            ("source_detail", "TEXT NOT NULL DEFAULT ''"),
            ("market_segment", "TEXT NOT NULL DEFAULT ''"),
            ("booking_notes", "TEXT NOT NULL DEFAULT ''"),
        ):
            _ensure_column(conn, "reservations", col, decl, cols)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_res_source_segment ON reservations(source, market_segment)")
        # Backfill booking_notes from legacy notes where empty (idempotent, additive)
        conn.execute(
            "UPDATE reservations SET booking_notes = COALESCE(notes,'') WHERE (booking_notes IS NULL OR booking_notes = '') AND COALESCE(notes,'') <> ''"
        )

    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS inventory_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id INTEGER NOT NULL,
        lot_code TEXT NOT NULL UNIQUE,
        barcode_value TEXT,
        barcode_type TEXT NOT NULL DEFAULT 'code128',
        quantity_received REAL NOT NULL,
        quantity_remaining REAL NOT NULL,
        unit_cost REAL NOT NULL DEFAULT 0,
        received_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        expiry_date TEXT,
        supplier TEXT NOT NULL DEFAULT '',
        reference TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        payload_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        FOREIGN KEY (item_id) REFERENCES inventory(id)
    );
    CREATE INDEX IF NOT EXISTS idx_batches_item ON inventory_batches(item_id);
    CREATE INDEX IF NOT EXISTS idx_batches_expiry ON inventory_batches(expiry_date);
    CREATE INDEX IF NOT EXISTS idx_batches_status ON inventory_batches(status);
    CREATE INDEX IF NOT EXISTS idx_batches_barcode ON inventory_batches(barcode_value);
    """)

    if _table_exists(conn, "inventory_logs"):
        log_cols = _table_columns(conn, "inventory_logs")
        _ensure_column(conn, "inventory_logs", "batch_id", "INTEGER REFERENCES inventory_batches(id)", log_cols)
        _ensure_column(conn, "inventory_logs", "unit_cost", "REAL", log_cols)
        _ensure_column(conn, "inventory_logs", "balance_after", "REAL", log_cols)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_invlogs_batch ON inventory_logs(batch_id)")

    if _table_exists(conn, "pos_tabs"):
        pos_cols = _table_columns(conn, "pos_tabs")
        _ensure_column(conn, "pos_tabs", "batch_id", "INTEGER REFERENCES inventory_batches(id)", pos_cols)
        _ensure_column(conn, "pos_tabs", "lot_code", "TEXT", pos_cols)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pos_batch ON pos_tabs(batch_id)")

    # Backfill legacy/opening batches for existing stock so traceability is consistent.
    # Provenance guard/marker: only create when no batch exists for the item AND no prior
    # v9 legacy backfill opening log exists (idempotent on re-run/partial states).
    if _table_exists(conn, "inventory"):
        items = conn.execute("SELECT id, stock_qty, unit_cost, created_at FROM inventory").fetchall()
        has_logs_table = _table_exists(conn, "inventory_logs")
        backfill_marker = "v9_legacy_backfill"
        legacy_ref = f"legacy opening batch [{backfill_marker}]"
        for it in items:
            has_batch = conn.execute("SELECT 1 FROM inventory_batches WHERE item_id=? LIMIT 1", (it["id"],)).fetchone()
            has_backfill_log = False
            if has_logs_table:
                has_backfill_log = conn.execute(
                    "SELECT 1 FROM inventory_logs WHERE item_id=? AND change_type='OPENING' AND reference=? LIMIT 1",
                    (it["id"], legacy_ref),
                ).fetchone()
            if has_batch or has_backfill_log:
                continue
            qty = float(it["stock_qty"] or 0)
            if abs(qty) < 1e-9:
                continue
            received_at = ""
            if has_logs_table:
                received_at = (
                    conn.execute("SELECT MIN(at) AS at FROM inventory_logs WHERE item_id=?", (it["id"],)).fetchone()[
                        "at"
                    ]
                    or ""
                )
            received_at = received_at or it["created_at"] or ""
            lot_code = f"LEGACY-{it['id']}"
            # ensure uniqueness
            if conn.execute("SELECT 1 FROM inventory_batches WHERE lot_code=?", (lot_code,)).fetchone():
                lot_code = f"LEGACY-{it['id']}-{abs(hash((it['id'], received_at))) % 100000}"
            conn.execute(
                """INSERT INTO inventory_batches
                   (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining,
                    unit_cost, received_at, expiry_date, supplier, reference, notes, status, payload_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    it["id"],
                    lot_code,
                    lot_code,
                    "code128",
                    qty,
                    qty,
                    float(it["unit_cost"] or 0),
                    received_at or "1970-01-01 00:00:00",
                    None,
                    "",
                    "legacy",
                    f"Opening/legacy stock backfill [{backfill_marker}]",
                    "active",
                    "{}",
                ),
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            if has_logs_table:
                conn.execute(
                    """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost, balance_after)
                       VALUES (?, 'OPENING', ?, ?, ?, ?, ?)""",
                    (it["id"], qty, legacy_ref, bid, float(it["unit_cost"] or 0), qty),
                )


def _migrate_to_11(conn):
    # P2: extra services/add-ons catalog and reservation service lines (additive)
    if not _table_exists(conn, "service_catalog"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS service_catalog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT 'Service',
            unit_price REAL NOT NULL DEFAULT 0,
            taxable INTEGER NOT NULL DEFAULT 1,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_service_catalog_active ON service_catalog(active);
        """)
    if not _table_exists(conn, "reservation_services"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id INTEGER NOT NULL,
            service_id INTEGER,
            description TEXT NOT NULL,
            quantity REAL NOT NULL DEFAULT 1,
            unit_price REAL NOT NULL DEFAULT 0,
            tax_amount REAL NOT NULL DEFAULT 0,
            gross_amount REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'posted',
            voided_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            posted_at TEXT,
            FOREIGN KEY (reservation_id) REFERENCES reservations(id),
            FOREIGN KEY (service_id) REFERENCES service_catalog(id)
        );
        CREATE INDEX IF NOT EXISTS idx_res_services_res ON reservation_services(reservation_id);
        CREATE INDEX IF NOT EXISTS idx_res_services_status ON reservation_services(status);
        """)


def _migrate_to_12(conn):
    # P2: pricing snapshots and rate rules (additive)
    if _table_exists(conn, "reservations"):
        cols = _table_columns(conn, "reservations")
        _ensure_column(conn, "reservations", "pricing_snapshot_json", "TEXT NOT NULL DEFAULT '{}'", cols)
    if not _table_exists(conn, "rate_rules"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS rate_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            rate_plan_id INTEGER,
            room_type TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            market_segment TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            min_nights INTEGER,
            max_nights INTEGER,
            adjustment_type TEXT NOT NULL DEFAULT 'amount',
            adjustment_value REAL NOT NULL DEFAULT 0,
            priority INTEGER NOT NULL DEFAULT 100,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY (rate_plan_id) REFERENCES rate_plans(id)
        );
        CREATE INDEX IF NOT EXISTS idx_rate_rules_active ON rate_rules(active, priority);
        """)


def _migrate_to_13(conn):
    # P2: discounts/vouchers and payment hardening fields (additive)
    if not _table_exists(conn, "discount_vouchers"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS discount_vouchers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            discount_type TEXT NOT NULL DEFAULT 'amount',
            value REAL NOT NULL DEFAULT 0,
            max_uses INTEGER,
            used_count INTEGER NOT NULL DEFAULT 0,
            valid_from TEXT NOT NULL DEFAULT '',
            valid_to TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_discount_vouchers_active ON discount_vouchers(active);
        """)
    if not _table_exists(conn, "reservation_discounts"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_discounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id INTEGER NOT NULL,
            voucher_id INTEGER,
            description TEXT NOT NULL,
            discount_type TEXT NOT NULL DEFAULT 'amount',
            value REAL NOT NULL DEFAULT 0,
            amount REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'applied',
            voided_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            applied_at TEXT,
            FOREIGN KEY (reservation_id) REFERENCES reservations(id),
            FOREIGN KEY (voucher_id) REFERENCES discount_vouchers(id)
        );
        CREATE INDEX IF NOT EXISTS idx_res_discounts_res ON reservation_discounts(reservation_id);
        """)
    if _table_exists(conn, "payments"):
        cols = _table_columns(conn, "payments")
        for col, decl in (
            ("idempotency_key", "TEXT NOT NULL DEFAULT ''"),
            ("allocation_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("reference", "TEXT NOT NULL DEFAULT ''"),
        ):
            _ensure_column(conn, "payments", col, decl, cols)
        _ensure_payments_idempotency_unique(conn)


def _migrate_to_14(conn):
    # P3: room blocks / out-of-order (additive)
    if not _table_exists(conn, "room_blocks"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS room_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL,
            block_type TEXT NOT NULL DEFAULT 'OOO',
            reason TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            resolved_at TEXT,
            FOREIGN KEY (room_id) REFERENCES rooms(id)
        );
        CREATE INDEX IF NOT EXISTS idx_room_blocks_room_dates ON room_blocks(room_id, start_date, end_date, status);
        """)


def _migrate_to_15(conn):
    # P3: housekeeping tasks (additive)
    if not _table_exists(conn, "housekeeping_tasks"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS housekeeping_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL,
            reservation_id INTEGER,
            task_type TEXT NOT NULL DEFAULT 'cleaning',
            priority TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'pending',
            assignee TEXT NOT NULL DEFAULT '',
            due_at TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            started_at TEXT,
            completed_at TEXT,
            inspected_at TEXT,
            FOREIGN KEY (room_id) REFERENCES rooms(id),
            FOREIGN KEY (reservation_id) REFERENCES reservations(id)
        );
        CREATE INDEX IF NOT EXISTS idx_housekeeping_tasks_room_status ON housekeeping_tasks(room_id, status);
        CREATE INDEX IF NOT EXISTS idx_housekeeping_tasks_due ON housekeeping_tasks(status, due_at);
        """)


def _migrate_to_16(conn):
    # P4: cash shifts/register and night audit advisory records (additive)
    if not _table_exists(conn, "cash_shifts"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS cash_shifts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            opened_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            closed_at TEXT,
            opening_float REAL NOT NULL DEFAULT 0,
            expected_cash REAL NOT NULL DEFAULT 0,
            counted_cash REAL,
            variance REAL,
            notes TEXT NOT NULL DEFAULT '',
            opened_by TEXT NOT NULL DEFAULT '',
            closed_by TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_cash_shifts_status ON cash_shifts(status, opened_at);
        """)
    if not _table_exists(conn, "cash_movements"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS cash_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_id INTEGER NOT NULL,
            movement_type TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            method TEXT NOT NULL DEFAULT 'Cash',
            reference TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY (shift_id) REFERENCES cash_shifts(id)
        );
        CREATE INDEX IF NOT EXISTS idx_cash_movements_shift ON cash_movements(shift_id, at);
        """)
    if not _table_exists(conn, "night_audit_runs"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS night_audit_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            completed_at TEXT,
            summary_json TEXT NOT NULL DEFAULT '{}',
            exceptions_json TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL DEFAULT '',
            run_by TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_night_audit_date ON night_audit_runs(business_date, status);
        """)


_DEFAULT_ROLES: tuple[tuple[str, str, str], ...] = (
    ("admin", "Full access (maps to existing unlock/super-password authority)", '["*"]'),
    (
        "manager",
        "Operational management",
        '["reservations.*","pos.*","inventory.*","housekeeping.*","reports.read","accounting.*"]',
    ),
    (
        "front_desk",
        "Front desk and reservations operations",
        '["reservations.*","guests.*","housekeeping.read","reports.read"]',
    ),
    ("housekeeping", "Housekeeping and room readiness", '["housekeeping.*","reservations.read"]'),
    (
        "accounting",
        "Accounting, payments, and reports",
        '["accounting.*","reports.read","reservations.read"]',
    ),
)


def _seed_default_roles(conn) -> int:
    """Insert the default RBAC roles (idempotent; no-op when the table is absent).

    Shared by the v17 upgrade step and the fresh-install path so new databases
    get exactly the same roles as upgraded ones. Returns rows inserted.
    """
    if not _table_exists(conn, "roles"):
        return 0
    inserted = 0
    for name, desc, perms in _DEFAULT_ROLES:
        cur = conn.execute(
            "INSERT OR IGNORE INTO roles (name, description, permissions_json) VALUES (?, ?, ?)",
            (name, desc, perms),
        )
        if cur.rowcount and cur.rowcount > 0:
            inserted += cur.rowcount
    return inserted


def _migrate_to_17(conn):
    # P4: RBAC/user groundwork and actor attribution (additive, non-breaking)
    if _table_exists(conn, "audit_log"):
        cols = _table_columns(conn, "audit_log")
        _ensure_column(conn, "audit_log", "actor_user_id", "INTEGER", cols)
        _ensure_column(conn, "audit_log", "actor_role", "TEXT NOT NULL DEFAULT ''", cols)
    if not _table_exists(conn, "users"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'staff',
            active INTEGER NOT NULL DEFAULT 1,
            password_salt TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_users_active ON users(active, role);
        """)
    if not _table_exists(conn, "roles"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS roles (
            name TEXT PRIMARY KEY,
            description TEXT NOT NULL DEFAULT '',
            permissions_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        """)
    # Seed default roles (idempotent); fresh installs get the same set from migrate().
    _seed_default_roles(conn)


def _migrate_to_18(conn):
    # P5: reservation groups (additive)
    if not _table_exists(conn, "reservation_groups"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            group_type TEXT NOT NULL DEFAULT 'group',
            contact_name TEXT NOT NULL DEFAULT '',
            contact_phone TEXT NOT NULL DEFAULT '',
            contact_email TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_reservation_groups_status ON reservation_groups(status);
        """)
    if not _table_exists(conn, "reservation_group_members"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_group_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER NOT NULL,
            reservation_id INTEGER NOT NULL UNIQUE,
            role TEXT NOT NULL DEFAULT 'member',
            notes TEXT NOT NULL DEFAULT '',
            added_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY (group_id) REFERENCES reservation_groups(id),
            FOREIGN KEY (reservation_id) REFERENCES reservations(id)
        );
        CREATE INDEX IF NOT EXISTS idx_res_group_members_group ON reservation_group_members(group_id);
        """)


def _migrate_to_19(conn):
    # P5: packages/bundles foundation (additive)
    if not _table_exists(conn, "packages"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS packages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_packages_active ON packages(active);
        """)
    if not _table_exists(conn, "package_items"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS package_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            package_id INTEGER NOT NULL,
            service_id INTEGER,
            description TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL DEFAULT 1,
            unit_price REAL,
            taxable INTEGER,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY (package_id) REFERENCES packages(id),
            FOREIGN KEY (service_id) REFERENCES service_catalog(id)
        );
        CREATE INDEX IF NOT EXISTS idx_package_items_pkg ON package_items(package_id);
        """)
    if not _table_exists(conn, "reservation_packages"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_packages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id INTEGER NOT NULL,
            package_id INTEGER,
            package_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'applied',
            total_net REAL NOT NULL DEFAULT 0,
            total_tax REAL NOT NULL DEFAULT 0,
            total_gross REAL NOT NULL DEFAULT 0,
            snapshot_json TEXT NOT NULL DEFAULT '{}',
            notes TEXT NOT NULL DEFAULT '',
            applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            voided_at TEXT,
            FOREIGN KEY (reservation_id) REFERENCES reservations(id),
            FOREIGN KEY (package_id) REFERENCES packages(id)
        );
        CREATE INDEX IF NOT EXISTS idx_res_packages_res ON reservation_packages(reservation_id);
        """)
    if not _table_exists(conn, "reservation_package_lines"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS reservation_package_lines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_package_id INTEGER NOT NULL,
            reservation_service_id INTEGER NOT NULL,
            item_snapshot_json TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY (reservation_package_id) REFERENCES reservation_packages(id),
            FOREIGN KEY (reservation_service_id) REFERENCES reservation_services(id)
        );
        CREATE INDEX IF NOT EXISTS idx_res_pkg_lines_pkg ON reservation_package_lines(reservation_package_id);
        """)


def _migrate_to_20(conn):
    # P4: link payments/refunds to cash shifts (additive)
    if _table_exists(conn, "payments"):
        cols = _table_columns(conn, "payments")
        _ensure_column(conn, "payments", "shift_id", "INTEGER", cols)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_shift ON payments(shift_id)")


def _migrate_to_21(conn):
    # P4: approvals workflow foundation (additive)
    if not _table_exists(conn, "approvals"):
        _exec_script_atomic(conn, """
        CREATE TABLE IF NOT EXISTS approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type TEXT NOT NULL,
            entity_type TEXT NOT NULL DEFAULT '',
            entity_id TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            reason TEXT NOT NULL DEFAULT '',
            requested_by TEXT NOT NULL DEFAULT '',
            requested_by_user_id INTEGER,
            requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            decided_by TEXT NOT NULL DEFAULT '',
            decided_by_user_id INTEGER,
            decided_at TEXT,
            executed_at TEXT,
            execution_result_json TEXT NOT NULL DEFAULT '{}',
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, requested_at);
        CREATE INDEX IF NOT EXISTS idx_approvals_entity ON approvals(entity_type, entity_id);
        """)


def _migrate_to_22(conn):
    # Smart Assistant V1/V2/V3 foundations (additive)
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS assistant_policy_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        session_id TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        actor_user_id INTEGER,
        actor_role TEXT NOT NULL DEFAULT '',
        message_preview TEXT NOT NULL DEFAULT '',
        intent TEXT NOT NULL DEFAULT '',
        action_type TEXT NOT NULL DEFAULT '',
        effect TEXT NOT NULL DEFAULT '',
        matched_rule_id TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        args_summary_json TEXT NOT NULL DEFAULT '{}',
        outcome TEXT NOT NULL DEFAULT '',
        details_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX IF NOT EXISTS idx_asst_policy_audit_at ON assistant_policy_audit(at);
    CREATE INDEX IF NOT EXISTS idx_asst_policy_audit_effect ON assistant_policy_audit(effect, at);
    CREATE INDEX IF NOT EXISTS idx_asst_policy_audit_session ON assistant_policy_audit(session_id, at);

    CREATE TABLE IF NOT EXISTS assistant_session_memory (
        session_id TEXT PRIMARY KEY,
        actor_user_id INTEGER,
        memory_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        expires_at TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_asst_mem_expires ON assistant_session_memory(expires_at);

    CREATE TABLE IF NOT EXISTS assistant_model_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        job_type TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        model_id TEXT NOT NULL DEFAULT '',
        bundle_id TEXT NOT NULL DEFAULT '',
        dataset_ref TEXT NOT NULL DEFAULT '',
        dataset_fingerprint TEXT NOT NULL DEFAULT '',
        config_json TEXT NOT NULL DEFAULT '{}',
        metrics_json TEXT NOT NULL DEFAULT '{}',
        artifact_path TEXT NOT NULL DEFAULT '',
        log_path TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_asst_jobs_status ON assistant_model_jobs(status, created_at);
    CREATE INDEX IF NOT EXISTS idx_asst_jobs_model ON assistant_model_jobs(model_id, created_at);

    CREATE TABLE IF NOT EXISTS assistant_model_evals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        job_id INTEGER,
        model_id TEXT NOT NULL DEFAULT '',
        dataset_ref TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        passed INTEGER NOT NULL DEFAULT 0,
        metrics_json TEXT NOT NULL DEFAULT '{}',
        details_json TEXT NOT NULL DEFAULT '{}',
        actor TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_asst_evals_model ON assistant_model_evals(model_id, created_at);
    """)


def _migrate_to_23(conn):
    # Durable assistant pending actions + idempotency executions (additive)
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS assistant_pending_actions (
        action_id TEXT PRIMARY KEY,
        action_type TEXT NOT NULL DEFAULT '',
        execute_action_type TEXT NOT NULL DEFAULT '',
        tier TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        actor TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        session_id TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT '{}',
        payload_hash TEXT NOT NULL DEFAULT '',
        precheck_json TEXT NOT NULL DEFAULT '{}',
        result_json TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        idempotency_key TEXT NOT NULL DEFAULT '',
        requires_confirmation INTEGER NOT NULL DEFAULT 1,
        requires_unlock INTEGER NOT NULL DEFAULT 0,
        expires_at TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        executed_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_asst_pending_status ON assistant_pending_actions(status, updated_at);
    CREATE INDEX IF NOT EXISTS idx_asst_pending_session ON assistant_pending_actions(session_id, updated_at);
    CREATE INDEX IF NOT EXISTS idx_asst_pending_idemp ON assistant_pending_actions(source, action_type, idempotency_key);

    CREATE TABLE IF NOT EXISTS assistant_action_executions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL DEFAULT '',
        action_type TEXT NOT NULL DEFAULT '',
        idempotency_key TEXT NOT NULL DEFAULT '',
        action_id TEXT NOT NULL DEFAULT '',
        payload_hash TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'reserved',
        result_json TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_asst_exec_idemp_uq
        ON assistant_action_executions(source, action_type, idempotency_key)
        WHERE idempotency_key <> '';
    CREATE INDEX IF NOT EXISTS idx_asst_exec_action ON assistant_action_executions(action_id, updated_at);
    """)


def _migrate_to_24(conn):
    # C2: Cloud SaaS entitlement/usage scaffold (additive, no behavior change)
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS saas_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL DEFAULT '',
        limits_json TEXT NOT NULL DEFAULT '{}',
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS saas_tenants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_key TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL DEFAULT '',
        plan_name TEXT NOT NULL DEFAULT 'local_free',
        status TEXT NOT NULL DEFAULT 'active',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_saas_tenants_status ON saas_tenants(status);

    CREATE TABLE IF NOT EXISTS saas_usage_counters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_key TEXT NOT NULL DEFAULT 'local',
        resource TEXT NOT NULL,
        count_value INTEGER NOT NULL DEFAULT 0,
        period_key TEXT NOT NULL DEFAULT '',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        UNIQUE(tenant_key, resource, period_key)
    );
    CREATE INDEX IF NOT EXISTS idx_saas_usage_tenant_resource ON saas_usage_counters(tenant_key, resource);
    """)


def _migrate_to_25(conn):
    # Retain schema version; external payment webhook scaffolding removed.
    pass


def _quote_sqlite_ident(identifier: str) -> str:
    """Quote a SQLite identifier safely (identifiers cannot be bound as parameters)."""
    name = str(identifier)
    if not name or "\x00" in name:
        raise ValueError("invalid empty/NUL SQLite identifier")
    return '"' + name.replace('"', '""') + '"'


def _migrate_to_26(conn):
    # Additive multi-tenant scaffold: nullable tenant_id on key tables.
    tables = [
        "rooms", "guests", "reservations", "inventory", "inventory_batches",
        "reservation_charges", "payments", "expenses", "users", "settings",
    ]
    for table in tables:
        # Legacy DBs may predate a table entirely: skipping it is intentional.
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        _ensure_column(conn, table, "tenant_id", "TEXT DEFAULT 'local-default'", cols)
    for table, index in (
        ("rooms", "idx_rooms_tenant_id"),
        ("guests", "idx_guests_tenant_id"),
        ("reservations", "idx_reservations_tenant_id"),
        ("inventory", "idx_inventory_tenant_id"),
    ):
        if _table_exists(conn, table):
            conn.execute(
                " ".join(
                    [
                        "CREATE INDEX IF NOT EXISTS",
                        _quote_sqlite_ident(index),
                        "ON",
                        _quote_sqlite_ident(table),
                        "(tenant_id)",
                    ]
                )
            )


def _migrate_to_27(conn):
    # Additive tenant/audit scaffold: tenant_id on audit_log for tenant-scoped auditing.
    if not _table_exists(conn, "audit_log"):
        return
    cols = _table_columns(conn, "audit_log")
    _ensure_column(conn, "audit_log", "tenant_id", "TEXT DEFAULT 'local-default'", cols)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_tenant_id ON audit_log(tenant_id)")


def _migrate_to_28(conn):
    # P1/P3/P5: SaaS job queue scaffold (additive, no behavior change)
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS saas_jobs (
        id TEXT PRIMARY KEY,
        job_type TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT '{}',
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        idempotency_key TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 3,
        last_error TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        started_at TEXT,
        finished_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_saas_jobs_status_created ON saas_jobs(status, created_at);
    CREATE INDEX IF NOT EXISTS idx_saas_jobs_tenant_status ON saas_jobs(tenant_id, status, created_at);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_saas_jobs_idempotency_uq
        ON saas_jobs(tenant_id, idempotency_key)
        WHERE idempotency_key <> '';
    """)


def _migrate_to_29(conn):
    # Public-page preparation (additive): publishable fields on rooms,
    # inventory, meals, activities + booking_requests table (manual-confirm
    # public booking requests with reference numbers).
    additions = {
        "rooms": [
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("capacity_guests", "INTEGER NOT NULL DEFAULT 2"),
            ("amenities", "TEXT NOT NULL DEFAULT ''"),
            ("size_sqm", "REAL NOT NULL DEFAULT 0"),
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ("is_public", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "inventory": [
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("is_public", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "meals": [
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("is_public", "INTEGER NOT NULL DEFAULT 1"),
        ],
        "activities": [
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("is_public", "INTEGER NOT NULL DEFAULT 0"),
        ],
    }
    for table, columns in additions.items():
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        for col_name, col_type in columns:
            _ensure_column(conn, table, col_name, col_type, cols)
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS booking_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reference TEXT NOT NULL UNIQUE,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        guest_name TEXT NOT NULL DEFAULT '',
        guest_phone TEXT NOT NULL DEFAULT '',
        guest_email TEXT NOT NULL DEFAULT '',
        room_type TEXT NOT NULL DEFAULT '',
        room_ids_json TEXT NOT NULL DEFAULT '[]',
        reservation_ids_json TEXT NOT NULL DEFAULT '[]',
        check_in_date TEXT NOT NULL DEFAULT '',
        check_out_date TEXT NOT NULL DEFAULT '',
        nights INTEGER NOT NULL DEFAULT 0,
        guests INTEGER NOT NULL DEFAULT 1,
        rooms_count INTEGER NOT NULL DEFAULT 1,
        nightly_subtotal REAL NOT NULL DEFAULT 0,
        service_amount REAL NOT NULL DEFAULT 0,
        vat_amount REAL NOT NULL DEFAULT 0,
        city_tax_amount REAL NOT NULL DEFAULT 0,
        total_amount REAL NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        decided_at TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_booking_requests_status ON booking_requests(status, created_at);
    """)


def _migrate_to_30(conn):
    # Public offers/gallery/tracking (additive): publishable flags + images on
    # service_catalog/packages, room gallery list, booking UTM/gclid capture.
    additions = {
        "service_catalog": [
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("is_public", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "packages": [
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
            ("is_public", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "rooms": [
            ("gallery_json", "TEXT NOT NULL DEFAULT '[]'"),
        ],
        "booking_requests": [
            ("utm_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("gclid", "TEXT NOT NULL DEFAULT ''"),
        ],
    }
    for table, columns in additions.items():
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        for col_name, col_type in columns:
            _ensure_column(conn, table, col_name, col_type, cols)


def _migrate_to_31(conn):
    # Extra-guest pricing (additive): included_guests NULL means "up to room
    # capacity is included" (the default); extra_guest_price is charged per
    # guest per night beyond the included count. Defaults preserve the old
    # flat per-room pricing exactly.
    additions = {
        "rooms": [
            ("included_guests", "INTEGER"),
            ("extra_guest_price", "REAL NOT NULL DEFAULT 0"),
        ],
    }
    for table, columns in additions.items():
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        for col_name, col_type in columns:
            _ensure_column(conn, table, col_name, col_type, cols)


def _migrate_to_32(conn):
    """v32: unified products catalog (additive) + backfill from legacy tables."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='products'"
    ).fetchone():
        return
    from app_core.services.products import apply_products_schema, sync_catalog_from_legacy

    apply_products_schema(conn)
    sync_catalog_from_legacy(conn)


def _migrate_to_33(conn):
    """v33: unified orders/order_items (web storefront) + generic pricing rules."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'"
    ).fetchone() and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pricing_rules'"
    ).fetchone():
        return
    from app_core.services import pricing, web_orders

    web_orders.apply_orders_schema(conn)
    pricing.apply_pricing_schema(conn)


def _migrate_to_34(conn):
    """v34: ensure payments.voided_at exists on upgraded databases.

    ``voided_at`` is part of the fresh ``_SCHEMA`` (void/refund flows read it)
    but no earlier step added it, so databases upgraded from before it appeared
    would miss the column.
    """
    if not _table_exists(conn, "payments"):
        return
    cols = _table_columns(conn, "payments")
    _ensure_column(conn, "payments", "voided_at", "TEXT", cols)


def _migrate_to_35(conn):
    """v35: payments store currency, staff attribution, integer minor units.

    Dual-write with amount during transition; amount_cents is the source of
    truth for currency-aware reconciliation.
    """
    additions = {
        "payments": [
            ("currency", "TEXT NOT NULL DEFAULT 'EGP'"),
            ("staff_id", "TEXT NOT NULL DEFAULT ''"),
            ("staff_name", "TEXT NOT NULL DEFAULT ''"),
            ("amount_cents", "INTEGER NOT NULL DEFAULT 0"),
        ],
    }
    for table, columns in additions.items():
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        for col_name, col_type in columns:
            _ensure_column(conn, table, col_name, col_type, cols)


def _migrate_to_36(conn):
    """v36: saas_jobs claim/lease fields so interrupted jobs are detectable and
    reclaimable, and completion requires the current claim identifier.
    """
    additions = {
        "saas_jobs": [
            ("claimed_by", "TEXT NOT NULL DEFAULT ''"),
            ("claim_token", "TEXT NOT NULL DEFAULT ''"),
            ("claimed_at", "TEXT"),
            ("lease_expires_at", "TEXT"),
            ("available_at", "TEXT"),
        ],
    }
    for table, columns in additions.items():
        if not _table_exists(conn, table):
            continue
        cols = _table_columns(conn, table)
        for col_name, col_type in columns:
            _ensure_column(conn, table, col_name, col_type, cols)


def _migrate_to_37(conn):
    """v37: order payment breakdown + integer minor-unit totals (idempotent)."""
    from app_core.services import web_orders

    web_orders.apply_orders_payment_fields(conn)


def _migrate_to_38(conn):
    """v38: payments.refund_of_payment_id links a refund to the payment it refunds.

    Nullable for legacy rows (older refunds have no link); new refunds set it so
    over-refunds can be rejected per original payment and refunds are traceable.
    """
    if not _table_exists(conn, "payments"):
        return
    cols = _table_columns(conn, "payments")
    _ensure_column(conn, "payments", "refund_of_payment_id", "INTEGER REFERENCES payments(id)", cols)


def _migrate_to_39(conn):
    """v39: Paymob integration scaffold (revenue, commissions, payouts, settings, subscriptions)."""
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS tenant_subscriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL,
        plan_name TEXT NOT NULL DEFAULT 'local_free',
        status TEXT NOT NULL DEFAULT 'active',
        billing_email TEXT NOT NULL DEFAULT '',
        trial_ends_at TEXT,
        current_period_start TEXT,
        current_period_end TEXT,
        cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_tenant_subscriptions_tenant ON tenant_subscriptions(tenant_id, status);

    CREATE TABLE IF NOT EXISTS tenant_payment_settings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL UNIQUE,
        provider TEXT NOT NULL DEFAULT 'paymob',
        merchant_id TEXT NOT NULL DEFAULT '',
        integration_id TEXT NOT NULL DEFAULT '',
        iframe_id TEXT NOT NULL DEFAULT '',
        api_key TEXT NOT NULL DEFAULT '',
        hmac_secret TEXT NOT NULL DEFAULT '',
        currency TEXT NOT NULL DEFAULT 'EGP',
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_tenant_payment_settings_provider ON tenant_payment_settings(provider, active);

    CREATE TABLE IF NOT EXISTS revenue_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        source_type TEXT NOT NULL DEFAULT '',
        source_id INTEGER,
        reservation_id INTEGER,
        payment_id INTEGER,
        amount REAL NOT NULL DEFAULT 0,
        amount_cents INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'EGP',
        description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'posted',
        at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        FOREIGN KEY (reservation_id) REFERENCES reservations(id),
        FOREIGN KEY (payment_id) REFERENCES payments(id)
    );
    CREATE INDEX IF NOT EXISTS idx_revenue_entries_tenant ON revenue_entries(tenant_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_revenue_entries_payment ON revenue_entries(payment_id);

    CREATE TABLE IF NOT EXISTS payouts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        payout_type TEXT NOT NULL DEFAULT 'commission',
        amount REAL NOT NULL DEFAULT 0,
        amount_cents INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'EGP',
        status TEXT NOT NULL DEFAULT 'pending',
        method TEXT NOT NULL DEFAULT '',
        reference TEXT NOT NULL DEFAULT '',
        provider_payout_id TEXT NOT NULL DEFAULT '',
        requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        processed_at TEXT,
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_payouts_tenant ON payouts(tenant_id, status);
    CREATE INDEX IF NOT EXISTS idx_payouts_status ON payouts(status, requested_at);

    CREATE TABLE IF NOT EXISTS commission_invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        invoice_number TEXT NOT NULL DEFAULT '',
        subscription_id INTEGER,
        period_start TEXT NOT NULL DEFAULT '',
        period_end TEXT NOT NULL DEFAULT '',
        amount REAL NOT NULL DEFAULT 0,
        amount_cents INTEGER NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'EGP',
        status TEXT NOT NULL DEFAULT 'draft',
        issued_at TEXT,
        due_at TEXT,
        paid_at TEXT,
        notes TEXT NOT NULL DEFAULT '',
        provider_invoice_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        FOREIGN KEY (subscription_id) REFERENCES tenant_subscriptions(id)
    );
    CREATE INDEX IF NOT EXISTS idx_commission_invoices_tenant ON commission_invoices(tenant_id, status);
    CREATE INDEX IF NOT EXISTS idx_commission_invoices_subscription ON commission_invoices(subscription_id);
    """)
    if _table_exists(conn, "payments"):
        cols = _table_columns(conn, "payments")
        for col, decl in (
            ("provider", "TEXT NOT NULL DEFAULT ''"),
            ("provider_order_id", "TEXT NOT NULL DEFAULT ''"),
            ("provider_transaction_id", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT ''"),
        ):
            _ensure_column(conn, "payments", col, decl, cols)


def _migrate_to_40(conn):
    """v40: tenant payout settings table (additive)."""
    from app_core.services.payouts import apply_payouts_schema

    apply_payouts_schema(conn)


def _migrate_to_41(conn):
    """v41: tenant_aliases table for host resolution (additive)."""
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS tenant_aliases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hostname TEXT NOT NULL UNIQUE,
        tenant_id TEXT NOT NULL,
        surface TEXT NOT NULL DEFAULT 'public',
        type TEXT NOT NULL DEFAULT 'alias',
        verified_at TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_tenant_aliases_hostname ON tenant_aliases(hostname);
    """)


def _migrate_to_42(conn):
    """v42: room_types entity (per-tenant); rooms gain room_type_id FK + backfill."""
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS room_types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_room_types_name ON room_types(name);
    """)
    # Add room_type_id column to rooms if missing.
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "rooms" not in tables:
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(rooms)").fetchall()]
    if "room_type_id" not in cols:
        conn.execute("ALTER TABLE rooms ADD COLUMN room_type_id INTEGER")
    # Backfill room_types from distinct existing room_type strings.
    try:
        distinct = [r[0] for r in conn.execute(
            "SELECT DISTINCT room_type FROM rooms WHERE COALESCE(room_type,'') <> ''"
        ).fetchall()]
    except Exception:
        distinct = []
    for name in distinct:
        nm = str(name or "").strip()
        if not nm:
            continue
        try:
            conn.execute(
                "INSERT OR IGNORE INTO room_types (name, active) VALUES (?, 1)", (nm,)
            )
        except Exception:
            pass
    # Link rooms to their room_type row.
    try:
        rows = conn.execute("SELECT id, room_type FROM rooms").fetchall()
        for rid, rtype in rows:
            nm = str(rtype or "").strip()
            if not nm:
                continue
            tr = conn.execute("SELECT id FROM room_types WHERE name=?", (nm,)).fetchone()
            if tr:
                conn.execute("UPDATE rooms SET room_type_id=? WHERE id=? AND room_type_id IS NULL", (tr[0], rid))
    except Exception:
        pass


def _migrate_to_44(conn):
    """v44: tenant_aliases gains Cloudflare provisioning metadata (additive).

    ``cf_hostname_id`` stores the Cloudflare for SaaS custom-hostname id and
    ``provision_mode`` records how the domain was provisioned (``auto`` =
    same-account DNS created by the platform, ``manual`` = tenant-managed
    DNS). Idempotent via _ensure_column.
    """
    if not _table_exists(conn, "tenant_aliases"):
        return
    cols = _table_columns(conn, "tenant_aliases")
    cols = _ensure_column(conn, "tenant_aliases", "cf_hostname_id", "TEXT", cols)
    _ensure_column(conn, "tenant_aliases", "provision_mode", "TEXT", cols)


def _migrate_to_43(conn):
    """v43: tenant-scoped room numbers and required room_type_id on rooms.

    Rebuilds ``rooms`` so that:
    - ``room_number`` is unique per tenant: ``UNIQUE(room_number, tenant_id)``
      (previously globally unique, which prevented two tenants from both
      having a room "101" in a hosted deployment).
    - ``room_type_id`` is ``INTEGER NOT NULL REFERENCES room_types(id)``
      (previously nullable; the free-text ``room_type`` label is retained for
      display/backwards compatibility, but every room must point at a real
      room-type row). The column default is a sentinel "Standard Room" type
      so legacy/raw inserts that omit the column still satisfy NOT NULL/FK;
      service-layer creation always resolves and passes an explicit active
      type id.

    The rebuild preserves every existing column (including public-page and
    extra-guest columns added by earlier migrations), row ids, and indexes,
    and is idempotent: re-running on an already-rebuilt table is a no-op.
    """
    if not _table_exists(conn, "rooms"):
        return

    # The room_types entity must exist before rooms can reference it.
    _exec_script_atomic(conn, """
    CREATE TABLE IF NOT EXISTS room_types (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        tenant_id TEXT NOT NULL DEFAULT 'local-default',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_room_types_name ON room_types(name);
    """)

    cols = _table_columns(conn, "rooms")
    if "room_type_id" not in cols:
        conn.execute("ALTER TABLE rooms ADD COLUMN room_type_id INTEGER")
        cols = _table_columns(conn, "rooms")
    if "tenant_id" not in cols:
        # Defensive only: tenant_id has existed since the base schema.
        conn.execute("ALTER TABLE rooms ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'local-default'")
        cols = _table_columns(conn, "rooms")

    # Already rebuilt? (room_type_id NOT NULL + composite unique index)
    table_info = conn.execute("PRAGMA table_info(rooms)").fetchall()
    info_by_name = {str(row[1]): row for row in table_info}
    type_col = info_by_name.get("room_type_id")
    has_composite_unique = False
    for idx in conn.execute("PRAGMA index_list(rooms)").fetchall():
        # index_list rows: seq, name, unique, origin, partial (SQLite >= 3.8)
        try:
            is_unique = int(idx[2]) == 1
            idx_name = str(idx[1])
        except Exception:
            continue
        if not is_unique:
            continue
        idx_cols = [str(r[2]) for r in conn.execute(f"PRAGMA index_info(\"{idx_name}\")").fetchall()]
        if idx_cols == ["room_number", "tenant_id"]:
            has_composite_unique = True
            break
    if type_col is not None and int(type_col[3]) == 1 and has_composite_unique:
        return

    # Backfill: every room gets a valid room_type_id before the NOT NULL
    # rebuild. Prefer the room's existing free-text label, then a default
    # "Standard" type for the room's tenant.
    def _ensure_room_type(name: str, tenant_id: str) -> int | None:
        nm = str(name or "").strip() or "Standard"
        row = conn.execute(
            "SELECT id FROM room_types WHERE name=? AND tenant_id=? LIMIT 1", (nm, tenant_id)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id FROM room_types WHERE name=? LIMIT 1", (nm,)
            ).fetchone()
        if row is not None:
            return int(row[0])
        cur = conn.execute(
            "INSERT INTO room_types (name, active, tenant_id) VALUES (?, 1, ?)", (nm, tenant_id)
        )
        return int(cur.lastrowid)

    rows = conn.execute(
        "SELECT id, COALESCE(room_type, ''), COALESCE(tenant_id, 'local-default'), room_type_id FROM rooms"
    ).fetchall()
    for rid, rtype, rtenant, current_tid in rows:
        if current_tid is not None:
            valid = conn.execute(
                "SELECT 1 FROM room_types WHERE id=? LIMIT 1", (current_tid,)
            ).fetchone()
            if valid is not None:
                continue
        tid = _ensure_room_type(str(rtype or ""), str(rtenant or "local-default"))
        if tid is None:
            raise RuntimeError(f"v43 backfill failed: no room type available for room id={rid}")
        conn.execute("UPDATE rooms SET room_type_id=? WHERE id=?", (tid, rid))

    remaining_nulls = conn.execute(
        "SELECT COUNT(*) FROM rooms WHERE room_type_id IS NULL"
    ).fetchone()[0]
    if int(remaining_nulls) > 0:
        raise RuntimeError("v43 backfill failed: rooms still have NULL room_type_id")

    # Sentinel default type for legacy/raw inserts that omit room_type_id.
    _sentinel_row = conn.execute(
        "SELECT id FROM room_types WHERE name='Standard Room' ORDER BY id LIMIT 1"
    ).fetchone()
    if _sentinel_row is not None:
        _sentinel_type_id = int(_sentinel_row[0])
    else:
        conn.execute(
            "INSERT INTO room_types (id, name, active, tenant_id) VALUES (0, 'Standard Room', 1, 'local-default')"
        )
        _sentinel_type_id = 0

    # Capture dependent indexes so they can be recreated on the new table.
    index_sql = [
        str(r[0])
        for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='rooms' AND sql IS NOT NULL"
        ).fetchall()
    ]

    # Build the replacement table definition from the live column metadata so
    # columns added by earlier migrations keep their types/defaults.
    col_defs: list[str] = []
    for _cid, cname, ctype, notnull, dflt, pk in table_info:
        decl_type = str(ctype or "TEXT").strip() or "TEXT"
        if cname == "id" and int(pk) == 1:
            col_defs.append('"id" INTEGER PRIMARY KEY AUTOINCREMENT')
            continue
        if cname == "room_type_id":
            col_defs.append(
                f'"room_type_id" INTEGER NOT NULL DEFAULT {int(_sentinel_type_id)} REFERENCES room_types(id)'
            )
            continue
        parts = [f'"{cname}"', decl_type]
        if int(pk) == 1:
            parts.append("PRIMARY KEY")
        elif int(notnull) == 1:
            parts.append("NOT NULL")
        if dflt is not None:
            parts.append(f"DEFAULT {dflt}")
        col_defs.append(" ".join(parts))
    col_defs.append("UNIQUE(room_number, tenant_id)")

    column_list = ", ".join(f'"{r[1]}"' for r in table_info)
    legacy_before = None
    try:
        legacy_before = conn.execute("PRAGMA legacy_alter_table").fetchone()[0]
    except Exception:
        legacy_before = None
    try:
        # The caller (migrate) disables FK enforcement around this table
        # rebuild, following SQLite's recommended schema-change procedure:
        # create the replacement, copy rows, drop the old table, then rename
        # the replacement into place. Child FK definitions reference the
        # table name "rooms" and therefore resolve to the replacement.
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute("DROP TABLE IF EXISTS rooms_new_v43")
        conn.execute(
            "CREATE TABLE rooms_new_v43 (\n    " + ",\n    ".join(col_defs) + "\n)"
        )
        conn.execute(
            f"INSERT INTO rooms_new_v43 ({column_list}) SELECT {column_list} FROM rooms"  # nosec B608 - identifiers from PRAGMA table_info of rooms itself
        )
        conn.execute("DROP TABLE rooms")
        conn.execute("ALTER TABLE rooms_new_v43 RENAME TO rooms")
    finally:
        if legacy_before is not None:
            try:
                conn.execute(f"PRAGMA legacy_alter_table = {int(legacy_before)}")
            except Exception:
                pass

    for sql in index_sql:
        # The composite UNIQUE constraint replaces the old global UNIQUE
        # autoindex (which vanished with the old table); recreate only
        # explicit indexes, skipping any that referenced the dropped
        # autoindex or are now redundant.
        if "UNIQUE" in sql.upper() and "room_number" in sql:
            continue
        try:
            conn.execute(sql)
        except Exception:
            pass



def _snapshot_is_restorable(result: dict) -> bool:
    """True when a failed snapshot result still produced a usable backup copy.

    ``doctor.verify_backup_file`` marks a backup invalid when tables introduced
    by later schema versions are missing, which is expected for a pre-migration
    snapshot of an older DB. A copy that exists and passes SQLite integrity
    (and is not a sha mismatch) is still restorable, so tolerate exactly that
    failure mode while surfacing every other one.
    """
    backup = result.get("backup") or {}
    verified = backup.get("verified") or {}
    path = result.get("path") or backup.get("backup_path")
    if not path or not os.path.isfile(str(path)):
        return False
    if not ((verified.get("integrity") or {}).get("sqlite") or {}).get("ok"):
        return False
    if verified.get("sha256_match") is False:
        return False
    tables = (verified.get("schema") or {}).get("tables") or {}
    return bool(tables.get("missing_tables")) and not tables.get("ok", True)


def _snapshot_before_migration(version: int) -> None:
    """Take a pre-migration backup snapshot before an upgrade (abort if it fails).

    Skipped for memory databases and missing/empty DB files. ``doctor``'s backup
    path opens its own raw sqlite3 connections and only calls
    ``effective_db_path()`` (never ``db._lock``/``transaction()``), so running
    under ``migrate()``'s lock cannot deadlock; ``_lock`` is also reentrant for
    the calling thread.
    """
    target = str(effective_db_path())
    if target in ("", ":memory:") or target.startswith("file:"):
        return
    try:
        if not os.path.isfile(target) or os.path.getsize(target) == 0:
            return
    except OSError:
        return
    from . import doctor

    result = doctor.pre_migration_snapshot() or {}
    if not result.get("ok") and not _snapshot_is_restorable(result):
        raise RuntimeError(
            f"Pre-migration snapshot failed (schema v{version} -> v{SCHEMA_VERSION}): "
            f"{result.get('error') or 'unknown error'}"
        )


def schema_version_of(path: Any) -> int | None:
    """Read ``PRAGMA user_version`` from a DB file without opening the app
    connection (read-only URI; never creates the file). None when absent."""
    target = str(path or "")
    if not target or target == ":memory:" or not os.path.isfile(target):
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=5.0)
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row else None
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_schema_current_paths: set[str] = set()


def ensure_current_schema(*, force: bool = False) -> bool:
    """Migrate the effective DB to SCHEMA_VERSION if it is stale.

    Tenant DBs are created at the then-current schema (provisioning calls
    init_db under the tenant context) but nothing re-migrated them after
    upgrades — a tenant created before v42 never gained ``room_types``.
    This is the lazy self-heal: cheap version check per path per process,
    full ``migrate()`` (with pre-migration snapshot) only when stale.
    Returns True when the effective DB is at SCHEMA_VERSION afterwards.
    Missing/empty files are left alone (creation stays with init_db paths).
    """
    target = str(effective_db_path())
    if not target or target == ":memory:" or target.startswith("file:"):
        return False
    with _lock:
        if not force and target in _schema_current_paths:
            return True
        if not os.path.isfile(target) or os.path.getsize(target) == 0:
            return False
        version = schema_version_of(target)
        if version is None:
            return False
        if version == SCHEMA_VERSION:
            _schema_current_paths.add(target)
            return True
        if version > SCHEMA_VERSION:
            return False
        migrate()
        _schema_current_paths.add(target)
        return True


def migrate():
    """Create or upgrade schema to SCHEMA_VERSION.

    Idempotent and serialized. Fresh DB is created inside an explicit transaction.
    Step migrations run in order and user_version is advanced only after success.
    Individual migration steps contain IF NOT EXISTS / column-existence / provenance guards.
    """
    conn = connect()
    with _lock:
        # Defensive: clear any stray transaction state before migration control.
        try:
            if getattr(conn, "in_transaction", False):
                conn.execute("ROLLBACK")
        except Exception:
            pass
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than supported {SCHEMA_VERSION}. "
                "Refusing to run to avoid data loss."
            )
        if 0 < version < SCHEMA_VERSION:
            # P1-2: never run upgrade DDL without a restorable snapshot first.
            _snapshot_before_migration(version)
        if version == 0:
            # v43 rebuilds the ``rooms`` parent table; FK enforcement must be
            # suspended before BEGIN (it cannot be changed mid-transaction).
            _fk_was_on = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            if _fk_was_on:
                conn.execute("PRAGMA foreign_keys = OFF")
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    _exec_script_atomic(conn, _SCHEMA)
                    # Fresh installs get the same default RBAC roles as upgrades.
                    _seed_default_roles(conn)
                    # Ensure additive scaffold migrations are present for fresh DBs too.
                    # Failures surface: a partial schema must never be committed with
                    # an advanced user_version (the whole transaction rolls back).
                    _migrate_to_24(conn)
                    _migrate_to_25(conn)
                    _migrate_to_26(conn)
                    _migrate_to_27(conn)
                    _migrate_to_28(conn)
                    _migrate_to_29(conn)
                    _migrate_to_30(conn)
                    _migrate_to_31(conn)
                    _migrate_to_32(conn)
                    _migrate_to_33(conn)
                    _migrate_to_34(conn)
                    _migrate_to_35(conn)
                    _migrate_to_36(conn)
                    _migrate_to_37(conn)
                    _migrate_to_38(conn)
                    _migrate_to_39(conn)
                    _migrate_to_40(conn)
                    _migrate_to_41(conn)
                    _migrate_to_42(conn)
                    _migrate_to_43(conn)
                    _migrate_to_44(conn)
                    _rooms_fk_violations = [
                        r for r in conn.execute("PRAGMA foreign_key_check").fetchall() if str(r[2]) == "rooms"
                    ]
                    if _rooms_fk_violations:
                        raise RuntimeError(f"v43 rooms rebuild left foreign-key violations: {_rooms_fk_violations!r}")
                    conn.execute("".join(["PRAGMA user_version = ", str(int(SCHEMA_VERSION))]))
                    ensure_runtime_indexes(conn)
                    _record_migration_meta(conn, status="created", from_version=0, to_version=SCHEMA_VERSION)
                    conn.execute("COMMIT")
                    if _fk_was_on:
                        conn.execute("PRAGMA foreign_keys = ON")
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    if _fk_was_on and not getattr(conn, "in_transaction", False):
                        conn.execute("PRAGMA foreign_keys = ON")
                    raise
            except Exception:
                raise
            return "created"
        if version < SCHEMA_VERSION:
            from_version = version
            # Versions 1-4 predate the step functions: the historical path
            # always started at _migrate_to_5 (steps 2-4 never existed).
            v = max(version, 4)
            while v < SCHEMA_VERSION:
                target = v + 1
                # target is an int from the version loop, never user input.
                step = globals().get(f"_migrate_to_{target}")  # nosemgrep: python.lang.security.dangerous-globals-use.dangerous-globals-use
                if step is None:
                    raise RuntimeError(f"No migration step _migrate_to_{target}")
                # v43 rebuilds the ``rooms`` parent table, which requires the
                # SQLite-recommended FK-off procedure (set before BEGIN).
                _disable_fk_for_step = target == 43
                _fk_was_on = int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) if _disable_fk_for_step else 0
                if _disable_fk_for_step and _fk_was_on:
                    conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    step(conn)
                    if target == 43:
                        _rooms_fk_violations = [
                            r for r in conn.execute("PRAGMA foreign_key_check").fetchall() if str(r[2]) == "rooms"
                        ]
                        if _rooms_fk_violations:
                            raise RuntimeError(
                                f"v43 rooms rebuild left foreign-key violations: {_rooms_fk_violations!r}"
                            )
                    conn.execute("".join(["PRAGMA user_version = ", str(int(target))]))
                    _record_migration_meta(conn, status="upgraded_step", from_version=v, to_version=target)
                    if getattr(conn, "in_transaction", False):
                        conn.execute("COMMIT")
                    if _disable_fk_for_step and _fk_was_on:
                        conn.execute("PRAGMA foreign_keys = ON")
                except Exception:
                    try:
                        if getattr(conn, "in_transaction", False):
                            conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    if _disable_fk_for_step and _fk_was_on and not getattr(conn, "in_transaction", False):
                        conn.execute("PRAGMA foreign_keys = ON")
                    raise
                v = target
            _seed_default_roles(conn)
            ensure_runtime_indexes(conn)
            _record_migration_meta(conn, status="upgraded", from_version=from_version, to_version=SCHEMA_VERSION)
            return "upgraded"
        # Even on current schema, ensure helper indexes/provenance markers are present (idempotent).
        try:
            _seed_default_roles(conn)
            ensure_runtime_indexes(conn)
            _record_migration_meta(conn, status="current", from_version=version, to_version=version)
        except Exception:
            pass
        return "current"
