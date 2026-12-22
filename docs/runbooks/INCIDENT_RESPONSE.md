# Runbook: Incident Response

Short, practical procedure for the hosted deployment. Full alert/SLO detail
is in [OBSERVABILITY.md](../OBSERVABILITY.md); status communication is in
[STATUS_PAGE.md](STATUS_PAGE.md); backups/restores in
[BACKUP_RESTORE.md](../BACKUP_RESTORE.md).

> Roles, contact names and paging tooling are deployment-specific and are
> intentionally left as placeholders - fill them in before launch and keep
> them current.

## 1. Severity levels

| Sev | Definition | Examples | Response |
| --- | --- | --- | --- |
| **SEV1** | All tenants down, data loss/corruption, or confirmed breach | `spms-web` down, control DB corrupt, cross-tenant exposure | Page on-call immediately; incident commander; status page red |
| **SEV2** | Major feature broken for many tenants, or backup pipeline dead | 5xx spike, tenant routing failures, R2 uploads failing | Page on-call; status page yellow if customer-visible |
| **SEV3** | One tenant degraded, or a non-critical component | single tenant 404/500, slow exports | Ticket to on-call; notify affected tenant |
| **SEV4** | Cosmetic or minor | typo, dashboard gap | Normal backlog |

## 2. First 15 minutes (any incident)

1. **Acknowledge** the alert; declare a severity.
2. **Check the basics** (never paste secrets):
   ```bash
   sudo systemctl status spms-web.service cloudflared.service --no-pager
   curl -fsS http://127.0.0.1:8000/healthz
   curl -fsS http://127.0.0.1:8000/readyz
   journalctl -u spms-web -n 200 --no-pager
   df -h /var/lib/spms; free -m
   ```
3. **Freeze changes**: stop deploys (the `oracle-provision-deploy` concurrency
   group serializes them, but cancel queued runs).
4. **Preserve evidence** before restarting/cleaning: copy logs
   (`journalctl -u spms-web > /tmp/incident-<ts>.log`), note request ids
   (`x-request-id`), snapshot metrics. Do not copy tenant databases off-host
   unless the incident procedure says so.
5. **Communicate**: open an incident channel; update the status page if
   customer-visible.
6. **Mitigate first, diagnose second** (restart, roll back, fail over,
   restore) - but never overwrite the only copy of data.

## 3. Common playbooks

### 3.1 Site down / `SPMSDown`
- `systemctl status spms-web`; `journalctl -u spms-web -n 200`.
- Disk full? Free space (verified backups/exports per retention), then restart.
- Bad deploy? Roll back per [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §8 or
  redeploy the previous commit via the workflow.
- Tunnel down? `systemctl status cloudflared`; check Cloudflare dashboard.
- VM unreachable? Use the deploy workflow's `reboot` input, or the Oracle
  console; then rebuild/restore if needed (RTO target 1 h).

### 3.2 5xx spike / latency (`SPMSHighErrorRate`, `SPMSLatencyP95High`)
- Group 5xx by route in Grafana; grep a request id in logs.
- Check `spms_db_write_locked`, WAL size, host load, recent deploy.
- If a tenant's data file is huge/looping, see `SPMSWalGrowing` /
  `SPMSDatabaseBusy` in [OBSERVABILITY.md](../OBSERVABILITY.md) §5.

### 3.3 Tenant routing failures (`SPMSTenantResolutionFailures`, 503 bursts)
- `python3 scripts/provision_tenant.py list` (with `PM_DATA_DIR=/var/lib/spms`).
- Check `saas_tenants` status, aliases in `SPMS_TENANT_HOST_ALIASES`, Access
  AUD configuration, tunnel ingress.
- Never disable `SPMS_TENANT_STRICT` to "make it work" - that risks
  cross-tenant data exposure. Fix the routing instead.

### 3.4 Backup failure (`SPMSBackupStale`, `SPMSBackupMissing`)
- Check the backup timer/cron and its logs; R2 credentials/endpoint; disk.
- Run manually and watch the exit code:
  `python3 scripts/tenant_backup.py --all-tenants --upload --retain 14`
- A stale backup is a SEV2, not a cosmetic alert: it silently shrinks your
  recovery point.

### 3.5 Suspected data loss / corruption
- Stop writes: `sudo systemctl stop spms-web.service`.
- Preserve the current data directory (copy aside).
- Verify the candidate backup, then restore offline
  ([BACKUP_RESTORE.md](../BACKUP_RESTORE.md) §5).
- Start, run doctor + smoke checks, reconcile with tenants.

### 3.6 Suspected security incident / breach
- Contain: revoke exposed keys, rotate `PM_WEB_SECRET_KEY`
  ([KEY_ROTATION.md](KEY_ROTATION.md)), restrict SSH/firewall, preserve logs.
- Assess: what data/tenants, how long, what evidence.
- Eradicate & recover: patch, restore if integrity is in doubt, verify.
- Notify per legal obligations (counsel is required; do not improvise
  notifications).
- Never destroy evidence by reinstalling before copying logs/artifacts.

### 3.7 Disk full (`SPMSDiskCritical`)
- `du -sh /var/lib/spms/*`.
- Prune **verified** backups/exports according to retention; never delete the
  newest verified backup. Check WAL and `-wal` size.

## 4. Communication

- Status page updates: see [STATUS_PAGE.md](STATUS_PAGE.md) (investigating ->
  identified -> monitoring -> resolved).
- Customer-facing messages should say what is affected, what they should do,
  and when the next update will be - not internal speculation.
- Share no secrets, tokens, tenant names beyond the affected tenant, or DB
  contents in public updates.

## 5. Post-incident

- Within 5 business days: written postmortem (timeline, impact, root cause,
  detection, response, contributing factors, action items with owners/dates).
- Add or fix an alert, test, or runbook step for the root cause.
- Verify backups/restore if data was touched.
- Update this runbook and [STATUS_PAGE.md](STATUS_PAGE.md) history.
