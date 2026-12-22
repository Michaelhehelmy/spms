# Runbook Index

Entry point for operational procedures on the hosted SPMS OS Cloud deployment
(Oracle Cloud VM + Cloudflare tunnel). Start here when something needs doing
or is on fire.

| Area | Primary runbook | Also see |
| --- | --- | --- |
| **Deploy / upgrade** | [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §3–4, §7 | [ORACLE_CLOUD_SHELL_SETUP.md](../ORACLE_CLOUD_SHELL_SETUP.md) Part A, `.github/workflows/oracle-provision.yml` |
| **Rollback** | [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §8 (back to single-tenant) | [ORACLE_CLOUD_SHELL_SETUP.md](../ORACLE_CLOUD_SHELL_SETUP.md) §C6, [UPDATES.md](../UPDATES.md) |
| **Restore** | [BACKUP_RESTORE.md](../BACKUP_RESTORE.md) §5, §11 | [RESTORE_REHEARSAL.md](../RESTORE_REHEARSAL.md) |
| **Backup** | [BACKUP_RESTORE.md](../BACKUP_RESTORE.md) §3.3, §9.4, §10 | `scripts/tenant_backup.py`, `scripts/storage_lifecycle.py` |
| **Tenant onboard / suspend / offboard** | [TENANT_LIFECYCLE.md](TENANT_LIFECYCLE.md) | [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §6, [SPMSOS_CLOUD_OPS.md](../SPMSOS_CLOUD_OPS.md) §4 |
| **Key / secret rotation** | [KEY_ROTATION.md](KEY_ROTATION.md) | [SECURITY.md](../SECURITY.md), [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §3.3 |
| **Incident response** | [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md) | [STATUS_PAGE.md](STATUS_PAGE.md), [OBSERVABILITY.md](../OBSERVABILITY.md) §5 |
| **Status communication** | [STATUS_PAGE.md](STATUS_PAGE.md) | [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md) |
| **Alert triage** | [OBSERVABILITY.md](../OBSERVABILITY.md) §5 "Runbook index" | `deploy/monitoring/prometheus-rules.yaml` |
| **Cloudflare / Access / DNS** | [SPMSOS_CLOUD_OPS.md](../SPMSOS_CLOUD_OPS.md) | `deploy/terraform/cloudflare/README.md`, `deploy/cloudflare/README.md` |
| **Troubleshooting (app)** | [TROUBLESHOOTING.md](../TROUBLESHOOTING.md) | [SECURITY.md](../SECURITY.md) |
| **Security / threat model** | [THREAT_MODEL.md](../THREAT_MODEL.md) | [web_authz_matrix.md](../web_authz_matrix.md) |
| **Launch gates** | [PRODUCTION_READINESS_HOSTED.md](../PRODUCTION_READINESS_HOSTED.md) | [GO_LIVE_CHECKLIST.md](../GO_LIVE_CHECKLIST.md) |

## Golden rules

1. **Back up and verify before anything risky** (updates, migrations,
   restores, offboarding).
2. **Never edit `/etc/spms/spms.env` while printing values**; use
   `sudoedit`, keep it `600`, restart `spms-web` after.
3. **No destructive one-click restore**: stop the service, verify the
   artifact, keep a safety copy, restore, start, verify.
4. **Record what you did**: timestamp, command, evidence path, and who was
   involved - incidents and drills need it.
5. **When in doubt, page the on-call and freeze changes**; don't improvise on
   tenant data.
