# Cloudflare edge as code (Terraform)

Terraform template for the Cloudflare pieces SPMS uses in hosted deployments,
mirroring the manual steps in `deploy/cloudflare/README.md`:

- Cloudflare Tunnel + ingress to the SPMS origin (`--workers 1`)
- Proxied CNAME for the app hostname
- Optional Zero Trust Access application/policy (email allow-list)
- Optional R2 bucket for artifacts/backups

This is infrastructure-as-code for the **edge only**; SPMS itself still runs
as the FastAPI app described in `docs/DEPLOYMENT.md`.

## Usage

```bash
cd deploy/terraform/cloudflare
export TF_VAR_cloudflare_api_token='...'   # never commit the token
cp terraform.tfvars.example terraform.tfvars
# edit terraform.tfvars (account/zone ids, domain)
terraform init
terraform plan
terraform apply
```

## State and credentials

- The API token is a `sensitive` variable supplied through
  `TF_VAR_cloudflare_api_token`; never put it in `terraform.tfvars`.
- State can still contain sensitive-derived values. Use the remote backend
  scaffold in `versions.tf` (S3-compatible, `encrypt = true`) and
  `terraform init -migrate-state`. For extra protection, encrypt the backend
  bucket and pass `-state` / plan files only over encrypted storage.
- `.gitignore` excludes `*.tfstate*`; never commit state or plan files.

## Notes

- Provider: `cloudflare/cloudflare ~> 5.0` (Zero Trust resource names).
- Remote state is recommended (R2/S3 backend with encryption); see
  `ADR-003-storage-and-backups.md` for object storage decisions.
- After apply, run `cloudflared tunnel run <tunnel>` on the origin host (or
  deploy the tunnel token via your process manager) and set
  `SPMS_TRUST_PROXY_HEADERS=1` + `SPMS_TRUSTED_PROXY_CIDRS` for the SPMS app.
- Turnstile widgets are not created here: create them in the dashboard (or add
  a `cloudflare_turnstile_widget` resource) and set
  `SPMS_TURNSTILE_SITE_KEY` / `SPMS_TURNSTILE_SECRET_KEY`.
- `terraform validate` requires the provider download (`terraform init`); the
  file set is kept syntactically minimal on purpose.
