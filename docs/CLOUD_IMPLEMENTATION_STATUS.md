# SPMS Cloud/SaaS + Cloudflare Implementation Status

**Date:** 2026-12-02  
**Scope:** Status of `docs/CLOUD_SAAS_MASTER_PLAN.md` implementation in this repository.  
**Legend:** ✅ Implemented | 🟡 Partial/scaffold | ❌ Missing | 🔒 External/ops/manual

> This is a code/docs/config status report. It does **not** mean Cloudflare/Stripe/Postgres are provisioned in production.

## Executive status

- **Cloudflare baseline (app-level):** 🟡 Partial. Trusted proxy/CF-Connecting-IP, Turnstile server-side verification, Access guard scaffold, R2 storage backend, deploy docs/scaffolds added. Edge provisioning/WAF/Access JWT verification/IaC remain external or follow-up.
- **SaaS foundations:** 🟡 Partial. Mode/tenant/entitlements/demo/billing scaffolds, saas tables, webhook endpoint, demo guards, some entitlement checks exist. Full tenant isolation, billing lifecycle, storage wiring, migration execution, and ops are incomplete.
- **Local/self-hosted mode:** ✅ Preserved as default (`SPMS_MODE=local`, SQLite, `--workers 1`).

## Phase/status map

| Plan item | Status | Evidence | Gaps / next action |
|---|---:|---|---|
| **P0 ADRs/decisions** | 🟡 | Master plan + scaffold docs exist | Formal ADR files/issue tracking not created in-repo; product/pricing/legal decisions external. |
| **P0 Cloudflare edge baseline decision** | 🟡 | `docs/CLOUD_SAAS_MASTER_PLAN.md`, `deploy/cloudflare/README.md` | Real Cloudflare zone/tunnel/Access/WAF provisioning is external. |
| **P1 Tenant model/migrations scaffold** | 🟡 | `src/app_core/tenant.py`, `db.py` tenant_id columns/indexes on key tables, `saas_tenants` table; tenant provisioning/list helpers | Tenant context not enforced across all queries/services; no RLS/policy layer; no schema-per-tenant/DB-per-tenant. |
| **P1 Tenant context middleware** | 🟡 | `ui/web/server.py` uses `tenant.resolve_tenant_from_request()` (header resolution opt-in via `SPMS_TENANT_HEADER_ENABLED`, default off) | No domain/auth-based tenant resolution; no per-tenant DB routing/isolation enforcement. |
| **P1 R2/object storage abstraction** | 🟡 | `src/app_core/storage.py` (`LocalFSStorage`, `R2StorageBackend`, tenant-aware keys, mirror helper), files route R2 read/stream, reports R2 listing, export/backup mirroring | Full write-path coverage for all artifacts, tenant-scoped lifecycle/presigned URLs, and service-layer storage abstraction adoption still incomplete. |
| **P1 Cloudflare edge baseline in app** | 🟡 | `cloudflare.py`, trusted proxy handling, Turnstile, Access guard (header + optional JWT/JWKS), request-id header, `/api/saas/status` diagnostics, deploy/smoke workflows | Edge provisioning/WAF/Access policies/Tunnel/R2 are external; full JWT verification depends on PyJWT/config; edge rules not IaC-managed. |
| **P1 Job queue abstraction** | 🟡 | `src/app_core/jobs.py` (in-memory + SQLite-backed scaffold, idempotent enqueue, Cloudflare Queues/Workflows stubs), `saas_jobs` table, tests | No worker runtime/scheduler, retries/backoff/leases, no Cloudflare Queues/Workflows integration, no app wiring. |
| **P2 Stripe plans/prices/subscriptions** | 🟡 | `src/app_core/billing.py` mock adapter + Stripe SDK-capable adapter (optional), normalized webhook mapping, webhook endpoint | Full Stripe catalog/checkout/portal/subscription lifecycle, entitlement sync, reconciliation, and production raw-body webhook handling still needed. |
| **P2 Webhook signature + idempotency** | 🟡 | `billing.process_webhook`, `saas_billing_events` table, idempotent by event id, Stripe signature verification path | Route should verify raw request body for Stripe signatures; add replay/dead-letter/audit integration. |
| **P2 Entitlement service/enforcement** | 🟡 | `src/app_core/entitlements.py`; checks in selected services/routes (rooms, users, inventory/POS items, assistant requests, uploads) | Not enforced everywhere (reservations/guests/storage bytes/features/all create paths). UI feedback/upgrade UX incomplete. |
| **P2 Usage counters/reconciliation** | 🟡 | `saas_usage_counters`, assistant request counter increment, entitlement diagnostics | No nightly reconciliation job, no authoritative storage metering, no billing-grade audit/export. |
| **P3 SQLite->Postgres migration tooling** | 🟡 | `scripts/migrate_sqlite_to_postgres.py` dry-run report with checksums/counts/tenant readiness; execute is explicitly guarded/refused (safe no-op) | Real execute path, type mapping, transactional import, rollback/restore drill, and verification remain. |
| **P3 Tenant provisioning workflow** | ❌ | Not implemented | Add signup/provisioning/onboarding workflow, tenant creation, default settings, admin audit. |
| **P3 Backup/restore per tenant to R2** | ❌ | Local backup helpers exist; R2 backend exists | Per-tenant backup keying, encryption, retention, restore drills, and RBAC/unlock/ops workflows missing. |
| **P3 Observability dashboards/alerts/runbooks** | 🟡 | Basic logging, `/health`, `/healthz`, `/readyz`, cloudflare diagnostics | No centralized metrics/traces/alerts/SLO dashboards; no incident/runbook pack for SaaS ops. |
| **P4 Public SaaS beta** | ❌ | Not implemented | Signup, email verification, password reset, support/billing flows, legal/compliance, abuse controls, beta ops. |
| **P5 Scale/optimization** | ❌ | Not started (ongoing) | Read replicas/caching/edge extraction/SSO/custom domains/dedicated tenants/cost optimization. |

