# Production Readiness — Hosted SPMS OS Cloud

**Status:** Living document (launch plan for the hosted multi-tenant deployment)
**Last updated:** 2026-12-22
**Audience:** Operators, release owners, on-call.
**Related:** [Hosted deployment runbook](runbooks/HOSTED_DEPLOYMENT.md), [Cloud ops](SPMSOS_CLOUD_OPS.md), [Oracle/Cloudflare setup](ORACLE_CLOUD_SHELL_SETUP.md), [Go-live checklist](GO_LIVE_CHECKLIST.md), [Threat model](THREAT_MODEL.md), [Observability](OBSERVABILITY.md), [Backup/restore](BACKUP_RESTORE.md), [SaaS beta](SAAS_BETA.md), [Implementation status](CLOUD_IMPLEMENTATION_STATUS.md).

This is the single launch plan for the hosted product: tenants at
`https://<tenant>.spmsos.com`, public pages at
`https://<tenant>.spmsos.com/public`, operator/registration host at
`https://app.spmsos.com`, landing at `https://spmsos.com`.

> **Evidence convention.** "Repo" evidence can be re-checked by anyone from a
> checkout. "Operator" evidence lives in the Oracle Cloud / Cloudflare
> accounts, the VM, or GitHub environment secrets and **cannot be verified
> from the repository**; it is marked as such instead of being claimed.

---

## 1. Architecture as deployed

```text
Browser
  -> Cloudflare edge (DNS/TLS, WAF managed rules, rate limits, Access, Turnstile)
  -> cloudflared tunnel (no inbound 80/443 on the origin)
  -> Oracle Cloud VM
       spms-web.service: uvicorn ui.web.server:app
       127.0.0.1:8000 --workers 1 (SQLite, single writer)
         -> /var/lib/spms/property_manager.db        control DB + default tenant
         -> /var/lib/spms/tenants/<slug>/property_manager.db   one file per tenant
         -> /var/lib/spms/backups/<slug>/...          local backup snapshots
         -> R2 (S3-compatible)                        backup uploads + media mirrors
  -> (out of band) Prometheus/Grafana on the VM, OCI Logging for logs
```

| Component | As deployed | Source of truth |
| --- | --- | --- |
| Compute | Oracle Cloud VM, systemd unit `spms-web.service`, uvicorn `--workers 1`, loopback `127.0.0.1:8000` | `.github/workflows/oracle-provision.yml`, [runbook](runbooks/HOSTED_DEPLOYMENT.md) §4 |
| Ingress | `cloudflared` tunnel; Cloudflare terminates TLS. No public origin ports. | [deploy/cloudflare/README.md](../deploy/cloudflare/README.md), `deploy/cloudflare/cloudflared-config.example.yml` |
| Edge config | `spmsos.com` zone: `*.spmsos.com`, apex, `app.spmsos.com` proxied to the tunnel; Access apps per tenant/operator host; WAF + rate limiting ruleset | `deploy/terraform/cloudflare/` (`main.tf`, `access.tf`, `waf.tf`) |
| Tenant routing | Host header -> exact alias -> `<tenant>.<base-domain>` slug -> opt-in header. Access identity outranks host when enabled and must agree. | `src/app_core/tenant.py` (`resolve_tenant_from_request`), `ui/web/server.py` |
| Tenancy isolation | **File per tenant** (`tenants/<slug>/property_manager.db`); strict mode refuses to fall back to the default DB | `src/app_core/db.py` (`effective_db_path`), `src/app_core/paths.py` (`tenant_data_dir`), [ADR-001](adr/ADR-001-tenancy.md) |
| Control plane | `saas_tenants` registry in the default DB; registration, approval, plans, subscriptions | `src/app_core/tenant.py`, `ui/web/routes/saas.py` |
| Object storage | Optional R2 backend (`SPMS_STORAGE_BACKEND=r2`), tenant-prefixed keys, presigned downloads | `src/app_core/storage.py`, [deploy/cloudflare/README.md](../deploy/cloudflare/README.md) §5 |
| Config | `/etc/spms/spms.env` (root `600`), managed with "never overwrite existing values" contract | `.github/workflows/oracle-provision.yml`, [runbook](runbooks/HOSTED_DEPLOYMENT.md) §3 |
| Deploy | GitHub Actions `oracle-provision.yml` on dispatch or after green CI on `main`, environment `oracle` | `.github/workflows/oracle-provision.yml` |
| Backups | `scripts/tenant_backup.py --all-tenants --upload --retain N` + manifest; `scripts/restore_drill.py` | [BACKUP_RESTORE.md](BACKUP_RESTORE.md) §9–11 |
| Observability | `/metrics` (token-protected), Prometheus rules, Grafana dashboard, SLOs, OCI Logging shipping | `src/app_core/metrics.py`, `deploy/monitoring/`, [OBSERVABILITY.md](OBSERVABILITY.md) |

