# Architecture Guide

This document describes the high-level architecture, module boundaries, data flow, and extension points for developers and contributors.

## Overview

SPMS is a **local-first** application with:
- **Shared core/backend:** `src/app_core/` (DB, services/business logic, paths/config, assistant, updater, doctor, barcodes/integrity helpers)
- **Web UI frontend:** FastAPI + HTMX/Jinja2 in `ui/web/` (entry: `ui.web.server:app`, launcher: `launcher.py --web`, `main.py`)
- **Datastore:** SQLite (local file under `PM_DATA_DIR`/defaults). **Web must run with `--workers 1`.**
- **Landing page:** static `index.html` (+ `wrangler.toml`) for download/install guidance and release-asset auto-detection (deployable via Cloudflare Worker/Pages).

Design intent: keep business rules and data access centralized in `app_core` so UI behavior stays consistent and maintainable. The application is web-only.

## Repository layout (developer map)

```text
.
├─ main.py                     # Web entry point (compat)
├─ launcher.py                 # Unified web launcher
├─ index.html                  # Landing/download page (static)
├─ wrangler.toml               # Cloudflare Worker static-assets config for landing page
├─ pyproject.toml              # Packaging, deps/extras, scripts, ruff config
├─ requirements.txt            # Runtime dependencies (web-only)
├─ requirements-dev.txt        # Dev/test dependencies
├─ scripts/                    # Install/setup/update/backup/build/lint/coverage helpers
├─ src/app_core/               # Shared backend (authoritative business/data layer)
│  ├─ db.py                    # SQLite connection/schema/migrations/helpers
│  ├─ paths.py                 # Data dirs/paths, runtime permissions/readiness helpers
│  ├─ services/                # Business logic/services facade + modules (and monolith internals)
│  ├─ assistant/               # Grounded assistant (read tools + guarded write proposals)
│  ├─ updater.py               # Git/release update checks, cached notices, ff-only apply
│  ├─ doctor.py                # Health/integrity/backup-verify/update-status checks
│  └─ barcodes*.py             # Barcode/batch/label related logic (as implemented)
├─ ui/
│  └─ web/                     # FastAPI routes/deps/rendering/templates/static
├─ docs/                       # Architecture, dev/ops/security/deployment/runbooks
├─ tests/                      # Pytest suite (core, web, scripts, etc.)
└─ .github/workflows/          # CI and release workflows
```

> Some areas are modularized with compatibility facades (e.g. `app_core.services`, `app_core.assistant`, web route/template packages). Prefer stable/public-facing module APIs when extending.

## Core backend (`src/app_core/`)

### Database and migrations (`db.py`)
- Owns SQLite connection management, schema creation, and migrations.
- Migrations run on startup/init paths and should be **additive/backward-compatible** where possible.
- Public helpers (e.g. initialization/readiness checks) are used by web readiness probes and doctor flows.
- **Rule:** avoid destructive schema/data changes without explicit safeguards and backup/restore guidance.

### Paths and runtime data (`paths.py`)
- Resolves data locations (`PM_DATA_DIR` overrides/defaults), DB/export/invoice paths, and ensures directories exist.
- Provides runtime permission/readiness checks used by `/healthz`/`/readyz` and `doctor`.
- Runtime data (DB, exports, invoices, data dir) must be preserved across updates, installs, and most scripts.

### Services/business logic (`services/`)
- Central place for domain operations: reservations/guests/folio/payments, POS/inventory/batches/recipes/meals/activities, accounting/expenses/ledger, reports/analytics, settings/branding, seed/demo/backup helpers, integrity checks, etc.
- Exposed via service modules/facade for UI consumption; some internals remain in monolith implementations with compatibility wrappers.
- **Rule:** validate inputs, enforce business invariants, and keep UIs thin. Parameterize SQL and avoid injection.