## Cloudflare capability checklist

| Cloudflare capability | Status | Evidence | Gaps |
|---|---:|---|---|
| DNS/CDN/SSL/TLS | 🔒 | `deploy/cloudflare/README.md`, Caddy scaffold | Provision in Cloudflare account; verify cert/TLS/HSTS/caching rules. |
| WAF/DDoS/bot baseline | 🔒 | Docs only | Configure managed rules/rate limits/bot protection in Cloudflare. |
| Turnstile | 🟡 | `cloudflare.py`, `deps.enforce_turnstile`, auth forms + support report, env vars | Expand to all abuse-prone/public endpoints; add client-side UX/retry; monitor failures. |
| Cloudflare Access | 🟡 | `SPMS_CF_ACCESS_ENABLED` guard, `verify_cloudflare_access_request()`, optional JWT/JWKS verify (`SPMS_CF_ACCESS_JWT_VERIFY`, PyJWT), diagnostics, docs | Trusted-edge header-presence fallback by default; optional in-app JWT verification when configured. Still recommend edge enforcement and integration tests. |
| R2 | 🟡 | `storage.R2StorageBackend`, `storage_key_for_local_path/mirror_local_file_to_storage`, env/config/docs, files route R2 read/stream, best-effort mirroring for seed/analytics/backup exports | Wire all export/invoice/backup/support write paths, tenant-scoped keys, presigned URLs, lifecycle/retention, migration compatibility. |
| Workers/Pages | 🔒/❌ | Docs mention; app is FastAPI container | Not applicable for core Python app; can be used for landing/docs/edge gateway later. |
| Queues/Workflows/Cron | ❌ | Not implemented | Add async job model and providers. |
| Zero Trust/Tunnel | 🔒 | Deploy docs | Create tunnel, restrict origin ingress, configure Access policies. |
| Email Routing/Workers | ❌ | Not implemented | Configure when support/transactional email flows are added. |
| Workers AI/AI Gateway | ❌ | Not implemented | Optional; keep assistant grounded and metered. |
| Analytics Engine/Logs/Observability | ❌ | Not implemented | Add telemetry pipeline; redact PII/secrets. |

## Acceptance criteria (plan §16) - current assessment

| Criterion | Status | Notes |
|---|---:|---|
| New tenant can sign up, subscribe, access only their tenant data | ❌ | No signup/provisioning; tenant isolation incomplete. |
| Rooms/POS/users/storage/assistant limits enforced in backend and tested | 🟡 | Some checks exist; storage/feature coverage incomplete. |
| Stripe upgrades/downgrades/webhook retries idempotent and audited | 🟡 | Webhook idempotency scaffold exists; full Stripe lifecycle missing. |
| Files/exports/backups in R2/object storage with tenant scoping | 🟡 | R2 backend exists; app-flow wiring/tenant scoping incomplete. |
| Backup and restore drill passes for a test tenant | ❌ | Not performed; per-tenant backup/restore missing. |
| Observability, rate limiting, Turnstile, Access controls active | 🟡 | App rate limiting/Turnstile/Access scaffold present; edge observability/WAF/Access hardening external. |
| Self-hosted/local mode remains functional and tested | 🟡/✅ | Default preserved; targeted tests pass (27). Full regression suite should be run before release. |

## Validation performed in this workspace

```bash
PYTHONPATH=src python3 -m pytest tests/test_cloudflare.py tests/test_cloud_foundations.py tests/test_saas_phase2_scaffolds.py tests/web/test_saas_phase2_web.py tests/test_jobs.py tests/test_billing.py tests/test_tenant_scaffold.py tests/test_migrate_sqlite_to_postgres.py -q
# 56 passed, 1 warning

python3 -m py_compile ui/web/routes/files.py ui/web/routes/support.py ui/web/server.py src/app_core/cloudflare.py src/app_core/storage.py src/app_core/jobs.py src/app_core/billing.py src/app_core/tenant.py scripts/migrate_sqlite_to_postgres.py
# OK
```

## Recommended next implementation order

1. **Storage wiring end-to-end**: exports/invoices/backups/support artifacts through `storage.get_storage()`, tenant-prefixed keys, R2 presigned/streaming downloads, migration compatibility.
2. **Tenant isolation pass**: tenant context resolution, service-layer guards, query scoping, cross-tenant tests, audit coverage.
3. **Cloudflare Access hardening**: full JWT/JWKS verification (optional dependency) or strict trusted-edge deployment contract; explicit exempt paths/config.
4. **Billing lifecycle**: Stripe SDK/API integration, plans/prices, checkout/portal, webhook event mapping, entitlement sync/reconciliation.
5. **Migration/ops**: SQLite->Postgres execute path with checksums/rollback drill, per-tenant backup/restore to R2, observability/runbooks.
6. **Beta readiness**: signup/auth/email/reset/legal/abuse controls, SLOs, incident process, DR drill.