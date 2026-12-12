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
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator, Protocol, runtime_checkable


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

    def mark_done(self, job_id: str, result: dict[str, Any] | None = None) -> Job | None: ...

    def mark_failed(self, job_id: str, error: str = "", *, retry: bool = True) -> Job | None: ...

    def get_status(self, job_id: str) -> Job | None: ...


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
            for jid in self._order:
                job = self._jobs.get(jid)
                if job is None or job.status != JobStatus.PENDING:
                    continue
                if tenant_filter is not None and job.tenant_id != tenant_filter:
                    continue
                job.status = JobStatus.RUNNING
                job.attempts = int(job.attempts) + 1
                now = _utc_now_iso()
                job.updated_at = now
                job.started_at = now
                return self._clone(job)
            return None

    def mark_done(self, job_id: str, result: dict[str, Any] | None = None) -> Job | None:
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                return None
            now = _utc_now_iso()
            job.status = JobStatus.DONE
            job.result = dict(result or {})
            job.last_error = ""
            job.updated_at = now
            job.finished_at = now
            return self._clone(job)

    def mark_failed(self, job_id: str, error: str = "", *, retry: bool = True) -> Job | None:
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                return None
            now = _utc_now_iso()
            job.last_error = str(error or "")
            job.updated_at = now
            can_retry = bool(retry) and int(job.attempts) < int(job.max_attempts)
            if can_retry:
                job.status = JobStatus.PENDING  # requeue
                job.finished_at = None
            else:
                job.status = JobStatus.DEAD
                job.finished_at = now
            return self._clone(job)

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
        )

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
            if tenant_id is None:
                row = conn.execute(
                    "SELECT * FROM saas_jobs WHERE status=? ORDER BY created_at ASC, rowid ASC LIMIT 1",
                    (JobStatus.PENDING,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM saas_jobs WHERE status=? AND tenant_id=? ORDER BY created_at ASC, rowid ASC LIMIT 1",
                    (JobStatus.PENDING, str(tenant_id)),
                ).fetchone()
            if not row:
                return None
            job = self._row_to_job(row)
            now = _utc_now_iso()
            attempts = int(job.attempts) + 1
            conn.execute(
                "UPDATE saas_jobs SET status=?, attempts=?, started_at=?, updated_at=? WHERE id=? AND status=?",
                (JobStatus.RUNNING, attempts, now, now, job.id, JobStatus.PENDING),
            )
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            updated = self._get(conn, job.id)
            return updated

    def mark_done(self, job_id: str, result: dict[str, Any] | None = None) -> Job | None:
        conn = self._connect()
        lock = self._lock()
        with lock:
            job = self._get(conn, str(job_id))
            if job is None:
                return None
            now = _utc_now_iso()
            conn.execute(
                "UPDATE saas_jobs SET status=?, result_json=?, last_error='', updated_at=?, finished_at=? WHERE id=?",
                (JobStatus.DONE, _json_dumps(dict(result or {})), now, now, job.id),
            )
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            return self._get(conn, job.id)

    def mark_failed(self, job_id: str, error: str = "", *, retry: bool = True) -> Job | None:
        conn = self._connect()
        lock = self._lock()
        with lock:
            job = self._get(conn, str(job_id))
            if job is None:
                return None
            now = _utc_now_iso()
            can_retry = bool(retry) and int(job.attempts) < int(job.max_attempts)
            if can_retry:
                conn.execute(
                    "UPDATE saas_jobs SET status=?, last_error=?, updated_at=?, finished_at=NULL WHERE id=?",
                    (JobStatus.PENDING, str(error or ""), now, job.id),
                )
            else:
                conn.execute(
                    "UPDATE saas_jobs SET status=?, last_error=?, updated_at=?, finished_at=? WHERE id=?",
                    (JobStatus.DEAD, str(error or ""), now, now, job.id),
                )
            if not getattr(conn, "in_transaction", False):
                conn.commit()
            return self._get(conn, job.id)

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
]
