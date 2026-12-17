# ADR-001: File-per-tenant tenancy

- Status: Accepted
- Date: 2026-12-17
- Issue: #150 (Phase 7 docs)

## Context

SPMS serves the local-default property plus provisioned hosted tenants
(`sunny`, …). The schema evolved with additive `tenant_id` columns
(`_migrate_to_26`/`_migrate_to_27` in `src/app_core/db.py`), which invites a
shared-database design: one SQLite file, every row tagged with `tenant_id`,
every query filtered by tenant. The deployed architecture instead routes at
the connection layer: `db.effective_db_path()` resolves the current tenant
(`app_core.tenant`, contextvar/Host-header/env) to
`<DATA_DIR>/tenants/<slug>/property_manager.db` for non-default tenants and
to `<DATA_DIR>/property_manager.db` (`DB_PATH`) for `local-default`.
`tests/test_tenant_routing.py` and `tests/e2e/test_tenant_routing_register.py`
pin this behaviour (per-tenant settings/reservations isolation, 404 for
unprovisioned hosts, reserved-slug rejection).

Constraints: single-process server (`--workers 1`, writers serialized by
`db.transaction()`'s process-wide lock), SQLite/WAL storage, and a
registration/provisioning flow (`saas_tenants` control rows in the default
DB; `tenant.provision_tenant_data` creates the tenant dir + DB).

## Decision

**The isolation unit is a file, not a row filter.** Each provisioned tenant
gets its own SQLite database file (plus its own `exports/`/`invoices/`)
under `<DATA_DIR>/tenants/<slug>/`. The default tenant keeps the legacy
file at `<DATA_DIR>/property_manager.db` and doubles as the control DB
holding the tenant registry. Routing happens in `effective_db_path()`
before any connection is opened; per-thread connections are keyed by
`(thread, path)` so a worker thread can never reuse another tenant's
connection. Unprovisioned tenant keys fall back to the default file in the
legacy/scaffold path, but Host routing 404s unprovisioned tenants at the
web edge — provisioning is what makes a hostname real.

The additive `tenant_id` columns are retained as defence-in-depth
(audit/job scoping, `saas_jobs.tenant_id` capture) and migration history,
not as the primary isolation boundary.

## Consequences

- Tenant isolation does not depend on every query remembering a
  `tenant_id` predicate; a missed filter cannot leak another camp's rows
  because the other camp's file is never opened.
- Backup/restore and data-export are per-file operations: one tenant can
  be backed up, migrated, or (subject to policy) removed without touching
  others. The control DB must still be backed up — it holds the registry.
- Cost: N files to migrate/backup (mitigated by idempotent, checkpointed
  `migrate()` and `doctor.create_backup`); no cross-tenant joins or shared
  reporting queries (each tenant reports on itself); storage overhead per
  tenant is a small empty schema.
- Connection cache keys on the effective path, so multi-tenant load opens
  several WAL files — acceptable under `--workers 1` at current scale;
  scaling beyond one process would require revisiting this (see ADR-003).
- Slugs are validated (`safe_tenant_slug`, reserved list) because the slug
  becomes a path component; traversal slugs can never escape `tenants/`.

## Alternatives considered

- **Shared DB + `tenant_id` on every table.** Rejected: isolation becomes a
  per-query discipline; one unfiltered query is a cross-tenant leak.
  SQLite row-level security does not exist, and `--workers 1` gives no
  transactional protection. The existing v26/v27 columns show this path
  was scaffolded but never adopted as the boundary.
- **Shared DB per tenant-class / Postgres with RLS.** Deferred: only
  justified by multi-process/hosted scale-out beyond a single file-hosted
  server; `SPMS_POSTGRES_URL` migration tooling stays dry-run-only.
  Revisit if worker count or tenant count outgrows file-per-tenant ops.
- **One DB per tenant inside a directory DB (SQLite ATTACH).** Equivalent
  isolation with more moving parts (cross-file transactions are limited);
  the plain file layout keeps backup/restore a file copy.
