# SPMS Cloud/SaaS + Cloudflare Implementation Status

**Date:** 2026-12-22 (hosted deployment docs refresh)
**Scope:** Status of [CLOUD_SAAS_MASTER_PLAN.md](CLOUD_SAAS_MASTER_PLAN.md)
implementation in this repository.
**Legend:** ✅ Implemented | 🟡 Partial/scaffold | ❌ Missing | 🔒 External/ops/manual

> This is a code/docs/config status report. It does **not** by itself mean
> Cloudflare/Postgres are provisioned. Hosted production state is tracked in
> [PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md); anything
> marked 🔒 needs an operator/cloud action.

## Executive status

- **Hosted deployment (Oracle Cloud + Cloudflare):** 🟡. The Oracle VM runs
  `spms-web.service` in hosted multi-tenant mode behind a `cloudflared` tunnel
  (`<tenant>.spmsos.com`), per operator report. Repo evidence: deploy workflow,
  hosted runbook, Terraform edge module, tenant lifecycle and backup tooling.
  Restore drill (operational), pentest and load test have **no evidence in the
  repo** and stay pending.
- **Cloudflare baseline (app-level):** 🟡 Partial. Trusted proxy/CF-Connecting-IP,
  Turnstile server-side verification, Access guard, R2 storage backend with
  presigned URLs + lifecycle, deploy docs and a Terraform module. Edge
  provisioning/WAF/Access policies are applied in the account (🔒) and cannot
  be verified from the repo.
- **SaaS foundations:** ✅/🟡 Mostly implemented. File-per-tenant routing
  (ADR-001), entitlement enforcement in services, nightly usage reconciliation,
  job worker runtime, per-tenant R2 backup upload/restore, verified Postgres
  migration execute path, signup/email-verification/approval/password-reset
  flows, 2FA and encrypted session cookies. Remaining: legal/compliance,
  production email, scale-out (Paymob optional/env-gated; manual payments remain fallback).
- **Local/self-hosted mode:** ✅ Preserved as default (`SPMS_MODE=local`,
  SQLite, `--workers 1`).

## Phase/status map

