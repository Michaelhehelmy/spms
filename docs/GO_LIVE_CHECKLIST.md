# Go-Live Checklist (Hosted SPMS OS Cloud)

Operational gate list for the hosted multi-tenant deployment
(`<tenant>.spmsos.com`, Oracle Cloud VM behind a Cloudflare tunnel). Use it
together with [PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md)
(the launch plan, SLOs and gate rationale) and
[runbooks/HOSTED_DEPLOYMENT.md](runbooks/HOSTED_DEPLOYMENT.md) (how to do each
step).

For a **self-hosted/local** install use `docs/DEPLOYMENT.md` and
`docs/PRODUCTION_ROADMAP.md` instead; this checklist is hosted-only.

Items marked **(tooling)** have repo automation; **(manual)** items are
operator actions. Record evidence (command output, report path, ticket) next
to each checked item.

## 1) Scope, ownership, and sign-off

- [ ] **(manual)** Launch owner, on-call operator, backup/restore owner, security contact and escalation path assigned.
- [ ] **(manual)** Launch decision recorded with date and named approver; any waived gate has a written, dated risk acceptance.
- [ ] **(manual)** Support channels and hours published (email/chat), plus the status page URL.

## 2) Hosted environment applied

- [ ] **(tooling)** `oracle-provision.yml` deploy succeeded for the current `main` (environment `oracle`); deploy log linked.
- [ ] **(manual)** `/etc/spms/spms.env` (root `600`) contains the hosted contract: `SPMS_MODE=cloud`, `SPMS_TENANT_HOST_ROUTING=1`, `SPMS_TENANT_STRICT=1`, `SPMS_TENANT_BASE_DOMAIN=spmsos.com`, `PM_DATA_DIR=/var/lib/spms`, `PM_WEB_COOKIE_SECURE=1`, `HOST=127.0.0.1`, `PORT=8000`, `SPMS_JOB_WORKER=1`, `SPMS_TRUST_PROXY_HEADERS=1`, `SPMS_TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128`.
- [ ] **(manual)** Required secrets present in `/etc/spms/spms.env` (never printed): `PM_WEB_SECRET_KEY`, `SPMS_METRICS_TOKEN`, `SPMS_MCP_HTTP_TOKEN`, Turnstile keys, `SPMS_CF_ACCESS_*`, `CLOUDFLARE_*` for helper scripts.
- [ ] **(manual)** `spms-web.service` and `cloudflared.service` active with `Restart=always`; hardened unit unchanged (`ProtectSystem=strict`, `ReadWritePaths=/var/lib/spms`, `UMask=0077`).
- [ ] **(manual)** No inbound 80/443/8000 on the origin security list; ingress is tunnel-only (SSH restricted to operator IPs).
- [ ] **(manual)** `/healthz`, `/readyz`, `/api/saas/status` return OK locally and through `https://app.spmsos.com`.
- [ ] **(manual)** Control DB migrated (`db.migrate()` ran during deploy); `/var/lib/spms/tenants/` exists with correct ownership.

## 3) Cloudflare edge, DNS and Access

- [ ] **(manual)** Proxied DNS: `*.spmsos.com`, apex `spmsos.com`, `app.spmsos.com` (and `www` if used) all point at the tunnel; Universal SSL active for the one-level wildcard.
- [ ] **(manual)** Tunnel ingress sends apex/platform/tenant hosts to `http://127.0.0.1:8000` with catch-all `404`; `httpHostHeader` is **not** overridden (SPMS needs the original Host).
- [ ] **(manual)** Cloudflare Access applied: operator host app for `app.spmsos.com` (public paths for `/register`, `/public*`, `/media/*`, health/static) and per-tenant app or wildcard app with `tenant-<slug>` groups; every AUD is in `SPMS_CF_ACCESS_AUD`.
- [ ] **(manual)** `SPMS_CF_ACCESS_ENABLED=1`, team domain set, `SPMS_CF_ACCESS_JWT_VERIFY=1` (preferred) or documented header-trust fallback; exempt host list reviewed.
- [ ] **(manual)** WAF managed ruleset active and edge rate limiting enabled for `/unlock`, `/unlock/recovery`, `/settings/users/login`, `/api/*`, assistant endpoints (`deploy/terraform/cloudflare`).
- [ ] **(manual)** Turnstile widget created; `SPMS_TURNSTILE_SITE_KEY`/`SPMS_TURNSTILE_SECRET_KEY` set; auth/recovery/support forms verified.
- [ ] **(manual)** `scripts/cloudflare_smoke_check.py --expect-cloudflare` passes; unknown tenant host returns 404.

## 4) Tenancy lifecycle and plan enforcement

