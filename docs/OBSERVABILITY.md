# Observability: metrics, logs, alerts, SLOs

SPMS exposes aggregate-only operational metrics at `GET /metrics`
(Prometheus text format), writes structured request logs, and ships alert
rules, a Grafana dashboard and SLO definitions. No identifiers or customer
data appear in metrics: route labels are coarse path groups, tenant labels are
never used, and business gauges are counts.

## 1) Metric reference (`/metrics`)

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `spms_up` | gauge | `mode` | 1 when the app is serving. |
| `spms_uptime_seconds` | counter | - | Process uptime (resets on restart; used for restart detection). |
| `spms_http_requests_total` | counter | `method`, `route`, `status` | Requests by coarse route group and status. |
| `spms_http_request_duration_seconds_*` | histogram | `route` | Latency buckets (5ms…10s) per route group (`_bucket`/`_sum`/`_count` are one family). |
| `spms_reservations` | gauge | `status` | Reservation rows by status. |
| `spms_rooms_total`, `spms_guests_total` | gauge | - | Master-data counts. |
| `spms_orders` | gauge | `status` | Storefront orders by status. |
| `spms_order_revenue` | gauge | `status` | Order totals by status. |
| `spms_usage` | gauge | `resource` | Entitlement usage counters (rooms, users, uploads, …). |
| `spms_backup_age_hours` | gauge | - | Age of the newest backup artifact (control and tenant data dirs). |
| `spms_backup_last_success_timestamp_seconds` | gauge | - | mtime of the newest backup artifact (epoch seconds). |
| `spms_jobs` | gauge | `status` | `saas_jobs` rows by status. |
| `spms_job_queue_depth` | gauge | - | Pending jobs (queue depth). |
| `spms_job_oldest_pending_age_seconds` | gauge | - | Age of the oldest pending job. |
| `spms_job_oldest_running_age_seconds` | gauge | - | Age of the oldest running job (stranded-job detection). |
| `spms_jobs_lease_expired` | gauge | - | Running jobs whose lease has expired (reclaimable). |
| `spms_tenants` | gauge | `status` | Tenants in the control registry by status. |
| `spms_tenant_databases_missing` | gauge | - | Active tenants whose database file is missing. |
| `spms_tenant_resolution_failures_total` | counter | `reason` | Failed tenant resolutions (normalized reason, no identifiers). |
| `spms_disk_used_ratio` | gauge | - | Used ratio of the filesystem holding `PM_DATA_DIR` (0–1). |
| `spms_disk_free_bytes` | gauge | - | Free bytes on the `PM_DATA_DIR` filesystem. |
| `spms_db_write_locked` | gauge | - | 1 when a short write-lock probe found the SQLite DB busy. |
| `spms_db_lock_wait_seconds` | gauge | - | Time the probe waited to acquire the write lock. |
| `spms_db_wal_bytes` | gauge | - | Size of the SQLite `-wal` file (checkpoint health). |

Business gauges are best effort: a broken gauge is skipped and never breaks the
endpoint. Hosted deployments should alert on `absent()` for the ones they rely
on (see `deploy/monitoring/prometheus-rules.yaml`).

Health probes: `GET /health`, `/healthz` (liveness), `/readyz` (readiness with checks).

`GET /metrics` requires auth whenever the deployment enforces it: set
`SPMS_METRICS_TOKEN` and scrape with a bearer token (or `x-metrics-token`);
without a token it needs an unlocked/privileged session, and on a plain local
install it stays public. Keep it behind the tunnel/loopback interface if you
consider counts sensitive.

## 2) Scrape configuration (hosted)

The hosted app binds loopback only (`127.0.0.1:8000`), so Prometheus runs on the
same Oracle Cloud VM or reaches the app through an SSH tunnel or a local scrape
agent. Token auth is a bearer header:

```yaml
scrape_configs:
  - job_name: spms
    metrics_path: /metrics
    scheme: http
    static_configs:
      - targets: ["127.0.0.1:8000"]
    authorization:
      type: Bearer
      credentials_file: /etc/spms/metrics-token   # same value as SPMS_METRICS_TOKEN
```

Ready-to-copy files live in `deploy/monitoring/`:
`prometheus-scrape.example.yml`, `prometheus-rules.yaml`,
`grafana-dashboard.json`, plus `README.md` for setup and OCI Logging shipping.

Alert rules in `deploy/monitoring/prometheus-rules.yaml` cover: process down
(`SPMSDown`), metrics missing (`SPMSMetricsAbsent`), 5xx ratio
(`SPMSHighErrorRate`, critical variant), p95 latency, restart flapping, disk
85%/95%, stale/missing backups, tenant resolution failures, 503 bursts, missing
tenant databases, job backlog, stranded jobs, dead jobs, DB write-lock
contention, WAL growth and storefront order backlog.

## 3) SLOs (hosted plan)

