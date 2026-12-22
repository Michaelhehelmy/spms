# Runbook: Key and Secret Rotation

Rotate on suspected exposure, personnel change, or the documented schedule
(choose one, e.g. annually for long-lived keys; Access/R2 tokens when staff
change). Never print, paste, or log secret values.

## 1. Inventory and blast radius

| Secret | Where it lives | Blast radius when rotated |
| --- | --- | --- |
| `PM_WEB_SECRET_KEY` | `/etc/spms/spms.env` (root `600`) | Invalidates all browser sessions/cookies - every user must sign in again |
| `SPMS_R2_ACCESS_KEY_ID` / `SPMS_R2_SECRET_ACCESS_KEY` | `spms.env`, backup env file | App/backup loses object-storage access until updated everywhere |
| `SPMS_CF_ACCESS_AUD` (and team domain) | `spms.env` | Access guard rejects/accepts the wrong applications until restarted |
| Cloudflare API token | `spms.env`, GitHub secrets | Tenant/Access/tunnel/DNS automation stops |
| Access service tokens (MCP/metrics) | Zero Trust dashboard + client config | Machine clients get 403 |
| `SPMS_METRICS_TOKEN` / `SPMS_MCP_HTTP_TOKEN` | `spms.env` + scraper/client | Metrics scrape or MCP calls fail |
| Turnstile site/secret keys | Dashboard + `spms.env` | Auth forms fail verification |
| SMTP credentials | `spms.env` | Verification/reset emails stop |
| SSH deploy key | GitHub environment `oracle` + VM `authorized_keys` | Deploys stop until both sides match |

## 2. General procedure

1. **Announce** if users are affected (e.g. session invalidation).
2. **Create the new value** in the issuing system (Cloudflare/R2/GitHub/VM),
   keeping the old one valid during the overlap where the provider allows it.
3. **Store it** in the vault and, on the host, edit with `sudoedit
   /etc/spms/spms.env` (never `echo` it into shell history).
4. **Restart** `spms-web.service` (and the backup timer's env consumers).
5. **Verify** health and the affected function:
   `curl -fsS http://127.0.0.1:8000/healthz`, a login, one backup upload, one
   Access-protected request.
6. **Revoke the old value** in the provider.
7. **Record** the rotation (date, owner, reason) without the value.

## 3. `PM_WEB_SECRET_KEY` (web session signing)

This one is self-contained and can be rehearsed:

```bash
# Backup + rotate without ever printing the value:
sudo sh -c 'umask 077; f=/etc/spms/spms.env; \
  cp -a "$f" "$f.bak-$(date -u +%Y%m%dT%H%M%SZ)"; \
  new=$(openssl rand -hex 32); \
  sed -i "s|^PM_WEB_SECRET_KEY=.*|PM_WEB_SECRET_KEY=$new|" "$f"'
sudo systemctl restart spms-web.service
curl -fsS http://127.0.0.1:8000/healthz && echo OK
```

Rollback: restore the newest `spms.env.bak-*` and restart. All users are logged
out by design; MFA and recovery codes are unaffected.

## 4. R2 tokens

- Create a new R2 API token with the same narrow scope (backup writer: write/list
  `backups/`; restore: read-only; media: the app's prefixes).
- Update every consumer (`spms.env`, `/etc/spms/backup.env`), restart the app and
  backup timer, run `python3 scripts/tenant_backup.py --all-tenants --upload
  --retain 1` as a smoke test, then revoke the old token.
- Never grant a backup token delete/read-all if it only needs to write.

## 5. Cloudflare Access

- Changing an Access application (host, policy, group) changes its AUD:
  update `SPMS_CF_ACCESS_AUD` (comma-separated, one per app) and restart
  `spms-web`. Keep `app.spmsos.com` and exempt hosts in sync with
  `SPMS_CF_ACCESS_EXEMPT_HOSTS`.
- Verify a tenant host redirects to the Access login and a mismatched
  tenant/identity returns 403, not a dashboard.

## 6. SSH deploy key

1. Generate a new keypair on a trusted machine (never commit it).
2. Add the public key to the deploy user's `authorized_keys` on the VM.
3. Update `DEPLOY_SSH_KEY` in the GitHub `oracle` environment.
4. Run a deploy to prove it works, then remove the old public key.

## 7. Checklist

- [ ] New value created and stored in the vault.
- [ ] Host env file updated (`sudoedit`, mode `600`).
- [ ] Service restarted and health/function verified.
- [ ] Old value revoked.
- [ ] Rotation recorded (no secret value).
- [ ] Backup of the previous env file kept root-only until verified.