### Assistant (`assistant/`)
- **Grounded, read-first** assistant over real app data/tools/services; write actions are proposal-only until the user allows them.
- Components include NLU/routing, tool execution, formatting, feedback/corrections, runtime/engine orchestration, and the proposal/policy/executor path (`actions.py`, `action_validation.py`, `policy.py`).
- Supports response modes (e.g. deterministic core, talking rephrase via compatible endpoint, tool-calling mode) as configured; must not invent data.
- Write path: proposal with read-only prechecks and policy evaluation → explicit Allow → re-validation, server-derived proofs, and idempotent execution through `app_core.commands.execute_action`. Service-level proofs are never bypassed. See `assistant.md` §1.2/§2.2.

### Job queue (`jobs.py`)
- `SaaSJobQueue` persists jobs in `saas_jobs`. Since schema v36 (`db.py` `_migrate_to_36`) the table includes `available_at`, `lease_expires_at`, `claimed_by`, `claim_token`, and `claimed_at` (on top of the v28 base columns).
- `claim_next()` claims a due pending job or reclaims a running job whose lease expired, records `lease_expires_at`, and increments `attempts`; retry/backoff sets `available_at`, and completion clears both. On legacy DBs without those columns the queue degrades to plain dequeue semantics.

### Updater (`updater.py`)
- **Git installs:** checks commits/changelog and applies **fast-forward-only** updates; preserves runtime data; restart required after apply.
- **Release awareness:** can fetch latest GitHub release metadata for notifications/native-update awareness.
- **Cached update notices:** polling-based checks (configurable, rate-limited/cached) used by web UI notifications.
- Network access to GitHub required for remote checks; failures should degrade gracefully.

### Doctor and integrity (`doctor.py`)
- Operational diagnostics: environment/config/data-dir permissions, DB/schema/integrity checks, backup/verify helpers, update status checks (`--check-updates`), JSON/strict modes.
- Used by CLI and referenced by ops workflows.

## Web UI (`ui/web/`)

- **`server.py`:** FastAPI app factory, middleware (sessions, CSRF enforcement for state-changing methods, request logging/error handling), static/templates mounting, router registration, health/readiness endpoints.
- **`deps.py`:** session/cookie handling, CSRF token/verification, unlock state, auth/rate-limit helpers, flash/session utilities, secure cookie/secret configuration (`PM_WEB_SECRET_KEY`, cookie flags).
- **`routes/`:** endpoint groups (dashboard, reservations, guests, POS/inventory, accounting, reports/analytics, assistant, settings/branding, files, etc.). ~260 route decorators across 16 modules (distinct paths fewer).
- **`route_utils.py` / helpers:** shared route utilities (e.g. safe local redirects/paths, flash redirects).
- **`rendering.py`:** template context assembly (brand, flashes, CSRF, unlock state, update notice banner, etc.).
- **`templates/` & `static/`:** Jinja2/HTMX UI, shared partials/components, CSS/JS assets.

### Web security model (high level)
- **CSRF:** enforced for state-changing requests (forms/tokens and header/middleware paths as applicable).
- **Unlock/super-password:** required for sensitive/destructive/admin mutations (and some protected downloads/exports/actions) per policy.
- **Sessions/secrets:** strong `PM_WEB_SECRET_KEY` required for non-local/shared deployments; cookie security flags configurable for HTTPS deployments.
- **Path/redirect safety:** local-path sanitization and controlled file handling for exports/downloads.
- **Authoritative matrix:** see [`docs/web_authz_matrix.md`](web_authz_matrix.md).


## Key runtime flows

### Startup
1. Resolve paths/data dirs and initialize DB/migrations.
2. Load settings/branding/language as needed.
3. Start Web server startup/wizards (`create_app` -> routes/middleware).
4. Optional/best-effort update notification checks (polling/cached).

### Update flow (git install)
1. Check updates/changelog (`updater.check_for_updates`, git remote compare).
2. Apply via fast-forward only when clean (`updater.apply_update`).
3. Preserve runtime data; restart process to load new code; refresh deps if required.