Deployment shape decisions are recorded in `docs/adr/` (ADR-001 tenancy,
ADR-003 storage/backups, ADR-004 deployment modes, ADR-005 entitlements).

---

## 2. Service level objectives

| SLO | Target | How it is measured | Current mechanism |
| --- | --- | --- | --- |
| Availability | **99.5% / month** (~3.6 h error budget) | `up{job="spms"}` scrapes and 1 − 5xx ratio from `spms_http_requests_total` | Single VM + single process: no redundancy yet. Alerts in `deploy/monitoring/prometheus-rules.yaml`. |
| Request success | 99% over 30 days | 1 − 5xx ratio | Same |
| Latency | p95 < 1 s, p99 < 2.5 s | `spms_http_request_duration_seconds` | Same |
| Durability (RPO) | **15 minutes** | Newest verified backup / WAL checkpoint age (`spms_backup_age_hours` is the safety net) | Nightly snapshots alone give ~24 h. **15 min requires Litestream WAL shipping or much more frequent backup runs** (see §5, open item). |
| Recovery (RTO) | **1 hour** | Measured `rto_seconds` in a restore drill report | Tooling exists (`scripts/restore_drill.py`); the measured operational number must be recorded per drill. The per-tenant drill target in [BACKUP_RESTORE.md](BACKUP_RESTORE.md) §11 (<30 min/tenant) is stricter than the platform SLO. |

The SLO definitions also live in [OBSERVABILITY.md](OBSERVABILITY.md) §3.
Error-budget policy: a burn alarm (5xx or `SPMSDown`/`SPMSMetricsAbsent`) pauses
feature rollout and prioritizes reliability work.

---

## 3. Workstream status

Legend: **DONE** = implemented and evidenced; **PARTIAL** = code/tooling exists
but an operational step is outstanding; **OPEN** = not done / no evidence;
**EXTERNAL** = cannot be verified from the repo (operated in cloud accounts).

