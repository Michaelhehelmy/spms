# SPMS Cloud SaaS — Master Implementation Plan

**Status:** Draft planning artifact + in-repo scaffolds underway (see `docs/CLOUD_IMPLEMENTATION_STATUS.md`)  
**Date:** 2026-12-01  
**Owner:** SPMS core team  
**Related:** `README.md`, `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/SECURITY.md`, `docs/PRODUCTION_ROADMAP.md`, `docs/CLOUD_IMPLEMENTATION_STATUS.md`

## 1) Executive summary

This plan defines how to evolve SPMS from a **local-first, single-tenant, SQLite/web-server product** into a **cloud-hosted SaaS** ("no install") with **subscription-based entitlements** (for example: more rooms than X, more POS items than Y, more users/storage/assistant usage).

The plan is intentionally pragmatic:

- **Preserve SPMS invariants:** grounded assistant, no silent writes/uploads, explicit confirmation for writes, CSRF/unlock/sensitive-action protections, auditability, data safety.
- **Minimize rewrite risk first:** start with a cloud-hostable architecture that reuses `app_core` and FastAPI where possible.
- **Use Cloudflare where it fits:** edge/security/CDN/R2/Queues/Turnstile/Access/observability; be explicit about free-tier limits and where paid services become necessary.
- **Make entitlements authoritative in backend services:** UI limits are not enough.

## 2) Goals

1. **No-install SaaS:** users access SPMS via browser; Cloudflare handles edge, TLS, DNS, CDN, baseline protection.
2. **Multi-tenancy:** strict tenant isolation for data, files, exports, backups, audit logs, settings, and assistant context.
3. **Subscription & entitlements:** plans enforce limits (rooms, POS items/SKUs, users, storage, assistant usage, retention, features).
4. **Operational SaaS readiness:** backups/restore, observability, support, migrations, manual payment audit, abuse protection, incident/runbook discipline.
5. **Safe migration path:** incremental rollout from current local-first product without breaking existing self-hosted users.

## 3) Non-goals (initial phases)

- Full Cloudflare-native rewrite of all Python/FastAPI logic in phase 1.
- "All free forever" production SaaS. Free Cloudflare tiers are suitable for prototype/edge/control-plane; production scale will require paid tiers.
- Replacing SPMS business rules with opaque AI behavior. Assistant remains grounded and policy-gated.
- Silent data migration or silent tenant provisioning.

## 4) Current-state constraints (repo-grounded)

| Current state | Source | Cloud/SaaS implication |
|---|---|---|
| FastAPI + HTMX/Jinja web UI, shared backend in `src/app_core/` | `README.md`, `docs/ARCHITECTURE.md` | Reuse backend possible in containerized SaaS; Workers-native rewrite is major. |
| SQLite local file, single writer, web must run `--workers 1` | `README.md`, `docs/DEPLOYMENT.md` | Must move to multi-tenant DB strategy (managed Postgres/MySQL or carefully designed D1/DO). |
| Runtime data in local `PM_DATA_DIR` (DB/exports/invoices/backups) | `README.md`, `docs/DEPLOYMENT.md` | Move objects to R2/object storage; DB backups/export jobs become managed. |
| CSRF, unlock/super-password, sensitive-action gates, safe downloads | `docs/ARCHITECTURE.md`, `docs/web_authz_matrix.md` | Preserve and extend for tenant users/RBAC/manual-payment/admin actions. |
| Assistant grounded with guarded writes, training-data sharing opt-in | `assistant.md`, settings/routes | Keep grounding; add tenant-aware context boundaries and usage metering. |
| Git FF-only in-app updates | `README.md`, `docs/UPDATES.md` | SaaS uses central CI/CD deploys and feature flags; self-hosted keeps git update path. |

## 5) Target product model

### 5.1 Deployment modes

| Mode | Target | Notes |
|---|---|---|
| **Self-hosted/local (existing)** | Continue supported | SQLite/local data dir, git updates, `--workers 1`. |
| **Cloud SaaS (new)** | Primary growth path | No install, browser access, central deploy, tenant isolation, subscription entitlements. |
| **Dedicated/enterprise (later)** | Optional | Single-tenant dedicated DB/container, custom domain, stronger SLA/compliance. |

### 5.2 Subscription/entitlement examples

