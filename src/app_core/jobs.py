"""Provider-neutral job queue abstraction scaffold (P1/P3/P5, additive).

Safe defaults:
- In-process memory queue (no external deps, no behavior change to existing flows)
- Idempotent enqueue by idempotency_key
- Optional SQLite persistence hooks via saas_jobs table (if DB is initialized)
- Stub adapters/interfaces for future Cloudflare Queues/Workflows integration
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Protocol, cast, runtime_checkable


def _resolve_tenant(tenant_id: str | None) -> str:
    """Explicit tenant wins; otherwise fall back to the current tenant context."""
    if tenant_id:
        return str(tenant_id)
    try:
        from . import tenant as _tenant

        return _tenant.get_current_tenant_id()
    except Exception:
        return "local-default"


@contextmanager
def job_tenant_context(job: Any) -> Iterator[None]:
    """Run a job body under its tenant context.

    Worker threads do not inherit contextvars, so dequeue consumers should
    wrap execution in this context manager (job.tenant_id was captured at
    enqueue time).
    """
    tenant_id = str(getattr(job, "tenant_id", "") or "local-default")
    try:
        from . import tenant as _tenant

        with _tenant.tenant_context(tenant_id):
            yield
    except Exception:
        yield


class JobStatus:
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    DEAD = "dead"


TERMINAL_STATUSES = {JobStatus.DONE, JobStatus.DEAD}


class JobOutcome:
    SUCCESS = "success"
    RETRYABLE = "retryable"
    TERMINAL = "terminal"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _json_loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(str(value))
    except Exception:
        return default
    return parsed


def _iso_after(seconds: float) -> str:
    """ISO timestamp ``seconds`` from now (same Z-format as _utc_now_iso)."""
    future = datetime.now(timezone.utc) + timedelta(seconds=max(float(seconds or 0), 0.0))
    return future.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_due(value: Any, now_iso: str) -> bool:
    """True when an ISO Z timestamp is unset or <= now (lexicographic == chronological here)."""
    if value in (None, ""):
        return True
    return str(value) <= now_iso


def _is_expired(value: Any, now_iso: str) -> bool:
    """True when a lease timestamp is set and <= now."""
    if value in (None, ""):
        return False
    return str(value) <= now_iso


@dataclass
class Job:
    """Job envelope. Serializable and provider-neutral."""

    id: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    tenant_id: str = "local-default"
    idempotency_key: str | None = None
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    attempts: int = 0
    max_attempts: int = 3
    status: str = JobStatus.PENDING
    last_error: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    started_at: str | None = None
    finished_at: str | None = None
    # Worker-runtime fields (Phase 3.4). Persisted by SQLiteJobQueue only when
    # the saas_jobs table actually has these columns (current schema does not;
    # see SQLiteJobQueue.claim_next). InMemoryJobQueue always honors them.
    available_at: str | None = None
    lease_expires_at: str | None = None
    # Claim/lease ownership (Finding 5): completion requires the current claim
    # token so a stale worker cannot complete another worker's job.
    claimed_by: str = ""
    claim_token: str = ""
    claimed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        payload = data.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {"value": payload}
        result = data.get("result") or {}
        if not isinstance(result, dict):
            result = {"value": result}
        return cls(
            id=str(data.get("id") or ""),
            type=str(data.get("type") or ""),
            payload=dict(payload),
            tenant_id=str(data.get("tenant_id") or "local-default"),
            idempotency_key=(str(data["idempotency_key"]) if data.get("idempotency_key") not in (None, "") else None),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or data.get("created_at") or _utc_now_iso()),
            attempts=int(data.get("attempts") or 0),
            max_attempts=int(data.get("max_attempts") or 3),
            status=str(data.get("status") or JobStatus.PENDING),
            last_error=str(data.get("last_error") or ""),
            result=dict(result),
            started_at=(str(data["started_at"]) if data.get("started_at") not in (None, "") else None),
            finished_at=(str(data["finished_at"]) if data.get("finished_at") not in (None, "") else None),
            available_at=(str(data["available_at"]) if data.get("available_at") not in (None, "") else None),
            lease_expires_at=(
                str(data["lease_expires_at"]) if data.get("lease_expires_at") not in (None, "") else None
            ),
            claimed_by=str(data.get("claimed_by") or ""),
            claim_token=str(data.get("claim_token") or ""),
            claimed_at=(str(data["claimed_at"]) if data.get("claimed_at") not in (None, "") else None),
        )


@runtime_checkable
class JobQueue(Protocol):
    """Minimal provider-neutral queue interface."""

    def enqueue(
        self,
        job_type: str,
        payload: dict[str, Any] | None = None,
        *,
        tenant_id: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        job_id: str | None = None,
    ) -> Job: ...

    def dequeue(self, *, tenant_id: str | None = None) -> Job | None: ...

    def mark_done(
        self, job_id: str, result: dict[str, Any] | None = None, claim_token: str | None = None
    ) -> Job | None: ...

    def mark_failed(
        self,
        job_id: str,
        error: str = "",
        *,
        retry: bool = True,
        delay_seconds: float = 0.0,
        claim_token: str | None = None,
    ) -> Job | None: ...

    def complete_job(
        self,
        job_id: str,
        outcome: str,
        result: dict[str, Any] | None = None,
        error: str = "",
        claim_token: str | None = None,
    ) -> Job | None: ...
    def get_status(self, job_id: str) -> Job | None: ...

    # Optional worker-runtime extension (not required by this protocol):
    #   claim_next(*, tenant_id=None, lease_seconds=300) -> Job | None
    # Leased claim: pending -> running with attempts increment, lease expiry,
    # and reclaim of running jobs whose lease has expired. run_job_worker()
    # uses claim_next when the queue provides it, else falls back to dequeue().
    # Kept out of the protocol so minimal custom queues (dequeue-only) remain
    # valid JobQueue implementations.


class InMemoryJobQueue:
    """Thread-safe in-process job queue. Default, no external deps."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []  # FIFO insertion order
        self._idempotency_index: dict[tuple[str, str], str] = {}  # (tenant_id, key) -> job_id

    def _clone(self, job: Job | None) -> Job | None:
        return Job.from_dict(job.to_dict()) if job is not None else None

    def _find_idempotent(self, tenant_id: str, idempotency_key: str | None) -> Job | None:
        key = str(idempotency_key or "").strip()
        if not key:
            return None
        job_id = self._idempotency_index.get((str(tenant_id), key))
        if not job_id:
            return None
        return self._jobs.get(job_id)

    def enqueue(
        self,
        job_type: str,
        payload: dict[str, Any] | None = None,
        *,
        tenant_id: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        job_id: str | None = None,
    ) -> Job:
        with self._lock:
            tenant = _resolve_tenant(tenant_id)
            idem = str(idempotency_key).strip() if idempotency_key not in (None, "") else None
            existing = self._find_idempotent(tenant, idem)
            if existing is not None:
                return Job.from_dict(existing.to_dict())  # idempotent: no duplicate

            now = _utc_now_iso()
            job = Job(
                id=str(job_id or uuid.uuid4()),
                type=str(job_type or ""),
                payload=dict(payload or {}),
                tenant_id=tenant,
                idempotency_key=idem,
                created_at=now,
                updated_at=now,
                attempts=0,
                max_attempts=max(1, int(max_attempts or 1)),
                status=JobStatus.PENDING,
            )
            self._jobs[job.id] = job
            self._order.append(job.id)
            if idem:
                self._idempotency_index[(tenant, idem)] = job.id
            return Job.from_dict(job.to_dict())

    def dequeue(self, *, tenant_id: str | None = None) -> Job | None:
        with self._lock:
            tenant_filter = str(tenant_id) if tenant_id is not None else None
            now = _utc_now_iso()
            for jid in self._order:
                job = self._jobs.get(jid)
                if job is None or job.status != JobStatus.PENDING:
                    continue
                if not _is_due(job.available_at, now):
                    continue  # delayed retry: not yet available
                if tenant_filter is not None and job.tenant_id != tenant_filter:
                    continue
                job.status = JobStatus.RUNNING
                job.attempts = int(job.attempts) + 1
                job.updated_at = now
                job.started_at = now
                return self._clone(job)
            return None

    def claim_next(
        self, *, tenant_id: str | None = None, lease_seconds: float = 300
    ) -> Job | None:
        """Leased claim: pending (due) -> running, or reclaim an expired lease.

        Sets attempts += 1, started_at, and lease_expires_at on the claimed job.
        A running job whose lease has not expired (or was claimed via plain
        dequeue() without a lease) is never stolen.
        """
        with self._lock:
            tenant_filter = str(tenant_id) if tenant_id is not None else None
            now = _utc_now_iso()
            for jid in self._order:
                job = self._jobs.get(jid)
                if job is None:
                    continue
                if tenant_filter is not None and job.tenant_id != tenant_filter:
                    continue
                if job.status == JobStatus.PENDING and _is_due(job.available_at, now):
                    pass  # eligible: fresh/due pending job
                elif job.status == JobStatus.RUNNING and _is_expired(job.lease_expires_at, now):
                    pass  # eligible: reclaim expired lease (new attempt)
                else:
                    continue
                job.status = JobStatus.RUNNING
                job.attempts = int(job.attempts) + 1
                job.updated_at = now
                job.started_at = now
                job.lease_expires_at = _iso_after(lease_seconds)
                job.claimed_by = str(tenant_id or "worker")
                job.claim_token = uuid.uuid4().hex
                job.claimed_at = now
                return self._clone(job)
            return None

    def mark_done(
        self, job_id: str, result: dict[str, Any] | None = None, claim_token: str | None = None
    ) -> Job | None:
        """Backward-compatible completion. Inspects ``result``: a dict with
        ``ok is False`` is treated as RETRYABLE (not DONE) so a handler that
        returns a failure result is never silently marked successful."""
        if isinstance(result, dict) and result.get("ok") is False:
            return self.complete_job(
                job_id, JobOutcome.RETRYABLE, error=str(result.get("error", "")), claim_token=claim_token
            )
        return self.complete_job(job_id, JobOutcome.SUCCESS, result=result, claim_token=claim_token)

    def complete_job(
        self,
        job_id: str,
        outcome: str,
        result: dict[str, Any] | None = None,
        error: str = "",
        claim_token: str | None = None,
        delay_seconds: float = 0.0,
    ) -> Job | None:
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                return None
            # Require current claim token when a claim exists.
            if claim_token is not None and getattr(job, "claim_token", "") and claim_token != job.claim_token:
                return None
            now = _utc_now_iso()
            job.last_error = str(error or "")
            job.updated_at = now
            job.finished_at = now
            job.available_at = None
            job.lease_expires_at = None
            if outcome == JobOutcome.SUCCESS:
                job.status = JobStatus.DONE
                job.result = dict(result or {})
                job.last_error = ""
            elif outcome == JobOutcome.RETRYABLE:
                can_retry = int(job.attempts) < int(job.max_attempts)
                if can_retry:
                    job.status = JobStatus.PENDING  # requeue
                    job.finished_at = None
                    job.last_error = str(error or "")
                    if float(delay_seconds or 0) > 0:
                        job.available_at = _iso_after(float(delay_seconds))
                else:
                    job.status = JobStatus.DEAD
            else:  # TERMINAL
                job.status = JobStatus.DEAD
            # release claim
            job.claimed_by = ""
            job.claim_token = ""
            return self._clone(job)

    def mark_failed(
        self,
        job_id: str,
        error: str = "",
        *,
        retry: bool = True,
        delay_seconds: float = 0.0,
        claim_token: str | None = None,
    ) -> Job | None:
        return self.complete_job(
            job_id,
            JobOutcome.RETRYABLE if retry else JobOutcome.TERMINAL,
            error=error,
            delay_seconds=delay_seconds,
            claim_token=claim_token,
        )

    def get_status(self, job_id: str) -> Job | None:
        with self._lock:
            return self._clone(self._jobs.get(str(job_id)))

    # Test/helper utilities (not part of JobQueue protocol, safe extras)
    def size(self) -> int:
        with self._lock:
            return len(self._jobs)

    def clear(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._order.clear()
            self._idempotency_index.clear()


class SQLiteJobQueue:
    """Optional SQLite-backed queue using app_core.db and saas_jobs table.

    This is an additive persistence hook. It is safe when DB is initialized;
    callers should prefer InMemoryJobQueue unless durable persistence is needed.
    """

    def __init__(self, conn_provider=None):
        self._conn_provider = conn_provider

    def _connect(self):
        if self._conn_provider is not None:
            return self._conn_provider()
        from . import db  # lazy import

        return db.connect()

    def _lock(self):
        try:
            from . import db

            return db._lock
        except Exception:
            return threading.RLock()

    def _row_to_job(self, row: Any) -> Job:
        if hasattr(row, "keys"):
            d = dict(row)
        else:
            # tuple fallback (not expected, but safe)
            d = {}
        payload = _json_loads(d.get("payload_json"), {})
        if not isinstance(payload, dict):
            payload = {"value": payload}
        result = _json_loads(d.get("result_json"), {})
        if not isinstance(result, dict):
            result = {"value": result}
        idem = d.get("idempotency_key")
        idem = str(idem).strip() if idem not in (None, "") else None
        return Job(
            id=str(d.get("id") or ""),
            type=str(d.get("job_type") or ""),
            payload=payload,
            tenant_id=str(d.get("tenant_id") or "local-default"),
            idempotency_key=idem,
            created_at=str(d.get("created_at") or _utc_now_iso()),
            updated_at=str(d.get("updated_at") or d.get("created_at") or _utc_now_iso()),
            attempts=int(d.get("attempts") or 0),
            max_attempts=int(d.get("max_attempts") or 3),
            status=str(d.get("status") or JobStatus.PENDING),
            last_error=str(d.get("last_error") or ""),
            result=result,
            started_at=(str(d["started_at"]) if d.get("started_at") not in (None, "") else None),
            finished_at=(str(d["finished_at"]) if d.get("finished_at") not in (None, "") else None),
            available_at=(str(d["available_at"]) if d.get("available_at") not in (None, "") else None),
            lease_expires_at=(
                str(d["lease_expires_at"]) if d.get("lease_expires_at") not in (None, "") else None
            ),
            claimed_by=str(d.get("claimed_by") or ""),
            claim_token=str(d.get("claim_token") or ""),
            claimed_at=(str(d["claimed_at"]) if d.get("claimed_at") not in (None, "") else None),
        )

    def _cols(self, conn) -> set[str]:
        """Column names of saas_jobs (empty set if the table/query is unavailable).

        The current schema (db migration 28) has no available_at /
        lease_expires_at columns. Lease and backoff-delay persistence is
        therefore conditional: used only when a future schema adds them.
        """
        try:
            return {str(r[1]) for r in conn.execute("PRAGMA table_info(saas_jobs)").fetchall()}
        except Exception:
            return set()

    def _get(self, conn, job_id: str) -> Job | None:
        row = conn.execute("SELECT * FROM saas_jobs WHERE id=?", (str(job_id),)).fetchone()
        return self._row_to_job(row) if row else None

    def _get_by_idempotency(self, conn, tenant_id: str, idempotency_key: str | None) -> Job | None:
        key = str(idempotency_key or "").strip()
        if not key:
            return None
        row = conn.execute(
            "SELECT * FROM saas_jobs WHERE tenant_id=? AND idempotency_key=? AND idempotency_key <> ''",
            (str(tenant_id), key),
        ).fetchone()
        return self._row_to_job(row) if row else None

    def enqueue(
        self,
        job_type: str,
        payload: dict[str, Any] | None = None,
        *,
        tenant_id: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        job_id: str | None = None,
    ) -> Job:
        conn = self._connect()
        lock = self._lock()
        tenant = _resolve_tenant(tenant_id)
        idem = str(idempotency_key).strip() if idempotency_key not in (None, "") else None
        with lock:
            existing = self._get_by_idempotency(conn, tenant, idem)
            if existing is not None:
                return existing
            now = _utc_now_iso()
            job = Job(
                id=str(job_id or uuid.uuid4()),
                type=str(job_type or ""),
                payload=dict(payload or {}),
                tenant_id=tenant,
                idempotency_key=idem,
                created_at=now,
                updated_at=now,
                attempts=0,
                max_attempts=max(1, int(max_attempts or 1)),
                status=JobStatus.PENDING,
            )
            try:
                conn.execute(
                    """INSERT INTO saas_jobs
                       (id, job_type, payload_json, tenant_id, idempotency_key, status, attempts, max_attempts,
                        last_error, result_json, created_at, updated_at, started_at, finished_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        job.id,
                        job.type,
                        _json_dumps(job.payload),
                        job.tenant_id,
                        idem or "",
                        job.status,
                        job.attempts,
                        job.max_attempts,
                        job.last_error,
                        _json_dumps(job.result),
                        job.created_at,
                        job.updated_at,
                        job.started_at,
                        job.finished_at,
                    ),
                )
                if not getattr(conn, "in_transaction", False):
                    conn.commit()
            except Exception:
                # Idempotency race: return existing row if unique constraint hit
                existing = self._get_by_idempotency(conn, tenant, idem)
                if existing is not None:
                    return existing
                raise
            return job

    def dequeue(self, *, tenant_id: str | None = None) -> Job | None:
        conn = self._connect()
        lock = self._lock()
        with lock:
            cols = self._cols(conn)
            now = _utc_now_iso()
            # available_at only exists on newer schemas; without it retries are immediate.
            due_sql = ""
            due_params: tuple[Any, ...] = ()
            if "available_at" in cols:
                due_sql = " AND (available_at IS NULL OR available_at='' OR available_at<=?)"
                due_params = (now,)
            if tenant_id is None:
                # Only static fragments are composed; all values stay bound.
                select_sql = (
                    f"SELECT * FROM saas_jobs WHERE status=?{due_sql} ORDER BY created_at ASC, rowid ASC LIMIT 1"
                )
                row = conn.execute(select_sql, (JobStatus.PENDING, *due_params)).fetchone()
            else:
                select_sql = (
                    f"SELECT * FROM saas_jobs WHERE status=? AND tenant_id=?{due_sql}"
                    " ORDER BY created_at ASC, rowid ASC LIMIT 1"
                )
                row = conn.execute(select_sql, (JobStatus.PENDING, str(tenant_id), *due_params)).fetchone()
            if not row:
                return None
            job = self._row_to_job(row)
            attempts = int(job.attempts) + 1
            conn.execute(
                "UPDATE saas_jobs SET status=?, attempts=?, started_at=?, updated_at=? WHERE id=? AND status=?",
                (JobStatus.RUNNING, attempts, now, now, job.id, JobStatus.PENDING),
            )
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            updated = self._get(conn, job.id)
            return updated

    def claim_next(
        self, *, tenant_id: str | None = None, lease_seconds: float = 300
    ) -> Job | None:
        """Leased claim over saas_jobs: pending (due) -> running, attempts += 1.

        Lease expiry (stored in lease_expires_at when that column exists) also
        makes a stuck running job reclaimable. SCHEMA CONSTRAINT: the current
        saas_jobs schema (db.py migration 28) has neither lease_expires_at nor
        available_at, so on current DBs this degrades to dequeue() semantics:
        status/attempts/started_at are updated, leases are not persisted, and
        a job abandoned mid-run stays 'running' until manually reconciled.
        No schema change is made here.
        """
        conn = self._connect()
        lock = self._lock()
        with lock:
            cols = self._cols(conn)
            now = _utc_now_iso()
            conditions: list[str] = []
            params: list[Any] = []
            pending_sql = "status=?"
            pending_params: list[Any] = [JobStatus.PENDING]
            if "available_at" in cols:
                pending_sql += " AND (available_at IS NULL OR available_at='' OR available_at<=?)"
                pending_params.append(now)
            conditions.append(pending_sql)
            params.extend(pending_params)
            if "lease_expires_at" in cols:
                conditions.append("(status=? AND lease_expires_at IS NOT NULL AND lease_expires_at<>'' AND lease_expires_at<=?)")
                params.extend([JobStatus.RUNNING, now])
            where_sql = "(" + ") OR (".join(conditions) + ")"
            tenant_sql = ""
            tenant_params: tuple[Any, ...] = ()
            if tenant_id is not None:
                tenant_sql = " AND tenant_id=?"
                tenant_params = (str(tenant_id),)
            # Only static fragments are composed; all values stay bound.
            claim_sql = (
                f"SELECT * FROM saas_jobs WHERE {where_sql}{tenant_sql} ORDER BY created_at ASC, rowid ASC LIMIT 1"
            )
            row = conn.execute(claim_sql, (*params, *tenant_params)).fetchone()
            if not row:
                return None
            job = self._row_to_job(row)
            attempts = int(job.attempts) + 1
            token = uuid.uuid4().hex
            set_sql = "status=?, attempts=?, started_at=?, updated_at=?"
            set_params: list[Any] = [JobStatus.RUNNING, attempts, now, now]
            if "claimed_by" in cols:
                set_sql += ", claimed_by=?"
                set_params.append(str(tenant_id or "worker"))
            if "claim_token" in cols:
                set_sql += ", claim_token=?"
                set_params.append(token)
            if "claimed_at" in cols:
                set_sql += ", claimed_at=?"
                set_params.append(now)
            if "lease_expires_at" in cols:
                set_sql += ", lease_expires_at=?"
                set_params.append(_iso_after(lease_seconds))
            claim_update_sql = f"UPDATE saas_jobs SET {set_sql} WHERE id=? AND status=?"
            conn.execute(
                claim_update_sql,
                (*set_params, job.id, job.status),
            )
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            updated = self._get(conn, job.id)
            # Guard-respecting check: if the guarded UPDATE did not claim it
            # (status changed under us), do not hand out a stale running job.
            if updated is None or updated.status != JobStatus.RUNNING or int(updated.attempts) != attempts:
                return None
            return updated

    def mark_done(
        self, job_id: str, result: dict[str, Any] | None = None, claim_token: str | None = None
    ) -> Job | None:
        """Backward-compatible completion. Inspects ``result``: a dict with
        ``ok is False`` is treated as RETRYABLE (not DONE) so a handler that
        returns a failure result is never silently marked successful."""
        if isinstance(result, dict) and result.get("ok") is False:
            return self.complete_job(
                job_id, JobOutcome.RETRYABLE, error=str(result.get("error", "")), claim_token=claim_token
            )
        return self.complete_job(job_id, JobOutcome.SUCCESS, result=result, claim_token=claim_token)

    def complete_job(
        self,
        job_id: str,
        outcome: str,
        result: dict[str, Any] | None = None,
        error: str = "",
        claim_token: str | None = None,
        delay_seconds: float = 0.0,
    ) -> Job | None:
        conn = self._connect()
        lock = self._lock()
        with lock:
            job = self._get(conn, str(job_id))
            if job is None:
                return None
            # Require current claim token when a claim exists (prevents another
            # worker/stale caller from completing a job it does not own).
            if claim_token is not None and job.claim_token and claim_token != job.claim_token:
                return None
            now = _utc_now_iso()
            cols = self._cols(conn)
            sets: list[str] = ["updated_at=?"]
            vals: list[Any] = [now]
            # Release the claim/lease (columns exist on current schema; guard
            # anyway for older files).
            if "claimed_by" in cols:
                sets.append("claimed_by=''")
            if "claim_token" in cols:
                sets.append("claim_token=''")
            if "claimed_at" in cols:
                sets.append("claimed_at=NULL")
            if "lease_expires_at" in cols:
                sets.append("lease_expires_at=NULL")
            if outcome == JobOutcome.SUCCESS:
                sets.extend(["status=?", "finished_at=?", "result_json=?", "last_error=''"])
                vals.extend([JobStatus.DONE, now, _json_dumps(dict(result or {}))])
            elif outcome == JobOutcome.RETRYABLE:
                can_retry = int(job.attempts) < int(job.max_attempts)
                if can_retry:
                    sets.extend(["status=?", "finished_at=NULL", "last_error=?"])
                    vals.extend([JobStatus.PENDING, str(error or "")])
                    if float(delay_seconds or 0) > 0 and "available_at" in cols:
                        sets.append("available_at=?")
                        vals.append(_iso_after(float(delay_seconds)))
                else:
                    sets.extend(["status=?", "finished_at=?", "last_error=?"])
                    vals.extend([JobStatus.DEAD, now, str(error or "")])
            else:  # TERMINAL
                sets.extend(["status=?", "finished_at=?", "last_error=?"])
                vals.extend([JobStatus.DEAD, now, str(error or "")])
            vals.append(str(job.id))
            sql = "UPDATE saas_jobs SET " + ", ".join(sets) + " WHERE id=?"
            conn.execute(sql, tuple(vals))
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            return self._get(conn, job.id)

    def mark_failed(
        self,
        job_id: str,
        error: str = "",
        *,
        retry: bool = True,
        delay_seconds: float = 0.0,
        claim_token: str | None = None,
    ) -> Job | None:
        return self.complete_job(
            job_id,
            JobOutcome.RETRYABLE if retry else JobOutcome.TERMINAL,
            error=error,
            delay_seconds=delay_seconds,
            claim_token=claim_token,
        )

    def get_status(self, job_id: str) -> Job | None:
        conn = self._connect()
        lock = self._lock()
        with lock:
            return self._get(conn, str(job_id))


# ── Cloudflare integration stubs (no external deps, no real cloud calls) ──


class CloudflareQueueAdapter:
    """Stub adapter for future Cloudflare Queues integration.

    This class intentionally does not make network calls or import Cloudflare SDKs.
    It defines the shape for a future adapter that can bridge JobQueue operations
    to Cloudflare Queues.
    """

    name = "cloudflare_queues"

    def __init__(self, *, queue_name: str = "", account_id: str = "", api_token: str = ""):
        self.queue_name = str(queue_name or "")
        self.account_id = str(account_id or "")
        self.api_token = str(api_token or "")

    def is_configured(self) -> bool:
        return bool(self.queue_name and self.account_id and self.api_token)

    def enqueue(self, job: Job) -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareQueueAdapter.enqueue is a scaffold stub; wire Cloudflare Queues producer in cloud deployment."
        )

    def ack(self, job_id: str) -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareQueueAdapter.ack is a scaffold stub; wire Cloudflare Queues ack in cloud deployment."
        )

    def nack(self, job_id: str, error: str = "") -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareQueueAdapter.nack is a scaffold stub; wire Cloudflare Queues retry/dead-letter in cloud deployment."
        )


class CloudflareWorkflowsAdapter:
    """Stub adapter for future Cloudflare Workflows integration.

    No external deps, no real cloud calls. Intended for long-running/durable
    async jobs where a workflow engine is a better fit than a simple queue.
    """

    name = "cloudflare_workflows"

    def __init__(self, *, workflow_name: str = "", account_id: str = "", api_token: str = ""):
        self.workflow_name = str(workflow_name or "")
        self.account_id = str(account_id or "")
        self.api_token = str(api_token or "")

    def is_configured(self) -> bool:
        return bool(self.workflow_name and self.account_id and self.api_token)

    def start(self, job: Job) -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareWorkflowsAdapter.start is a scaffold stub; wire Cloudflare Workflows in cloud deployment."
        )

    def get_status(self, workflow_instance_id: str) -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareWorkflowsAdapter.get_status is a scaffold stub; wire Cloudflare Workflows in cloud deployment."
        )

    def cancel(self, workflow_instance_id: str) -> dict[str, Any]:
        raise NotImplementedError(
            "CloudflareWorkflowsAdapter.cancel is a scaffold stub; wire Cloudflare Workflows in cloud deployment."
        )


# ── Default queue selection (safe local default) ──────────────────────────

_default_job_queue: JobQueue | None = None
_default_job_queue_lock = threading.RLock()


def get_default_job_queue(*, refresh: bool = False) -> JobQueue:
    """Return process-default job queue. Defaults to InMemoryJobQueue."""
    global _default_job_queue
    with _default_job_queue_lock:
        if _default_job_queue is None or refresh:
            _default_job_queue = InMemoryJobQueue()
        return _default_job_queue


def set_default_job_queue(queue: JobQueue | None) -> None:
    """Override default queue (tests/integration). Pass None to reset."""
    global _default_job_queue
    with _default_job_queue_lock:
        _default_job_queue = queue


def reset_default_job_queue_for_tests() -> None:
    set_default_job_queue(None)


# ── Worker runtime (Phase 3.4) ────────────────────────────────────────────
# app_core.jobs queues only. This is deliberately separate from assistant
# model_ops jobs (model_jobs), which have their own execution path.


def _normalize_result(result: Any) -> dict[str, Any]:
    if result is None:
        return {}
    if isinstance(result, dict):
        return dict(result)
    return {"value": result}


def _claim_next(queue: Any, *, tenant_id: str | None, lease_seconds: float) -> Job | None:
    """Claim via queue.claim_next when available, else plain dequeue()."""
    claim: Any = getattr(queue, "claim_next", None)
    if callable(claim):
        try:
            return cast("Job | None", claim(tenant_id=tenant_id, lease_seconds=lease_seconds))
        except TypeError:
            pass  # minimal custom claim_next signatures: retry with fewer args
        try:
            return cast("Job | None", claim(tenant_id=tenant_id))
        except TypeError:
            return cast("Job | None", claim())
    return queue.dequeue(tenant_id=tenant_id)


def _queue_mark_failed(
    queue: Any,
    job_id: str,
    error: str,
    *,
    retry: bool,
    delay_seconds: float = 0.0,
    claim_token: str | None = None,
) -> Job | None:
    kwargs: dict[str, Any] = {"retry": retry, "delay_seconds": delay_seconds}
    if claim_token:
        kwargs["claim_token"] = claim_token
    try:
        return queue.mark_failed(job_id, error, **kwargs)
    except TypeError:
        # Queue predates delay_seconds/claim_token kwargs: retry immediately.
        try:
            return queue.mark_failed(job_id, error, retry=retry)
        except TypeError:
            return queue.mark_failed(job_id, error)


def _queue_mark_done(queue: Any, job: Any, result: dict[str, Any] | None) -> Job | None:
    token = getattr(job, "claim_token", None) or None
    if token:
        try:
            return queue.mark_done(job.id, result, claim_token=token)
        except TypeError:
            pass
    return queue.mark_done(job.id, result)


def run_job_worker(
    queue: Any,
    handlers: dict[str, Callable[[Job], Any]],
    *,
    once: bool = False,
    poll_interval: float = 0.2,
    max_attempts: int | None = 3,
    backoff_base: float = 1.0,
    lease_seconds: float = 300,
    tenant_id: str | None = None,
    stop_event: threading.Event | None = None,
    max_jobs: int | None = None,
    stop_when_idle: bool = False,
) -> dict[str, int]:
    """Process jobs from ``queue`` by dispatching to ``handlers`` by job type.

    Handler contract: ``handler(job) -> dict | Any | None``. The return value
    is persisted as the job result (dicts as-is, None as {}, anything else as
    ``{"value": ...}``) and the job is marked done. Handlers run under the
    job's tenant context (see job_tenant_context).

    Failure handling:
    - Handler exception: job is requeued with exponential backoff
      (``available_at = now + backoff_base * 2 ** (attempts - 1)``; honored by
      InMemoryJobQueue and by SQLiteJobQueue when its schema has the column,
      immediate otherwise) while ``attempts < effective_max_attempts``, else
      the job is terminally ``dead`` with ``last_error`` recorded.
    - Unknown job type: terminally ``dead`` (no retry), ``last_error`` set.
    - ``max_attempts`` is a worker-level cap: the effective limit is
      ``min(job.max_attempts, max_attempts)`` (pass None to use each job's own
      limit only).

    ``once=True`` claims and processes at most one job, then returns (for
    tests/cron). Otherwise loops until ``stop_event`` is set; if no event is
    given it loops forever, sleeping ``poll_interval`` when the queue is empty.

    Returns stats: {"processed", "succeeded", "failed", "retried"} where
    failed counts terminal (dead) jobs and retried counts requeued failures.
    """
    stats: dict[str, int] = {"processed": 0, "succeeded": 0, "failed": 0, "retried": 0}
    handler_map = dict(handlers or {})
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        job = _claim_next(queue, tenant_id=tenant_id, lease_seconds=lease_seconds)
        if job is None:
            if once or stop_when_idle:
                break
            wait = max(float(poll_interval or 0), 0.0)
            if stop_event is not None:
                stop_event.wait(wait)
            elif wait > 0:
                time.sleep(wait)
            continue

        stats["processed"] += 1
        handler = handler_map.get(job.type)
        with job_tenant_context(job):
            if handler is None:
                _queue_mark_failed(queue, job.id, f"unknown job type: {job.type!r}", retry=False)
                stats["failed"] += 1
            else:
                try:
                    result = handler(job)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    try:
                        job_max = int(job.max_attempts)
                    except Exception:
                        job_max = 3
                    effective_max = job_max if max_attempts is None else min(job_max, int(max_attempts))
                    retry = int(job.attempts) < effective_max
                    delay = float(backoff_base or 0) * (2 ** max(int(job.attempts) - 1, 0)) if retry else 0.0
                    updated = _queue_mark_failed(
                        queue,
                        job.id,
                        error,
                        retry=retry,
                        delay_seconds=delay,
                        claim_token=getattr(job, "claim_token", None),
                    )
                    if updated is not None:
                        if updated.status == JobStatus.PENDING:
                            stats["retried"] += 1
                        else:
                            stats["failed"] += 1
                    elif retry:
                        stats["retried"] += 1
                    else:
                        stats["failed"] += 1
                else:
                    completed = _queue_mark_done(queue, job, _normalize_result(result))
                    completed_status = getattr(completed, "status", None)
                    # A handler that returns a failure result is retried/dead
                    # by the queue, never counted as a success.
                    if completed_status == JobStatus.PENDING:
                        stats["retried"] += 1
                    elif completed_status == JobStatus.DEAD:
                        stats["failed"] += 1
                    else:
                        stats["succeeded"] += 1
        if once:
            break
        if max_jobs is not None and stats["processed"] >= int(max_jobs):
            break
    return stats


class _JobWorkerThread(threading.Thread):
    """Daemon worker thread with an exposed stop event and last-run stats."""

    def __init__(self, queue: Any, handlers: dict[str, Callable[[Job], Any]], **kwargs: Any):
        super().__init__(daemon=True, name="spms-job-worker")
        external_stop = kwargs.pop("stop_event", None)
        self._queue = queue
        self._handlers = handlers
        self._kwargs = kwargs
        self.stop_event = external_stop if external_stop is not None else threading.Event()
        self.stats: dict[str, int] | None = None
        self.error: BaseException | None = None

    def run(self) -> None:  # noqa: D102 - threading entry point
        try:
            self.stats = run_job_worker(
                self._queue, self._handlers, stop_event=self.stop_event, **self._kwargs
            )
        except BaseException as exc:  # surfaced via .error for callers/tests
            self.error = exc

    def stop(self) -> None:
        self.stop_event.set()


def start_job_worker_thread(
    queue: Any, handlers: dict[str, Callable[[Job], Any]], **kwargs: Any
) -> threading.Thread:
    """Start run_job_worker() on a daemon thread and return the thread.

    Extra kwargs are forwarded to run_job_worker (once is not meaningful here
    and is ignored by the loop semantics if passed). Stop the worker via
    ``thread.stop()`` or by setting ``thread.stop_event``.

    Production entry points should call :func:`start_default_job_worker`
    instead: it adds the process-wide single-instance guard.
    """
    thread = _JobWorkerThread(queue, handlers, **kwargs)
    thread.start()
    return thread


# Process-wide worker guard (P4-1): app factories run many times per process
# (every test that builds an app, every create_app call), so starting a worker
# must be idempotent. Only one worker thread is ever alive at a time.
_shared_worker_lock = threading.Lock()
_shared_worker_thread: threading.Thread | None = None


def start_default_job_worker(
    *,
    queue: Any | None = None,
    handlers: dict[str, Callable[[Job], Any]] | None = None,
    **kwargs: Any,
) -> threading.Thread | None:
    """Start the shared daemon job worker at most once per process.

    Returns the started thread, or ``None`` when a worker is already running.
    ``queue`` defaults to the process-default queue and ``handlers`` to
    :func:`default_job_handlers`. Extra kwargs are forwarded to
    ``run_job_worker``.
    """
    global _shared_worker_thread
    with _shared_worker_lock:
        if _shared_worker_thread is not None and _shared_worker_thread.is_alive():
            return None
        thread = start_job_worker_thread(
            queue if queue is not None else get_default_job_queue(),
            dict(handlers) if handlers is not None else default_job_handlers(),
            **kwargs,
        )
        _shared_worker_thread = thread
        return thread


def stop_default_job_worker(*, timeout: float = 2.0) -> bool:
    """Stop the shared worker started by :func:`start_default_job_worker`.

    Returns True when a thread was signalled. Idempotent; a later
    ``start_default_job_worker`` call may start a fresh worker.
    """
    global _shared_worker_thread
    with _shared_worker_lock:
        thread = _shared_worker_thread
        _shared_worker_thread = None
    if thread is None:
        return False
    stop = getattr(thread, "stop", None)
    if callable(stop):
        stop()
    else:
        stop_event = getattr(thread, "stop_event", None)
        if stop_event is not None:
            stop_event.set()
    if thread is not threading.current_thread():
        thread.join(timeout=max(float(timeout or 0), 0.0))
    return True


# ── Usage-counter reconciliation (Phase 3.6) ──────────────────────────────
# Row-count resources below are exactly the ones entitlements.check_limit()
# resolves via entitlements.usage_snapshot() live COUNTs. Reconciliation
# materializes those true counts into saas_usage_counters (period_key='')
# grouped by tenant, repairing counters that drifted/corrupted.
#
# NOT recomputed (authoritative/event-sourced, left untouched):
# - assistant_requests: incremented event-by-event in
#   assistant/runtime.py; the counter itself is the record (no per-request
#   source table to recount from). usage_snapshot() SUMs it.
# - storage_mb / uploads: plan limits with no countable source table here.
# - payments: no corresponding plan-limit resource in entitlements.

_ROW_COUNT_RESOURCES: tuple[tuple[str, str, str], ...] = (
    # (resource, source table, extra WHERE clause or "")
    ("rooms", "rooms", ""),
    ("users", "users", ""),
    ("guests", "guests", ""),
    ("reservations", "reservations", ""),
    ("inventory_items", "inventory", ""),
    ("pos_items", "inventory", "active = 1"),  # mirrors usage_snapshot()
)

_EVENT_SOURCED_RESOURCES: tuple[str, ...] = ("assistant_requests", "storage_mb", "uploads", "payments")


def reconcile_usage_counters(
    conn_provider: Callable[[], Any] | None = None, *, tenant_key: str | None = None
) -> dict[str, Any]:
    """Recompute row-count usage counters in saas_usage_counters from source tables.

    For each row-count resource (see _ROW_COUNT_RESOURCES), counts source rows
    per tenant (source ``tenant_id`` column when present, else the literal
    'local-default'; note counters written by the assistant runtime use
    tenant_key 'local' for the event-sourced assistant_requests resource,
    which is never touched here). Tenants present only in existing counters
    are reconciled to 0 when their source count is 0. Rows are upserted at
    period_key='' (the period the assistant counter writer uses).

    ``tenant_key`` optionally restricts reconciliation to a single tenant.

    Returns a summary dict: {"resources": {resource: {"source_table": ...,
    "tenants": {tenant_key: {"previous": int|None, "current": int}}}},
    "recomputed": [...], "authoritative_event": [...], "skipped": {resource:
    reason}, "tenant_key": ..., "updated_rows": int, "corrected_rows": int}.
    Resources whose source table is missing are skipped (counters preserved),
    never zeroed.
    """
    if conn_provider is not None:
        conn = conn_provider()
    else:
        from . import db as _db  # lazy, mirrors SQLiteJobQueue

        conn = _db.connect()
    try:
        from . import db as _db

        lock = _db._lock
    except Exception:
        lock = threading.RLock()

    summary: dict[str, Any] = {
        "resources": {},
        "recomputed": [],
        "authoritative_event": list(_EVENT_SOURCED_RESOURCES),
        "skipped": {},
        "tenant_key": tenant_key,
        "updated_rows": 0,
        "corrected_rows": 0,
    }

    def _table_exists(name: str) -> bool:
        try:
            return bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
                ).fetchone()
            )
        except Exception:
            return False

    def _columns(name: str) -> set[str]:
        try:
            # name is an internal table constant; PRAGMA cannot take bind parameters.
            return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
        except Exception:
            return set()

    with lock:
        if not _table_exists("saas_usage_counters"):
            summary["skipped"]["saas_usage_counters"] = "table missing"
            return summary
        for resource, table, extra_where in _ROW_COUNT_RESOURCES:
            try:
                if not _table_exists(table):
                    summary["skipped"][resource] = f"source table missing: {table}"
                    continue
                has_tenant = "tenant_id" in _columns(table)
                tenant_expr = "COALESCE(tenant_id, 'local-default')" if has_tenant else "'local-default'"
                conds: list[str] = []
                params: list[Any] = []
                if extra_where:
                    conds.append(f"({extra_where})")  # internal constant, never user input
                if tenant_key is not None:
                    if has_tenant:
                        conds.append("COALESCE(tenant_id, 'local-default')=?")
                    else:
                        conds.append("'local-default'=?")
                    params.append(str(tenant_key))
                where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
                # table name is an internal constant from _ROW_COUNT_RESOURCES.
                count_sql = f'SELECT {tenant_expr} AS tk, COUNT(*) FROM "{table}"{where_sql} GROUP BY tk'
                true_counts = {str(row[0]): int(row[1]) for row in conn.execute(count_sql, params).fetchall()}

                if tenant_key is not None:
                    counter_tenants = [str(tenant_key)]
                else:
                    counter_tenants = [
                        str(row[0])
                        for row in conn.execute(
                            "SELECT DISTINCT tenant_key FROM saas_usage_counters WHERE resource=?",
                            (resource,),
                        ).fetchall()
                    ]
                tenant_results: dict[str, dict[str, Any]] = {}
                for tk in sorted(set(true_counts) | set(counter_tenants)):
                    current = int(true_counts.get(tk, 0))
                    prev_row = conn.execute(
                        "SELECT count_value FROM saas_usage_counters"
                        " WHERE tenant_key=? AND resource=? AND period_key=''",
                        (tk, resource),
                    ).fetchone()
                    previous = int(prev_row[0]) if prev_row is not None else None
                    conn.execute(
                        """INSERT INTO saas_usage_counters
                           (tenant_key, resource, count_value, period_key, updated_at)
                           VALUES (?, ?, ?, '', datetime('now','localtime'))
                           ON CONFLICT(tenant_key, resource, period_key) DO UPDATE SET
                             count_value=excluded.count_value,
                             updated_at=datetime('now','localtime')""",
                        (tk, resource, current),
                    )
                    tenant_results[tk] = {"previous": previous, "current": current}
                    summary["updated_rows"] += 1
                    if previous != current:
                        summary["corrected_rows"] += 1
                summary["resources"][resource] = {"source_table": table, "tenants": tenant_results}
                summary["recomputed"].append(resource)
            except Exception as exc:
                summary["skipped"][resource] = f"{type(exc).__name__}: {exc}"
        if not getattr(conn, "in_transaction", False):
            conn.commit()
    return summary


def default_job_handlers() -> dict[str, Callable[[Job], Any]]:
    """Handlers for the built-in maintenance job types.

    - ``usage.reconcile``: recompute materialized usage counters.
    - ``backup.create``: verified database backup (payload ``backup_to`` optional).
    """

    def _usage_reconcile(job: Job) -> dict[str, Any]:
        # Counters are materialized per tenant DB; a single global job must
        # iterate tenants (mirroring commission billing) or non-default
        # tenants' counters are never reconciled.
        from . import tenant as _tenant

        keys: list[str] = []
        try:
            for row in _tenant.list_tenants(status="active") or []:
                key = row.get("tenant_key") or row.get("tenant_id") or row.get("key")
                if key:
                    keys.append(str(key))
        except Exception:
            keys = []
        if not keys:
            try:
                keys = [str(_tenant.get_current_tenant_id() or _tenant.DEFAULT_TENANT_ID)]
            except Exception:
                keys = [_tenant.DEFAULT_TENANT_ID]
        if len(keys) == 1:
            with _tenant.tenant_context(keys[0]):
                return reconcile_usage_counters()
        per_tenant: dict[str, Any] = {}
        for key in keys:
            try:
                with _tenant.tenant_context(key):
                    per_tenant[key] = reconcile_usage_counters()
            except Exception:
                continue
        return {"per_tenant": per_tenant}

    def _backup_create(job: Job) -> dict[str, Any]:
        from . import doctor

        payload = dict(job.payload or {})
        result = doctor.create_backup(payload.get("backup_to") or None)
        rules = payload.get("lifecycle_rules")
        if rules:
            try:
                from . import storage as _storage

                apply_lifecycle = getattr(_storage.get_storage(), "apply_lifecycle_policy", None)
                if callable(apply_lifecycle):
                    result["lifecycle"] = apply_lifecycle(rules)
            except Exception as exc:  # lifecycle is best-effort; backup already succeeded
                result["lifecycle_error"] = str(exc)
        return result

    def _email_send(job: Job) -> dict[str, Any]:
        from . import emailer

        payload = dict(job.payload or {})
        result = emailer.send_email(
            str(payload.get("to") or ""),
            str(payload.get("subject") or ""),
            str(payload.get("text") or ""),
            payload.get("html"),
        )
        # A handler returning normally is treated as success by the worker:
        # raise for real send failures so the job is retried, but keep the
        # benign no-ops (no SMTP configured, no recipient) successful.
        if not result.get("sent") and result.get("reason") not in ("not_configured", "missing_recipient"):
            raise RuntimeError(f"email send failed: {result.get('reason')}: {result.get('error', '')}")
        return result

    def _abandoned_orders(job: Job) -> dict[str, Any]:
        from . import emailer
        from .services import web_orders

        payload = dict(job.payload or {})
        hours = int(payload.get("older_than_hours") or 24)
        sent = []
        for order in web_orders.list_abandoned_orders(hours):
            result = emailer.notify_order(order, event="abandoned")
            if result.get("sent"):
                web_orders.mark_order_notified(int(order["id"]), "abandoned")
                sent.append(order["id"])
        return {"notified": sent, "checked_hours": hours}

    def _paymob_configured() -> bool:
        try:
            import os

            from . import paymob as _paymob

            key = ""
            try:
                key = str(_paymob._api_key() or "").strip()
            except Exception:
                key = ""
            if not key:
                key = str(os.environ.get(getattr(_paymob, "PAYMOB_API_KEY_ENV", "PAYMOB_API_KEY"), "") or "").strip()
            return bool(key)
        except Exception:
            import os

            return bool(str(os.environ.get("PAYMOB_API_KEY", "") or "").strip())

    # Plans that carry the Paymob commission bundle. Tenants without an explicit
    # plan (local installs / tests) are treated as eligible so the job is useful
    # out of the box; explicitly higher-tier plans are skipped.
    _BASIC_TENANT_PLANS = {"", "basic", "local_free", "starter", "demo", "free", "trial", "basic (commission)"}

    def _commission_monthly_billing(job: Job) -> list[Any]:
        from datetime import datetime, timezone

        from . import tenant as _tenant
        from .services import commission as _commission

        if not _paymob_configured():
            return []

        payload = dict(getattr(job, "payload", None) or {})
        period = payload.get("period")
        if not period:
            period = datetime.now(timezone.utc).strftime("%Y-%m")

        tenants: list[dict[str, Any]] = []
        try:
            tenants = list(_tenant.list_tenants(status="active") or [])
        except Exception:
            tenants = []
        if not tenants:
            try:
                tenants = [{"tenant_key": _tenant.get_current_tenant_id(), "plan_name": ""}]
            except Exception:
                tenants = [{"tenant_key": "local-default", "plan_name": ""}]

        generated: list[Any] = []
        for row in tenants:
            key = row.get("tenant_key") or row.get("tenant_id") or row.get("key")
            if not key:
                continue
            key = str(key)
            plan = str(row.get("plan_name") or "").strip().lower()
            if plan and plan not in _BASIC_TENANT_PLANS:
                continue
            try:
                with _tenant.tenant_context(key):
                    inv = _commission.generate_commission_invoice(key, period)
                generated.append(inv)
            except Exception:
                continue
        return generated

    def _process_pending_payouts(job: Job) -> list[Any]:
        from . import tenant as _tenant
        from .services import payouts as _payouts

        if not _paymob_configured():
            return []
        # Payouts live in each tenant's DB; iterate tenants (like commission
        # billing) instead of processing only the ambient/default DB.
        keys: list[str] = []
        try:
            for row in _tenant.list_tenants(status="active") or []:
                key = row.get("tenant_key") or row.get("tenant_id") or row.get("key")
                if key:
                    keys.append(str(key))
        except Exception:
            keys = []
        if not keys:
            try:
                keys = [str(_tenant.get_current_tenant_id() or _tenant.DEFAULT_TENANT_ID)]
            except Exception:
                keys = [_tenant.DEFAULT_TENANT_ID]
        results: list[Any] = []
        for key in keys:
            try:
                with _tenant.tenant_context(key):
                    results.extend(_payouts.process_pending_payouts())
            except Exception:
                continue
        return results

    handlers = {
        "usage.reconcile": _usage_reconcile,
        "backup.create": _backup_create,
        "email.send": _email_send,
        "orders.abandoned_reminder": _abandoned_orders,
        "commission.monthly_billing": _commission_monthly_billing,
        "commission.generate_commission_invoice": _commission_monthly_billing,
        "commission.billing": _commission_monthly_billing,
        "paymob.commission_billing": _commission_monthly_billing,
        "paymob.monthly_commission": _commission_monthly_billing,
        "payouts.process_pending": _process_pending_payouts,
        "payouts.process_pending_payouts": _process_pending_payouts,
        "paymob.process_payouts": _process_pending_payouts,
        "paymob.process_pending_payouts": _process_pending_payouts,
    }
    return handlers


def enqueue_nightly_maintenance(
    queue: JobQueue, *, day: str | None = None, backup_to: str | None = None
) -> list[Job]:
    """Idempotently enqueue the nightly maintenance jobs for one day.

    Running this from a cron/systemd timer (or any scheduler) is safe to
    repeat: the per-day idempotency keys prevent duplicate work.
    """
    day_key = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload: dict[str, Any] = {"backup_to": backup_to} if backup_to else {}
    return [
        queue.enqueue("usage.reconcile", {}, idempotency_key=f"usage.reconcile:{day_key}"),
        queue.enqueue("backup.create", payload, idempotency_key=f"backup.create:{day_key}"),
        queue.enqueue(
            "orders.abandoned_reminder",
            {},
            idempotency_key=f"orders.abandoned_reminder:{day_key}",
        ),
    ]


def enqueue_paymob_maintenance(
    queue: JobQueue, *, day: str | None = None, period: str | None = None
) -> list[Job]:
    """Idempotently enqueue the Paymob commission + payout jobs for one day.

    Safe to repeat: per-day idempotency keys prevent duplicate work. The
    handlers themselves are no-ops when ``PAYMOB_API_KEY`` is unset.
    """
    day_key = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload: dict[str, Any] = {}
    if period:
        payload["period"] = period
    return [
        queue.enqueue(
            "commission.monthly_billing",
            dict(payload),
            idempotency_key=f"commission.monthly_billing:{day_key}",
        ),
        queue.enqueue(
            "payouts.process_pending",
            {},
            idempotency_key=f"payouts.process_pending:{day_key}",
        ),
    ]


__all__ = [
    "Job",
    "JobStatus",
    "JobQueue",
    "InMemoryJobQueue",
    "SQLiteJobQueue",
    "CloudflareQueueAdapter",
    "CloudflareWorkflowsAdapter",
    "get_default_job_queue",
    "set_default_job_queue",
    "reset_default_job_queue_for_tests",
    "run_job_worker",
    "start_job_worker_thread",
    "start_default_job_worker",
    "stop_default_job_worker",
    "reconcile_usage_counters",
    "default_job_handlers",
    "enqueue_nightly_maintenance",
    "enqueue_paymob_maintenance",
]