| # | Workstream | State | Evidence | What remains |
| --- | --- | --- | --- | --- |
| W1 | Infrastructure & host | **DONE (operator)** | Oracle VM exists and runs `spms-web.service` in hosted mode (operator report). Repo: `oracle-provision.yml`, hardened unit in the runbook. | Capacity headroom check; tenant-per-host ceiling documented. |
| W2 | Runtime hosted config | **DONE (operator) / PARTIAL (secrets)** | `/etc/spms/spms.env` contract (`SPMS_MODE=cloud`, host routing, strict tenant, loopback, proxy trust, job worker) written by the deploy. | Manual secrets confirmed present (Turnstile, Access AUDs, metrics/MCP tokens). |
| W3 | Tenancy & lifecycle | **DONE (code) / PARTIAL (ops)** | Register/verify/approve/reject/provision, suspend/resume, offboard with export, plan/subscription APIs (`src/app_core/tenant.py`), UI (`ui/web/routes/saas.py`), CLI (`scripts/approve_tenant.py`, `scripts/provision_tenant.py`), tests (`tests/test_tenant_lifecycle.py`, `tests/test_tenant_routing.py`, `tests/test_tenant_isolation_matrix.py`). | End-to-end lifecycle rehearsal on the hosted VM with a real tenant, including Access sync and offboard. |
| W4 | Plans & entitlement enforcement | **DONE (code) / PARTIAL (ops)** | `entitlements.PLAN_DEFINITIONS` (`local_free`, `demo`, `starter`, `pro`, `enterprise`), service-layer checks, subscription statuses (`trial/active/past_due/canceled`), plan audit history, `/saas/tenants` + `/settings/subscription`. | Commercial plan/price decisions, billing process, and an enforcement spot-check on the live instance. |
| W5 | Backups & DR | **PARTIAL** | `tenant_backup.py --all-tenants --upload --retain`, manifest + sha256, `restore_drill.py`, automated CI drill (`tests/test_restore_drill.py`, `.github/workflows/restore-rehearsal.yml`), R2 lifecycle/lock guidance (`BACKUP_RESTORE.md` §10–11). | Production timer actually scheduled; R2 versioning + object lock enabled; an operational drill report with measured RTO recorded; RPO 15 min mechanism (Litestream or frequent runs). |
| W6 | Observability & alerting | **PARTIAL** | `/metrics`, Prometheus rules, Grafana dashboard, SLOs, structured logs with request/trace ids, OCI Logging guidance. | `SPMS_METRICS_TOKEN` set; Prometheus scraping the VM; Alertmanager route that **pages** on-call; a fired test alert acknowledged. |
| W7 | SaaS plane | **PARTIAL** | Signup (`/register`), email verification, approval UI/CLI/workflows, password reset, 2FA, support reports, subscription page, tenant backups. | Production SMTP/ESP configured; abuse/takedown process; support SLA and channels; registration feature flag decision (`SPMS_TENANT_REGISTRATION_ENABLED`). |
| W8 | Edge & security | **PARTIAL / EXTERNAL** | Terraform for tunnel ingress, wildcard DNS, Access apps/policies, WAF managed ruleset, rate limits, optional R2 bucket; Turnstile and Access guards in app (`src/app_core/cloudflare.py`, `ui/web/server.py`). | Confirm applied state in the Cloudflare account; AUDs in `SPMS_CF_ACCESS_AUD`; Turnstile keys; Access exempt-host list; independent security review/pentest. |
| W10 | Edition awareness (local vs hosted surfaces) | **DONE (code)** | `mode.get_edition()/capabilities()` derives hosted from `SPMS_MODE` (override `SPMS_EDITION`); hosted hides/gates model training, bundles, updates, demo/reset, seed import, backups and platform-scope settings (`_seed_data.PLATFORM_SETTING_KEYS`) while local keeps everything (`tests/test_edition_awareness.py`). | Admin console at `admin.spmsos.com` to manage the platform-gated surfaces for all tenants (see the admin-console design); set `SPMS_EDITION=hosted` explicitly in the hosted env if desired (already derived from `SPMS_MODE=cloud`). |
| W9 | Legal, compliance & launch ops | **OPEN** | Drafts only: `docs/legal/*.template.md`, outlines in [SAAS_BETA.md](SAAS_BETA.md). | Counsel review and publication, retention/deletion policy, DPA, status page, incident process, pilot tenants. |

### DONE vs OPEN in one line

- **DONE:** hosted runtime shape, edition-aware surfaces, multi-tenant routing and file isolation, tenant lifecycle APIs, plan/subscription model, backup/restore tooling, metrics/alerts, R2 storage abstraction, Cloudflare edge IaC.
- **OPEN:** operational restore drill with measured RTO, 15-minute RPO mechanism, paging destination, production email, legal documents, pentest, load/capacity validation, pilot tenants.

---

## 4. Go/no-go gates

All gates must be **PASS** (or explicitly waived in writing by the launch
owner with a dated risk acceptance) before opening registration to real
tenants. Status is repo evidence unless marked operator/external; re-check
every gate at the launch review.