- [ ] **(manual)** End-to-end lifecycle rehearsal on the hosted instance: register -> email verify (or manual link) -> approve -> provision -> first-run setup -> plan change -> suspend/resume -> offboard with exported archive.
- [ ] **(manual)** Cross-tenant isolation probe: tenant A's session cannot read tenant B's reservations/settings/files; unprovisioned host is refused (no default-DB fallback).
- [ ] **(manual)** Access group sync verified (`scripts/approve_tenant.py <slug> --approve --sync-access` or `scripts/cloudflare_access_sync.py --apply`) and `spms-web` restarted.
- [ ] **(manual)** Plan enforcement spot check: over-limit create/upload blocked in the service layer with an upgrade message; `past_due`/`canceled` removes quota; plan change appears in `plan_history` and is visible on `/settings/subscription`.
- [ ] **(manual)** Offboarding retains `backups/<slug>` and writes an offboarding archive; default tenant can never be suspended/offboarded.

## 5) R2 storage, backups and disaster recovery

- [ ] **(manual)** R2 bucket configured (endpoint, bucket, least-privilege token); `SPMS_STORAGE_BACKEND=r2`; upload, presigned download and media serving verified.
- [ ] **(manual)** R2 protection: versioning enabled, object lock on `backups/`, lifecycle applied (`scripts/storage_lifecycle.py`), separate write-only backup token vs read-only restore token.
- [ ] **(tooling)** Backup timer/cron runs `scripts/tenant_backup.py --all-tenants --upload --retain 14` nightly; manifest written; a failed tenant exits non-zero into an alert.
- [ ] **(manual)** **Restore drill passed** on a scratch host: `scripts/restore_drill.py` report `ok: true`, integrity ok, manifest row counts match, measured **RTO <= 1 h** recorded.
- [ ] **(manual)** RPO mechanism documented: 15-minute RPO requires Litestream WAL shipping or a backup interval of minutes, not just nightly snapshots.
- [ ] **(manual)** Pre-restore safety copy procedure and manual offline restore documented for the on-call (no one-click restore exists).

## 6) Observability and alerting

- [ ] **(manual)** Prometheus scrapes `127.0.0.1:8000/metrics` with the bearer token; Grafana dashboard imported.
- [ ] **(manual)** **Alerts page on-call**: Alertmanager route configured and a test alert (`SPMSDown` or `SPMSBackupStale`) delivered and acknowledged.
- [ ] **(manual)** Log shipping to OCI Logging (or equivalent) works; logs rotate; no secrets are shipped.
- [ ] **(manual)** Error-budget policy agreed (burn alarm pauses rollout).

## 7) Security

- [ ] **(manual)** `PM_WEB_SECRET_KEY` is strong and unique; key-rotation procedure rehearsed (rotating it invalidates sessions).
- [ ] **(manual)** 2FA/TOTP and recovery codes enabled for owner/admin accounts; super password stored in a password manager.
- [ ] **(manual)** SSH key and Cloudflare/GitHub tokens scoped and stored in the right vaults; no secrets in git (gitleaks green).
- [ ] **(manual)** **Pentest / independent security review completed**, findings triaged; no open critical/high without accepted risk.
- [ ] **(manual)** Dependency and image scans reviewed (`pip-audit`, `trivy`, `codeql`, `semgrep` workflows) for the release commit.

## 8) Legal, compliance and support

- [ ] **(manual)** Terms of Service, Privacy Policy and DPA reviewed by counsel and published; `[BRACKET]` placeholders resolved (`docs/legal/`).
- [ ] **(manual)** Data retention/deletion policy and tenant export procedure agreed (`BACKUP_RESTORE.md`, `SAAS_BETA.md`).
- [ ] **(manual)** Sub-processor list (Oracle Cloud, Cloudflare, email provider) documented.
- [ ] **(manual)** Production email configured (`PM_SMTP_*`) and verification/reset delivery tested; fallback (manual link sharing) documented if not.

## 9) Pilot tenants and launch

- [ ] **(manual)** 2–3 **pilot tenants** onboarded with named contacts and a hypercare window.
- [ ] **(manual)** Basic capacity check done: tenant-per-host ceiling documented, p95 latency within SLO under expected pilot load.
- [ ] **(manual)** Status page live and incident process walkthrough completed ([runbooks/INCIDENT_RESPONSE.md](runbooks/INCIDENT_RESPONSE.md), [runbooks/STATUS_PAGE.md](runbooks/STATUS_PAGE.md)).
- [ ] **(manual)** Final pre-launch backup + verify completed.
- [ ] **(manual)** Launch announced: start date, known limitations, support contacts, maintenance windows.
- [ ] **(manual)** Hypercare: daily backup/integrity check, alert review, and a post-launch review scheduled.

## 10) Automated vs operational summary

- **Automated/tooling:** deploy workflow, hardened systemd unit, env-file merge contract, tenant provisioning/lifecycle CLI, per-tenant backup + manifest + sha256, restore drill, metrics/alerts/dashboard, Cloudflare Terraform module, restore-rehearsal CI workflow.
- **Operational/manual (must be executed):** Cloudflare account/zone/Access/WAF application, R2 bucket and token setup, backup timer installation, paging route, restore drill on a real host, pentest, legal review, pilot tenant support, launch sign-off.
