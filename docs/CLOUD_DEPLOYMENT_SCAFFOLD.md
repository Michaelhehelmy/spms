# Cloud/Demo Deployment Scaffold (Additive)

This is an **additive scaffold**. Default local self-hosted behavior is unchanged (`SPMS_MODE=local`, SQLite, `--workers 1`).

## Modes

- `local` (default): no entitlement enforcement, local filesystem storage, manual payment recording only; no external payment gateway.
- `demo`: demo guards enabled, tighter session/rate limits, seeded/resettable demo DB, entitlement scaffold active.
- `cloud`: cloud entitlements/storage scaffolds active; real R2 provider credentials required for real R2 integration; no payment provider credentials.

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
- `SPMS_R2_*` for R2/S3-compatible storage (requires optional `boto3`)
- `SPMS_POSTGRES_URL` for migration CLI (dry-run default; execute guarded)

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
PYTHONPATH=src python3 scripts/migrate_sqlite_to_postgres.py \
  --postgres-url "$SPMS_POSTGRES_URL" --execute --confirm MIGRATE --json
```

Dry-run is the default. The execute path requires the optional `psycopg`
driver, runs in a single transaction, verifies per-table SHA-256 checksums,
rolls back automatically on mismatch, and prints restore guidance. Use the
dry-run report for planning first.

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