| Entitlement | Example free/starter | Example paid |
|---|---:|---:|
| Rooms | 5 | 20 / 50 / unlimited |
| POS items/SKUs | 50 | 500 / 5,000 / unlimited |
| Users/staff seats | 2 | 10 / 25 / custom |
| Storage (exports/invoices/uploads) | 1 GB | 10 GB / 100 GB |
| Assistant requests/month | 100 | 2,000 / 20,000 |
| Backup retention | 7 days | 30 / 90 days |
| Custom domain / SSO / audit export | No | Plan-dependent |

> Final limits/prices are product decisions; this plan defines the enforcement architecture.

## 6) Architecture options & recommendation

### Option A — Containerized SPMS + Cloudflare edge (Recommended MVP)

**Summary:** Keep FastAPI/Python `app_core` largely intact, run as container/service, put Cloudflare in front for edge/security/static/files/async.

- **Compute:** Cloudflare Containers (Workers Paid) or external container host behind Cloudflare. 
- **DB:** Managed Postgres (Neon/Supabase/RDS/Cloud SQL) initially; Hyperdrive optional if Workers/edge access pattern fits.
- **Objects:** Cloudflare R2 for exports/invoices/backups/attachments.
- **Edge:** Cloudflare CDN/WAF/SSL/DNS/Turnstile/Rate Limiting/Access for admin.
- **Async:** Queues/Workflows/Cron Triggers for emails, exports, backups, metering.
- **Pros:** lowest rewrite risk, reuses SPMS business logic, fastest path to SaaS.
- **Cons:** not fully free; requires operational DB/hosting.

### Option B — Cloudflare-native rewrite (Long-term option)

**Summary:** Rebuild on Workers + DO/D1 + R2.

- **Control plane:** D1 for tenants/users/plans/entitlements.
- **Tenant data plane:** Durable Object per tenant (SQLite-backed DO) for strong isolation/coordination.
- **Files:** R2. **Async:** Queues/Workflows. **Auth:** custom/IdP.
- **Pros:** edge-native, strong per-tenant isolation, elegant long-term platform.
- **Cons:** major rewrite of Python business logic; free-tier limits tight; high migration/testing cost.

### Option C — Hybrid incremental

**Summary:** Workers gateway/BFF in front, Python core behind, gradually extract services.

- **Pros:** incremental, can move auth/entitlements/files/async first.
- **Cons:** two runtimes, more operational complexity.

### Recommendation

**Adopt Option A for MVP, design for Option C evolution.**  
Rationale: SPMS already has substantial Python business logic, SQLite assumptions, and tests. A containerized SaaS preserves value while adding tenant/subscription-entitlement layers. Cloudflare should be used aggressively for free/low-cost edge capabilities (DNS/CDN/SSL/WAF/Turnstile/R2/Queues/Pages), while compute/DB are chosen for correctness.

## 7) Cloudflare capability plan (free-first, paid-aware)

> Verify current limits/pricing in Cloudflare docs before implementation. Values below are planning-level and based on docs retrieved 2026-12-01.

| Cloudflare capability | Free/plan note | SPMS use | Phase | Gate |
|---|---|---|---|---|
| DNS/CDN/SSL/HTTP(S) | Free zone baseline | Public SaaS domain, TLS, caching static assets | P0 | Domain + TLS active |
| WAF/DDoS/bot baseline | Free baseline; advanced paid | Protect login/signup/API/assistant endpoints | P0 | Baseline rules enabled |
| Turnstile | Free widget | Signup/login/contact/report/abuse-prone forms | P0 | Tokens verified server-side |
| Pages | Free plan limits apply | Landing/docs/status/marketing; optional SPA | P0 | Static deploy pipeline |
| R2 | 10GB-month, 1M Class A, 10M Class B, free egress | Exports, invoices, backups, attachments, dataset packages | P1 | Object storage abstraction |
| Workers (edge) | 100k req/day, 10ms CPU on Free | Lightweight edge checks, redirects, webhooks, feature flags | P1/P2 | Keep heavy logic out of free Worker CPU limits |
| Queues | 10k ops/day, 24h retention on Free | Async export/email/backup/webhook/metering jobs | P1 | Idempotent consumers |
| Workflows | 3k steps/day, 1GB-month on Free | Onboarding/provisioning/backup/report workflows | P2 | Step idempotency |
| Cron Triggers | Included; limits apply | Trial expiry, metering rollups, cleanup, backup checks | P1 | Observed runs + alerts |
| Zero Trust Access | Free up to 50 users (verify) | Admin/staging/support/internal tools | P0/P1 | Admin paths protected |
| Email Routing | Free | Inbound support/billing aliases | P1 | Routing tested |
| Email Workers/Email Service | Product-specific; verify | Transactional email/support pipelines | P2 | Spam/deliverability checks |
| Workers AI | 10k Neurons/day free | Optional assistant classification/rephrase; grounded only | P3 | No silent writes; usage metered |
| AI Gateway | Free/control plane (verify) | LLM routing/cache/rate/observability | P3 | Provider keys secured |
| Analytics Engine | Verify limits/pricing | Usage telemetry/metering events | P2 | Not billing source of truth |
| Workers Logs/Observability | Free/paid allocations | Debugging, audit pipeline, alerts | P1 | PII/secrets redacted |
| KV | 100k reads/day, 1k writes/day on Free | Edge config/cache/flags | P2 | Not primary transactional DB |
| D1 | 5M reads/day, 100k writes/day, 5GB, 10 DBs free | Prototype/control plane only; not main multi-tenant DB initially | P2/exp | Do not overcommit |
| Durable Objects (SQLite) | Free tier exists; limits apply | Per-tenant coordination/idempotency/counters/locks | P3/exp | Evaluate carefully |
| Containers | Workers Paid / usage-based | Run existing FastAPI app with minimal rewrite | P1 alt | Cost/ops approved |
| Browser Rendering | Usage-based; verify | PDF/screenshot generation if needed | P3 | Cost guardrails |

