output "tunnel_id" {
  value = cloudflare_zero_trust_tunnel_cloudflared.spms.id
}

output "app_hostname" {
  value = var.domain
}

output "access_application_id" {
  value = local.has_access ? cloudflare_zero_trust_access_application.spms[0].id : null
}

output "r2_bucket_name" {
  value = local.has_r2 ? cloudflare_r2_bucket.spms[0].name : null
}
