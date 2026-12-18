# ADR-004: Deployment modes (local-first, containerized SaaS, Cloudflare edge)

- Status: Accepted
- Date: 2026-12-17
- Issue: #150 (Phase 7 docs)
- Related: ADR-001 (tenancy), ADR-003 (storage and backups)

## Context

SPMS started as a **local-first, single-tenant** SQLite/web-server product
installed on a property's own machine (or small host) and grew a multi-tenant
hosted story (`saas_tenants`, per-tenant data directories, public signup).
`CLOUD_SAAS_MASTER_PLAN.md` §5.1 defines three deployment modes:

| Mode | Primary use | Characteristics |
| --- | --- | --- |
| **Local / on-prem** | Primary today | Operator-owned host, SQLite file, no subscription |
| **Cloud SaaS** | Growth path | Browser access, central deploy, tenant isolation, subscription entitlements |
| **Demo** | Evaluation | Seeded demo data, restricted writes |

`app_core.mode` exposes the active mode (`SPMS_MODE` = `local` / `demo` /
`cloud`) and is read by entitlements, storage key prefixing, and feature
flags. Two SaaS architecture options were on the table:

- **Option A (recommended MVP):** containerized SPMS (FastAPI + SQLite) behind
  the Cloudflare edge (Tunnel/Access/WAF/Turnstile, R2 for artifacts).
- **Option B (long-term):** Cloudflare-native rewrite (Workers/D1/Durable
  Objects/Queues).

## Decision

**Ship Option A now, keep the codebase compatible with an eventual Option C
(hybrid) evolution.**

1. The product remains one FastAPI app with one SQLite file per tenant,
   deployable as: a local desktop/server install, a Docker/Compose service, or
   a Helm/Kubernetes workload behind the Cloudflare edge.
2. Cloudflare provides the edge layer (DNS, TLS, Tunnel, Access, WAF,
   Turnstile, R2, Queues-compatible async) without owning business data.
3. `SPMS_MODE` selects policy (plan defaults, storage prefixes, feature
   flags); it never changes schema or data location rules beyond what
   `app_core.tenant` and `app_core.paths` already decide.
4. Postgres remains an optional migration target (`SPMS_POSTGRES_URL`), not a
   deployment requirement; the SQLite path stays first-class.
5. No external payment gateway: subscription/entitlement changes are
   backend-authoritative, recorded manually in the tenant control plane.

## Consequences

- One codebase, one test suite, and one data format across local, demo, and
  hosted deployments; a tenant can be exported/restored between them.
- The edge adds security (Access, Turnstile, WAF) with no application rewrite,
  at the cost of Cloudflare coupling for the hosted story (documented in
  `deploy/cloudflare/`).
- Cloud-native features (Queues/Workflows) must stay behind adapter
  interfaces (`app_core.jobs`) so the local mode keeps working.
- Scaling beyond a single process per tenant (multiple writers, shared DB)
  would force a Postgres/Workers revisit; tracked in ADR-001/ADR-003.

## Alternatives considered

- **Cloudflare-native rewrite first (Option B).** Rejected for now: the
  Python business logic, SQLite invariants, and existing test suite are the
  product's value; a rewrite would duplicate them before the SaaS market is
  proven.
- **Local-only forever.** Rejected: blocks the hosted/subscription path the
  product is explicitly growing into.
- **Postgres-only deployment.** Rejected: heavier ops for single-property
  installs and not required for correctness at current scale.