| Gate | Pass criterion | Evidence required | Status |
| --- | --- | --- | --- |
| **G1 Hosted env applied** | `spms-web.service` active; `SPMS_MODE=cloud`, host routing, strict tenant, loopback bind, proxy trust in `/etc/spms/spms.env`; `/healthz` + `/readyz` OK locally and via `app.spmsos.com`. | `systemctl status`, curl output, redacted env key list. | Operator-reported live; re-verify at launch. |
| **G2 Tenant isolation** | Tenant A cannot read Tenant B data; unknown host -> 404; unprovisioned tenant never served from default DB; offboard removes registry row + data dir. | Isolation tests + one manual cross-tenant probe on the VM. | Code done; manual probe pending. |
| **G3 Cloudflare wildcard/Access applied** | `*.spmsos.com`, apex, `app` proxied to tunnel; ingress -> `127.0.0.1:8000`; per-tenant Access policy/group with AUD in env; WAF managed rules + rate-limit ruleset active; Turnstile on auth forms. | `terraform plan` clean / dashboard screenshots, `cloudflare_smoke_check.py` output. | Terraform ready; applied state external. |
| **G4 R2 configured** | Bucket exists; app token least-privilege; `SPMS_STORAGE_BACKEND=r2`; upload, presigned download and backup upload verified; versioning + object lock on `backups/`. | `tenant_backup.py --upload` log, `--list-storage`, lifecycle output. | Pending. |
| **G5 Backups scheduled + drill passed** | Nightly `--all-tenants --upload` timer enabled; a real restore drill report with `ok: true`, integrity ok, manifest counts matching, and measured RTO <= 1 h; RPO mechanism documented. | Timer unit + drill JSON report. | Pending (automated CI drill only). |
| **G6 Alerts paging** | Alertmanager route to on-call; a test alert (`SPMSDown` or `SPMSBackupStale`) delivered and acknowledged. | Alert screenshot / incident id. | Pending. |
| **G7 Tenant lifecycle tested** | Register -> verify -> approve -> provision -> first-run setup -> plan change -> suspend/resume -> offboard with archive, all on the hosted instance; Access group synced. | Dated rehearsal log. | Pending (code tested in CI). |
| **G8 Plan enforcement** | Over-limit create/upload blocked in services with upgrade message; `past_due`/`canceled` removes quota; plan change is audited in `plan_history`. | Live spot check + test references (`tests/test_saas_entitlements_wiring.py`). | Pending live check. |
| **G9 Legal docs** | ToS, Privacy Policy, DPA reviewed by counsel; retention/deletion policy published; data-processing roles documented. | Published URLs + counsel sign-off. | Open. |
| **G10 Pentest** | Independent pentest or equivalent security review completed; critical/high findings fixed or accepted with owner + date. | Pentest report + triage. | Pending. |
| **G11 Load/capacity** | Tenant-per-host ceiling documented and a basic load test confirms p95 latency SLO at the ceiling; disk/WAL growth projected. | Load test summary. | Pending. |
| **G12 Pilot tenants** | At least 2–3 pilot tenants onboarded with named support contact, status page, and hypercare window. | Pilot list + support plan. | Pending. |

Suggested minimum for a **limited beta**: G1–G8 and G12, with G9–G11 tracked
as conditions (G9 before any paid tenant, G10 before broad public launch).

---

## 5. Known gaps and risks

1. **RPO 15 min is not met by nightly snapshots.** Either enable Litestream
   WAL shipping to R2 (see [BACKUP_RESTORE.md](BACKUP_RESTORE.md) §9.3) or run
   the backup timer several times per hour for tenant DBs that need it. Until
   then the honest RPO is "since last successful backup" (~24 h).
2. **Single point of failure:** one VM, one process, one SQLite writer. A
   crash or host loss affects every tenant. `Restart=always` covers process
   crashes; host loss needs VM rebuild + restore (RTO target 1 h).
