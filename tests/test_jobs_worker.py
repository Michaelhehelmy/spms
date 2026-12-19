"""Job worker runtime (Phase 3.4) + usage reconciliation (Phase 3.6).

Covers app_core.jobs only (assistant model_ops jobs are a separate path).
Uses the clean_db fixture (tmp DB) for SQLite/reconcile tests.
"""
from __future__ import annotations

import time

from app_core import db, jobs
from app_core.jobs import InMemoryJobQueue, JobStatus, SQLiteJobQueue


def test_worker_once_processes_job_to_success_and_persists_result():
    q = InMemoryJobQueue()
    job = q.enqueue("email.send", {"to": "guest@example.com"}, tenant_id="t1")

    def handler(claimed):
        assert claimed.id == job.id
        return {"sent": True, "to": claimed.payload["to"]}

    stats = jobs.run_job_worker(q, {"email.send": handler}, once=True, backoff_base=0)

    assert stats == {"processed": 1, "succeeded": 1, "failed": 0, "retried": 0}
    done = q.get_status(job.id)
    assert done is not None and done.status == JobStatus.DONE
    assert done.result == {"sent": True, "to": "guest@example.com"}
    assert done.last_error == ""
    assert done.finished_at is not None


def test_worker_once_on_empty_queue_processes_nothing():
    q = InMemoryJobQueue()
    stats = jobs.run_job_worker(q, {}, once=True)
    assert stats == {"processed": 0, "succeeded": 0, "failed": 0, "retried": 0}


def test_worker_failing_handler_retries_then_terminal_failed():
    q = InMemoryJobQueue()
    calls = []
    job = q.enqueue("flaky", {}, max_attempts=3)

    def handler(claimed):
        calls.append(claimed.id)
        raise RuntimeError("boom")

    handlers = {"flaky": handler}
    s1 = jobs.run_job_worker(q, handlers, once=True, backoff_base=0)
    assert s1 == {"processed": 1, "succeeded": 0, "failed": 0, "retried": 1}
    assert q.get_status(job.id).status == JobStatus.PENDING

    s2 = jobs.run_job_worker(q, handlers, once=True, backoff_base=0)
    assert s2["retried"] == 1 and q.get_status(job.id).status == JobStatus.PENDING

    s3 = jobs.run_job_worker(q, handlers, once=True, backoff_base=0)
    assert s3 == {"processed": 1, "succeeded": 0, "failed": 1, "retried": 0}

    dead = q.get_status(job.id)
    assert dead.status == JobStatus.DEAD
    assert dead.attempts == 3
    assert "RuntimeError" in dead.last_error and "boom" in dead.last_error
    assert dead.finished_at is not None
    assert len(calls) == 3


def test_worker_backoff_hides_job_until_available():
    q = InMemoryJobQueue()
    job = q.enqueue("flaky", {}, max_attempts=3)

    def handler(claimed):
        raise ValueError("nope")

    stats = jobs.run_job_worker(q, {"flaky": handler}, once=True, backoff_base=60)
    assert stats["retried"] == 1
    pending = q.get_status(job.id)
    assert pending.status == JobStatus.PENDING
    assert pending.available_at is not None and pending.available_at > pending.updated_at

    # Not yet due: an immediate once-run finds nothing to do.
    stats2 = jobs.run_job_worker(q, {"flaky": handler}, once=True, backoff_base=60)
    assert stats2["processed"] == 0

    # Once due (simulate time passing), the retry is claimed again.
    q._jobs[job.id].available_at = "2000-01-01T00:00:00Z"
    stats3 = jobs.run_job_worker(q, {"flaky": handler}, once=True, backoff_base=0)
    assert stats3["processed"] == 1 and stats3["retried"] == 1
    assert q.get_status(job.id).attempts == 2


def test_worker_unknown_job_type_fails_terminally():
    q = InMemoryJobQueue()
    job = q.enqueue("does.not.exist", {"x": 1}, max_attempts=3)

    stats = jobs.run_job_worker(q, {"known": lambda j: {}}, once=True, backoff_base=0)

    assert stats == {"processed": 1, "succeeded": 0, "failed": 1, "retried": 0}
    dead = q.get_status(job.id)
    assert dead.status == JobStatus.DEAD
    assert dead.attempts == 1  # terminal on first sight, no retries burned
    assert "unknown job type" in dead.last_error


def test_claim_next_lease_blocks_second_claim_until_expired():
    q = InMemoryJobQueue()
    job = q.enqueue("work", {})
    claimed = q.claim_next(lease_seconds=60)
    assert claimed is not None and claimed.id == job.id
    assert claimed.status == JobStatus.RUNNING and claimed.attempts == 1
    assert claimed.lease_expires_at is not None

    assert q.claim_next(lease_seconds=60) is None  # live lease not stealable

    q._jobs[job.id].lease_expires_at = "2000-01-01T00:00:00Z"  # lease expired
    reclaimed = q.claim_next(lease_seconds=60)
    assert reclaimed is not None and reclaimed.id == job.id
    assert reclaimed.attempts == 2