### Update notifications (polling)
- `updater.get_cached_update_notice()` caches results for a configurable interval.
- Web injects notice into render context/banner and can surface startup/config notices.
- Not push-based: clients notify when running and online.

## Extension points (common tasks)

- **New domain capability:** add/extend service logic in `app_core/services` (+ DB/schema changes/migrations in `db.py` if needed) → expose in web route/template and/or web route/template → add tests and docs.
- **New web endpoint/page:** route in `ui/web/routes/*`, template/partial in `ui/web/templates/*`, enforce CSRF/unlock/rate-limit/path safety as appropriate, update `docs/web_authz_matrix.md` if authz posture changes.
- **New assistant capability:** add a grounded read tool/NLU mapping in `app_core/assistant/*`; write actions must go through the proposal/policy/executor path (proofs, idempotency, post-verification), with seeds/tests/eval updates.
- **Install/update/ops:** scripts in `scripts/`, docs in `docs/`, CI in `.github/workflows/`.
- **Native releases:** `docs/NATIVE_BUILDS.md`, `.github/workflows/release-native.yml`, landing page asset detection in `index.html`.

## Tenant data boundary (control DB vs tenant DBs)

- The **control DB** (default tenant file, `DB_PATH`) is the authoritative
  tenant registry: `saas_tenants` + `tenant_aliases`. Lifecycle operations
  that must be tenant-context independent (suspend/resume/offboard, owner
  email, plan changes) read/write it directly by file path
  (`tenant._control_tenant_record` / `_update_control_tenant`).
- Each provisioned tenant has its own SQLite file at
  `<DATA_DIR>/tenants/<slug>/property_manager.db` holding that tenant's
  business data (rooms, reservations, payments, ledger, inventory, ...).
  `db.effective_db_path()` routes by the request-scoped tenant context and,
  in strict/cloud mode, refuses to fall back to the default DB for an
  unprovisioned tenant.
- `migrate()` creates the full schema (including `saas_*` scaffold tables)
  in every DB file. Those per-DB registry tables are a compatibility
  replica for scaffold code paths that query through the ambient
  connection; they are **not** a second source of truth — registry writes
  go through the control-DB helpers above, and business rows are always
  scoped by the tenant DB file / `tenant_id`.

## Currency

- Amounts are stored as major-unit decimals (`REAL`, quantized to cents via
  `app_core.domain.money` on service paths that compute money) and as
  integer minor units (`*_cents`) where amounts cross the tenant/payment
  boundary (`revenue_entries.amount_cents`, Paymob intentions/webhooks).
- The tenant currency is the `currency` setting (default `EGP`); payment
  settings, revenue, commission and payout rows carry their own `currency`
  column defaulting to `EGP`. Multi-currency folios (mixed currencies on
  one reservation) are not supported — a reservation's charges and payments
  are assumed to share the tenant currency.

## Time zones and business dates

- Stay dates (`check_in_date`/`check_out_date`) are **property-local
  calendar dates** (`YYYY-MM-DD`, no time zone conversion): a stay is the
  nights between the two dates in the property's local calendar.
- Audit/activity timestamps use SQLite `datetime('now','localtime')`, i.e.
  the **server process local time**. Single-property deployments should run
  the server with its system timezone set to the property timezone.
  Day-boundary logic (arrivals/departures "today", night audit) compares
  against that local date.
- Normalized UTC storage is future work; until then, do not mix UTC and
  local values in the same column, and set `TZ` on the host for hosted
  multi-property deployments served from one process.

## Canonical custom-domain routing

