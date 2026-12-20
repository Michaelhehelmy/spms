# Observability: metrics, logs, alerts, SLOs

SPMS exposes aggregate-only operational metrics at `GET /metrics`
(Prometheus text format), writes structured request logs, and ships example
alert rules and SLO definitions. No identifiers or customer data appear in
metrics: route labels are coarse path groups, and business gauges are counts.

## 1) Metric reference (`/metrics`)

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `spms_up` | gauge | `mode` | 1 when the app is serving. |
| `spms_uptime_seconds` | counter | - | Process uptime. |
| `spms_http_requests_total` | counter | `method`, `route`, `status` | Requests by coarse route group and status. |
| `spms_http_request_duration_seconds_*` | histogram | `route` | Latency buckets (5ms…10s) per route group. |
| `spms_reservations` | gauge | `status` | Reservation rows by status. |
| `spms_rooms_total`, `spms_guests_total` | gauge | - | Master-data counts. |
| `spms_orders` | gauge | `status` | Storefront orders by status. |
| `spms_order_revenue` | gauge | `status` | Order totals by status. |
| `spms_usage` | gauge | `resource` | Entitlement usage counters (rooms, users, uploads, …). |
| `spms_backup_age_hours` | gauge | - | Age of the newest local backup (when one exists). |

Health probes: `GET /health`, `/healthz` (liveness), `/readyz` (readiness with checks).
`GET /metrics` requires auth whenever the deployment enforces it: set
`SPMS_METRICS_TOKEN` and scrape with a bearer token (or `x-metrics-token`);
without a token it needs an unlocked/privileged session, and on a plain local
install it stays public. Keep it behind Cloudflare Access or an internal
network if you consider counts sensitive.

## 2) Scrape configuration (Prometheus)

```yaml
scrape_configs:
  - job_name: spms
    metrics_path: /metrics
    scheme: https
    authorization:
      credentials: "${SPMS_METRICS_TOKEN}"  # when the endpoint is token-protected
    static_configs:
      - targets: ["spms.example.com"]
```

The example alert rules are in `deploy/monitoring/prometheus-rules.yaml`:
`SPMSDown`, `SPMSHighErrorRate`, `SPMSLatencyP95High`, `SPMSMetricsAbsent`,
`SPMSOrderBacklog`.

## 3) SLOs (initial targets)

| SLO | Target | Measurement |
| --- | --- | --- |
| Availability | 99.5% monthly | `up{job="spms"}` successful scrapes / expected |
| Request success | 99% of requests over 30d | 1 − 5xx ratio from `spms_http_requests_total` |
| Latency | p95 < 1s, p99 < 2.5s | `spms_http_request_duration_seconds` histogram |
| Durability | RPO ≤ 24h, RTO ≤ 1h | nightly verified backups + quarterly restore rehearsal (`docs/RESTORE_REHEARSAL.md`) |

Error budget: 0.5% unavailability per month (~3.6h). Burn alarms fire on the
5xx ratio and `SPMSDown` alerts above.

## 4) Logs and traces

- Request logs: `web_request method=… path=… status=… dur_ms=… request_id=… trace_id=… unlocked=…`.
  Every response echoes `x-request-id`; use it to correlate a user report with logs.
- Distributed trace context: W3C `traceparent` is parsed/continued on every
  request (`app_core.tracing`) and echoed on the response, so an
  OpenTelemetry collector at the proxy can stitch edge → app spans without an
  in-app OTel dependency. Invalid/absent headers start a new trace.
- Log levels follow uvicorn/stdlib defaults; aggregate with your log collector.

## 5) Incident/runbook pack

- App problems: `docs/TROUBLESHOOTING.md`
- Backups/restores: `docs/BACKUP_RESTORE.md`, `docs/RESTORE_REHEARSAL.md`
- Hosted operations: `docs/SPMSOS_CLOUD_OPS.md`, `docs/GO_LIVE_CHECKLIST.md`
- Security: `docs/SECURITY.md`
- Deployment: `docs/DEPLOYMENT.md`, `deploy/helm/spms`, `deploy/terraform/cloudflare`

Incident flow: alert → check `/health` + `/metrics` → correlate `x-request-id`
in logs → follow the matching runbook → record post-mortem.
