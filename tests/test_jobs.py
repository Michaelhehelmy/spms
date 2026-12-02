from __future__ import annotations

import pytest

from app_core import db
from app_core.jobs import (
    CloudflareQueueAdapter,
    CloudflareWorkflowsAdapter,
    InMemoryJobQueue,
    JobStatus,
    SQLiteJobQueue,
    get_default_job_queue,
    reset_default_job_queue_for_tests,
)


def test_enqueue_dequeue_done_status_memory():
    q = InMemoryJobQueue()
    job = q.enqueue("send_email", {"to": "a@example.com"}, tenant_id="t1", max_attempts=2)

    assert job.id
    assert job.type == "send_email"
    assert job.payload == {"to": "a@example.com"}
    assert job.tenant_id == "t1"
    assert job.attempts == 0
    assert job.max_attempts == 2
    assert job.status == JobStatus.PENDING

    got = q.get_status(job.id)
    assert got is not None
    assert got.status == JobStatus.PENDING

    running = q.dequeue()
    assert running is not None
    assert running.id == job.id
    assert running.status == JobStatus.RUNNING
    assert running.attempts == 1
    assert running.started_at

    # no pending jobs left
    assert q.dequeue() is None

    done = q.mark_done(job.id, result={"ok": True})
    assert done is not None
    assert done.status == JobStatus.DONE
    assert done.result == {"ok": True}
    assert done.finished_at
    assert q.get_status(job.id).status == JobStatus.DONE


def test_idempotent_enqueue_no_duplicates_memory():
    q = InMemoryJobQueue()
    j1 = q.enqueue("sync", {"x": 1}, tenant_id="t1", idempotency_key="k1")
    j2 = q.enqueue("sync", {"x": 999}, tenant_id="t1", idempotency_key="k1")
    j3 = q.enqueue("sync", {"x": 2}, tenant_id="t1", idempotency_key="k2")
    j4 = q.enqueue("sync", {"x": 3}, tenant_id="t2", idempotency_key="k1")  # different tenant

    assert j2.id == j1.id
    assert j2.payload == {"x": 1}  # original preserved
    assert q.size() == 3
    assert j3.id != j1.id
    assert j4.id != j1.id

    # Empty idempotency key should not dedupe
    a = q.enqueue("sync", {"n": 1}, tenant_id="t1", idempotency_key="")
    b = q.enqueue("sync", {"n": 2}, tenant_id="t1", idempotency_key="")
    assert a.id != b.id


def test_retry_then_dead_on_failure_memory():
    q = InMemoryJobQueue()
    job = q.enqueue("job.fail", {"n": 1}, max_attempts=2)

    r1 = q.dequeue()
    assert r1 is not None and r1.attempts == 1
    f1 = q.mark_failed(job.id, "boom1", retry=True)
    assert f1 is not None
    assert f1.status == JobStatus.PENDING
    assert f1.last_error == "boom1"
    assert f1.finished_at is None

    r2 = q.dequeue()
    assert r2 is not None
    assert r2.id == job.id
    assert r2.attempts == 2
    f2 = q.mark_failed(job.id, "boom2", retry=True)
    assert f2 is not None
    assert f2.status == JobStatus.DEAD  # max attempts exhausted
    assert f2.last_error == "boom2"
    assert f2.finished_at is not None

    assert q.dequeue() is None
    assert q.get_status(job.id).status == JobStatus.DEAD


def test_get_status_unknown_returns_none():
    q = InMemoryJobQueue()
    assert q.get_status("missing") is None
    assert q.mark_done("missing") is None
    assert q.mark_failed("missing", "x") is None


def test_default_queue_is_memory_and_resettable():
    reset_default_job_queue_for_tests()
    q1 = get_default_job_queue()
    q2 = get_default_job_queue()
    assert isinstance(q1, InMemoryJobQueue)
    assert q1 is q2
    reset_default_job_queue_for_tests()
    q3 = get_default_job_queue()
    assert q3 is not q1


def test_cloudflare_stub_adapters_no_real_calls():
    q = CloudflareQueueAdapter(queue_name="q", account_id="a", api_token="t")
    w = CloudflareWorkflowsAdapter(workflow_name="wf", account_id="a", api_token="t")
    assert q.is_configured() is True
    assert w.is_configured() is True
    with pytest.raises(NotImplementedError):
        q.enqueue(object())  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        w.start(object())  # type: ignore[arg-type]


def test_sqlite_queue_persistence_hooks(clean_db):
    q = SQLiteJobQueue()
    job = q.enqueue("report", {"id": 7}, tenant_id="tenant-a", idempotency_key="idem-1", max_attempts=2)
    assert job.status == JobStatus.PENDING

    # idempotent
    dup = q.enqueue("report", {"id": 999}, tenant_id="tenant-a", idempotency_key="idem-1", max_attempts=2)
    assert dup.id == job.id
    count = db.query_one("SELECT COUNT(*) AS c FROM saas_jobs WHERE idempotency_key=?", ("idem-1",))
    assert int(count["c"]) == 1

    running = q.dequeue(tenant_id="tenant-a")
    assert running is not None
    assert running.id == job.id
    assert running.status == JobStatus.RUNNING
    assert running.attempts == 1

    failed = q.mark_failed(job.id, "temp", retry=True)
    assert failed is not None
    assert failed.status == JobStatus.PENDING

    running2 = q.dequeue(tenant_id="tenant-a")
    assert running2 is not None
    assert running2.attempts == 2
    dead = q.mark_failed(job.id, "final", retry=True)
    assert dead is not None
    assert dead.status == JobStatus.DEAD

    done_job = q.enqueue("report2", {"ok": 1}, tenant_id="tenant-a")
    r = q.dequeue(tenant_id="tenant-a")
    assert r is not None
    done = q.mark_done(r.id, result={"done": True})
    assert done is not None
    assert done.status == JobStatus.DONE
    assert done.result == {"done": True}
    assert q.get_status(r.id).status == JobStatus.DONE
