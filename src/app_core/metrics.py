"""Lightweight in-process metrics with Prometheus text exposition.

No external dependency: the web middleware records request counts and latency
buckets, and ``render_prometheus`` adds business gauges read from the database
at scrape time (best effort; a broken gauge never breaks the endpoint).

Route labels are coarse path groups (first segment), never full paths, so
metrics never leak identifiers or customer data.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

_LOCK = threading.Lock()
_REQUESTS: Counter[tuple[str, str, str]] = Counter()  # (method, group, status) -> n
_DURATION_SUM: defaultdict[str, float] = defaultdict(float)
_DURATION_COUNT: Counter[str] = Counter()
_DURATION_BUCKETS: defaultdict[str, Counter[float]] = defaultdict(Counter)
_TENANT_RESOLUTION_FAILURES: Counter[str] = Counter()
_STARTED_AT = time.time()

LATENCY_BUCKETS = (0.005, 0.025, 0.1, 0.25, 1.0, 2.5, 10.0, float("inf"))
# Write-lock probe bound: a scrape must never stall behind a busy writer.
_DB_LOCK_PROBE_TIMEOUT_S = 0.05


def path_group(path: str) -> str:
    """Coarse, low-cardinality route label: first path segment."""
    segment = str(path or "/").strip("/").split("/")[0]
    return segment if segment else "root"


def observe_request(method: str, path: str, status: int, duration_s: float) -> None:
    group = path_group(path)
    method = str(method or "GET").upper()
    try:
        status_label = str(int(status))
    except (TypeError, ValueError):
        status_label = "0"
    duration = max(float(duration_s or 0.0), 0.0)
    with _LOCK:
        _REQUESTS[(method, group, status_label)] += 1
        _DURATION_SUM[group] += duration
        _DURATION_COUNT[group] += 1
        for bound in LATENCY_BUCKETS:
            if duration <= bound:
                _DURATION_BUCKETS[group][bound] += 1


def reset_for_tests() -> None:
    with _LOCK:
        _REQUESTS.clear()
        _DURATION_SUM.clear()
        _DURATION_COUNT.clear()
        _DURATION_BUCKETS.clear()
        _TENANT_RESOLUTION_FAILURES.clear()


def record_tenant_resolution_failure(reason: str = "other") -> None:
    """Count a failed tenant resolution (host, header, Access, unprovisioned).

    Callable from the web middleware or workers without importing anything
    else. The reason is normalized to a short label, so a tenant identifier or
    a raw exception message can never leak into the metric.
    """
    label = _metric_label(reason)
    with _LOCK:
        _TENANT_RESOLUTION_FAILURES[label] += 1


def _metric_label(value: object, default: str = "other") -> str:
    text = str(value or "").strip().lower()
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in text)
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_")[:40] or default


def _age_seconds(value: object) -> float | None:
    """Age of an ISO-8601 timestamp (Z, offset, or naive localtime), or None.

    Handles both timestamp styles in saas_jobs: app-written UTC 'Z' values and
    schema defaults from SQLite's datetime('now','localtime').
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    try:
        if parsed.tzinfo is None:
            # Naive values come from SQLite localtime defaults; .timestamp()
            # interprets them in the process timezone.
            return max(time.time() - parsed.timestamp(), 0.0)
        return max((datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds(), 0.0)
    except (OverflowError, OSError, ValueError):
        return None


def _fmt(value: float) -> str:
    return repr(round(float(value), 6))


def _business_gauges() -> list[str]:
    lines: list[str] = []
    from pathlib import Path

    def gauge(name: str, value, labels: str = "") -> None:
        try:
            lines.append(f"{name}{labels} {_fmt(float(value))}")
        except (TypeError, ValueError):
            return

    label = 'mode="%s"' % _mode()
    gauge("spms_up", 1, "{" + label + "}")
    try:
        from . import services

        stats = services.get_property_stats()
        for status, count in sorted((stats.get("reservations_by_status") or {}).items()):
            gauge("spms_reservations", count, '{status="%s"}' % _escape(status))
        gauge("spms_rooms_total", stats.get("rooms_total", 0))
        gauge("spms_guests_total", stats.get("guests_total", 0))
    except Exception:
        pass
    try:
        from .services import web_orders

        for status, info in sorted((web_orders.order_stats().get("by_status") or {}).items()):
            gauge("spms_orders", info.get("count", 0), '{status="%s"}' % _escape(status))
            gauge("spms_order_revenue", info.get("total", 0), '{status="%s"}' % _escape(status))
    except Exception:
        pass
    try:
        from . import entitlements

        counts = (entitlements.usage_snapshot().get("counts") or {})
        for resource, value in sorted(counts.items()):
            if value is None:
                continue
            gauge("spms_usage", value, '{resource="%s"}' % _escape(resource))
    except Exception:
        pass
    try:
        from . import paths

        patterns = (
            "property_manager.backup.*.db",
            "backups/*/backup-*.db",
            "pre-migration/*.db",
            "tenants/*/property_manager.backup.*.db",
            "tenants/*/backups/*/backup-*.db",
            "tenants/*/pre-migration/*.db",
        )
        newest = 0.0
        for pattern in patterns:
            for candidate in Path(paths.DATA_DIR).glob(pattern):
                try:
                    newest = max(newest, candidate.stat().st_mtime)
                except OSError:
                    continue
        if newest:
            gauge("spms_backup_age_hours", max((time.time() - newest) / 3600.0, 0.0))
            gauge("spms_backup_last_success_timestamp_seconds", newest)
    except Exception:
        pass
    try:
        from . import db

        conn = db.connect()
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM saas_jobs GROUP BY status").fetchall()
        for row in rows:
            gauge("spms_jobs", int(row["n"]), '{status="%s"}' % _escape(row["status"]))
        pending = conn.execute(
            "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM saas_jobs WHERE status='pending'"
        ).fetchone()
        gauge("spms_job_queue_depth", int((pending["n"] if pending else 0) or 0))
        oldest_pending = _age_seconds(pending["oldest"]) if pending else None
        gauge("spms_job_oldest_pending_age_seconds", oldest_pending or 0.0)
        running = conn.execute(
            "SELECT MIN(COALESCE(NULLIF(started_at,''), NULLIF(updated_at,''), created_at)) AS oldest "
            "FROM saas_jobs WHERE status='running'"
        ).fetchone()
        oldest_running = _age_seconds(running["oldest"]) if running else None
        gauge("spms_job_oldest_running_age_seconds", oldest_running or 0.0)
        try:
            expired = conn.execute(
                "SELECT COUNT(*) AS n FROM saas_jobs WHERE status='running' "
                "AND lease_expires_at IS NOT NULL AND lease_expires_at <> '' "
                "AND lease_expires_at <= strftime('%Y-%m-%dT%H:%M:%SZ','now')"
            ).fetchone()
            gauge("spms_jobs_lease_expired", int((expired["n"] if expired else 0) or 0))
        except Exception:
            # lease columns exist from schema v36; older files simply omit it.
            pass
    except Exception:
        pass
    try:
        from . import db, paths, tenant

        control = Path(str(db.DB_PATH))
        if control.is_file():
            conn = sqlite3.connect(str(control), timeout=2.0)
            try:
                rows = conn.execute(
                    "SELECT lower(COALESCE(status, 'unknown')) AS status, COUNT(*) AS n "
                    "FROM saas_tenants GROUP BY lower(COALESCE(status, 'unknown'))"
                ).fetchall()
                active = conn.execute("SELECT tenant_key FROM saas_tenants WHERE lower(status)='active'").fetchall()
            finally:
                conn.close()
            for status, count in rows:
                gauge("spms_tenants", int(count), '{status="%s"}' % _escape(status))
            missing = 0
            for (key,) in active:
                key = str(key or "")
                if not key or key == tenant.DEFAULT_TENANT_ID:
                    continue
                try:
                    if not paths.tenant_db_path(key).is_file():
                        missing += 1
                except Exception:
                    missing += 1
            gauge("spms_tenant_databases_missing", missing)
    except Exception:
        pass
    try:
        import shutil

        from . import paths

        usage = shutil.disk_usage(str(paths.DATA_DIR))
        if usage.total:
            gauge("spms_disk_used_ratio", float(usage.used) / float(usage.total))
            gauge("spms_disk_free_bytes", usage.free)
    except Exception:
        pass
    try:
        _db_lock_gauges(gauge)
    except Exception:
        pass
    return lines


def _db_lock_gauges(gauge) -> None:
    """Probe the effective DB for write-lock contention with a short timeout.

    Opens a dedicated connection and tries ``BEGIN IMMEDIATE``: success means no
    other writer holds the lock (rolled back immediately), a busy error means a
    writer is active right now. Bounded by ``_DB_LOCK_PROBE_TIMEOUT_S`` so a
    scrape can never stall behind a busy database. The DB file is never created
    by the probe (only existing files are probed).
    """
    from pathlib import Path

    from . import db

    try:
        db_path = Path(str(db.effective_db_path()))
    except Exception:
        return
    if not db_path.is_file():
        return
    started = time.monotonic()
    conn = None
    busy = 0
    try:
        conn = sqlite3.connect(str(db_path), timeout=_DB_LOCK_PROBE_TIMEOUT_S)
        try:
            conn.execute("PRAGMA busy_timeout = %d" % int(_DB_LOCK_PROBE_TIMEOUT_S * 1000))  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
        except Exception:
            pass
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            busy = 1
        else:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        gauge("spms_db_write_locked", busy)
        gauge("spms_db_lock_wait_seconds", time.monotonic() - started)
        try:
            wal = Path(str(db_path) + "-wal")
            gauge("spms_db_wal_bytes", wal.stat().st_size if wal.is_file() else 0)
        except OSError:
            pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _mode() -> str:
    try:
        from . import mode

        return mode.get_mode()
    except Exception:
        return "local"


def _escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_prometheus() -> str:
    """Render the current metrics in Prometheus text exposition format."""
    lines = [
        "# HELP spms_up Process is serving requests.",
        "# TYPE spms_up gauge",
        "# HELP spms_uptime_seconds Process uptime.",
        "# TYPE spms_uptime_seconds counter",
        f"spms_uptime_seconds {_fmt(time.time() - _STARTED_AT)}",
    ]
    with _LOCK:
        requests_snapshot = dict(_REQUESTS)
        duration_sum = dict(_DURATION_SUM)
        duration_count = dict(_DURATION_COUNT)
        bucket_snapshot = {group: dict(buckets) for group, buckets in _DURATION_BUCKETS.items()}
        failures_snapshot = dict(_TENANT_RESOLUTION_FAILURES)
    lines += [
        "# HELP spms_http_requests_total HTTP requests by method, route group and status.",
        "# TYPE spms_http_requests_total counter",
    ]
    for (method, group, status), count in sorted(requests_snapshot.items()):
        lines.append(
            f'spms_http_requests_total{{method="{_escape(method)}",route="{_escape(group)}",status="{_escape(status)}"}} {count}'
        )
    # _bucket/_sum/_count belong to one histogram family: a single HELP/TYPE
    # block, no standalone counter declarations for the _sum/_count series.
    lines += [
        "# HELP spms_http_request_duration_seconds Request latency histogram.",
        "# TYPE spms_http_request_duration_seconds histogram",
    ]
    for group in sorted(duration_count):
        buckets = bucket_snapshot.get(group, {})
        for bound in LATENCY_BUCKETS:
            le = "+Inf" if bound == float("inf") else _fmt(bound)
            lines.append(
                f'spms_http_request_duration_seconds_bucket{{route="{_escape(group)}",le="{le}"}} {buckets.get(bound, 0)}'
            )
        lines.append(
            f'spms_http_request_duration_seconds_sum{{route="{_escape(group)}"}} {_fmt(duration_sum.get(group, 0))}'
        )
        lines.append(
            f'spms_http_request_duration_seconds_count{{route="{_escape(group)}"}} {duration_count[group]}'
        )
    lines += [
        "# HELP spms_tenant_resolution_failures_total Tenant resolutions that failed (host, header, Access, unprovisioned).",
        "# TYPE spms_tenant_resolution_failures_total counter",
    ]
    for reason, count in sorted(failures_snapshot.items()):
        lines.append(f'spms_tenant_resolution_failures_total{{reason="{_escape(reason)}"}} {count}')
    lines += _business_gauges()
    return "\n".join(lines) + "\n"
