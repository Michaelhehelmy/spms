variable "cloudflare_api_token" {
  description = "Cloudflare API token (Zone:Read, DNS:Edit, Zone WAF:Edit, Account: Cloudflare Tunnel/Zero Trust/Access/R2 as used). Prefer the TF_VAR_cloudflare_api_token environment variable."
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
  description = "Zone id for the SPMS base domain (spmsos.com)."
  type        = string
}

variable "base_domain" {
  description = "Zone apex and tenant base domain. Tenants are served at <tenant>.<base_domain>."
  type        = string
  default     = "spmsos.com"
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

# --- DNS ---------------------------------------------------------------------

variable "manage_dns" {
  description = "Create proxied DNS records for the apex, platform hosts, tenant wildcard and extra zone records."
  type        = bool
  default     = true
}

variable "dns_ttl" {
  description = "TTL for created records. 1 means automatic (required for proxied records)."
  type        = number
  default     = 1
}

variable "manage_tenant_wildcard" {
  description = "Create the proxied *.spmsos.com record (all tenant hosts) and add it to the tunnel ingress."
  type        = bool
  default     = true
}

variable "manage_apex_record" {
  description = "Create the proxied apex record (CNAME flattened by Cloudflare) and add the apex to the tunnel ingress."
  type        = bool
  default     = true
}

variable "platform_hosts" {
  description = "Subdomain labels that are reserved platform hosts (explicit records, never tenants). app is the operator/registration host."
  type        = list(string)
  default     = ["app", "www"]
}

variable "extra_zone_records" {
  description = "Extra full hostnames in this zone that should point at the tunnel (e.g. operator aliases). Also added to the tunnel ingress."
  type        = set(string)
  default     = []
}

variable "extra_ingress_hostnames" {
  description = "Extra full hostnames served through the tunnel without a DNS record here (e.g. custom tenant domains in other zones)."
  type        = set(string)
  default     = []
}

# --- Access ------------------------------------------------------------------

variable "manage_access" {
  description = "Master switch for Zero Trust Access resources (applications/policies)."
  type        = bool
  default     = true
}

variable "access_session_duration" {
  description = "Access application session duration."
  type        = string
  default     = "24h"
}

variable "access_operator_emails" {
  description = "Emails allowed into the operator/admin Access application(s). Empty = no admin Access app is created."
  type        = list(string)
  default     = []
}

variable "access_admin_hosts" {
  description = "Operator/admin hostnames protected by Access. null = [\"app.<base_domain>\"]."
  type        = list(string)
  default     = null
}

variable "access_admin_public_paths" {
  description = "Path patterns left public on the admin host(s) (registration, public pages, media, health, static). Overrides do not implicitly cover subpaths; use wildcards."
  type        = list(string)
  default = [
    "/register",
    "/public",
    "/public/*",
    "/api/public/*",
    "/media/*",
    "/health",
    "/healthz",
    "/readyz",
    "/static/*",
    "/favicon.ico",
    "/robots.txt",
    "/sitemap.xml",
  ]
}

variable "manage_access_service_tokens" {
  description = "Ensure Access service tokens exist for machine clients (MCP/metrics). Existing tokens with the same name are imported, never recreated."
  type        = bool
  default     = true
}

variable "access_service_token_names" {
  description = "Names of the Access service tokens for machine clients."
  type        = list(string)
  default     = ["spms-mcp", "spms-metrics"]
}

variable "tenant_access" {
  description = "Per-tenant Access applications: map of tenant slug => allowed emails on <slug>.<base_domain>. Empty = no per-tenant apps (the wildcard app from scripts/cloudflare_access_sync.py can manage tenant Access instead)."
  type        = map(list(string))
  default     = {}
}

# --- WAF / rate limiting -----------------------------------------------------

variable "manage_waf" {
  description = "Create the managed WAF ruleset execution at the zone edge."
  type        = bool
  default     = true
}

variable "waf_managed_ruleset_ids" {
  description = "Managed ruleset ids to execute. Defaults to the Cloudflare Managed Ruleset; append 4814384a9e5d4991b9815dcfc25d2f1f for OWASP Core Ruleset."
  type        = list(string)
  default     = ["efb7b8c949ac4650a09736fc376e9aee"]
}

variable "manage_rate_limiting" {
  description = "Create the edge rate limiting ruleset (backstop for in-app limits)."
  type        = bool
  default     = true
}

variable "rate_limit_rules" {
  description = "Edge rate limit rules keyed by name. `expression` is a Wirefilter expression; requests_per_period/period/mitigation_timeout are in seconds. Plan limits apply (entrypoint ruleset may need `terraform import`)."
  type = map(object({
    expression          = string
    requests_per_period = number
    period              = optional(number, 60)
    mitigation_timeout  = optional(number, 600)
    characteristics     = optional(list(string), ["cf.colo.id", "ip.src"])
  }))
  default = {
    auth = {
      expression          = "http.request.uri.path in {\"/unlock\" \"/unlock/recovery\" \"/settings/users/login\"}"
      requests_per_period = 10
      period              = 60
      mitigation_timeout  = 600
    }
    api = {
      expression          = "starts_with(http.request.uri.path, \"/api/\")"
      requests_per_period = 120
      period              = 60
      mitigation_timeout  = 300
    }
    assistant = {
      expression          = "starts_with(http.request.uri.path, \"/assistant/\")"
      requests_per_period = 60
      period              = 60
      mitigation_timeout  = 300
    }
  }
}

# --- R2 ----------------------------------------------------------------------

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