| Plan item | Status | Evidence | Gaps / next action |
|---|---:|---|---|
| **P0 ADRs/decisions** | ✅ | `docs/adr/ADR-001..005` (tenancy, product model, storage/backups, deployment modes, entitlements) | Product/pricing/legal decisions remain external. |
| **P0 Cloudflare edge baseline decision** | 🟡 | `docs/CLOUD_SAAS_MASTER_PLAN.md`, `deploy/cloudflare/README.md`, `deploy/terraform/cloudflare/` | IaC module exists; applied zone/tunnel/Access/WAF state is external (🔒). |
| **P1 Tenant model/migrations scaffold** | ✅ | File-per-tenant routing in `db.effective_db_path()` + `tenant.py` provisioning (ADR-001); `tenant_id` columns kept as defence-in-depth; strict fallback guard (cloud mode refuses to serve an unprovisioned tenant from the default DB) | Row-level RLS intentionally not the boundary; shared-DB/Postgres scale-out is a future decision. |
| **P1 Tenant context middleware** | ✅ | Host routing/aliases (`SPMS_TENANT_HOST_ROUTING`, `SPMS_TENANT_HOST_ALIASES`), Access-derived tenant, header resolution opt-in; per-tenant DB routing | Multi-process scale-out would revisit ADR-001/003. |
| **P1 R2/object storage abstraction** | ✅ | `storage.py` presigned URLs, tenant-prefixed write mirrors (exports/invoices/backups/support), `scripts/storage_lifecycle.py` retention policies, streaming downloads in files route | R2 bucket provisioning and credentials are external (🔒); lifecycle requires R2/S3 backend. |
| **P1 Cloudflare edge baseline in app** | 🟡 | `cloudflare.py`, trusted proxy handling, Turnstile, Access guard (header + optional JWT/JWKS), request-id header, `/api/saas/status`, `deploy/terraform/cloudflare/` | Edge provisioning/WAF/Access policies are external; Turnstile/Access AUDs must be configured on the host. |
| **P1 Job queue abstraction** | ✅ | `jobs.py` worker runtime with leased claims, retries/backoff, terminal states, Cloudflare adapters; `scripts/nightly_maintenance.py` (cron/systemd documented) | App-startup wiring is deliberately operator-scheduled (cron/timer), not an in-process scheduler. |
| **P2 Entitlement service/enforcement** | ✅ | `entitlements.py` + checks in services (rooms, users, inventory, reservations, guests, uploads, storage bytes, assistant); tenant `plan_name` drives plan; feature flags plan-aware (ADR-005) | Upgrade/feedback UX minimal; counts are live table counts; commercial limits/prices are product decisions. |
| **P2 Usage counters/reconciliation** | ✅ | `jobs.reconcile_usage_counters` run nightly via `scripts/nightly_maintenance.py`; storage/upload metering in `entitlements.usage_snapshot()` | Counters are materialized for cross-tenant views; DB counts stay authoritative. |
| **P3 SQLite->Postgres migration tooling** | ✅ | `scripts/migrate_sqlite_to_postgres.py`: dry-run report + real `--execute --confirm MIGRATE` path (optional `psycopg`), single transaction, per-table SHA-256 verification, automatic rollback, sequence continuity, restore guidance | Requires the optional `psycopg` driver and a Postgres target; no production target provisioned here. |
| **P3 Tenant provisioning workflow** | ✅ | `/register` signup, email verification, `/saas/tenants` approval UI + CLI/workflows, `provision_tenant_data`, first-run `/setup` onboarding, owner password reset, suspend/resume/offboard | Legal/billing process external ([SAAS_BETA.md](SAAS_BETA.md)); end-to-end hosted rehearsal pending. |
| **P3 Backup/restore per tenant to R2** | 🟡 | `scripts/tenant_backup.py` (`--upload`, `--restore-from-storage`, `--retain`, `--list-storage`) with `.sha256` verification; automated restore drill test + CI workflow; quarterly checklist `docs/RESTORE_REHEARSAL.md` | Tooling and automated drill exist; **operational restore drill with measured RTO and the production backup timer are pending**. Encryption at rest is delegated to R2/server-side encryption. |
| **P3 Observability dashboards/alerts/runbooks** | 🟡 | `/metrics` (Prometheus), W3C `traceparent` propagation, `deploy/monitoring/prometheus-rules.yaml`, Grafana dashboard, `docs/OBSERVABILITY.md` (SLOs, logs, runbooks) | Metrics/alerts exist; **paging route to on-call is not evidenced**. An OTel collector at the proxy is optional/external. |
| **P4 Public SaaS beta** | 🟡 | Signup, email verification, admin approval UI, password reset, support flows, entitlements, 2FA, manual plan administration, legal drafts (`docs/legal/`) | Counsel review, production email, abuse controls, pentest and beta ops are external ([SAAS_BETA.md](SAAS_BETA.md)). |
| **P5 Scale/optimization** | ❌ | Not started (ongoing) | Read replicas/caching/edge extraction/SSO/custom domains/dedicated tenants/cost optimization. |

## Hosted deployment workstreams

Full detail and gates: [PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md).
Runbook: [runbooks/HOSTED_DEPLOYMENT.md](runbooks/HOSTED_DEPLOYMENT.md).

| Workstream | Status | Notes |
|---|---:|---|
| Infrastructure & host (Oracle VM, systemd, tunnel) | 🟡🔒 | VM live in hosted mode (operator report); no repo evidence of live state. |
| Runtime hosted config (`/etc/spms/spms.env` contract) | 🟡🔒 | Deploy writes non-secret contract; secrets are manual. |
| Tenancy & lifecycle (register/approve/suspend/resume/offboard) | ✅ | Code + tests (`tests/test_tenant_lifecycle.py`); hosted rehearsal pending. |
| Plans/entitlements/subscription | ✅ | `PLAN_DEFINITIONS`, `set_tenant_plan`, `set_tenant_subscription`, audited history; live enforcement spot check pending. |
| Backups & DR | 🟡 | Tooling + automated drill; operational drill and 15-min RPO mechanism pending. |
| Observability | 🟡 | Metrics/rules/dashboard; paging pending. |
| SaaS plane (signup, email, password reset, support) | 🟡 | SMTP/ESP configuration and abuse process external. |
| Edge/security (Cloudflare Access/WAF/Turnstile, pentest) | 🟡🔒 | Terraform ready; applied state external; **pentest pending**. |
| Legal/compliance | ❌ | Drafts only; counsel review required. |
| Pilot tenants | ❌ | Not started. |

## Cloudflare capability checklist

