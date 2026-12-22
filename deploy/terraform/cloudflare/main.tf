# Cloudflare edge for SPMS hosted multi-tenant deployments.
#
# Inventory managed here:
#   - Tunnel + ingress for the apex, platform hosts and *.base_domain
#   - Proxied DNS records (apex, platform hosts, tenant wildcard, extras)
#   - Zero Trust Access applications/policies (access.tf)
#   - Access service tokens for machine clients (access.tf)
#   - WAF managed rules + edge rate limiting (waf.tf)
#   - Optional R2 bucket for artifacts/backups
#
# Usage:
#   cd deploy/terraform/cloudflare
#   cp terraform.tfvars.example terraform.tfvars   # fill credentials/ids
#   terraform init && terraform plan
#
# State contains the API token: keep the token in TF_VAR_cloudflare_api_token
# rather than tfvars, and store state remotely with encryption (README §State).

locals {
  has_r2 = var.r2_bucket_name != ""

  tunnel_target   = "${cloudflare_zero_trust_tunnel_cloudflared.spms.id}.cfargotunnel.com"
  tenant_wildcard = "*.${var.base_domain}"

  platform_hostnames = [for label in var.platform_hosts : "${label}.${var.base_domain}"]

  # Hostnames routed through the tunnel to the SPMS origin. Order matters to
  # cloudflared: specific hosts first, wildcard last, catch-all 404 at the end.
  ingress_hostnames = distinct(concat(
    var.manage_apex_record ? [var.base_domain] : [],
    local.platform_hostnames,
    var.manage_tenant_wildcard ? [local.tenant_wildcard] : [],
    tolist(var.extra_zone_records),
    tolist(var.extra_ingress_hostnames),
  ))
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "spms" {
  account_id = var.cloudflare_account_id
  name       = var.tunnel_name
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "spms" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.spms.id

  config = {
    ingress = concat(
      [
        for hostname in local.ingress_hostnames : {
          hostname = hostname
          service  = var.origin_url
          # No http_host_header override: the original Host header must reach
          # SPMS so it can resolve <tenant>.base_domain itself.
        }
      ],
      [{ service = "http_status:404" }],
    )
  }
}

resource "cloudflare_dns_record" "tenant_wildcard" {
  count   = var.manage_dns && var.manage_tenant_wildcard ? 1 : 0
  zone_id = var.cloudflare_zone_id
  name    = local.tenant_wildcard
  type    = "CNAME"
  content = local.tunnel_target
  proxied = true
  ttl     = var.dns_ttl
  comment = "SPMS tenant wildcard (<tenant>.${var.base_domain})"
}

resource "cloudflare_dns_record" "apex" {
  count   = var.manage_dns && var.manage_apex_record ? 1 : 0
  zone_id = var.cloudflare_zone_id
  name    = var.base_domain
  type    = "CNAME"
  content = local.tunnel_target
  proxied = true
  ttl     = var.dns_ttl
  comment = "SPMS apex (public landing)"
}

# Explicit records for reserved platform hosts (they shadow the wildcard and
# can never be claimed by a tenant).
resource "cloudflare_dns_record" "platform" {
  for_each = var.manage_dns ? toset(var.platform_hosts) : toset([])
  zone_id  = var.cloudflare_zone_id
  name     = "${each.value}.${var.base_domain}"
  type     = "CNAME"
  content  = local.tunnel_target
  proxied  = true
  ttl      = var.dns_ttl
  comment  = "SPMS platform host (reserved)"
}

resource "cloudflare_dns_record" "extra" {
  for_each = var.manage_dns ? var.extra_zone_records : toset([])
  zone_id  = var.cloudflare_zone_id
  name     = each.value
  type     = "CNAME"
  content  = local.tunnel_target
  proxied  = true
  ttl      = var.dns_ttl
  comment  = "SPMS extra host"
}

resource "cloudflare_r2_bucket" "spms" {
  count      = local.has_r2 ? 1 : 0
  account_id = var.cloudflare_account_id
  name       = var.r2_bucket_name
  location   = var.r2_location != "" ? var.r2_location : null
}
