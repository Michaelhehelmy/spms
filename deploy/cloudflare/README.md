# Cloudflare deployment (SPMS edge baseline)

This directory documents the **Cloudflare edge** setup for SPMS SaaS/cloud deployments.  
SPMS remains a FastAPI app run with **`--workers 1`** (SQLite-safe) behind Cloudflare.

> Do not commit secrets. Configure credentials in Cloudflare dashboard/API/secret manager.

## What Cloudflare handles

- **DNS + TLS**: public hostname, HTTPS, certificates.
- **WAF/CDN/DDoS baseline**: protect origin; cache only safe static assets.
- **Turnstile**: bot verification on auth/unlock forms (server-side verified by SPMS).
- **Access (optional)**: protect admin/staging paths with Cloudflare Access.
- **R2 (optional)**: object storage backend via S3-compatible API (`SPMS_STORAGE_BACKEND=r2`).
- **Tunnel (recommended)**: expose origin without opening inbound firewall ports.

## 1) Origin app

Run SPMS app (container or host process):

```bash
# example
SPMS_MODE=cloud \
PM_WEB_SECRET_KEY='<strong-random>' \
SPMS_TRUST_PROXY_HEADERS=1 \
SPMS_TRUSTED_PROXY_CIDRS='<tunnel-or-proxy-cidr>' \
uvicorn ui.web.server:app --host 127.0.0.1 --port 8000 --workers 1
```

Key rules:
- Keep `--workers 1` while SQLite is used.
- Set `PM_WEB_SECRET_KEY` to a strong random value.
- Only enable `SPMS_TRUST_PROXY_HEADERS=1` when requests arrive through trusted Cloudflare/Tunnel/proxy hops.

## 2) Cloudflare Tunnel (recommended)

1. Create tunnel in Cloudflare Zero Trust.
2. Route the hosted layout to `http://127.0.0.1:8000`:
   - `spmsos.com` (apex) and reserved platform hosts (`app.spmsos.com`, `www.spmsos.com`)
   - `*.spmsos.com` for every tenant host (`<tenant>.spmsos.com`)
   Keep the catch-all `http_status:404` last. Do **not** set
   `httpHostHeader` on the wildcard rule: SPMS resolves the tenant from the
   original `Host` header.
3. Restrict origin ingress to tunnel only (firewall/security group).
4. Set SPMS env:
   - `SPMS_TRUST_PROXY_HEADERS=1`
   - `SPMS_TRUSTED_PROXY_CIDRS=<cloudflared/tunnel network CIDR>` (or loopback when proxy is local)

Terraform (`deploy/terraform/cloudflare`) manages the tunnel, ingress, DNS and
Access objects for the hosted layout; `cloudflared-config.example.yml` shows
the equivalent local configuration.

## 3) Turnstile

1. Create a Turnstile widget in Cloudflare dashboard.
2. Set SPMS env vars:
   - `SPMS_TURNSTILE_SITE_KEY=...`
   - `SPMS_TURNSTILE_SECRET_KEY=...`
3. SPMS renders widget and verifies tokens server-side on:
   - `/unlock` (POST)
   - `/unlock/recovery` (POST)
   - `/settings/users/login` (POST)
   - `/support/report/send` (POST, JSON `cf_turnstile_response`)

If keys are unset, Turnstile enforcement is disabled (local/self-hosted default behavior).

## 4) Cloudflare Access (admin/staging)

Recommended for `/settings`, staging, and internal ops endpoints.

- Create Access application/policy in Cloudflare Zero Trust. Hosted layout:
  - operator/admin host(s) (default `app.spmsos.com`) with public path
    overrides for registration/public/media/health, managed by Terraform;
  - per-tenant apps (static tenants) or one `*.spmsos.com` wildcard app with a
    policy per `tenant-<slug>` group (`scripts/cloudflare_access_sync.py`).
- Set `SPMS_CF_ACCESS_ENABLED=1` to enable the in-app guard: SPMS requires `Cf-Access-Authenticated-User-Email` or `Cf-Access-Jwt-Assertion` on non-exempt paths (health/static exempt).
- Optional in-app JWT verification: set `SPMS_CF_ACCESS_JWT_VERIFY=1`, `SPMS_CF_ACCESS_TEAM_DOMAIN` (or `SPMS_CF_ACCESS_JWKS_URL`), and `SPMS_CF_ACCESS_AUD`; install `PyJWT` in runtime. If not configured/available, SPMS falls back to trusted-edge header-presence.
- **Important:** edge enforcement is still recommended. Ensure Cloudflare Access/Tunnel strips spoofed headers.
- Machine clients (MCP/metrics) should use Access service tokens (`CF-Access-Client-Id`/`CF-Access-Client-Secret`), not shared user sessions.
- Example tunnel config: `deploy/cloudflare/cloudflared-config.example.yml`.

## 5) R2 object storage

SPMS includes an optional R2/S3-compatible backend (`app_core.storage.R2StorageBackend`).

Set:
- `SPMS_STORAGE_BACKEND=r2`
- `SPMS_R2_BUCKET=...`
- `SPMS_R2_ENDPOINT_URL=https://<accountid>.r2.cloudflarestorage.com`
- `SPMS_R2_ACCESS_KEY_ID=...`
- `SPMS_R2_SECRET_ACCESS_KEY=...`
- `SPMS_R2_REGION=auto`