## 8) Target SaaS reference architecture (MVP)

```text
Users/Browsers
  -> Cloudflare DNS/CDN/WAF/Turnstile
  -> Cloudflare Pages (landing/docs) and/or Edge Worker (light routing/auth checks)
  -> App Service (FastAPI + app_core, containerized, single logical app; internal scaling strategy later)
      -> Managed DB (Postgres; tenant_id scoped tables / RLS where appropriate)
      -> R2 (exports/invoices/attachments/backups)
      -> Queue/Workflow (async jobs)
      -> Email provider/Cloudflare Email Service
      -> Observability (logs/metrics/traces/alerts)
  -> No external payment gateway; guests pay manager; manual payment records; backend entitlement updates
  -> Admin/Support protected by Cloudflare Access
```

### Key architecture rules

- **Tenant ID everywhere:** every table, object key, cache key, job payload, log/audit record.
- **Entitlement checks in service layer:** before create/import/upload/assistant usage; UI mirrors but does not enforce alone.
- **Idempotent jobs:** retry-safe jobs must not duplicate state.
- **No silent destructive actions:** backups/restores/migrations/deletes require explicit operator flows.
- **Preserve self-hosted mode:** do not break local SQLite/`--workers 1` path.

## 9) Data & tenancy design

### 9.1 Tenancy model

| Model | Use | Decision |
|---|---|---|
| Shared DB, shared schema, `tenant_id` column + indexes + RLS/policies | MVP default | **Recommended** for speed/cost; requires strict code discipline/tests. |
| Shared DB, schema-per-tenant | Mid-stage | Possible for larger tenants/isolation; migration complexity. |
| DB-per-tenant | Enterprise/dedicated | Strong isolation; higher ops/cost. |
| DO-per-tenant (Cloudflare-native) | Future experiment | Consider for edge-native rewrite or specific coordination workloads. |

### 9.2 Data classification

| Data | Storage | Notes |
|---|---|---|
| Transactional business data | Managed DB | Guests, reservations, rooms, POS, inventory, accounting, audit. |
| Files/exports/invoices/backups | R2/object storage | Tenant-prefixed keys; signed/authorized download paths. |
| Secrets/API keys | Secret manager/env/Cloudflare secrets | Never in DB plain text unless encrypted by design. |
| Assistant sessions/feedback/training data | DB + controlled export packages | Tenant-scoped; opt-in sharing remains explicit. |
| Usage/metering events | DB + Analytics Engine (optional) | DB authoritative for billing/entitlements. |

### 9.3 Migration strategy

1. **Introduce tenant-aware schema** in app_core/db migrations (additive, backward-compatible for self-hosted single-tenant default).
2. **Build data access guards**: require tenant context in service methods for SaaS mode.
3. **Add export/import/migration tools** from local SQLite to cloud DB.
4. **Validate with integrity/doctor checks** before cutover.
5. **Run dual-write/read verification** only where safe; prefer staged migration with checksums/counts.

