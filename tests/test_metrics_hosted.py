"""Hosted (multi-tenant) metrics: jobs, tenant registry, disk, DB lock gauges.

W3 verification workstream: exercises ``app_core.metrics.render_prometheus``
with seeded rows in a temp data dir (``clean_db``) and checks the
tenant-resolution failure counter and the Prometheus exposition shape.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app_core import db, metrics, paths


@pytest.fixture
def fresh_metrics(clean_db):
    metrics.reset_for_tests()
    yield metrics
    metrics.reset_for_tests()


def _samples(text: str) -> dict[str, float]:
    """Map ``name{labels}`` -> value for every sample line."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, value = line.rpartition(" ")
        out[name] = float(value)
    return out


def _type_families(text: str) -> list[str]:
    return [line.split()[2] for line in text.splitlines() if line.startswith("# TYPE ")]


def _has_samples(family: str, sample_lines: list[str]) -> bool:
    prefixes = (f"{family}{{", f"{family} ", f"{family}_bucket{{", f"{family}_sum{{", f"{family}_count{{")
    return any(line.startswith(prefixes) for line in sample_lines)


def _seed_jobs() -> None:
    now = datetime.now(timezone.utc)
    pending_created = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    running_started = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expired_lease = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.transaction() as conn:
        conn.execute("DELETE FROM saas_jobs")
        conn.execute(
            "INSERT INTO saas_jobs (id, job_type, status, created_at) VALUES ('job-pending','backup','pending',?)",
            (pending_created,),
        )
        conn.execute(
            "INSERT INTO saas_jobs (id, job_type, status, created_at, started_at, lease_expires_at) "
            "VALUES ('job-running','backup','running',?,?,?)",
            (running_started, running_started, expired_lease),
        )
        conn.execute(
            "INSERT INTO saas_jobs (id, job_type, status, created_at) VALUES ('job-failed','backup','failed',?)",
            (pending_created,),
        )


def _seed_tenants(tmp_path: Path) -> None:
    # acme is provisioned (DB file exists), beta is registered but missing its DB.
    acme_db = paths.tenant_db_path("acme")
    acme_db.parent.mkdir(parents=True, exist_ok=True)
    acme_db.write_bytes(b"")
    with db.transaction() as conn:
        conn.execute("DELETE FROM saas_tenants")
        for key, status in (
            ("local-default", "active"),
            ("acme", "active"),
            ("beta", "active"),
            ("gamma", "suspended"),
        ):
            conn.execute(
                "INSERT INTO saas_tenants (tenant_key, name, status) VALUES (?, ?, ?)",
                (key, key.title(), status),
            )


def test_job_gauges(fresh_metrics, clean_db):
    _seed_jobs()
    samples = _samples(fresh_metrics.render_prometheus())

    assert samples['spms_jobs{status="pending"}'] == 1
    assert samples['spms_jobs{status="running"}'] == 1
    assert samples['spms_jobs{status="failed"}'] == 1
    assert samples["spms_job_queue_depth"] == 1
    # 3h-old pending job / 2h-old running job (ages are time-based, so lower-bound them).
    assert samples["spms_job_oldest_pending_age_seconds"] >= 2.5 * 3600
    assert samples["spms_job_oldest_running_age_seconds"] >= 1.5 * 3600
    assert samples["spms_jobs_lease_expired"] == 1


def test_tenant_registry_gauges(fresh_metrics, clean_db, tmp_path):
    _seed_tenants(tmp_path)
    samples = _samples(fresh_metrics.render_prometheus())

    assert samples['spms_tenants{status="active"}'] == 3
    assert samples['spms_tenants{status="suspended"}'] == 1
    # Only beta lacks its tenant DB (local-default is the control DB, acme exists).
    assert samples["spms_tenant_databases_missing"] == 1

    # Provisioning beta clears the missing-DB signal on the next scrape.
    beta_db = paths.tenant_db_path("beta")
    beta_db.parent.mkdir(parents=True, exist_ok=True)
    beta_db.write_bytes(b"")
    assert _samples(fresh_metrics.render_prometheus())["spms_tenant_databases_missing"] == 0


def test_disk_and_db_lock_gauges(fresh_metrics, clean_db):
    samples = _samples(fresh_metrics.render_prometheus())

    assert 0.0 <= samples["spms_disk_used_ratio"] <= 1.0
    assert samples["spms_disk_free_bytes"] > 0
    assert samples["spms_db_write_locked"] in (0.0, 1.0)
    assert samples["spms_db_lock_wait_seconds"] >= 0.0
    assert samples["spms_db_wal_bytes"] >= 0.0


def test_tenant_resolution_failure_counter(fresh_metrics, clean_db):
    fresh_metrics.record_tenant_resolution_failure("host")
    fresh_metrics.record_tenant_resolution_failure("host")
    fresh_metrics.record_tenant_resolution_failure("unprovisioned")
    fresh_metrics.record_tenant_resolution_failure("Bad Tenant: secret/acme!")

    text = fresh_metrics.render_prometheus()
    samples = _samples(text)
    assert samples['spms_tenant_resolution_failures_total{reason="host"}'] == 2
    assert samples['spms_tenant_resolution_failures_total{reason="unprovisioned"}'] == 1
    # Labels are normalized: a raw tenant id / exception text never leaks.
    assert samples['spms_tenant_resolution_failures_total{reason="bad_tenant_secret_acme"}'] == 1
    assert "secret/acme" not in text


def test_up_metric_reports_mode(fresh_metrics, clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_MODE", "cloud")
    samples = _samples(fresh_metrics.render_prometheus())
    assert samples['spms_up{mode="cloud"}'] == 1


def test_prometheus_exposition_has_one_type_line_per_family(fresh_metrics, clean_db):
    fresh_metrics.observe_request("GET", "/reservations/1", 200, 0.01)
    fresh_metrics.observe_request("POST", "/pos/cart/add", 500, 2.0)
    fresh_metrics.record_tenant_resolution_failure("host")
    text = fresh_metrics.render_prometheus()

    families = _type_families(text)
    assert len(families) == len(set(families)), f"duplicate TYPE declaration: {families}"
    # The histogram _sum/_count are part of one family, never their own counters.
    assert "spms_http_request_duration_seconds_sum" not in families
    assert "spms_http_request_duration_seconds_count" not in families

    sample_lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    for family in set(families):
        assert _has_samples(family, sample_lines), f"TYPE declared but no samples exported: {family}"

    # Families every hosted scrape must declare exactly once.
    for required in (
        "spms_up",
        "spms_uptime_seconds",
        "spms_http_requests_total",
        "spms_http_request_duration_seconds",
        "spms_tenant_resolution_failures_total",
    ):
        assert families.count(required) == 1, f"{required} TYPE declarations: {families.count(required)}"


def test_prometheus_exposition_is_well_formed(fresh_metrics, clean_db):
    fresh_metrics.observe_request("GET", "/", 200, 0.02)
    text = fresh_metrics.render_prometheus()

    assert text.endswith("\n")
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, value = line.rpartition(" ")
        assert name, f"sample without a name: {line!r}"
        float(value)  # every sample value is numeric
