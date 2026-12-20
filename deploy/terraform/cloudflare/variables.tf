variable "cloudflare_api_token" {
  description = "Cloudflare API token (Zone:Read, DNS:Edit, Account: Cloudflare Tunnel/Zero Trust/Access/R2 as used). Prefer the TF_VAR_cloudflare_api_token environment variable."
  type        = string
  sensitive   = true
  # On Terraform >= 1.10 this can also be marked `ephemeral = true` so it is
  # never persisted to state or plan files (CI validates with 1.9.8 today).
}

variable "cloudflare_account_id" {
  description = "Cloudflare account id."
  type        = string
}

variable "cloudflare_zone_id" {
  description = "Zone id for the SPMS domain."
  type        = string
}

variable "domain" {
  description = "Public hostname for the SPMS app (e.g. app.example.com)."
  type        = string
}

variable "tunnel_name" {
  description = "Name of the Cloudflare Tunnel."
  type        = string
  default     = "spms"
}

variable "origin_url" {
  description = "Origin the tunnel forwards to (SPMS web, workers=1)."
  type        = string
  default     = "http://127.0.0.1:8000"
}

variable "access_allowed_emails" {
  description = "Emails allowed through Cloudflare Access on the app hostname. Empty list = Access app not created."
  type        = list(string)
  default     = []
}

variable "r2_bucket_name" {
  description = "R2 bucket for SPMS artifacts/backups. Empty string = bucket not created."
  type        = string
  default     = "spms-artifacts"
}

variable "r2_location" {
  description = "R2 bucket location hint (e.g. ENAM, WNAM, EEUR, WEUR, APAC)."
  type        = string
  default     = ""
}

variable "manage_dns" {
  description = "Create the proxied CNAME for the app hostname."
  type        = bool
  default     = true
}
