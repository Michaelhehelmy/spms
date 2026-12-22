# Hosted multi-tenant deployment runbook (spmsos.com)

Operator runbook for the hosted SPMS deployment on the Oracle Cloud VM:
one `spms-web.service` process, SQLite file per tenant, Cloudflare edge.

Related docs: [Oracle/Cloudflare setup](../ORACLE_CLOUD_SHELL_SETUP.md),
[SPMSOS cloud operations](../SPMSOS_CLOUD_OPS.md),
[Cloud deployment scaffold](../CLOUD_DEPLOYMENT_SCAFFOLD.md),
[Backup and restore](../BACKUP_RESTORE.md).

## 1. Topology

- VM (Oracle Cloud) runs `spms-web.service` (uvicorn, `--workers 1`, bound to
  `127.0.0.1:8000`) behind a `cloudflared` tunnel. No inbound 80/443 needed.
- Cloudflare terminates TLS for `spmsos.com` and its subdomains and proxies
  the tunnel.
- Tenants are served at `https://<tenant>.spmsos.com/`; public pages at
  `https://<tenant>.spmsos.com/public`; the operator host (registration,
  landing) is a reserved subdomain such as `app.spmsos.com`.
- Deploys come from `.github/workflows/oracle-provision.yml`
  (`workflow_dispatch` or after a green CI run on `main`).

## 2. Runtime data layout

`PM_DATA_DIR=/var/lib/spms` and `paths.tenant_data_dir()` decide where data
lives (`src/app_core/paths.py`):

| Path | Meaning |
| --- | --- |
| `/var/lib/spms/property_manager.db` | **Control DB and default tenant DB** (`local-default`). Tenant registry (`saas_tenants`), Access/aliases, and the operator's own data. |
| `/var/lib/spms/tenants/<slug>/property_manager.db` | Per-tenant DB. Created on approval/provisioning. |
| `/var/lib/spms/tenants/<slug>/exports/`, `invoices/` | Per-tenant artifacts. |
| `/var/lib/spms/assistant_models/`, `models/`, `backups/` | Shared runtime artifacts. |
| `/etc/spms/spms.env` | Root-only (`600`) service environment. |

**Switching an existing local install to hosted mode needs no data
migration:** the existing `/var/lib/spms` data already sits at the control
path, and `tenant_data_dir(None)` returns `PM_DATA_DIR` itself, so it becomes
the control/default tenant DB. The deploy also runs `db.migrate()` against it
before restarting the service. Tenant DBs are only ever added under
`tenants/<slug>`; nothing is moved or deleted.

## 3. Environment file contract

`/etc/spms/spms.env` is managed by the deploy with a strict rule:

- **Existing values are never overwritten** (secrets above all). Missing keys
  are appended.
- Only known legacy non-secret defaults are upgraded:
  `SPMS_MODE=local` → `cloud` and `SPMS_STORAGE_BACKEND=local` → `r2` (the
  latter only when R2 is fully configured and `boto3` is installed).
- Any other existing value is treated as an operator override and preserved.
- Values are never printed; the file stays `chmod 600`.

### 3.1 Non-secret keys managed by the deploy

| Key | Value | Notes |
| --- | --- | --- |
| `PM_DATA_DIR` | `/var/lib/spms` | Must match `ReadWritePaths` in the unit. |
| `SPMS_MODE` | `cloud` | Upgraded from `local`; `demo`/other values are preserved. |
| `SPMS_TENANT_HOST_ROUTING` | `1` | Resolve tenants from `<tenant>.spmsos.com`. |
| `SPMS_TENANT_STRICT` | `1` | Never serve an unprovisioned tenant from the default DB. |
| `SPMS_TENANT_BASE_DOMAIN` | `spmsos.com` | |
| `PM_WEB_COOKIE_SECURE` | `1` | HTTPS via Cloudflare. |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Loopback only. |
| `SPMS_JOB_WORKER` | `1` | In-process durable job worker. |
| `SPMS_ASSISTANT_MODEL_PULL` | `0` | No model downloads at startup. |
| `SPMS_TENANT_REGISTRATION_ENABLED` | `0` | Set to `1` to expose public signup. |
| `SPMS_TRUST_PROXY_HEADERS` | `1` | cloudflared connects from loopback. |
| `SPMS_TRUSTED_PROXY_CIDRS` | `127.0.0.1/32,::1/128` | |

