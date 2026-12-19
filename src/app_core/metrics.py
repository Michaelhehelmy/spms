"""Lightweight in-process metrics with Prometheus text exposition.

No external dependency: the web middleware records request counts and latency
buckets, and ``render_prometheus`` adds business gauges read from the database
at scrape time (best effort; a broken gauge never breaks the endpoint).

Route labels are coarse path groups (first segment), never full paths, so
metrics never leak identifiers or customer data.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict

_LOCK = threading.Lock()
_REQUESTS: Counter[tuple[str, str, str]] = Counter()  # (method, group, status) -> n
_DURATION_SUM: defaultdict[str, float] = defaultdict(float)
_DURATION_COUNT: Counter[str] = Counter()
_DURATION_BUCKETS: defaultdict[str, Counter[float]] = defaultdict(Counter)
_STARTED_AT = time.time()

LATENCY_BUCKETS = (0.005, 0.025, 0.1, 0.25, 1.0, 2.5, 10.0, float("inf"))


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


def _fmt(value: float) -> str:
    return repr(round(float(value), 6))


def _business_gauges() -> list[str]:
    lines: list[str] = []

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
        from pathlib import Path

        from . import paths

        patterns = (
            "property_manager.backup.*.db",
            "backups/*/backup-*.db",
            "pre-migration/*.db",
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
    except Exception:
        pass
    try:
        from . import db

        rows = db.connect().execute("SELECT status, COUNT(*) AS n FROM saas_jobs GROUP BY status").fetchall()
        for row in rows:
            gauge("spms_jobs", int(row["n"]), '{status="%s"}' % _escape(row["status"]))
    except Exception:
        pass
    return lines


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
    lines += [
        "# HELP spms_http_requests_total HTTP requests by method, route group and status.",
        "# TYPE spms_http_requests_total counter",
    ]
    for (method, group, status), count in sorted(requests_snapshot.items()):
        lines.append(
            f'spms_http_requests_total{{method="{_escape(method)}",route="{_escape(group)}",status="{_escape(status)}"}} {count}'
        )
    lines += [
        "# HELP spms_http_request_duration_seconds_sum Total request duration.",
        "# TYPE spms_http_request_duration_seconds_sum counter",
        "# HELP spms_http_request_duration_seconds_count Request count.",
        "# TYPE spms_http_request_duration_seconds_count counter",
    ]
    for group in sorted(duration_count):
        lines.append(f'spms_http_request_duration_seconds_sum{{route="{_escape(group)}"}} {_fmt(duration_sum.get(group, 0))}')
        lines.append(f'spms_http_request_duration_seconds_count{{route="{_escape(group)}"}} {duration_count[group]}')
    lines += [
        "# HELP spms_http_request_duration_seconds Request latency histogram.",
        "# TYPE spms_http_request_duration_seconds histogram",
    ]
    for group in sorted(bucket_snapshot):
        buckets = bucket_snapshot[group]
        for bound in LATENCY_BUCKETS:
            le = "+Inf" if bound == float("inf") else _fmt(bound)
            lines.append(
                f'spms_http_request_duration_seconds_bucket{{route="{_escape(group)}",le="{le}"}} {buckets.get(bound, 0)}'
            )
    lines += _business_gauges()
    return "\n".join(lines) + "\n"
