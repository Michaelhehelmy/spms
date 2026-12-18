# SPMS Cloud/SaaS + Cloudflare Implementation Status

**Date:** 2026-12-17 (updated after issue #150 implementation)
**Scope:** Status of `docs/CLOUD_SAAS_MASTER_PLAN.md` implementation in this repository.  
**Legend:** ✅ Implemented | 🟡 Partial/scaffold | ❌ Missing | 🔒 External/ops/manual

> This is a code/docs/config status report. It does **not** mean Cloudflare/Postgres are provisioned in production.

## Executive status

- **Cloudflare baseline (app-level):** 🟡 Partial. Trusted proxy/CF-Connecting-IP, Turnstile server-side verification, Access guard, R2 storage backend with presigned URLs + lifecycle, deploy docs and a Terraform template. Edge provisioning/WAF/Access policies remain external.
- **SaaS foundations:** ✅/🟡 Mostly implemented. File-per-tenant routing (ADR-001), entitlement enforcement in services, nightly usage reconciliation, job worker runtime, per-tenant R2 backup upload/restore, verified Postgres migration execute path, signup/email-verification/approval/password-reset flows, 2FA and encrypted session cookies. Remaining: legal/compliance, external edge provisioning, scale-out (no external payment gateway by design).
- **Local/self-hosted mode:** ✅ Preserved as default (`SPMS_MODE=local`, SQLite, `--workers 1`).

## Phase/status map

| Plan item | Status | Evidence | Gaps / next action |
|---|---:|---|---|
| **P0 ADRs/decisions** | ✅ | `docs/adr/ADR-001..005` (tenancy, product model, storage/backups, deployment modes, entitlements) | Product/pricing/legal decisions remain external. |
| **P0 Cloudflare edge baseline decision** | 🟡 | `docs/CLOUD_SAAS_MASTER_PLAN.md`, `deploy/cloudflare/README.md`, `deploy/terraform/cloudflare/` | IaC template exists; real zone/tunnel/Access/WAF provisioning is external (needs account/token). |
| **P1 Tenant model/migrations scaffold** | ✅ | File-per-tenant routing in `db.effective_db_path()` + `tenant.py` provisioning (ADR-001); `tenant_id` columns kept as defence-in-depth; strict fallback guard (cloud mode refuses to serve an unprovisioned tenant from the default DB) | Row-level RLS intentionally not the boundary; shared-DB/Postgres scale-out is a future decision. |
| **P1 Tenant context middleware** | ✅ | Host routing/aliases (`SPMS_TENANT_HOST_ROUTING`, `SPMS_TENANT_HOST_ALIASES`), Access-derived tenant, header resolution opt-in; per-tenant DB routing | Multi-process scale-out would revisit ADR-001/003. |
| **P1 R2/object storage abstraction** | ✅ | `storage.py` presigned URLs, tenant-prefixed write mirrors (exports/invoices/backups/support), `scripts/storage_lifecycle.py` retention policies, streaming downloads in files route | R2 bucket provisioning is external; lifecycle requires R2/S3 backend. |
| **P1 Cloudflare edge baseline in app** | 🟡 | `cloudflare.py`, trusted proxy handling, Turnstile, Access guard (header + optional JWT/JWKS), request-id header, `/api/saas/status`, `deploy/terraform/cloudflare/` | Edge provisioning/WAF/Access policies are external; Terraform template needs account credentials to apply. |
| **P1 Job queue abstraction** | ✅ | `jobs.py` worker runtime with leased claims, retries/backoff, terminal states, Cloudflare adapters; `scripts/nightly_maintenance.py` (cron/systemd documented) | App-startup wiring is deliberately operator-scheduled (cron/timer), not an in-process scheduler. |
| **P2 Entitlement service/enforcement** | ✅ | `entitlements.py` + checks in services (rooms, users, inventory, reservations, guests, uploads, storage bytes, assistant); tenant `plan_name` drives plan; feature flags plan-aware (ADR-005) | Upgrade/feedback UX minimal; counts are live table counts. |
| **P2 Usage counters/reconciliation** | ✅ | `jobs.reconcile_usage_counters` run nightly via `scripts/nightly_maintenance.py`; storage/upload metering in `entitlements.usage_snapshot()` | Counters are materialized for cross-tenant views; DB counts stay authoritative. |
| **P3 SQLite->Postgres migration tooling** | ✅ | `scripts/migrate_sqlite_to_postgres.py`: dry-run report + real `--execute --confirm MIGRATE` path (optional `psycopg`), single transaction, per-table SHA-256 verification, automatic rollback, sequence continuity, restore guidance | Requires the optional `psycopg` driver and a Postgres target; no production target provisioned here. |
| **P3 Tenant provisioning workflow** | ✅ | `/register` signup, email verification, `/saas/tenants` approval UI + CLI/workflows, `provision_tenant_data`, first-run `/setup` onboarding, owner password reset | Legal/billing process external (docs/SAAS_BETA.md). |
| **P3 Backup/restore per tenant to R2** | ✅ | `scripts/tenant_backup.py` (`--upload`, `--restore-from-storage`, `--retain`, `--list-storage`) with `.sha256` verification; automated restore drill test; quarterly checklist `docs/RESTORE_REHEARSAL.md` | Encryption at rest is delegated to R2/server-side encryption. |
| **P3 Observability dashboards/alerts/runbooks** | ✅ | `/metrics` (Prometheus), W3C `traceparent` propagation, `deploy/monitoring/prometheus-rules.yaml`, Grafana dashboard, `docs/OBSERVABILITY.md` (SLOs, logs, runbooks) | An OTel collector at the proxy is optional/external. |
| **P4 Public SaaS beta** | 🟡 | Signup, email verification, admin approval UI, password reset, support flows, entitlements, 2FA, manual plan administration, legal drafts (`docs/legal/`) | Counsel review, real billing records, abuse controls and beta ops are external (docs/SAAS_BETA.md). |
| **P5 Scale/optimization** | ❌ | Not started (ongoing) | Read replicas/caching/edge extraction/SSO/custom domains/dedicated tenants/cost optimization. |

## Cloudflare capability checklist

| Cloudflare capability | Status | Evidence | Gaps |
|---|---:|---|---|
| DNS/CDN/SSL/TLS | 🔒 | `deploy/cloudflare/README.md`, Caddy scaffold | Provision in Cloudflare account; verify cert/TLS/HSTS/caching rules. |
| WAF/DDoS/bot baseline | 🔒 | Docs only | Configure managed rules/rate limits/bot protection in Cloudflare. |
| Turnstile | 🟡 | `cloudflare.py`, `deps.enforce_turnstile`, auth forms + support report, env vars | Expand to all abuse-prone/public endpoints; add client-side UX/retry; monitor failures. |
| Cloudflare Access | 🟡 | `SPMS_CF_ACCESS_ENABLED` guard, `verify_cloudflare_access_request()`, optional JWT/JWKS verify (`SPMS_CF_ACCESS_JWT_VERIFY`, PyJWT), diagnostics, docs | Trusted-edge header-presence fallback by default; optional in-app JWT verification when configured. Still recommend edge enforcement and integration tests. |
| R2 | ✅ | `storage.R2StorageBackend` (presigned URLs, lifecycle), tenant-prefixed mirrors for exports/invoices/backups/support, files route R2 streaming, `scripts/storage_lifecycle.py`, `scripts/tenant_backup.py --upload/--restore-from-storage` | Bucket provisioning/credentials are external (`deploy/terraform/cloudflare`). |
| Workers/Pages | 🔒/❌ | Docs mention; app is FastAPI container | Not applicable for core Python app; can be used for landing/docs/edge gateway later. |
| Queues/Workflows/Cron | 🟡 | `jobs.py` worker runtime + Cloudflare Queues/Workflows adapters; nightly maintenance runner for cron/systemd | Real Cloudflare queue bindings are external; in-process scheduler intentionally not embedded. |
| Zero Trust/Tunnel | 🔒 | Deploy docs | Create tunnel, restrict origin ingress, configure Access policies. |
| Email Routing/Workers | 🟡 | `emailer.py` SMTP sender (order/status/abandoned, verification and reset emails) with safe no-op when unconfigured | SMTP/ESP credentials and legal email content are external. |
| Workers AI/AI Gateway | ❌ | Not implemented | Optional; keep assistant grounded and metered. |
| Analytics Engine/Logs/Observability | 🟡 | `/metrics` Prometheus endpoint, structured request logs with request ids, alert rules, SLO/runbook docs | Long-term metrics storage/dashboards are external (Prometheus/Grafana). |

## Acceptance criteria (plan §16) - current assessment

| Criterion | Status | Notes |
|---|---:|---|
| New tenant can sign up, subscribe, access only their tenant data | ✅/🟡 | Signup + verification + approval + provisioning + file-per-tenant isolation implemented; manual subscription records (no payment gateway). |
| Rooms/POS/users/storage/assistant limits enforced in backend and tested | ✅ | Service-layer checks across resources; plan-aware features; tests in `tests/test_issue150_completion.py`, `test_entitlements_coverage.py`, `test_saas_entitlements_wiring.py`. |
| Files/exports/backups in R2/object storage with tenant scoping | ✅ | Tenant-prefixed keys on write mirrors, presigned URLs, per-tenant backup upload/restore. |
| Backup and restore drill passes for a test tenant | ✅ | Automated drill (`tests/test_restore_drill.py`) + tenant backup roundtrip tests; quarterly operational checklist `docs/RESTORE_REHEARSAL.md`. |
| Observability, rate limiting, Turnstile, Access controls active | 🟡 | App metrics/SLO/alerts + rate limiting/Turnstile/Access implemented; edge WAF/Access policy configuration external. |
| Self-hosted/local mode remains functional and tested | ✅ | Default preserved; local mode remains unlimited/offline-first; full suite run before release. |

## Validation performed in this workspace

```bash
PYTHONPATH=src python3 -m pytest tests/test_cloudflare.py tests/test_cloud_foundations.py tests/test_saas_phase2_scaffolds.py tests/web/test_saas_phase2_web.py tests/test_jobs.py tests/test_tenant_scaffold.py tests/test_migrate_sqlite_to_postgres.py -q
# 56 passed, 1 warning

python3 -m py_compile ui/web/routes/files.py ui/web/routes/support.py ui/web/server.py src/app_core/cloudflare.py src/app_core/storage.py src/app_core/jobs.py src/app_core/tenant.py scripts/migrate_sqlite_to_postgres.py
# OK
```

## Recommended next implementation order (remaining work)

1. **External provisioning**: apply `deploy/terraform/cloudflare` in the real account; configure WAF/Access policies and SMTP.
2. **Legal/compliance**: counsel-reviewed ToS/Privacy/DPA (`docs/SAAS_BETA.md` outlines).
3. **Scale/optimization (P5)**: Postgres target decision, read scaling, custom domains/SSO, cost optimization.
4. **Tracing**: optional OpenTelemetry collector at the proxy if distributed traces are needed.
