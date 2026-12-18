# ADR-005: Entitlements are enforced in the service layer

- Status: Accepted
- Date: 2026-12-17
- Issue: #150 (Phase 7 docs)
- Related: ADR-001 (tenancy), ADR-004 (deployment modes)

## Context

Plans limit rooms, users, guests, POS items, reservations, inventory,
assistant requests, storage, and uploads (`app_core.entitlements`). UI-only
limits were rejected early (`CLOUD_SAAS_MASTER_PLAN.md` §10.2): every create
path can also be reached from the CLI, the assistant, the MCP server, or an
API client, so a hidden form button is not enforcement.

Counters live in the tenant database (or `saas_usage_counters` in the control
DB for cross-tenant views) and can drift after imports, restores, or manual
SQL. `local` mode is the self-hosted product and must never be artificially
limited; `demo` and `cloud` modes carry plan limits.

## Decision

1. **Enforcement point:** `entitlements.check_limit(resource, current)` is
   called inside the shared service function that creates the resource
   (`add_room`, `create_user`, `add_inventory_item`, `create_reservation`,
   `add_pos_item`, `create_order`, guest creation, upload handlers, assistant
   runtime), never only in the web layer.
2. **Plan source:** the effective plan comes from the tenant's
   `plan_name` when a SaaS tenant is active, falling back to the mode default
   (`local_free`, `demo`, `starter`).
3. **Local mode is unlimited:** `check_limit` always allows in `local` mode so
   self-hosters never lose access to their own data.
4. **Counters are recomputed, not trusted:** `jobs.reconcile_usage_counters`
   recomputes row-count counters from source tables and the nightly job runs
   it; entitlement checks read the authoritative table counts where cheap.
5. **Failing closed on unknown resources is wrong; failing closed on known
   limits is right:** an unknown resource name is allowed (forward compatible),
   an exceeded known limit raises a clear `ValueError` naming the resource and
   limit.
6. **Feature flags are not entitlements:** `mode.feature_enabled` gates
   optional functionality; entitlements gate quantity/usage.

## Consequences

- Every new create path must add a `check_limit` call and a test; the
  enforcement coverage test file (`tests/test_entitlements_coverage.py`) and
  the wiring test (`tests/test_saas_entitlements_wiring.py`) pin this.
- Limits can be hit from any client consistently (web, CLI, assistant, MCP).
- A drifted counter can over- or under-block until reconciliation runs; the
  nightly reconciliation job and the on-demand `usage_snapshot` bound the
  window.
- `local` mode can never be locked out by plan logic, which keeps
  self-hosted installs sovereign over their data.

## Alternatives considered

- **UI-only limits.** Rejected: trivially bypassed by any non-web client.
- **Hard-coded limits per resource.** Rejected: plan tiers change without
  code changes.
- **External billing provider as the source of truth.** Rejected for now:
  no payment gateway is part of the product; entitlement changes are
  administered in the control plane (ADR-004).