When a tenant has a **verified** custom domain (both the apex alias and
its `spms.` app alias carry `verified_at` in `tenant_aliases`), the slug
host 301-redirects to the canonical custom host: public paths to
`https://<custom-domain>/…` (with `/public` stripped) and app paths to
`https://spms.<custom-domain>/…` (with `/spms` stripped), query strings
preserved, static assets exempt. Pending or removed domains never
redirect — the slug host keeps serving. Canonical tags, `sitemap.xml`,
and `robots.txt` all resolve through the same verified-custom-domain
preference (`tenant.resolve_verified_custom_domain`). Any registered
custom-domain apex — verified or still pending — serves the public
surface at `/` when the tenant's public page is enabled (the host gate
is surface-based: app paths on the apex are rejected, the app lives on
`spms.<custom>`). When a tenant's domain is a zone in the platform's
Cloudflare account, registration auto-provisions DNS records + both
custom hostnames and polls for certificate activation
(`provision_mode='auto'` in `tenant_aliases`); other domains use the
manual DNS flow with the same polling (`docs/DEPLOYMENT.md` §12.1). The
operator console (`admin.spmsos.com`, `ui/web/routes/admin.py`) can manage
custom domains for any tenant — view, add, re-verify (poll), re-provision,
and remove per tenant (`/admin/tenants/{slug}/domains…`), plus a
cross-tenant support list (`GET /admin/domains`) — by calling the same
`custom_domains` service functions as the tenant-side Settings → Domains
flow, so same-account auto-provisioning behaves identically whoever clicks
the button. Every admin action is audit-logged in the control DB
(`custom_domain_*` actions, actor `platform-admin`). The apex
`spmsos.com` marketing site remains a separate Cloudflare Worker
(`website/`); its `/register*` paths must be routed to this origin by
Cloudflare configuration (see `docs/DEPLOYMENT.md` §12).

Surface classification is centralized in `determine_surface()`
(`ui/web/server.py`), computed in middleware after tenant resolution and
the `/spms` + public-root rewrites and stored on `request.state.surface`
(`public` / `app` / `admin` / `apex` / `unknown`). The single-password
unlock gate (`SPMS_REQUIRE_UNLOCK_FOR_APP`) gates only the app surface;
the public surface (storefront at `/` on public-enabled slug hosts,
root-served public paths, `/public/*`, verified custom-domain apex) is
never gated. This keeps the gate correct when surfaces move, instead of
depending on a path exemption list staying in sync (see
`docs/security.md`).

## Tenant DB schema migrations

Each tenant has its own SQLite file (`tenants/<slug>/property_manager.db`);
the control DB holds the registry. A tenant DB is initialized at the
current schema when the tenant is provisioned (registration approval calls
`init_db` under the tenant context), but older tenant DBs are **not**
re-migrated by the control DB's startup migration. `db.ensure_current_schema()`
closes that gap: middleware runs it lazily on the first request to a
tenant host (cached per process/path afterwards), startup runs
`tenant.migrate_all_tenants()` in a background sweep for hosted installs
(so startup never blocks on tenant count; the lazy path covers requests
meanwhile), and
`PYTHONPATH=src python3 -m app_core.doctor --migrate-tenants` backfills on demand. Every
upgrade takes the usual pre-migration snapshot of that tenant's DB first
(snapshots accumulate in `<PM_DATA_DIR>/pre-migration/` — one per DB
upgrade event; prune manually per your retention policy). Migration is
failure-safe: the snapshot gate aborts before any DDL, each step runs in
its own transaction (rollback on error, `user_version` advances only on
commit), steps are idempotent so a retry resumes, and concurrent
first-requests serialize on the DB lock (single-worker deployment).
Diagnostics (`doctor.collect_health`, support report) inspect the
*effective* (request tenant) DB and report its path, tenant id,
`user_version`, and missing tables — a stale tenant DB no longer hides
behind the healthy control DB. See `docs/TROUBLESHOOTING.md` §7b.

## Invariants to preserve
- Shared backend source of truth in `app_core`
- SQLite web runtime: `--workers 1`
- Runtime data preserved across updates/builds/scripts (use `PM_DATA_DIR` appropriately)
- CSRF + unlock/sensitive-action protections and safe file/redirect handling in web
- Grounded assistant behavior (no invented data; writes only through proposal → Allow → proof-checked, idempotent execution)
