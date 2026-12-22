# Monitoring pack (Prometheus + Grafana + OCI Logging)

Files in this directory:

| File | Purpose |
| --- | --- |
| `prometheus-rules.yaml` | Alert rules (severity, summary, runbook hint per alert). |
| `prometheus-scrape.example.yml` | Scrape config for `/metrics` with bearer-token auth. |
| `grafana-dashboard.json` | "SPMS operations" dashboard (import, pick the Prometheus datasource). |

Everything else (SLOs, metric reference, runbook index) lives in
`docs/OBSERVABILITY.md`.

## Hosted topology

The hosted app runs on one Oracle Cloud VM behind a Cloudflare tunnel:

```
Cloudflare edge -> cloudflared -> 127.0.0.1:8000 (spms-web, --workers 1)
Prometheus (same VM) --scrape--> http://127.0.0.1:8000/metrics (Bearer token)
Grafana (same VM or laptop) <-- Prometheus
spms-web logs --> journald/file --> OCI Logging agent --> OCI Logging
```

`/metrics` is loopback-only by construction (the app binds `127.0.0.1`), so
Prometheus normally runs on the VM next to the app. Do not punch a public route
to `/metrics`; if an off-host Prometheus is required, use an SSH local forward
(`ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 opc@<vm>`) or a scrape agent
(Prometheus agent mode / Grafana Alloy) on the VM and keep the target loopback.

## Setup

1. Create the token (on the VM, once):

   ```bash
   openssl rand -hex 32 | sudo tee /etc/spms/metrics-token >/dev/null
   sudo chmod 600 /etc/spms/metrics-token
   sudo chown prometheus:prometheus /etc/spms/metrics-token
   ```

2. Put the same value in the app environment (`/etc/spms/spms.env`) as
   `SPMS_METRICS_TOKEN=...` and restart `spms-web`.

3. Install Prometheus (package or tarball), copy
   `prometheus-scrape.example.yml` into `prometheus.yml` next to
   `prometheus-rules.yaml`, and start it. Verify:

   ```bash
   promtool check config /etc/prometheus/prometheus.yml
   promtool check rules /etc/prometheus/prometheus-rules.yaml
   curl -fsS -H "Authorization: Bearer $(sudo cat /etc/spms/metrics-token)" \
     http://127.0.0.1:8000/metrics | head
   ```

4. Grafana: add the Prometheus datasource, then import
   `grafana-dashboard.json`. The dashboard expects a datasource variable named
   `DS_PROMETHEUS` (Grafana offers it during import).

5. Route alerts by severity: `critical` pages the on-call operator,
   `warning` opens a ticket, `info` is dashboard-only.

## Log shipping to OCI Logging

The app writes one structured line per request to stdout/journald, e.g.
`web_request method=GET path=/... status=200 dur_ms=... request_id=... trace_id=...`
plus `web_tenant_resolution_failed`, `web_unhandled_exception` and job errors.
Request ids correlate a user report with logs; secrets are redacted by the app
(`paths.redact_sensitive`).

Shipping options (pick one, verify against the current OCI docs in your
tenancy - the OCI Console is authoritative):

- **OCI Logging agent (recommended):** in OCI Console create a log group and a
  custom log, then an agent configuration with a tail source for the SPMS log
  file (`/var/log/spms/spms.log`) and attach it to the VM. The agent
  authenticates with instance principals, so no keys are stored on disk.
  Prefer a plain file over journald: configure journald forwarding or a
  `StandardOutput=append:/var/log/spms/spms.log` drop-in in the systemd unit.
- **CLI/cron shipper:** rotate logs locally and push batches with
  `oci logging-ingestion put-logs` from a small cron script (needs an OCI
  config/instance principal).

Recommendations:

- Keep raw text and use saved searches; the `key=value` format is easy to
  query without a parser.
- Create a Logging alarm on `web_tenant_resolution_failed` and on
  `web_unhandled_exception` counts, routed to the same Notifications topic as
  the Prometheus alerts.
- Do not ship `.env`, the DB, backups or exports - logs only.
- Set retention in OCI Logging and archive to Object Storage if you need
  longer history.