Optional extras (operator-managed, not written by the deploy):
`SPMS_TENANT_HOST_ALIASES=host=tenant,...` maps extra hostnames (e.g. a
customer's own domain) to a tenant - alias hosts are public-facing only;
`SPMS_TENANT_REGISTRATION_AUTO_APPROVE`, `SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION`,
`SPMS_STRICT_TENANT` (reject requests where no tenant resolves).

### 3.2 Secrets supplied by GitHub (optional, environment `oracle`)

Set any of these as GitHub Actions secrets and the deploy streams them over
SSH stdin (never argv or logs) into `/etc/spms/spms.env` **only when absent**:

| GitHub secret | Env key |
| --- | --- |
| `SPMS_R2_ENDPOINT_URL` | `SPMS_R2_ENDPOINT_URL` |
| `SPMS_R2_BUCKET` | `SPMS_R2_BUCKET` |
| `SPMS_R2_REGION` | `SPMS_R2_REGION` (default `auto`) |
| `SPMS_R2_ACCESS_KEY_ID` | `SPMS_R2_ACCESS_KEY_ID` |
| `SPMS_R2_SECRET_ACCESS_KEY` | `SPMS_R2_SECRET_ACCESS_KEY` |
| `SPMS_METRICS_TOKEN` | `SPMS_METRICS_TOKEN` |
| `SPMS_MCP_HTTP_TOKEN` | `SPMS_MCP_HTTP_TOKEN` |

Existing deploy secrets `DEPLOY_SSH_HOST`, `DEPLOY_SSH_USER`, `DEPLOY_SSH_KEY`,
`DEPLOY_PATH`, optional `DEPLOY_SSH_PORT` are unchanged.

### 3.3 Secrets the operator must add manually

Edit as root (`sudoedit /etc/spms/spms.env`), never commit or paste them into
issues/logs:

- `PM_WEB_SECRET_KEY` - generated on first boot; rotate by replacing it and
  restarting (this invalidates sessions).
- `SPMS_TURNSTILE_SITE_KEY` / `SPMS_TURNSTILE_SECRET_KEY`
- `SPMS_METRICS_TOKEN` (protects `/metrics`; configure the scraper with the
  same bearer token) and `SPMS_MCP_HTTP_TOKEN` (required before mounting the
  MCP HTTP router - never leave it unauthenticated on a hosted host)
- `SPMS_CF_ACCESS_ENABLED=1`, `SPMS_CF_ACCESS_TEAM_DOMAIN`,
  `SPMS_CF_ACCESS_AUD` (comma-separated AUDs, one per Access app),
  optional `SPMS_CF_ACCESS_JWT_VERIFY=1`, `SPMS_CF_ACCESS_EXEMPT_HOSTS`
- `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_ZONE_ID` (used by
  the tenant/Access/tunnel helper scripts)
- `SPMS_POSTGRES_URL` (only for the Postgres migration CLI)

After any manual edit: `sudo systemctl restart spms-web.service`.

## 4. systemd unit (hardened)

`/etc/systemd/system/spms-web.service` is rewritten on every deploy:

```
Restart=always  RestartSec=5  TimeoutStopSec=30  UMask=0077
NoNewPrivileges=true  PrivateTmp=true  PrivateDevices=true
ProtectSystem=strict  ProtectHome=read-only  ReadWritePaths=/var/lib/spms
ProtectKernelTunables=true  ProtectKernelModules=true  ProtectControlGroups=true
RestrictSUIDSGID=true  LockPersonality=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
```

Consequences:

- The repo checkout is read-only to the service; in-app self-update is
  disabled by design. Update through GitHub Actions + restart.
- Only `/var/lib/spms` is writable. If `PM_DATA_DIR` is ever changed, update
  `ReadWritePaths` too.
- The sudoers contract is unchanged: the deploy user may restart
  `spms-web.service` and `cloudflared.service`.

## 5. DNS and Cloudflare

Required records in the `spmsos.com` zone (all **proxied**):

| Name | Type | Target | Purpose |
| --- | --- | --- | --- |
| `*.spmsos.com` | CNAME | `<tunnel-id>.cfargotunnel.com` | Every tenant host in one record. |
| `spmsos.com` (apex) | CNAME-flattened / AAAA | tunnel | Public landing/apex. |
| `app.spmsos.com` | CNAME | tunnel | Operator host: registration, landing. |

Created with `cloudflared tunnel route dns spms '*.spmsos.com'` (repeat for
apex/`app`). Universal SSL covers one-level wildcards, so
`<tenant>.spmsos.com` works; deeper names need an Advanced cert or Cloudflare
for SaaS custom hostnames.

- Tunnel ingress must send all these hosts to `http://127.0.0.1:8000`
  (`scripts/cloudflare_tunnel_ingress.py --apply`, then
  `sudo systemctl restart cloudflared.service`).
- Cloudflare Access (recommended): one Access application per tenant host
  with a `tenant-<slug>` group; append each AUD to `SPMS_CF_ACCESS_AUD`.
  Exempt operator hosts via `SPMS_CF_ACCESS_EXEMPT_HOSTS`.
- Tenant-owned domains from other zones: Cloudflare for SaaS custom hostnames
  on the `spmsos.com` zone with a fallback origin (see
  [SPMSOS cloud operations](../SPMSOS_CLOUD_OPS.md) §5b).
- Public pages are on the tenant host: `https://<tenant>.spmsos.com/public`.
  Do not create a separate `public.spmsos.com` host.

## 6. Tenant lifecycle

1. Owner registers at `https://app.spmsos.com/register` (needs
   `SPMS_TENANT_REGISTRATION_ENABLED=1`; default is off). Row lands in the
   control DB as `pending`.
2. `python3 scripts/approve_tenant.py --list` (with `PM_DATA_DIR=/var/lib/spms`).
3. `python3 scripts/approve_tenant.py <slug> --approve` provisions
   `tenants/<slug>/` (or `--sync-access` to create the Access app too).
4. Send the owner `https://<slug>.spmsos.com`; first-run wizard sets branding
   and the super password.
5. Nightly backups: `scripts/tenant_backup.py <slug>` per tenant.

## 7. Verification

```bash
sudo systemctl status spms-web.service --no-pager
curl -fsS http://127.0.0.1:8000/healthz && echo OK
curl -fsS http://127.0.0.1:8000/readyz  && echo OK
curl -fsS https://app.spmsos.com/healthz
curl -fsS https://<tenant>.spmsos.com/public
curl -s -o /dev/null -w '%{http_code}\n' https://ghost.spmsos.com/health   # 404
# run as the deploy user from the repo checkout
PYTHONPATH=<repo>/src PM_DATA_DIR=/var/lib/spms \
  <repo>/.venv/bin/python -m app_core.doctor --json
```

## 8. Rollback to local (single-tenant) mode

```bash
sudo cp -a /etc/spms/spms.env "/etc/spms/spms.env.bak-$(date -u +%Y%m%dT%H%M%SZ)"
sudo sed -i \
  -e 's/^SPMS_MODE=.*/SPMS_MODE=local/' \
  -e 's/^SPMS_TENANT_HOST_ROUTING=.*/SPMS_TENANT_HOST_ROUTING=0/' \
  -e 's/^SPMS_TENANT_STRICT=.*/SPMS_TENANT_STRICT=0/' \
  -e 's/^SPMS_STRICT_TENANT=.*/SPMS_STRICT_TENANT=0/' \
  /etc/spms/spms.env
sudo systemctl restart spms-web.service
curl -fsS http://127.0.0.1:8000/healthz && echo OK
```

Notes:

- No data rollback is needed: the default tenant data was always at
  `/var/lib/spms`; `tenants/<slug>` DBs stay untouched (and unusable while
  routing is off).
- The next `oracle-provision.yml` run upgrades `SPMS_MODE=local` back to
  `cloud`. While rolled back, disable/pause the workflow (or expect the
  re-upgrade).
- If the rollback was caused by a bad release, also `git checkout <previous
  commit>` in the deploy checkout and restart - the deploy refuses dirty
  trees, so coordinate with the next CI run.

## 9. Known residual risks

- `ProtectSystem=strict` can break features that write outside
  `/var/lib/spms` (in-app updater, ad-hoc scripts run inside the unit).
  Intentional; use the CLI as the deploy user.
- R2 stays off unless `boto3` is installed in the venv **and** all
  `SPMS_R2_*` credentials exist; otherwise attachments stay local.
- A single process serves every tenant: one crash/restart affects all tenants
  and SQLite writers are serialized. Keep `--workers 1`.
- Secrets staged as `/etc/spms/spms.env.incoming` are root-only `600` and are
  deleted by the next successful deploy if a deploy aborts mid-way.
- Cloudflare Access is the outer gate; the in-app super-password unlock is the
  second gate. Neither replaces `PM_WEB_SECRET_KEY` hygiene.
