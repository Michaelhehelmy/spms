# Deployment (SPMS)

Runtime deployment rules shared by every target: SQLite means **one worker**
(`--workers 1`), `PM_WEB_SECRET_KEY` is required outside localhost, TLS
terminates in front of the app, and `PM_DATA_DIR` must persist across restarts
and upgrades. `README.md.example` has the container/systemd/Caddy/Nginx
starting points; this file indexes the hosted edge deployment.

## Cloudflare edge (hosted multi-tenant)

Tenants are served at `https://<tenant>.spmsos.com` (public pages at
`/public`), base domain `spmsos.com`. The Oracle VM runs `spms-web.service`
on `127.0.0.1:8000` behind a `cloudflared` tunnel; Cloudflare terminates TLS.

| Piece | Where |
| --- | --- |
| Tunnel, DNS, Access, WAF, R2 (Terraform) | `deploy/terraform/cloudflare/` |
| Manual edge setup + workflows | `deploy/cloudflare/README.md` |
| Hosted operator runbook | `docs/runbooks/HOSTED_DEPLOYMENT.md` |

Key points:

- Proxied records: `*.spmsos.com` (tenants), `spmsos.com` (apex),
  `app.spmsos.com` (operator/registration) and `www.spmsos.com`; all point at
  `<tunnel-id>.cfargotunnel.com`. Reserved platform hosts get explicit records.
- Tunnel ingress must preserve the original `Host` header (no
  `httpHostHeader`) so SPMS can resolve the tenant.
- Access: operator/admin host(s) protected with public path overrides;
  per-tenant apps or the wildcard app from `scripts/cloudflare_access_sync.py`;
  service tokens for machine clients (MCP/metrics).
- WAF managed rules + edge rate limiting complement the in-app limits.
- Terraform state: local by default; opt into the encrypted S3-compatible (R2)
  backend with `backend.tf.example` + `backend.hcl.example`. Never commit
  state, plans, `terraform.tfvars`, tokens, or client secrets.
- CI: `.github/workflows/cloudflare-deploy.yml` plans on PRs touching the
  module and applies on `main` in the `production` environment;
  `.github/workflows/cloudflare-smoke.yml` checks the north-star host, a tenant
  host + `/public`, and an unknown tenant (404).
