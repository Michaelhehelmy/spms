from __future__ import annotations

import threading

import pytest

from app_core import db, jobs


def test_db_job_queue_lock_fallback_and_row_to_job(monkeypatch):
    q = jobs.SQLiteJobQueue()

    # 265-266: missing _lock attribute triggers fallback
    import app_core.db as dbmod
    monkeypatch.delattr(dbmod, "_lock", raising=False)
    lock = q._lock()
    assert isinstance(lock, type(threading.RLock()))

    # 276,279: payload/result non-dict
    row = {
        "id": "j1",
        "job_type": "t",
        "payload_json": "[1,2,3]",
        "result_json": '"ok"',
        "tenant_id": "local-default",
        "idempotency_key": "",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "attempts": 0,
        "max_attempts": 3,
        "status": jobs.JobStatus.PENDING,
        "last_error": "",
        "started_at": None,
        "finished_at": None,
    }
    job = q._row_to_job(row)
    assert job.payload == {"value": [1, 2, 3]}
    assert job.result == {"value": "ok"}
    assert job.idempotency_key is None


def test_db_job_queue_idempotency_race_and_dequeue_none_tenant(clean_db, monkeypatch):
    q = jobs.SQLiteJobQueue()
    # normal enqueue
    j1 = q.enqueue("demo", {"a": 1}, tenant_id="local-default", idempotency_key="k1")
    assert j1.idempotency_key == "k1"

    # 369-374: force insert exception then existing found
    real_get = q._get_by_idempotency
    calls = {"n": 0}
    def fake_get(conn, tenant, idem):
        calls["n"] += 1
        return real_get(conn, tenant, idem)
    monkeypatch.setattr(q, "_get_by_idempotency", fake_get)

    # Cause execute INSERT to raise by monkeypatching on the connection object
    conn = q._connect()
    real_execute = conn.execute
    def flaky_execute(sql, params=()):
        if isinstance(sql, str) and sql.strip().upper().startswith("INSERT INTO SAAS_JOBS"):
            # simulate race: another row exists (it does, k1)
            raise RuntimeError("unique conflict")
        return real_execute(sql, params)
    # Patch q._connect to return a wrapper that uses flaky execute
    class ConnWrap:
        def __getattr__(self, name):
            if name == "execute":
                return flaky_execute
            return getattr(conn, name)
    real_connect = q._connect
    monkeypatch.setattr(q, "_connect", lambda: ConnWrap())
    got = q.enqueue("demo", {"a": 1}, tenant_id="local-default", idempotency_key="k1")
    assert got.id == j1.id
    assert calls["n"] >= 1

    # 374: existing is None -> re-raise
    def flaky_execute2(sql, params=()):
        if isinstance(sql, str) and sql.strip().upper().startswith("INSERT INTO SAAS_JOBS"):
            raise RuntimeError("unique conflict")
        return real_execute(sql, params)
    class ConnWrap2:
        def __getattr__(self, name):
            if name == "execute":
                return flaky_execute2
            return getattr(conn, name)
    monkeypatch.setattr(q, "_connect", lambda: ConnWrap2())
    monkeypatch.setattr(q, "_get_by_idempotency", lambda conn, tenant, idem: None)
    with pytest.raises(RuntimeError, match="unique conflict"):
        q.enqueue("demo2", {"b": 2}, tenant_id="local-default", idempotency_key="k-new")

    # 382: dequeue with tenant_id None (select across tenants)
    monkeypatch.setattr(q, "_connect", real_connect)
    monkeypatch.setattr(q, "_get_by_idempotency", real_get)
    q2 = jobs.SQLiteJobQueue()
    q2.enqueue("t_none", {}, tenant_id="local-default")
    got2 = q2.dequeue(tenant_id=None)
    assert got2 is not None
    assert got2.type in ("demo", "t_none")
