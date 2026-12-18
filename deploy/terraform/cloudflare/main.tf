# Cloudflare edge for SPMS, managed as code.
#
# Mirrors the manual steps in deploy/cloudflare/README.md:
#   - Tunnel + ingress to the SPMS origin
#   - Proxied DNS record for the app hostname
#   - Optional Access application/policy for the app hostname
#   - Optional R2 bucket for artifacts/backups
#
# Usage:
#   cd deploy/terraform/cloudflare
#   cp terraform.tfvars.example terraform.tfvars   # fill credentials/ids
#   terraform init && terraform plan
#
# State contains the API token: keep the token in TF_VAR_cloudflare_api_token
# rather than tfvars, and store state remotely with encryption.

locals {
  has_access = length(var.access_allowed_emails) > 0
  has_r2     = var.r2_bucket_name != ""
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "spms" {
  account_id = var.cloudflare_account_id
  name       = var.tunnel_name
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "spms" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.spms.id

  config {
    ingress = [
      {
        hostname = var.domain
        service  = var.origin_url
      },
      {
        service = "http_status:404"
      },
    ]
  }
}

resource "cloudflare_dns_record" "spms" {
  count   = var.manage_dns ? 1 : 0
  zone_id = var.cloudflare_zone_id
  name    = var.domain
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.spms.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
}

resource "cloudflare_zero_trust_access_application" "spms" {
  count            = local.has_access ? 1 : 0
  account_id       = var.cloudflare_account_id
  name             = "SPMS ${var.domain}"
  domain           = var.domain
  type             = "self_hosted"
  session_duration = "24h"
}

resource "cloudflare_zero_trust_access_policy" "spms_allow" {
  count          = local.has_access ? 1 : 0
  account_id     = var.cloudflare_account_id
  application_id = cloudflare_zero_trust_access_application.spms[0].id
  name           = "allow-operators"
  precedence     = 1
  decision       = "allow"

  include = [
    for email in var.access_allowed_emails : {
      email = {
        email = email
      }
    }
  ]
}

resource "cloudflare_r2_bucket" "spms" {
  count      = local.has_r2 ? 1 : 0
  account_id = var.cloudflare_account_id
  name       = var.r2_bucket_name
  location   = var.r2_location != "" ? var.r2_location : null
}
