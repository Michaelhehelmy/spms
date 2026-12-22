# Production Roadmap (Phased)

Concise, factual roadmap for operating SPMS in production-like environments.
It covers the **self-hosted** product and the **hosted multi-tenant** deployment
on Oracle Cloud + Cloudflare. The hosted launch plan with SLOs and go/no-go
gates is [PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md); the
hosted gate list is [GO_LIVE_CHECKLIST.md](GO_LIVE_CHECKLIST.md).

Legend: **[tooling]** exists in the repo | **[ops]** operator/cloud action |
**[pending]** no evidence in the repo yet.

## Hosted deployment snapshot (2026-12-22)

- Oracle Cloud VM runs `spms-web.service` (uvicorn, `--workers 1`, loopback
  `127.0.0.1:8000`) behind a `cloudflared` tunnel; tenants at
  `<tenant>.spmsos.com`, public pages at `<tenant>.spmsos.com/public`
  (operator-reported live state - not verifiable from the repo).
- Multi-tenant code is present: file-per-tenant DBs, host/Access routing,
  registration/approval, plan/subscription entitlements, per-tenant backups,
  R2 storage backend, metrics/alerts, Cloudflare Terraform.
- Open: operational restore drill, 15-minute RPO mechanism, paging route,
  production email, pentest, load test, legal review, pilot tenants.

## P0 — Go-live safety baseline

- [x] **Runtime constraints [tooling]:** web runs `--workers 1` only (SQLite,
  single writer); systemd unit enforces one uvicorn process.
- [x] **Secrets [tooling + ops]:** `PM_WEB_SECRET_KEY` required for any
  non-local/shared deployment (the hosted app is publicly reachable through the
  tunnel even though it binds loopback); deploy writes a generated key on first
  boot into root-only `/etc/spms/spms.env` and never overwrites existing
  values. Operator must store a copy.
- [x] **Transport/network [tooling + ops]:** origin binds loopback behind the
  Cloudflare tunnel; no public origin ports. Plain HTTP is never exposed
  publicly.
- [x] **Health/readiness [tooling]:** `GET /health`, `/healthz` (liveness),
  `/readyz` (readiness with data-dir checks) wired in `ui/web/server.py`.
- [ ] **Backups/restore readiness [tooling done, ops pending]:** verified
  backup tooling and an automated restore drill exist
  (`scripts/tenant_backup.py`, `scripts/restore_drill.py`,
  `tests/test_restore_drill.py`, `.github/workflows/restore-rehearsal.yml`),
  but **no operational restore drill report with measured RTO is recorded**.
- [x] **Access controls [tooling]:** CSRF enforced centrally in middleware;
  sensitive/admin mutations unlock-gated per
  [web_authz_matrix.md](web_authz_matrix.md) and [SECURITY.md](SECURITY.md).
- [x] **Service operation [tooling + ops]:** hardened systemd unit
  (`ProtectSystem=strict`, `ReadWritePaths=/var/lib/spms`, `UMask=0077`,
  `Restart=always`), least-privilege service user, tunnel ingress only.

## P1 — Operational reliability & maintenance

- [x] **Update discipline [tooling]:** hosted deploys go through
  `.github/workflows/oracle-provision.yml` (green CI on `main` or manual
  dispatch); self-hosted keeps in-app fast-forward / `git pull --ff-only`;
  restart after apply.
- [ ] **Rollback/readiness [tooling + pending drill]:** rollback to single
  tenant mode is documented in
  [runbooks/HOSTED_DEPLOYMENT.md](runbooks/HOSTED_DEPLOYMENT.md) §8; a full
  rollback rehearsal with a bad release is pending.
- [ ] **Backup operations [tooling, schedule pending]:** nightly
  `tenant_backup.py --all-tenants --upload --retain` timer + R2
  versioning/object lock. Scheduling and object-lock enablement are operator
  steps not evidenced in the repo.
- [x] **Integrity/doctor checks [tooling]:** `python -m app_core.doctor`,
  in-app integrity checks, post-restore verification steps in
  [BACKUP_RESTORE.md](BACKUP_RESTORE.md).
- [x] **Environment hardening [tooling]:** `PM_DATA_DIR`, permissions, log
  locations and service supervision documented for the hosted VM.

## P2 — Monitoring, security operations, and resilience

- [ ] **Monitoring/alerting [tooling done, paging pending]:**
  `GET /metrics`, Prometheus rules, Grafana dashboard and SLOs exist
  ([OBSERVABILITY.md](OBSERVABILITY.md)); the Alertmanager route that actually
  pages on-call is not evidenced.
- [ ] **Security operations [partial]:** secret management/rotation and TLS
  lifecycle documented; **independent pentest pending**; incident process now
  in [runbooks/INCIDENT_RESPONSE.md](runbooks/INCIDENT_RESPONSE.md).
- [ ] **DR maturity [partial]:** RPO 15 min / RTO 1 h defined; rebuild steps
  documented; full operational drill and measured RTO pending.
- [ ] **Change control [pending]:** maintenance windows, release tracking,
  and operator training on unlock/CSRF/restore procedures.

## P3 — Continuous improvement

- [x] **Documentation upkeep [ongoing]:** hosted readiness, threat model,
  runbook index and status docs kept aligned with implementation.
- [ ] **Platform/dependency resilience [ongoing]:** constrained-environment
  fallbacks, dependency refresh, reproducible hash-pinned installs.
- [ ] **Audit and refinement [ongoing]:** periodic review of the authz matrix,
  backup/restore outcomes, monitoring coverage and operational pain points.

## References

- `README.md`, `docs/DEPLOYMENT.md`, `docs/SECURITY.md`, `docs/web_authz_matrix.md`
- `docs/BACKUP_RESTORE.md`, `docs/UPDATES.md`, `docs/TROUBLESHOOTING.md`, `docs/GO_LIVE_CHECKLIST.md`
- Hosted: `docs/PRODUCTION_READINESS_HOSTED.md`, `docs/runbooks/HOSTED_DEPLOYMENT.md`, `docs/SPMSOS_CLOUD_OPS.md`, `docs/THREAT_MODEL.md`
- Tooling/endpoints: `python -m app_core.doctor`, `scripts/backup_runtime.*`, `scripts/tenant_backup.py`, `scripts/restore_drill.py`, `GET /health`, `/healthz`, `/readyz`, `/metrics`
