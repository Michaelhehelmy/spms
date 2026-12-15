# SPMS OS Cloud — manual operations checklist

Everything that cannot be automated from the repo (credentials, dashboard
actions, per-tenant Cloudflare objects) lives here. Code-side automation is
in place; the steps below activate it. Domain layout:

- `spmsos.com` — landing page (Cloudflare Worker assets from `website/`)
- `app.spmsos.com` — registration host (reserved slug → default tenant app)
- `<tenant>.spmsos.com` — each tenant's app (wildcard DNS + tunnel ingress)
- `acacia.spmsos.com`, `spmsos.acaciacamp.com`, `spms.acaciacamp.com` — operator's
  own camp (default tenant, aliases in `SPMS_TENANT_HOST_ALIASES`)

## 1. Cloudflare dashboard — spmsos.com account

1. **Landing deploy:** deploy the repo Worker (`wrangler.toml`, assets `./website`)
   and bind custom domains `spmsos.com` (+ `www.spmsos.com` redirect to apex).
   Or connect Pages to the repo. Verify `https://spmsos.com` shows “SPMS OS Cloud”.
2. **Zero Trust enablement:** create the Zero Trust organization/team domain;
   configure an IdP (Google / Microsoft / OIDC, or One-time PIN email for owners).
3. **Per tenant, at approval time** (order matters — owner needs Access *before*
   they can open their setup wizard). Automated path (recommended): one
   **wildcard Access application** for `*.spmsos.com` with one policy per
   tenant group `tenant-<slug>` — the app enforces group↔hostname match
   (403 on mismatch), so this is as safe as per-host apps with a single AUD:
   a. `scripts/approve_tenant.py <slug> --approve --sync-access` (or
      `scripts/cloudflare_access_sync.py --apply` anytime) ensures each active
      tenant's group (owner email from registration metadata), rebuilds the
      wildcard app policies, and writes `SPMS_CF_ACCESS_*` (incl. AUD) to the
      instance env file. Restart `spms-web` afterwards.
   b. Token: scoped to the spmsos.com account (Access Apps/Policies edit +
      Groups edit + Zone Access edit), stored only in the instance env
      (`CLOUDFLARE_API_TOKEN` etc.), never in the repo.
   Manual fallback: create group `tenant-<slug>` + application for
   `<slug>.spmsos.com` in the dashboard, copy its AUD into
   `SPMS_CF_ACCESS_AUD` (comma-append), restart.
4. **Turnstile:** create a widget for `app.spmsos.com` (and `spmsos.com` if the
   form ever moves there); keep site key public, secret key server-only.

## 2. GitHub secrets (never paste tokens in chat)

From your machine, in the repo checkout:

```bash
gh secret set CLOUDFLARE_API_TOKEN   # scoped: spmsos Zone DNS Edit + Workers/Pages edit (+ Access edit optional)
gh secret set CLOUDFLARE_ACCOUNT_ID
```

Optional: `CLOUDFLARE_ZONE_ID` (spmsos.com zone) for cache-purge jobs.
With these set, `landing-deploy.yml` deploys on push to `website/**`;
without them it warns and skips (green).

## 3. Instance env (`/etc/spms/spms.env`, then `sudo systemctl restart spms-web`)

Registration:

```ini
SPMS_TENANT_REGISTRATION_ENABLED=1
# SPMS_TENANT_REGISTRATION_AUTO_APPROVE=0   # set to 0 to require manual review (auto-approve is ON by default)
# SPMS_TENANT_REGISTER_RATE_LIMIT_PER_HOUR=5
SPMS_TURNSTILE_SITE_KEY=...
SPMS_TURNSTILE_SECRET_KEY=...
```

Zero Trust gate (app-side verification; identity can *select* the tenant):

```ini
SPMS_CF_ACCESS_ENABLED=1
SPMS_CF_ACCESS_JWT_VERIFY=1
SPMS_CF_ACCESS_TEAM_DOMAIN=<your-team>.cloudflareaccess.com
SPMS_CF_ACCESS_AUD=<aud-tenant-a>,<aud-tenant-b>   # comma-separated, one per Access application
SPMS_CF_ACCESS_TENANT_GROUP_PREFIX=tenant-
SPMS_CF_ACCESS_EXEMPT_HOSTS=spms.acaciacamp.com,spmsos.acaciacamp.com,acacia.spmsos.com,app.spmsos.com
```

Notes:

- Exempt hosts keep the in-app super-password unlock as their only gate
  (operator camp + public registration page). Tenant hosts are always gated.
- Access-derived tenant must match the host slug when both are tenant-specific,
  otherwise the app returns `403 Access tenant does not match tenant host`.
- The acacia/operator identity does **not** need a `tenant-acacia` group
  (its hosts are exempt); registering slug `acacia` as a tenant is reserved
  by the alias and must not be provisioned as a separate file.