3. **No operational restore drill recorded in the repo.** The automated drill
   exercises the code path, not the operator's ability to rebuild a host.
4. **No independent pentest or load test evidence.** Treat as pending.
5. **Email depends on SMTP configuration**; without it verification/reset
   links must be shared manually by an operator.
6. **Access is the outer gate but header trust is a fallback.** Prefer
   `SPMS_CF_ACCESS_JWT_VERIFY=1`; the header-presence fallback assumes the
   tunnel is the only path to the origin. See [THREAT_MODEL.md](THREAT_MODEL.md).
7. **Secrets governance:** `/etc/spms/spms.env` is root-only; rotation is
   manual and should be rehearsed (`PM_WEB_SECRET_KEY` rotation invalidates
   sessions).

---

## 6. Verification commands

```bash
# On the VM (or via the deploy user)
sudo systemctl status spms-web.service cloudflared.service --no-pager
curl -fsS http://127.0.0.1:8000/healthz && echo OK
curl -fsS http://127.0.0.1:8000/readyz  && echo OK
curl -fsS https://app.spmsos.com/healthz
curl -fsS https://<tenant>.spmsos.com/public
curl -s -o /dev/null -w '%{http_code}\n' https://ghost.spmsos.com/health   # expect 404

# Registry / lifecycle (run as the deploy user with PM_DATA_DIR=/var/lib/spms)
python3 scripts/approve_tenant.py --list
python3 scripts/provision_tenant.py list

# Backups
python3 scripts/tenant_backup.py --all-tenants --upload --retain 14
python3 scripts/tenant_backup.py --list-storage

# Edge smoke check (from a workstation with access)
python3 scripts/cloudflare_smoke_check.py --base-url https://app.spmsos.com \
  --north-star-host app.spmsos.com --tenant-host <tenant>.spmsos.com \
  --base-domain spmsos.com --expect-cloudflare --allow-access-challenge
```

---

## 7. Document map

| Topic | Document |
| --- | --- |
| Deploy / rollback / tenant lifecycle | [runbooks/HOSTED_DEPLOYMENT.md](runbooks/HOSTED_DEPLOYMENT.md) |
| Runbook index | [runbooks/INDEX.md](runbooks/INDEX.md) |
| Incident response / status page | [runbooks/INCIDENT_RESPONSE.md](runbooks/INCIDENT_RESPONSE.md), [runbooks/STATUS_PAGE.md](runbooks/STATUS_PAGE.md) |
| Cloudflare / Access / registration ops | [SPMSOS_CLOUD_OPS.md](SPMSOS_CLOUD_OPS.md) |
| Oracle VM + Cloudflare setup | [ORACLE_CLOUD_SHELL_SETUP.md](ORACLE_CLOUD_SHELL_SETUP.md) |
| Threat model | [THREAT_MODEL.md](THREAT_MODEL.md) |
| Backups / restore / DR | [BACKUP_RESTORE.md](BACKUP_RESTORE.md), [RESTORE_REHEARSAL.md](RESTORE_REHEARSAL.md) |
| Metrics / alerts / SLOs | [OBSERVABILITY.md](OBSERVABILITY.md) |
| Security hardening / authz | [SECURITY.md](SECURITY.md), [web_authz_matrix.md](web_authz_matrix.md) |
| Beta + legal outlines | [SAAS_BETA.md](SAAS_BETA.md), `docs/legal/` |
| Go-live checklist | [GO_LIVE_CHECKLIST.md](GO_LIVE_CHECKLIST.md) |
| Implementation status / roadmap | [CLOUD_IMPLEMENTATION_STATUS.md](CLOUD_IMPLEMENTATION_STATUS.md), [PRODUCTION_ROADMAP.md](PRODUCTION_ROADMAP.md) |
| Master SaaS plan | [CLOUD_SAAS_MASTER_PLAN.md](CLOUD_SAAS_MASTER_PLAN.md) |
