# Zero Trust Access for the SPMS edge.
#
# Model:
#   - Operator/admin hosts: one Access application per host, allowing operator
#     emails (plus Access service tokens for machine clients). Public paths
#     (registration, /public*, media, health, static) stay reachable via
#     destination path overrides so the app's own public routing keeps working.
#   - Tenant hosts: optional per-tenant Access applications from the
#     `tenant_access` map (slug => allowed emails). These are more specific
#     than the `*.base_domain` wildcard app managed by
#     scripts/cloudflare_access_sync.py, so both can coexist: use this module
#     for static tenants and the script for dynamic ones, or only one owner.
#   - Machine clients: Access service tokens (MCP/metrics) created only when
#     absent; existing tokens with the same name are imported instead of
#     duplicated.

locals {
  admin_hosts = toset(
    var.access_admin_hosts != null ? var.access_admin_hosts : ["app.${var.base_domain}"]
  )

  admin_access_enabled = (
    var.manage_access && length(local.admin_hosts) > 0 && length(var.access_operator_emails) > 0
  )

  tenant_access = {
    for slug, emails in var.tenant_access : slug => emails if length(emails) > 0
  }

  service_token_names = var.manage_access_service_tokens ? toset(var.access_service_token_names) : toset([])
}

# --- Machine clients ---------------------------------------------------------

# Look up tokens by name so an already-provisioned token is adopted (import
# below) instead of creating a duplicate.
data "cloudflare_zero_trust_access_service_tokens" "existing" {
  for_each   = local.service_token_names
  account_id = var.cloudflare_account_id
  name       = each.key
}

locals {
  existing_service_tokens = {
    for name, found in data.cloudflare_zero_trust_access_service_tokens.existing :
    name => [for token in found.result : token if token.name == name][0]
    if length([for token in found.result : token if token.name == name]) > 0
  }
}

import {
  for_each = local.existing_service_tokens
  to       = cloudflare_zero_trust_access_service_token.machine[each.key]
  id       = "accounts/${var.cloudflare_account_id}/${each.value.id}"
}

resource "cloudflare_zero_trust_access_service_token" "machine" {
  for_each   = local.service_token_names
  account_id = var.cloudflare_account_id
  name       = each.key
}

# --- Operator / admin hosts --------------------------------------------------

resource "cloudflare_zero_trust_access_application" "admin" {
  for_each = local.admin_access_enabled ? local.admin_hosts : toset([])

  account_id           = var.cloudflare_account_id
  name                 = "SPMS operator ${each.value}"
  type                 = "self_hosted"
  session_duration     = var.access_session_duration
  app_launcher_visible = false

  destinations = [
    {
      type = "public"
      uri  = each.value
      overrides = [
        for path_pattern in var.access_admin_public_paths : {
          behavior     = "public"
          path_pattern = path_pattern
        }
      ]
    }
  ]

  policies = concat(
    [
      {
        name       = "allow-operators"
        decision   = "allow"
        precedence = 1
        include = [
          for email in var.access_operator_emails : { email = { email = email } }
        ]
      },
    ],
    length(cloudflare_zero_trust_access_service_token.machine) > 0 ? [
      {
        name       = "allow-service-tokens"
        decision   = "non_identity"
        precedence = 2
        include = [
          for token in cloudflare_zero_trust_access_service_token.machine :
          { service_token = { token_id = token.id } }
        ]
      },
    ] : [],
  )
}

# --- Tenant hosts ------------------------------------------------------------

resource "cloudflare_zero_trust_access_application" "tenant" {
  for_each = local.tenant_access

  account_id           = var.cloudflare_account_id
  name                 = "SPMS tenant ${each.key}"
  type                 = "self_hosted"
  session_duration     = var.access_session_duration
  app_launcher_visible = false

  destinations = [
    {
      type = "public"
      uri  = "${each.key}.${var.base_domain}"
    }
  ]

  policies = [
    {
      name       = "allow-${each.key}"
      decision   = "allow"
      precedence = 1
      include = [
        for email in each.value : { email = { email = email } }
      ]
    },
  ]
}
