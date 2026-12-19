# P1 Deep Dive — Data Integrity / Data Loss (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P1 (execute after P0)
**Status:** Proposed
**Labels:** `enhancement`, `data-integrity`, `p1`

---

## 1. Summary

P1 covers data-loss and data-integrity risks: migrations that silently advance `user_version` on partial schema, missing pre-migration snapshots, unsafe demo reset, backups that can clobber the live DB, seed-import deleting operational tables, tenant-provisioning false positives, connection fd leaks, non-unique idempotency indexes, and default roles missing on fresh DBs.

**Acceptance criteria (from #152):**
- Migrations can never advance `user_version` on partial schema; a pre-migration snapshot exists.
- Stock batches can never go negative from rounding; reversing a ledger ref is idempotent. *(stock rounding also in P2)*

---

## 2. All P1 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P1-1 | Migration steps swallow exceptions (`logger.debug`) then `migrate()` advances `user_version` anyway. DB can be permanently marked up-to-date with missing tables/columns. | Critical | `src/app_core/db.py:2150-2169`, `:2285-2318` |
| P1-2 | `pre_migration_snapshot` exists in doctor but is only called from tests; `db.migrate()` never takes one. | High | `src/app_core/doctor.py:527-558`, `src/app_core/db.py` |
| P1-3 | Demo reset `os.replace`s the live DB after closing only this process's connection; no WAL checkpoint, no `-wal`/`-shm` cleanup, no fsync. Stale WAL replay can corrupt/mix data. | Critical | `src/app_core/demo.py:142-168` |
| P1-4 | `create_backup` never verifies `dst != src`; `VACUUM INTO` fallback can replace the live DB while app connections hold the old inode. | Critical | `src/app_core/doctor.py:465-486`, `:313-344` |
| P1-5 | Seed-config import deletes `inventory_logs` and `inventory_batches` as "master data"; operational-data guard ignores them. | High | `src/app_core/services/_monolith.py:10328-10335` |
| P1-6 | `effective_db_path` treats "parent dir exists" as "tenant provisioned". | High | `src/app_core/db.py:95-96` |
| P1-7 | Per-thread SQLite connections are never evicted → fd leak until restart. | Medium | `src/app_core/db.py:44-45,147-178` |
| P1-8 | Payments idempotency index is non-unique (unlike `saas_jobs`/`assistant_action_executions`). | Medium | `src/app_core/db.py:857` |
| P1-9 | Default roles seeded only in `_migrate_to_17` (upgrade-only); fresh DBs have none. | High | `src/app_core/db.py:1619-1645,2297-2314` |

---

## 3. Implementation plan

### P1-1 — Atomic migrations: never advance `user_version` on partial schema
**Files:** `src/app_core/db.py:2150-2169, :2285-2318`

Changes:
1. In each `_migrate_to_X()` step, replace exception-swallowing (`logger.debug`) with `raise` so any failure aborts the step.
2. Restructure `migrate()` so each step is its own transaction: `BEGIN IMMEDIATE` → run step → `PRAGMA user_version = target` → record migration meta → `COMMIT`. On exception: `ROLLBACK` and re-raise; do **not** advance `user_version`.
3. For fresh install (`version == 0`): run `_SCHEMA` inside `BEGIN IMMEDIATE`, then steps, then set `user_version` once, then `COMMIT`. On failure → `ROLLBACK` everything (all-or-nothing).
4. Remove `try/pass` tolerance so startup failures are surfaced.

Verification:
- Test: simulate a failing step mid-chain → earlier steps rolled back, `user_version` unchanged, retry succeeds.
- Test: fresh install with failure after `_SCHEMA` → nothing committed.
- Test: `user_version == target` only after each step commits.

Definition of done: every migration step is atomic (DDL + version bump in one transaction); startup failures surface; interrupted upgrade is retry-safe.

### P1-2 — Pre-migration snapshot before every `db.migrate()`
**Files:** `src/app_core/doctor.py:527-558`, `src/app_core/db.py`

Changes:
1. Call `pre_migration_snapshot()` at the start of `db.migrate()` (not only from tests).
2. Snapshot should copy the DB file (or schema + data) to a timestamped backup location before any DDL runs.
3. If snapshot fails, abort migration rather than proceeding blind.

Verification:
- Test: `migrate()` creates a pre-migration snapshot file before DDL.
- Test: migration aborts if snapshot cannot be created.

Definition of done: a pre-migration snapshot exists for every migration run.

### P1-3 — Safe demo reset (WAL checkpoint, fsync, cleanup)
**Files:** `src/app_core/demo.py:142-168`

Changes:
1. Before `os.replace`, checkpoint the WAL (`PRAGMA wal_checkpoint(TRUNCATE)`), close all connections in the process, remove `-wal`/`-shm` sidecar files.
2. `fsync` the target file and the directory after replace.
3. Coordinate with other processes/connections to avoid stale WAL replay.

Verification:
- Test: demo reset leaves no orphan `-wal`/`-shm` files.
- Test: post-reset DB is consistent and matches the seed.

Definition of done: demo reset cannot corrupt/mix data via stale WAL.

### P1-4 — Backup never clobbers live DB; verify `dst != src`
**Files:** `src/app_core/doctor.py:465-486, :313-344`

Changes:
1. In `create_backup`, explicitly verify `dst != src` (resolve realpaths, compare inodes/paths); raise if equal.
2. Remove/guard the `VACUUM INTO` fallback that can replace the live DB while connections hold the old inode. If used, ensure it writes to a temp path then atomically renames, and no active connections hold the source.
3. Verify backup integrity after creation (e.g., `PRAGMA integrity_check` on the copy).

Verification:
- Test: `create_backup(dst=src)` raises.
- Test: backup file passes `integrity_check`.
- Test: backup does not replace live DB inode while connections active.

Definition of done: backups cannot overwrite the source; every backup is verified.

### P1-5 — Seed import must not delete operational tables
**Files:** `src/app_core/services/_monolith.py:10328-10335`

Changes:
1. Remove `inventory_logs` and `inventory_batches` from the "master data delete" list in seed-config import.
2. Ensure the operational-data guard protects these tables (they are operational, not master).
3. Add a regression test asserting seed import preserves `inventory_logs`/`inventory_batches`.

Verification:
- Test: after seed import, `inventory_logs` and `inventory_batches` rows still exist.

Definition of done: seed-config import never deletes operational tables.

### P1-6 — Tenant provisioning: don't treat "parent dir exists" as provisioned
**Files:** `src/app_core/db.py:95-96`

Changes:
1. In `effective_db_path()`, require an actual tenant DB file (and registry row) to consider a tenant provisioned, not just the parent directory existing.
2. If the tenant DB file is missing, treat as unprovisioned (raise or fall back per strict mode — see P0-3/P3).

Verification:
- Test: directory exists but no DB file → tenant considered unprovisioned.

Definition of done: no false-positive tenant provisioning.

### P1-7 — Evict idle SQLite connections to prevent fd leak
**Files:** `src/app_core/db.py:44-45,147-178`

Changes:
1. Track per-thread connection last-used time.
2. Add a periodic eviction (or evict-on-idle-timeout) that closes connections idle beyond a TTL.
3. Ensure connections are closed on thread teardown / request end.

Verification:
- Test: idle connections are closed after TTL; fd count does not grow unboundedly.

Definition of done: no fd leak from per-thread SQLite connections.

### P1-8 — Unique payments idempotency index
**Files:** `src/app_core/db.py:857`

Changes:
1. Make the payments idempotency index unique (matching `saas_jobs`/`assistant_action_executions`).
2. Backfill/deduplicate existing rows if needed before applying uniqueness.

Verification:
- Test: index is unique; duplicate idempotency keys rejected.

Definition of done: payments idempotency index is unique.

### P1-9 — Default roles seeded on fresh DBs, not only upgrades
**Files:** `src/app_core/db.py:1619-1645,2297-2314`

Changes:
1. Move default-role seeding out of `_migrate_to_17` into the fresh-install `_SCHEMA` path (or a step that runs on version 0).
2. Ensure fresh DBs get the same default roles as upgraded DBs.

Verification:
- Test: fresh DB contains default roles after initialization.

Definition of done: fresh and upgraded DBs both have default roles.

---

## 4. Verification / exit criteria for P1

| Criterion | How to verify |
|-----------|---------------|
| Migrations never advance `user_version` on partial schema | P1-1: failing step rolls back; version unchanged |
| Pre-migration snapshot exists | P1-2: snapshot created before DDL; aborts if snapshot fails |
| Demo reset is safe | P1-3: WAL checkpointed, fsynced, no orphan sidecars |
| Backup never clobbers live DB | P1-4: `dst != src` enforced; backup integrity-checked |
| Seed import preserves operational tables | P1-5: `inventory_logs`/`inventory_batches` survive seed |
| No false-positive tenant provisioning | P1-6: missing DB file = unprovisioned |
| No fd leak | P1-7: idle connections evicted |
| Unique payments idempotency index | P1-8: duplicate keys rejected |
| Default roles on fresh DB | P1-9: fresh DB has default roles |

**Suggested test file:** `tests/test_p1_data_integrity.py` (plus additions to `tests/test_migrations.py`).

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `data-integrity`, `p1`
5. Reference it back in #152 under the P1 section
