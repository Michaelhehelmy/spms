from __future__ import annotations

import sqlite3

from app_core.jobs import Job, JobStatus, SQLiteJobQueue


def _make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX idx_saas_jobs_idempotency_uq
            ON saas_jobs(tenant_id, idempotency_key)
            WHERE idempotency_key <> ''
        """
    )
    return conn


def test_sqlite_enqueue_returns_existing_on_idempotency_race():
    conn = _make_conn()
    q = SQLiteJobQueue(conn_provider=lambda: conn)

    first = q.enqueue(
        "sync",
        {"n": 1},
        tenant_id="tenant-a",
        idempotency_key="dup-key",
        job_id="job-1",
    )
    assert first.id == "job-1"

    real_lookup = q._get_by_idempotency
    calls = {"n": 0}

    def flaky_lookup(conn_arg, tenant, idem):
        calls["n"] += 1
        # First call is the pre-insert duplicate check: force miss.
        # Second call is inside the UNIQUE-constraint exception handler.
        if calls["n"] == 1:
            return None
        return real_lookup(conn_arg, tenant, idem)

    q._get_by_idempotency = flaky_lookup  # type: ignore[method-assign]

    second = q.enqueue(
        "sync",
        {"n": 2},
        tenant_id="tenant-a",
        idempotency_key="dup-key",
        job_id="job-2",
    )

    # Race handler should return the already-existing row, not raise.
    assert second.id == "job-1"
    assert second.tenant_id == "tenant-a"
    assert second.idempotency_key == "dup-key"
    assert second.status == JobStatus.PENDING
    assert calls["n"] >= 2