def test_worker_thread_processes_and_stops(clean_db=None):
    q = InMemoryJobQueue()
    seen = []
    job = q.enqueue("ping", {"n": 1})

    def handler(claimed):
        seen.append(claimed.payload["n"])
        return {"pong": True}

    thread = jobs.start_job_worker_thread(q, {"ping": handler}, poll_interval=0.02, backoff_base=0)
    try:
        deadline = time.time() + 5
        status = None
        while time.time() < deadline:
            status = q.get_status(job.id)
            if status is not None and status.status == JobStatus.DONE:
                break
            time.sleep(0.02)
        assert status is not None and status.status == JobStatus.DONE
        assert status.result == {"pong": True}
        assert seen == [1]
    finally:
        thread.stop()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert thread.error is None
    assert thread.stats is not None and thread.stats["succeeded"] >= 1


def test_sqlite_worker_once_success_and_failure_exhaustion(clean_db):
    q = SQLiteJobQueue()
    ok_job = q.enqueue("sqlite.ok", {"a": 1}, tenant_id="local-default")

    def ok_handler(claimed):
        return {"echo": claimed.payload["a"]}

    stats = jobs.run_job_worker(q, {"sqlite.ok": ok_handler}, once=True)
    assert stats == {"processed": 1, "succeeded": 1, "failed": 0, "retried": 0}
    done = q.get_status(ok_job.id)
    assert done.status == JobStatus.DONE and done.result == {"echo": 1}

    # saas_jobs has an available_at column now, so a retry is hidden until its
    # backoff expires; make it due to exercise the exhaustion path.
    bad_job = q.enqueue("sqlite.bad", {}, tenant_id="local-default", max_attempts=2)

    def bad_handler(claimed):
        raise RuntimeError("sqlite boom")

    handlers = {"sqlite.bad": bad_handler}
    s1 = jobs.run_job_worker(q, handlers, once=True)
    assert s1["retried"] == 1 and q.get_status(bad_job.id).status == JobStatus.PENDING
    conn = q._connect()
    conn.execute("UPDATE saas_jobs SET available_at='2000-01-01T00:00:00Z' WHERE id=?", (bad_job.id,))
    conn.commit()
    s2 = jobs.run_job_worker(q, handlers, once=True)
    assert s2["failed"] == 1
    dead = q.get_status(bad_job.id)
    assert dead.status == JobStatus.DEAD and dead.attempts == 2
    assert "sqlite boom" in dead.last_error


def test_reconcile_recomputes_corrupted_counter(clean_db):
    conn = db.connect()
    true_rooms = conn.execute(
        "SELECT COUNT(*) FROM rooms WHERE COALESCE(tenant_id, 'local-default') = 'local-default'"
    ).fetchone()[0]

    # Corrupt the rooms counter and seed an authoritative event counter.
    conn.execute(
        "INSERT INTO saas_usage_counters (tenant_key, resource, count_value, period_key)"
        " VALUES ('local-default', 'rooms', 9999, '')"
        " ON CONFLICT(tenant_key, resource, period_key) DO UPDATE SET count_value=9999"
    )
    conn.execute(
        "INSERT INTO saas_usage_counters (tenant_key, resource, count_value, period_key)"
        " VALUES ('local', 'assistant_requests', 7, '')"
        " ON CONFLICT(tenant_key, resource, period_key) DO UPDATE SET count_value=7"
    )
    conn.commit()

    summary = jobs.reconcile_usage_counters()

    assert "rooms" in summary["recomputed"]
    assert "assistant_requests" in summary["authoritative_event"]
    assert "assistant_requests" not in summary["resources"]
    assert summary["corrected_rows"] >= 1

    rooms_tenant = summary["resources"]["rooms"]["tenants"]["local-default"]
    assert rooms_tenant["previous"] == 9999
    assert rooms_tenant["current"] == true_rooms

    row = conn.execute(
        "SELECT count_value FROM saas_usage_counters"
        " WHERE tenant_key='local-default' AND resource='rooms' AND period_key=''"
    ).fetchone()
    assert row is not None and int(row[0]) == int(true_rooms)

    # Event-sourced counter untouched by reconciliation.
    assist = conn.execute(
        "SELECT count_value FROM saas_usage_counters"
        " WHERE tenant_key='local' AND resource='assistant_requests' AND period_key=''"
    ).fetchone()
    assert assist is not None and int(assist[0]) == 7


def test_reconcile_tenant_filter_scopes_repair(clean_db):
    conn = db.connect()
    conn.execute(
        "INSERT INTO saas_usage_counters (tenant_key, resource, count_value, period_key)"
        " VALUES ('other-tenant', 'guests', 4242, '')"
        " ON CONFLICT(tenant_key, resource, period_key) DO UPDATE SET count_value=4242"
    )
    conn.commit()

    summary = jobs.reconcile_usage_counters(tenant_key="local-default")

    assert summary["tenant_key"] == "local-default"
    for resource in summary["resources"].values():
        assert set(resource["tenants"]) <= {"local-default"}
    # The other tenant's (corrupt) row was not in scope and is left alone.
    row = conn.execute(
        "SELECT count_value FROM saas_usage_counters"
        " WHERE tenant_key='other-tenant' AND resource='guests' AND period_key=''"
    ).fetchone()
    assert row is not None and int(row[0]) == 4242