| Cloudflare capability | Status | Evidence | Gaps |
|---|---:|---|---|
| DNS/CDN/SSL/TLS | 🔒 | `deploy/terraform/cloudflare/`, `deploy/cloudflare/README.md` | Managed in the Cloudflare account (🔒); verify cert/TLS/HSTS/caching and wildcard coverage. |
| WAF/DDoS/bot baseline | 🔒 | `deploy/terraform/cloudflare/waf.tf` | Applied ruleset/policies external; verify in dashboard. |
| Turnstile | 🟡 | `cloudflare.py`, auth forms + support report, env vars | Keys must be set; expand to all abuse-prone endpoints; monitor failures. |
| Cloudflare Access | 🟡 | `SPMS_CF_ACCESS_ENABLED` guard, `verify_cloudflare_access_request()`, optional JWT/JWKS verify, diagnostics, Terraform access module | AUDs per app must be in env; header-presence fallback unless JWT verification is on. |
| R2 | ✅ | `storage.R2StorageBackend`, tenant-prefixed mirrors, files route streaming, `scripts/storage_lifecycle.py`, `scripts/tenant_backup.py --upload/--restore-from-storage` | Bucket/token provisioning external. |
| Workers/Pages | 🔒/❌ | `wrangler.toml` serves `website/` landing only | Core Python app is not Workers-native; landing deploy is separate. |
| Queues/Workflows/Cron | 🟡 | `jobs.py` worker runtime + adapters; nightly maintenance runner | Real Cloudflare queue bindings external; scheduling is host cron/systemd. |
| Zero Trust/Tunnel | 🔒 | `deploy/terraform/cloudflare/main.tf`, `scripts/cloudflare_tunnel_ingress.py` | Tunnel/ingress applied in the account; verify catch-all 404 and original Host preservation. |
| Email Routing/Workers | 🟡 | `emailer.py` SMTP sender with safe no-op when unconfigured | SMTP/ESP credentials and email content external. |
| Workers AI/AI Gateway | ❌ | Not implemented | Optional; keep assistant grounded and metered. |
| Analytics Engine/Logs/Observability | 🟡 | `/metrics`, structured request logs, alert rules, SLO/runbook docs | Long-term storage/dashboards and paging are external (Prometheus/Grafana/Alertmanager). |

## Acceptance criteria (plan §16) - current assessment

| Criterion | Status | Notes |
|---|---:|---|
| New tenant can sign up, subscribe, access only their tenant data | ✅/🟡 | Signup + verification + approval + provisioning + file-per-tenant isolation implemented; subscription is manual by default (Paymob optional/env-gated; manual payments remain fallback); hosted rehearsal pending. |
| Rooms/POS/users/storage/assistant limits enforced in backend and tested | ✅ | Service-layer checks across resources; plan-aware features; tests in `tests/test_saas_entitlements_wiring.py`, `tests/test_entitlements_coverage.py`. |
| Files/exports/backups in R2/object storage with tenant scoping | ✅ | Tenant-prefixed keys on write mirrors, presigned URLs, per-tenant backup upload/restore (bucket provisioning external). |
| Backup and restore drill passes for a test tenant | 🟡 | Automated drill (`tests/test_restore_drill.py`) + tenant backup roundtrip tests pass in CI; **operational drill on a real host with measured RTO is pending**. |
| Observability, rate limiting, Turnstile, Access controls active | 🟡 | App metrics/SLO/alerts + rate limiting/Turnstile/Access implemented; edge WAF/Access policy configuration and paging are external. |
| Self-hosted/local mode remains functional and tested | ✅ | Default preserved; local mode remains unlimited/offline-first; CI is authoritative for the test suite. |

## Not yet evidenced (do not claim as done)

- **Operational restore drill** with measured RTO and a signed report.
- **15-minute RPO** mechanism (Litestream WAL shipping or sub-hour backups) in production.
- **Pentest / independent security review.**
- **Load test / tenant-per-host capacity ceiling.**
- **Paging** from Alertmanager to an on-call human.
- **Production email delivery** (SMTP/ESP) for verification and reset.
- **Legal review** of ToS/Privacy/DPA.

## Recommended next implementation order

1. **Operational DR:** install the backup timer, enable R2 object lock, run and record a restore drill.
2. **Paging + metrics token:** finish Prometheus/Alertmanager on the VM and prove a test alert reaches on-call.
3. **Hosted tenant rehearsal:** full lifecycle with Access sync on the live instance.
4. **Security review/pentest** and a basic load test; fix findings.
5. **Legal/compliance:** counsel-reviewed ToS/Privacy/DPA (`docs/SAAS_BETA.md` outlines).
6. **Pilot tenants** and hypercare; then revisit P5 scale/optimization.
