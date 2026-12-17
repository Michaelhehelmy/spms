# ADR-003: Storage and backup strategy (local + optional R2/Litestream)

- Status: Accepted
- Date: 2026-12-17
- Issue: #150 (Phase 7 docs)

## Context

Runtime state lives under `PM_DATA_DIR` (`paths.DATA_DIR`): the SQLite DB
(`property_manager.db`, WAL mode), `exports/`, and `invoices/` — per tenant
under `tenants/<slug>/` (ADR-001). The server runs single-process
(`--workers 1`; writers serialized in-process), so SQLite/WAL is adequate
and file-level operations are safe when the app is stopped. Backups must
never delete or move runtime data, and operators need a verify-before-restore
discipline: corruption discovered *during* a restore is data loss.

`src/app_core/doctor.py` provides the primitives:
`create_backup()` (SQLite online backup API, file-copy fallback, verified
after creation), `verify_backup_file()` (read-only integrity/schema check),
and `restore_precheck()` (read-only; restore itself is a documented manual
copy — there is intentionally no in-app `restore()` that overwrites the
live DB). `tests/test_restore_drill.py` drills backup → corrupt-copy
rejection → mutate → manual restore → integrity/row-count match, including
the WAL case (uncheckpointed committed writes are captured by the online
backup API).

## Decision

**Local-first storage, verified backups, manual restore, optional
off-host replication.**

1. **Primary storage is local disk** under `PM_DATA_DIR` (SQLite WAL,
   `busy_timeout`, foreign keys on — enforced in `db._apply_pragmas`).
   `SPMS_STORAGE_BACKEND=local` is the default; object storage is for
   artifacts/backups, not a live multi-writer DB.
2. **Backups are created with `doctor.create_backup()`**
   (`python -m app_core.doctor --backup [--backup-to <path>]`), which uses
   the SQLite backup API so a consistent snapshot is taken even with WAL
   frames uncheckpointed, then verifies the copy. Prefer running with the
   app stopped when feasible; never copy only the `.db` file out from
   under a running WAL writer as the *sole* backup method.
3. **Restore is manual and verified** (doctor guidance steps): stop the
   app, take a safety backup of current data, run
   `scripts/backup_runtime.py --restore-precheck <backup.db>`, copy the
   verified file over the target DB path (dropping stale `-wal`/`-shm`
   sidecars), restart (`--workers 1`), and confirm with
   `python -m app_core.doctor --json`. `exports/` and `invoices/` are
   preserved alongside the DB — a DB-only restore that deletes them is an
   operator error this procedure exists to prevent.
4. **Off-host copies are optional but recommended**: replicate verified
   backup files (and, where used, exports) to R2
   (`SPMS_STORAGE_BACKEND=r2`, `SPMS_R2_*`) or stream the SQLite WAL with
   Litestream to compatible object storage. Keep several generations
   (daily + weekly) per a retention policy (e.g.
   `PM_BACKUP_RETENTION_DAYS=30` as a scheduler hint) and prune old
   generations only after newer ones verify.
5. **Per-tenant files backup independently** (ADR-001): a restore targets
   exactly one tenant's file; the control (default) DB is backed up too
   since it holds the tenant registry.

## Consequences

- Recovery is a boring, rehearsed file operation with a verification gate;
  a corrupt candidate backup is rejected *before* it can replace live data
  (drill-tested).
- No code path in the app overwrites the live DB, so a web bug/compromised
  session cannot destroy the primary store via the restore feature.
- WAL mode is safe for backup correctness (online API) but operators must
  treat `-wal`/`-shm` as part of the live dataset during manual moves:
  copy the whole data dir (or stop the app), and clear sidecars on restore.
- Local-first means host loss = data loss unless off-host replication (4)
  is enabled; the env template (`.env.production.example`) defaults R2 to
  off and documents turning it on.
- Backup cadence/retention is an operator/scheduler responsibility; the
  app surfaces recency warnings via `doctor` (stale/missing backup config
  issues) rather than silently assuming someone else's schedule.

## Alternatives considered

- **In-app one-click restore (overwrite live DB from UI/API).** Rejected:
  replacing the DB under a running single-process server invites WAL
  sidecar corruption and removes the human verification step; the manual
  procedure is short and drill-tested.
- **Plain file copy of `property_manager.db` as the backup mechanism.**
  Rejected as primary: misses uncheckpointed WAL frames and can capture a
  torn state mid-write. Retained only as `create_backup`'s fallback.
- **Postgres/object-storage-primary from the start.** Deferred: the
  single-worker SQLite deployment is operationally simpler and sufficient
  at current scale; `SPMS_POSTGRES_URL` tooling remains dry-run. Revisit
  under multi-process scale-out (see ADR-001/002).
- **Litestream/R2 as the only backup.** Rejected as sole mechanism: needs
  credentials/network and a restorable verified snapshot discipline on top;
  local verified backups remain the baseline every install gets for free.