Operator/alias/reserved hosts (`app.spmsos.com`, apex/custom domains,
`acacia.spmsos.com`, …) are restricted by the app itself to public paths
only (`/public*`, `/api/public/*`, `/media/*`, `/register`, health/static):
the full app UI is never served there, even before Cloudflare Access is
enabled. Tenant slug hosts (`<tenant>.spmsos.com`) serve the app behind
Access (when enabled) + the in-app super-password unlock.

**Single-password gate mode (recommended default for the operator host):**
set `SPMS_REQUIRE_UNLOCK_FOR_APP=1` and restart `spms-web`. The wizard super
password is then the *only* gate — every app page redirects to `/unlock`
until the per-browser session is unlocked (shift timeout still applies).
Public paths (`/public*`, `/api/public/*`, `/media/*`, `/register`,
health/static, setup/recovery) stay reachable. Cloudflare Access remains an
optional second layer on tenant hosts (see §1.3); operator hosts exempted via
`SPMS_CF_ACCESS_EXEMPT_HOSTS` rely on this unlock alone.

Tenant routing (already set on the acacia instance):

```ini
SPMS_TENANT_HOST_ROUTING=1
SPMS_TENANT_BASE_DOMAIN=spmsos.com
SPMS_TENANT_HOST_ALIASES=acacia.spmsos.com=local-default,spmsos.acaciacamp.com=local-default
```

## 4. Registration operations (per tenant)

1. Owner submits `https://app.spmsos.com/register` → row lands in the control
   DB with `status=pending` (no tenant DB created yet).
2. Review: `python3 scripts/approve_tenant.py --list` on the host
   (`PM_DATA_DIR=/var/lib/spms`).
3. Approve: `python3 scripts/approve_tenant.py <slug> --approve`
   (provisions `tenants/<slug>/` DB; or `--reject`).
4. Create the Access group + application (step 1.3) and append its AUD to
   `SPMS_CF_ACCESS_AUD`; restart `spms-web`.
5. Send the owner `https://<slug>.spmsos.com` — they sign in via Access, then
   complete the first-run setup wizard (branding + **super password**, shown
   only when unset) and unlock with that password as the second factor.

## 5. Scheduling on the host (manual cron/systemd timers)

- Nightly per-tenant backup: `scripts/tenant_backup.py <slug>` for each tenant
  (snapshot under `backups/<slug>/`, integrity-checked).
- Weekly trainer aggregation: `scripts/train_tenant_aggregate.py --train`
  (consent-gated per tenant, sanitized rows only, bundles under `models/intent-router/`).

## 5b. Custom tenant domains (e.g. the camp's own domain)

App-side routing already supports any hostname: provision the tenant with its
custom hostnames (`scripts/provision_tenant.py <slug> --hostname booking.example.com`,
stored in control-registry metadata) and resolution prefers exact alias →
`<tenant>.spmsos.com` slug → header. Public pages work on custom domains with
no code change. What differs is DNS/TLS/ingress. Pick one path:

**Path A — domain's zone is in the same Cloudflare account as the tunnel**
(e.g. `acaciacamp.com` subdomains like `booking.acaciacamp.com`):

1. On the host: `cloudflared tunnel route dns spms <host>` (creates the proxied CNAME).
2. `python3 scripts/cloudflare_tunnel_ingress.py --apply` (adds missing ingress rules, backs up config).
3. `sudo systemctl restart cloudflared.service`.
4. Access (optional for public pages; required for tenant app paths if Access is on):
   create the per-hostname Access app + `tenant-<slug>` group, append its AUD to
   `SPMS_CF_ACCESS_AUD`, restart `spms-web`.

**Path B — tenant's domain is in another Cloudflare account (or another registrar):**
cloudflared CNAMEs only proxy same-account DNS records, so use
**Cloudflare for SaaS custom hostnames** on the `spmsos.com` zone:

1. In the spmsos.com zone: create a proxied fallback origin record (e.g.
   `fallback.spmsos.com` CNAME → `<tunnel-id>.cfargotunnel.com`) and designate
   it as the Custom Hostnames fallback origin (SSL/TLS → Custom Hostnames).
2. Register the tenant hostname as a custom hostname (dashboard or API);
   the tenant adds the CNAME (`booking.theirdomain` → `fallback.spmsos.com`)
   plus the verification TXT record Cloudflare returns, until status = active
   (this also provisions the TLS certificate).
3. Steps A2–A4 above (ingress script + Access app/AUD + restart) — the app
   resolves the tenant from the Host header via the registry alias.

Verify: `curl -fsS https://<custom-host>/health` and `/public` (after enabling
`public_page_enabled` for that tenant), plus an unknown custom host returns 404.

## 6. Go-live verification

```bash
curl -fsS https://spmsos.com/ | grep -i "SPMS OS Cloud"
curl -fsS https://app.spmsos.com/register | grep -i "Register your camp"
curl -fsS https://acacia.spmsos.com/health
curl -s -o /dev/null -w '%{http_code}\n' https://ghost.spmsos.com/health   # 404 Unknown tenant
# after first tenant approval + Access app:
curl -s -o /dev/null -w '%{http_code}\n' https://<slug>.spmsos.com/        # 302/403→Access login challenge, never 200 dashboard
```
