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
2. Route `app.example.com` to `http://spms-app:8000` (docker network) or `http://127.0.0.1:8000`.
3. Restrict origin ingress to tunnel only (firewall/security group).
4. Set SPMS env:
   - `SPMS_TRUST_PROXY_HEADERS=1`
   - `SPMS_TRUSTED_PROXY_CIDRS=<cloudflared/tunnel network CIDR>` (or loopback when proxy is local)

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

- Create Access application/policy in Cloudflare Zero Trust.
- Set `SPMS_CF_ACCESS_ENABLED=1` to enable the in-app guard: SPMS requires `Cf-Access-Authenticated-User-Email` or `Cf-Access-Jwt-Assertion` on non-exempt paths (health/static exempt).
- Optional in-app JWT verification: set `SPMS_CF_ACCESS_JWT_VERIFY=1`, `SPMS_CF_ACCESS_TEAM_DOMAIN` (or `SPMS_CF_ACCESS_JWKS_URL`), and `SPMS_CF_ACCESS_AUD`; install `PyJWT` in runtime. If not configured/available, SPMS falls back to trusted-edge header-presence.
- **Important:** edge enforcement is still recommended. Ensure Cloudflare Access/Tunnel strips spoofed headers.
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
- Add rate limiting rules for `/unlock`, `/unlock/recovery`, `/settings/users/login`, `/api/*`, assistant endpoints.
- Keep SPMS in-process rate limits enabled; they are best-effort (single worker) and should be complemented by Cloudflare edge limits.

## 7) Verification checklist

- [ ] `GET /health` and `GET /readyz` return OK through Cloudflare.
- [ ] `GET /api/saas/status` shows expected `cloudflare` diagnostics (no secrets).
- [ ] Unlock/login fails with Turnstile error when token missing/invalid (when enabled).
- [ ] Real client IPs appear correctly in logs/rate-limit behavior when trusted proxy headers enabled.
- [ ] R2 backend can put/get/list when configured (optional).
- [ ] No secrets committed; env vars managed via secret store.

## 8) GitHub Actions workflows (repo-side automation)

### `.github/workflows/cloudflare-deploy.yml`
Manual deploy workflow (`workflow_dispatch`) with optional steps:
- test (targeted cloud/SaaS tests)
- build/push GHCR image
- deploy over SSH (`docker compose pull && docker compose up -d`)
- Cloudflare cache purge
- smoke check (`scripts/cloudflare_smoke_check.py`)

**Secrets/inputs (configure only what you use):**
- `DEPLOY_SSH_HOST`, `DEPLOY_SSH_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_PATH`, optional `DEPLOY_SSH_PORT`
- `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ZONE_ID` (cache purge)
- workflow input `smoke_base_url` (e.g. `https://spms.example.com`)

### `.github/workflows/cloudflare-smoke.yml`
Scheduled/manual smoke check for `/health`, `/healthz`, `/readyz`, `/api/saas/status`.
Configure `vars.SMOKE_BASE_URL` or `secrets.SMOKE_BASE_URL`, or pass `base_url` on manual dispatch.
`/api/saas/status` may legitimately answer `401`/`403` when Access or the app unlock gate protects
it; the check treats that as reachable-and-protected and only requires the Cloudflare diagnostics
payload when the endpoint is open (`200`).

### Notes
- These workflows automate repo-side checks/deploy steps; they **do not** create Cloudflare accounts/zones/tunnels/Access policies.
- Use GitHub Environment protection rules for production deploys.
- Keep secrets in GitHub Secrets / Cloudflare secrets manager, never in git.
