# Cloudflare edge as code (Terraform)

Terraform module for the Cloudflare pieces of the hosted SPMS deployment
(`<tenant>.spmsos.com`, public pages at `<tenant>.spmsos.com/public`, apex
`spmsos.com`). It manages the edge only; SPMS itself still runs as the FastAPI
app (`--workers 1`) on the Oracle VM behind the tunnel.

## What it manages

| Area | Resources |
| --- | --- |
| Tunnel | `cloudflare_zero_trust_tunnel_cloudflared` + `_config` with ingress for the apex, platform hosts and `*.spmsos.com` → `origin_url`, catch-all 404 |
| DNS (proxied) | `*.spmsos.com` (tenant wildcard), apex `spmsos.com`, explicit `app`/`www` platform hosts, `platform_hosts`, `extra_zone_records` |
| Access | Operator/admin app per host (`access_admin_hosts`, default `app.spmsos.com`) with public path overrides; optional per-tenant app per `tenant_access` slug; service tokens for machine clients |
| WAF | Cloudflare Managed Ruleset execution (`waf_managed_ruleset_ids`) and an edge rate limiting ruleset for auth/API/assistant paths |
| Storage | Optional R2 bucket (`r2_bucket_name`) |

The tunnel ingress deliberately does **not** set `http_host_header`: SPMS needs
the original `Host` header to resolve `<tenant>.spmsos.com` itself.

## Usage

```bash
cd deploy/terraform/cloudflare
export TF_VAR_cloudflare_api_token='...'   # never commit the token
cp terraform.tfvars.example terraform.tfvars
# edit terraform.tfvars (account/zone ids, base_domain, Access emails, ...)
terraform init
terraform plan
terraform apply
```

Variables all have defaults except the API token and the account/zone ids; the
important ones:

| Variable | Default | Meaning |
| --- | --- | --- |
| `base_domain` | `spmsos.com` | Zone apex; tenants are `<tenant>.<base_domain>` |
| `origin_url` | `http://127.0.0.1:8000` | Tunnel origin (SPMS web) |
| `platform_hosts` | `["app", "www"]` | Reserved hosts with explicit records |
| `manage_tenant_wildcard` | `true` | Create `*.spmsos.com` + ingress |
| `access_admin_hosts` | `null` → `["app.<base_domain>"]` | Operator/admin Access hosts |
| `access_operator_emails` | `[]` | Emails allowed on admin hosts; **empty = no admin Access app** |
| `access_admin_public_paths` | registration/public/media/health/static | Paths left public on admin hosts |
| `tenant_access` | `{}` | slug => allowed emails; per-tenant Access apps |
| `manage_access_service_tokens` | `true` | Ensure MCP/metrics Access service tokens exist |
| `waf_managed_ruleset_ids` | Cloudflare Managed | Add `4814384a9e5d4991b9815dcfc25d2f1f` for OWASP |
| `rate_limit_rules` | auth/api/assistant | Map of Wirefilter rules |

## Access model

- **Operator/admin hosts** (`access_admin_hosts`, default `app.spmsos.com`):
  one Access app per host allowing `access_operator_emails` plus Access
  service tokens. Registration and public pages stay reachable through
  destination path overrides (`access_admin_public_paths`) so the app's own
  public routing keeps working. Enabled only when at least one operator email
  is configured.
- **Tenant hosts** (`tenant_access`): one app per tenant, allowing only that
  tenant's emails on `<slug>.<base_domain>`. These are more specific than the
  `*.spmsos.com` wildcard app managed by `scripts/cloudflare_access_sync.py`,
  so both can coexist; pick one owner per host. Empty map = this module does
  not touch tenant Access.
- **Machine clients**: Access service tokens named
  `access_service_token_names` (default `spms-mcp`, `spms-metrics`). Existing
  tokens with the same name are looked up and imported, never recreated.
  Client IDs are output; client secrets are sensitive and never output.

AUD tags are exposed as `access_admin_auds` / `tenant_access_auds`; append them
to `SPMS_CF_ACCESS_AUD` on the instance and restart `spms-web`.

## State and credentials

Local state works out of the box. For shared/CI state use the opt-in partial
backend (S3-compatible, e.g. Cloudflare R2):

```bash
cp backend.tf.example backend.tf          # declares backend "s3" with only the key
cp backend.hcl.example backend.hcl        # bucket/endpoint/settings, git-ignored
export AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...   # R2 token, never in files
terraform init -backend-config=backend.hcl -migrate-state
```

- `encrypt = true` is set in `backend.hcl`; R2 also encrypts at rest.
- `backend.tf` / `backend.hcl` / `terraform.tfvars` / state files are
  git-ignored (`.gitignore` here and in the repo root).
- The API token is a `sensitive` variable supplied via
  `TF_VAR_cloudflare_api_token`; state still contains sensitive-derived values,
  so keep the state bucket private and never commit state/plan files.
- `use_lockfile` is off in CI (Terraform 1.9.8); the deploy workflow serializes
  applies with a `concurrency` group instead.

## Importing existing resources

The zone already exists, so first applies usually need imports:

```bash
# Tunnel / DNS / Access objects created by the scripts or dashboard:
terraform import cloudflare_zero_trust_tunnel_cloudflared.spms <account_id>/<tunnel_id>
terraform import 'cloudflare_dns_record.tenant_wildcard[0]' <zone_id>/<record_id>
terraform import 'cloudflare_dns_record.apex[0]' <zone_id>/<record_id>
terraform import 'cloudflare_dns_record.platform["app"]' <zone_id>/<record_id>

# Ruleset phases have ONE entrypoint per zone - import it if rules exist:
terraform import 'cloudflare_ruleset.waf_managed[0]' <zone_id>/<ruleset_id>
terraform import 'cloudflare_ruleset.rate_limit[0]'  <zone_id>/<ruleset_id>
```

Service tokens are adopted automatically: the module looks them up by name and
uses `import` blocks for any that already exist (Terraform >= 1.7, which is why
`required_version` is `>= 1.7`).

## Verify

```bash
terraform fmt -check -recursive
terraform validate        # after terraform init
```

## Notes

- Provider: `cloudflare/cloudflare ~> 5.0` (v5 resource names, `destinations`
  instead of deprecated `self_hosted_domains`).
- Turnstile widgets are not created here: create them in the dashboard (or add
  a `cloudflare_turnstile_widget` resource) and set
  `SPMS_TURNSTILE_SITE_KEY` / `SPMS_TURNSTILE_SECRET_KEY`.
- After apply, run `cloudflared` on the origin host and set
  `SPMS_TRUST_PROXY_HEADERS=1` + `SPMS_TRUSTED_PROXY_CIDRS` for the app.
- Rate limiting/WAF availability depends on the zone plan; adjust
  `rate_limit_rules` if the plan rejects a rule.