| SLO | Target | Measurement |
| --- | --- | --- |
| Availability | 99.5% monthly | `up{job="spms"}` successful scrapes / expected scrapes (and 1 − 5xx ratio for request-level availability) |
| Request success | 99% of requests over 30d | 1 − 5xx ratio from `spms_http_requests_total` |
| Latency | p95 < 1s, p99 < 2.5s | `spms_http_request_duration_seconds` histogram |
| Durability (RPO) | 15 minutes | Continuous WAL shipping / frequent verified backups; `spms_backup_age_hours` is the safety net, not the RPO mechanism |
| Recovery (RTO) | 1 hour | Restore rehearsal in `docs/RESTORE_REHEARSAL.md` |

Error budget: 0.5% unavailability per month (~3.6h). Burn alarms fire on the
5xx-ratio alerts and `SPMSDown`/`SPMSMetricsAbsent`. A 15-minute RPO requires
backups (or WAL archiving) more often than the 26h `SPMSBackupStale` alert: that
alert only catches a dead backup pipeline.

## 4) Logs and traces

- Request logs: `web_request method=… path=… status=… dur_ms=… request_id=… trace_id=… unlocked=…`.
  Every response echoes `x-request-id`; use it to correlate a user report with logs.
- Tenant/exception events: `web_tenant_resolution_failed`, `web_unhandled_exception`,
  `web_http_exception` and job errors are logged with redacted details.
- Distributed trace context: W3C `traceparent` is parsed/continued on every
  request (`app_core.tracing`) and echoed on the response, so an
  OpenTelemetry collector at the proxy can stitch edge → app spans without an
  in-app OTel dependency. Invalid/absent headers start a new trace.
- Log shipping: on the hosted VM, ship the SPMS log file to OCI Logging with the
  OCI Logging agent (instance principals, no keys on disk). See
  `deploy/monitoring/README.md`. Do not ship `.env`, databases or backups.
- Log levels follow uvicorn/stdlib defaults.

## 5) Incident/runbook pack

- App problems: `docs/TROUBLESHOOTING.md`
- Backups/restores: `docs/BACKUP_RESTORE.md`, `docs/RESTORE_REHEARSAL.md`
- Hosted operations: `docs/SPMSOS_CLOUD_OPS.md`, `docs/GO_LIVE_CHECKLIST.md`, `docs/ORACLE_CLOUD_SHELL_SETUP.md`
- Security: `docs/SECURITY.md`
- Deployment: `docs/DEPLOYMENT.md`, `deploy/helm/spms`, `deploy/terraform/cloudflare`

Incident flow: alert → check `/health` + `/metrics` → correlate `x-request-id`
in logs → follow the matching runbook → record post-mortem.

## Runbook index

Every alert's `runbook` annotation points here. First response, then the
detailed doc.

| Area | Alerts | First checks |
| --- | --- | --- |
| Process down | `SPMSDown`, `SPMSMetricsAbsent`, `SPMSProcessFlapping` | `systemctl status spms-web`; `curl -s localhost:8000/health`; token/tunnel for metrics; `journalctl -u spms-web -n 200`; disk space. |
| 5xx / latency | `SPMSHighErrorRate`, `SPMSHighErrorRateCritical`, `SPMSLatencyP95High` | Group 5xx by route in Grafana; grep `x-request-id` in logs; check `spms_db_write_locked`, host load, recent deploy (`docs/DEPLOYMENT.md`). |
| Disk | `SPMSDiskHigh`, `SPMSDiskCritical` | `du -sh $PM_DATA_DIR/*`; prune verified backups/exports per retention; check WAL size. SQLite writes fail when the disk is full. |
| Backups | `SPMSBackupStale`, `SPMSBackupMissing` | Backup timer/cron; recent job errors; `python3 -m app_core.doctor --backup` then `--verify-backup`; `docs/BACKUP_RESTORE.md`. |
| Tenant routing | `SPMSTenantResolutionFailures`, `SPMSUnavailable503Burst`, `SPMSTenantDatabaseMissing` | `scripts/approve_tenant.py --list`; control DB `saas_tenants`; `SPMS_TENANT_HOST_ALIASES`; Access AUD config; grep `web_tenant_resolution_failed`; `docs/SPMSOS_CLOUD_OPS.md`. |
| Jobs | `SPMSJobBacklog`, `SPMSStrandedJobs`, `SPMSDeadJobs` | Worker process alive; `saas_jobs.last_error` by `job_type`; expired leases are reclaimable via `claim_next`; requeue after fixing. |
| Database | `SPMSDatabaseBusy`, `SPMSWalGrowing` | Confirm `--workers 1`; find long transactions/readers; let WAL checkpoint or restart in a quiet window; `docs/TROUBLESHOOTING.md`. |
| Business | `SPMSOrderBacklog` | Review pending storefront orders in the admin UI. |