Install optional dependency in the runtime image/env:
```bash
pip install boto3
```

## 6) WAF / rate limiting

- Enable Cloudflare WAF managed rules/bot protections as appropriate.
  `deploy/terraform/cloudflare` executes the Cloudflare Managed Ruleset by
  default (add the OWASP Core Ruleset id via `waf_managed_ruleset_ids`).
- Add rate limiting rules for `/unlock`, `/unlock/recovery`, `/settings/users/login`, `/api/*`, assistant endpoints.
  Terraform creates an edge rate limiting ruleset for these paths
  (`rate_limit_rules`); tune thresholds per plan.
- Keep SPMS in-process rate limits enabled; they are best-effort (single worker) and should be complemented by Cloudflare edge limits.
- WAF/rate limiting rulesets are per-phase entrypoints: import an existing one
  before the first apply (`terraform import 'cloudflare_ruleset.waf_managed[0]' <zone_id>/<ruleset_id>`).

## 7) Verification checklist

- [ ] `GET /health` and `GET /readyz` return OK through Cloudflare.
- [ ] `GET /api/saas/status` shows expected `cloudflare` diagnostics (no secrets).
- [ ] `app.spmsos.com` (north-star/operator host) resolves and answers.
- [ ] `<tenant>.spmsos.com` resolves and serves the app; `/public` returns 200.
- [ ] An unknown tenant host (`ghost.spmsos.com/health`) returns 404.
- [ ] Unlock/login fails with Turnstile error when token missing/invalid (when enabled).
- [ ] Real client IPs appear correctly in logs/rate-limit behavior when trusted proxy headers enabled.
- [ ] R2 backend can put/get/list when configured (optional).
- [ ] No secrets committed; env vars managed via secret store.

`scripts/cloudflare_smoke_check.py` automates the host checks:

```bash
python3 scripts/cloudflare_smoke_check.py \
  --base-url https://app.spmsos.com \
  --north-star-host app.spmsos.com \
  --tenant-host acacia.spmsos.com \
  --base-domain spmsos.com \
  --expect-cloudflare
```

Add `--allow-access-challenge` when Access is expected to redirect (302/403)
tenant/public requests.

## 8) GitHub Actions workflows (repo-side automation)

### `.github/workflows/cloudflare-deploy.yml`
Edge Terraform plus an optional container deploy:
- **Terraform** (`deploy/terraform/cloudflare`): plan on PRs touching the
  module, apply on `main` (or manual dispatch) in the `production`
  environment. Requires repo secrets `CLOUDFLARE_API_TOKEN`,
  `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_ZONE_ID`, vars `CF_TF_STATE_BUCKET` /
  `CF_TF_STATE_ENDPOINT` (R2 state) and secrets `TF_STATE_ACCESS_KEY_ID` /
  `TF_STATE_SECRET_ACCESS_KEY`; otherwise the job warns and skips.
- **Manual (`workflow_dispatch`) container steps**: test (targeted cloud/SaaS
  tests), build/push GHCR image, deploy over SSH
  (`docker compose pull && docker compose up -d`), Cloudflare cache purge,
  smoke check (`scripts/cloudflare_smoke_check.py`).

**Secrets/inputs (configure only what you use):**
- `DEPLOY_SSH_HOST`, `DEPLOY_SSH_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_PATH`, optional `DEPLOY_SSH_PORT`
- `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ZONE_ID` (cache purge / Terraform)
- workflow input `smoke_base_url` (e.g. `https://spms.example.com`)

### `.github/workflows/cloudflare-smoke.yml`
Scheduled/manual smoke check for `/health`, `/healthz`, `/readyz`, `/api/saas/status`,
the north-star host (`vars.SMOKE_NORTH_STAR_HOST`, default `app.spmsos.com`), an
optional tenant host (`vars.SMOKE_TENANT_HOST`) with `/public`, and a random
unknown tenant under `vars.SMOKE_BASE_DOMAIN` (default `spmsos.com`) expected to 404.
Configure `vars.SMOKE_BASE_URL` or `secrets.SMOKE_BASE_URL` (optional), or pass
`base_url` on manual dispatch.
`/api/saas/status` may legitimately answer `401`/`403` when Access or the app unlock gate protects
it; the check treats that as reachable-and-protected and only requires the Cloudflare diagnostics
payload when the endpoint is open (`200`).

### Notes
- These workflows automate repo-side checks/deploy steps; they **do not** create Cloudflare accounts/zones/tunnels/Access policies (Terraform manages existing-account resources).
- Use GitHub Environment protection rules for production deploys.
- Keep secrets in GitHub Secrets / Cloudflare secrets manager, never in git.

## 9) Terraform state

`deploy/terraform/cloudflare` runs with local state by default. For shared/CI
state, copy `backend.tf.example` → `backend.tf` and `backend.hcl.example` →
`backend.hcl`, fill the R2 bucket/endpoint, export the R2 S3 credentials, and
run `terraform init -backend-config=backend.hcl -migrate-state`. The backend is
S3-compatible with `encrypt = true`; `backend.tf`/`backend.hcl` and all state
files are git-ignored. The deploy workflow generates the same partial config
from `CF_TF_STATE_*` variables when they are configured.
