# Runbook: Tenant Lifecycle (onboard / suspend / resume / offboard)

Hosted multi-tenant operations on the Oracle VM. The control-plane commands
read/write the registry in `PM_DATA_DIR/property_manager.db` directly, so run
them as the deploy user with `PM_DATA_DIR=/var/lib/spms` - never from inside a
tenant's environment.

Related: [HOSTED_DEPLOYMENT.md](HOSTED_DEPLOYMENT.md) §6,
[SPMSOS_CLOUD_OPS.md](../SPMSOS_CLOUD_OPS.md) §4, [KEY_ROTATION.md](KEY_ROTATION.md),
[BACKUP_RESTORE.md](../BACKUP_RESTORE.md).

## 0. Common setup

```bash
cd /opt/spms            # or the deploy checkout
export PM_DATA_DIR=/var/lib/spms
python3 scripts/provision_tenant.py list          # registry + db presence
python3 scripts/approve_tenant.py --list          # pending registrations
```

## 1. Onboard a tenant

1. **Registration.** Owner submits `https://app.spmsos.com/register`
   (requires `SPMS_TENANT_REGISTRATION_ENABLED=1`). A `pending` row lands in
   `saas_tenants`; no tenant DB is created yet. Turnstile, honeypot and per-IP
   limits apply.
2. **Email verification** (if `SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION=1`): the
   owner clicks the single-use link. If SMTP is not configured, an operator
   shares the link manually from the admin UI.
3. **Review and approve** (either path):
   - UI: `https://app.spmsos.com/saas/tenants` (unlocked admin).
   - CLI (preferred on the host):
     ```bash
     python3 scripts/approve_tenant.py <slug> --approve --sync-access
     # --reject to refuse; --sync-access creates the Access group/app too
     ```
   - GitHub workflow: `tenant-approve.yml` (requires the same host access).
   Approval creates `/var/lib/spms/tenants/<slug>/` with its own DB.
4. **Cloudflare Access.** With `--sync-access` (or
   `scripts/cloudflare_access_sync.py --apply`) the tenant group
   `tenant-<slug>` and wildcard app policies are rebuilt and the AUD written to
   the instance env file. Restart afterwards: `sudo systemctl restart
   spms-web.service`.
5. **Invite.** Send the owner `https://<slug>.spmsos.com`; they pass Access,
   complete the first-run `/setup` wizard (branding + super password), and
   unlock. The super password is shown only when unset.
6. **Plan.** Set it explicitly (defaults are not a commercial commitment):
   - UI: `/saas/tenants` -> plan, or the tenant's `/settings/subscription`.
   - Code: `tenant.set_tenant_plan(slug, "starter", actor=..., reason=...)`.
7. **Backup check.** Run one backup and confirm it uploads:
   `python3 scripts/tenant_backup.py <slug> --upload`.

## 2. Suspend / resume

Suspension disables service while keeping data (status `suspended`); every
non-`active` status is already unserved at the hosted edge.

```bash
python3 scripts/provision_tenant.py suspend <slug> --reason "non-payment"
# tenant host no longer serves the app; data stays under tenants/<slug>/
python3 scripts/provision_tenant.py resume <slug> --reason "paid"
```

Verify with `provision_tenant.py list --status suspended` and by requesting the
tenant host (expect 404/gated, never a dashboard).

The default tenant (`local-default`) can never be suspended or offboarded.

## 3. Offboard (permanent)

Destructive and irreversible for live data - require a written request from
the tenant or a documented policy decision.

1. **Notify** the tenant and confirm the export window.
2. **Final backup** (kept after offboarding):
   ```bash
   python3 scripts/tenant_backup.py <slug> --upload
   ```
3. **Drain.** Suspend first so the tenant stops serving:
   ```bash
   python3 scripts/provision_tenant.py suspend <slug> --reason "offboarding"
   ```
4. **Export + delete** (archive is written under
   `/var/lib/spms/offboarding/<slug>/` before any deletion; a failed archive
   aborts):
   ```bash
   python3 scripts/provision_tenant.py offboard <slug> --confirm <slug>
   # --no-export only with explicit owner sign-off
   ```
   This deletes the registry row and `tenants/<slug>/`, and **retains**
   `backups/<slug>/` and usage counters.
5. **Cloudflare cleanup.** Remove the tenant Access app/group, tunnel ingress
   rule and DNS record(s):
   `python3 scripts/cloudflare_tunnel_ingress.py --apply` after removing the
   hostname, then restart `cloudflared`.
6. **Verify** `https://<slug>.spmsos.com` no longer serves the tenant (404 or
   no route), and record the archive + retained backup locations.
7. **Retention.** Keep the archive/backups per policy (legal/billing
   requirements), then delete them deliberately with a second approval.

## 4. Checklist

- [ ] Slug validated (canonical, not reserved, not the default tenant).
- [ ] Access group/app synced and AUD in env; service restarted.
- [ ] First-run setup completed by the owner; super password stored by them.
- [ ] Plan set and audited (`plan_history`).
- [ ] First backup uploaded and listed.
- [ ] For offboarding: written request, final backup, archive path recorded,
      Access/DNS cleaned up, host no longer serves.