## 10) Subscription and entitlement enforcement (Paymob optional, env-gated)

### 10.1 Billing components

- **Payment gateway (optional, env-gated):** Paymob may be enabled via `PAYMOB_*` environment variables for hosted payments/payouts. When disabled, manual payments remain fallback. Backend management is not a payment processor; guests pay the manager; payment entries are manual; no payment webhook is required. Cloudflare is not the billing system of record.
- **Plans/prices:** backend subscription plan/entitlement definitions only; optional Paymob integration/price IDs are env-gated and not required.
- **No required payment webhook:** entitlement changes are administered/backend-authoritative; optional Paymob webhooks are verified via `PAYMOB_HMAC_SECRET` when enabled.
- **Customer portal:** upgrade/downgrade/cancel/payment method.

### 10.2 Entitlement enforcement points

| Limit | Enforcement point | Behavior |
|---|---|---|
| Rooms | room create/import/activate | Block above limit with upgrade message; allow read/manage existing per policy. |
| POS items/SKUs | inventory/POS item create/import/activate | Block new active items above limit. |
| Users/seats | invite/create user/activate | Block new active seats above limit. |
| Storage | upload/export/invoice/backup generation | Block or warn by plan; track bytes. |
| Assistant requests | assistant ask/action endpoints | Meter per tenant/month; soft warn then hard cap by plan. |
| Feature flags | service/route guards | Plan/tenant feature gate; audited. |

### 10.3 Metering rules

- **Authoritative counters in DB** (or transactional counters) for entitlement-critical limits.
- **Analytics Engine/events optional** for observability, not source of truth.
- **Idempotent increments/decrements** for create/delete/void flows.
- **Reconciliation job** nightly to recompute counters from source tables.

## 11) Security, privacy, and compliance

- Preserve CSRF, unlock/super-password, sensitive action confirmations, safe download/path checks.
- Add tenant RBAC: owner/admin/staff/read-only/support (internal).
- Encrypt secrets at rest; TLS everywhere; HSTS at edge.
- Turnstile on public abuse-prone forms.
- Rate limit login/reset/API/assistant endpoints (edge + app).
- Audit log for auth, entitlement changes, manual payment corrections, admin actions, exports, restores, permission changes.
- PII/data retention policies per tenant/plan; explicit deletion/export flows.
- Backups encrypted; restore drills; no destructive one-click restore.
- Support diagnostics remain sanitized; no secrets/DB dumps by default.

## 12) Observability & operations

| Area | Tooling | Minimum |
|---|---|---|
| App logs | structured JSON logs | request id, tenant id, actor, route, latency, status, error code |
| Metrics | Prometheus/hosted metrics/Analytics Engine | latency, errors, queue depth, job failures, DB health, usage counters |
| Alerts | Pager/Slack/email | 5xx spike, DB down, queue backlog, backup failure, webhook failure |
| Traces | OpenTelemetry optional | request/job traces for slow paths |
| SLOs | service targets | availability, p95 latency, job success, backup success |

## 13) Implementation phases & milestones

### P0 — Foundations & decisions (1–2 weeks)
- [ ] Approve Option A MVP + Option C evolution.
- [ ] Choose DB (managed Postgres recommended), object storage (R2), subscription entitlements (no payment gateway), hosting.
- [ ] Create RFC/issues for tenancy, entitlements, auth, migration.
- [ ] Define plan tiers and entitlement matrix.
- **Exit gate:** architecture decision record approved.

### P1 — SaaS core skeleton (2–4 weeks)
- [ ] Add tenant model/migrations (single default tenant for self-hosted compatibility).
- [ ] Add tenant context middleware/service guard.
- [ ] Add R2/object storage abstraction for exports/invoices/backups.
- [ ] Add Cloudflare edge baseline: DNS/TLS/WAF/Turnstile/Access for admin.
- [ ] Add job queue abstraction (Queue/worker/cron).
- **Exit gate:** app boots in SaaS mode with tenant context; self-hosted tests still pass.

### P2 — Billing & entitlements (2–4 weeks)
- [ ] Backend plan/subscription entitlement model (no payment gateway); manual payment recording only.
- [ ] Webhook ingestion with signature verification + idempotency.
- [ ] Entitlement service and enforcement in rooms/POS/users/storage/assistant.
- [ ] Usage counters + reconciliation job.
- [ ] Upgrade/downgrade UX and admin override/audit.
- **Exit gate:** over-limit operations blocked correctly; webhook replay safe.

