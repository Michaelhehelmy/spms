# Cloud/Demo Deployment Scaffold (Additive)

This is an **additive scaffold**. Default local self-hosted behavior is unchanged (`SPMS_MODE=local`, SQLite, `--workers 1`).

## Modes

- `local` (default): no entitlement enforcement, local filesystem storage, mock/local billing behavior.
- `demo`: demo guards enabled, tighter session/rate limits, seeded/resettable demo DB, entitlement scaffold active.
- `cloud`: cloud entitlements/billing/storage scaffolds active; real provider credentials required for real integrations.

## Quick scaffold (Docker Compose)

```bash
cp .env.cloud.example .env.cloud
# Edit .env.cloud: set PM_WEB_SECRET_KEY and desired SPMS_MODE
docker compose -f deploy/docker-compose.cloud.yml --env-file .env.cloud up --build
```

SQLite-safe: keep `--workers 1`.

## Env/config

See `.env.cloud.example`. Key vars:

- `SPMS_MODE=local|demo|cloud`
- `SPMS_STORAGE_BACKEND=local|r2`
- `SPMS_BILLING_ADAPTER=mock|stripe`
- `SPMS_STRIPE_API_KEY`, `SPMS_STRIPE_WEBHOOK_SECRET`
- `SPMS_R2_*` for R2/S3-compatible storage (requires optional `boto3`)
- `SPMS_POSTGRES_URL` for migration CLI (dry-run default; execute guarded)

## Stripe (real env scaffold)

- Set `SPMS_BILLING_ADAPTER=stripe`.
- Provide `SPMS_STRIPE_API_KEY` and `SPMS_STRIPE_WEBHOOK_SECRET`.
- Webhook endpoint: `POST /api/billing/webhook` (idempotent by event id).
- Real Stripe API calls are scaffolded; verify before production enablement.

## R2 storage (optional)

- Set `SPMS_STORAGE_BACKEND=r2` and provide R2 env vars.
- Install optional dependency: `pip install boto3`.
- Local storage remains default; no hard boto3 dependency.

## SQLite -> Postgres migration

Dry-run report (safe default):

```bash
PYTHONPATH=src python3 scripts/migrate_sqlite_to_postgres.py --json --out /tmp/spms-migration-report.json
```

Execute is explicitly guarded:

```bash
PYTHONPATH=src python3 scripts/migrate_sqlite_to_postgres.py --postgres-url "$SPMS_POSTGRES_URL" --execute --json
```

Current scaffold refuses writes unless explicitly implemented/reviewed; use report for planning.

## Demo reset

CLI (demo mode only):

```bash
SPMS_MODE=demo PYTHONPATH=src python3 scripts/demo_seed_reset.py --seed ./data/demo_seed.db --force
```

Protected API route (demo mode, unlocked + CSRF): `POST /api/demo/reset`.

## Cloudflare edge integration

SPMS includes additive Cloudflare integration hooks (safe defaults when unset):

- `SPMS_TRUST_PROXY_HEADERS=1` + `SPMS_TRUSTED_PROXY_CIDRS` - trust `CF-Connecting-IP` / `X-Forwarded-For` only from trusted proxies for rate limiting/client IP.
- `SPMS_TURNSTILE_SITE_KEY` / `SPMS_TURNSTILE_SECRET_KEY` - enable Cloudflare Turnstile server-side verification on unlock/login/recovery/support-report forms.
- `SPMS_CF_ACCESS_ENABLED` - optional trusted-edge Access guard (requires Access identity/assertion header on non-exempt paths; full JWT/JWKS verification should still be enforced at edge or added in-app).
- `SPMS_STORAGE_BACKEND=r2` - optional R2/S3-compatible object storage (requires `boto3`).

See `deploy/cloudflare/README.md` for deployment checklist and `docs/CLOUD_IMPLEMENTATION_STATUS.md` for plan status. Do not commit secrets.
