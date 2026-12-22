output "tunnel_id" {
  value = cloudflare_zero_trust_tunnel_cloudflared.spms.id
}

output "tunnel_cname" {
  description = "Tunnel target used by proxied DNS records."
  value       = local.tunnel_target
}

output "base_domain" {
  value = var.base_domain
}

output "tenant_wildcard_hostname" {
  description = "Wildcard covering every tenant host (null when disabled)."
  value       = var.manage_tenant_wildcard ? local.tenant_wildcard : null
}

output "platform_hostnames" {
  value = local.platform_hostnames
}

output "ingress_hostnames" {
  description = "Hostnames routed through the tunnel to the SPMS origin."
  value       = local.ingress_hostnames
}

output "access_admin_application_ids" {
  value = { for host, app in cloudflare_zero_trust_access_application.admin : host => app.id }
}

output "access_admin_auds" {
  description = "AUD tags to append to SPMS_CF_ACCESS_AUD for the admin host(s)."
  value       = { for host, app in cloudflare_zero_trust_access_application.admin : host => app.aud }
}

output "tenant_access_application_ids" {
  value = { for slug, app in cloudflare_zero_trust_access_application.tenant : slug => app.id }
}

output "tenant_access_auds" {
  description = "AUD tags to append to SPMS_CF_ACCESS_AUD (one per tenant app)."
  value       = { for slug, app in cloudflare_zero_trust_access_application.tenant : slug => app.aud }
}

output "access_service_token_client_ids" {
  description = "Client IDs for machine clients (client secrets are sensitive and never output)."
  value       = { for name, token in cloudflare_zero_trust_access_service_token.machine : name => token.client_id }
}

output "r2_bucket_name" {
  value = local.has_r2 ? cloudflare_r2_bucket.spms[0].name : null
}