### P3 — Data migration & multi-tenant operations (3–6 weeks)
- [ ] SQLite -> cloud DB migration tooling with checksums/counts/integrity checks.
- [ ] Tenant provisioning workflow.
- [ ] Backup/restore per tenant to R2; restore drill.
- [ ] Observability dashboards/alerts/runbooks.
- **Exit gate:** test tenant migration and restore drill pass.

### P4 — Public SaaS beta (2–4 weeks)
- [ ] Signup/onboarding, email verification, password reset, support flow.
- [ ] Rate limiting/abuse controls/Turnstile coverage.
- [ ] Legal/compliance basics: ToS, privacy, data retention, DPA/process as needed.
- [ ] Beta monitoring and incident response.
- **Exit gate:** beta checklist green; no P0/P1 security/data-loss issues.

### P5 — Scale & optimization (ongoing)
- [ ] Performance tuning, read replicas/caching where safe.
- [ ] Extract hot paths to Workers/DO where beneficial.
- [ ] Advanced plans: SSO, custom domains, dedicated tenants, audit exports.
- [ ] Cost optimization against Cloudflare/DB/storage usage.

## 14) Workstreams & initial backlog

### A. Product/Architecture
- [ ] ADR: SaaS deployment mode (Option A).
- [ ] ADR: tenancy model (shared schema + tenant_id).
- [ ] ADR: no external payment gateway; backend entitlement source of truth; manual-only guest payments.
- [ ] ADR: file/object storage abstraction.

### B. Backend/core
- [ ] Tenant context object and service guard helpers.
- [ ] Add `tenant_id` migrations for core tables (additive, default tenant for self-hosted).
- [ ] Entitlement checks in room/inventory/user/upload/assistant flows.
- [ ] Idempotent webhook/job framework.

### C. Data/storage
- [ ] R2 storage adapter for exports/invoices/backups.
- [ ] Migration CLI: SQLite -> Postgres with verification.
- [ ] Backup/restore commands and runbook.

### D. Edge/security
- [ ] Turnstile integration on public forms.
- [ ] Cloudflare Access for admin/staging.
- [ ] Rate-limit policy for auth/API/assistant.
- [ ] Security headers/CSP review for cloud mode.

### E. Billing/ops
- [ ] No external payment integration; verify manual-only payment recording + backend entitlement audit.
- [ ] Usage metering/reconciliation jobs.
- [ ] Observability dashboards and alerts.
- [ ] Support/incident runbooks.

## 15) Risks & mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| SQLite assumptions leak into SaaS | Data corruption/concurrency bugs | Tenant-aware DB layer, transaction/idempotency tests, migration verification. |
| Entitlement bypass in service layer | Revenue leakage/abuse | Central entitlement checks, tests, audit logs, reconciliation. |
| Multi-tenant data leak | Critical security incident | tenant_id everywhere, RLS/guards, tests, scoped object keys, access reviews. |
| Free-tier overcommit | Outages/throttling | Design with paid thresholds; monitor usage; fail gracefully. |
| Rewrite too large | Delivery stall | Option A MVP; incremental extraction. |
| Manual payment correction/out-of-order entries | Wrong balances/entitlements | Audited manual payment records, corrections/voids, reconciliation; no external payment webhook. |
| Backup/restore untested | Data loss | Scheduled backups, restore drills, checksums, runbooks. |

## 16) Acceptance criteria (program-level)

The cloud SaaS MVP is ready for limited beta when:

1. A new tenant can sign up, subscribe, and access only their tenant data.
2. Rooms/POS/users/storage/assistant limits are enforced in backend services and tested.
3. Subscription plan changes are backend-authoritative/audited; no payment-gateway webhook; guest payments are manual.
4. Files/exports/backups are stored in R2/object storage with tenant scoping.
5. Backup and restore drill passes for a test tenant.
6. Observability, rate limiting, Turnstile, and admin access controls are active.
7. Self-hosted/local mode remains functional and tested.

## 17) Immediate next actions

1. Create GitHub tracking issue/epic for this plan.
2. Add ADRs for deployment mode, tenancy, entitlements, and storage.
3. Implement entitlement model scaffold in `app_core` (no payment integration).
4. Prototype R2 storage adapter behind an interface.
5. Draft migration CLI contract for SQLite -> managed Postgres.

---
*This is a planning document. Verify Cloudflare limits/pricing and legal/compliance requirements before production commitments.*
