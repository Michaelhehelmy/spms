# Edge WAF + rate limiting backstop (in-app limits stay enabled).
#
# Both phases have ONE entrypoint ruleset per zone. If the zone already has
# rules in a phase, importing the existing entrypoint is required before the
# first apply, otherwise the API rejects the create:
#   terraform import cloudflare_ruleset.waf_managed[0] <zone_id>/<ruleset_id>
#   terraform import cloudflare_ruleset.rate_limit[0]  <zone_id>/<ruleset_id>
# (find the ids with: curl .../zones/<zone_id>/rulesets | jq)

resource "cloudflare_ruleset" "waf_managed" {
  count = var.manage_waf && length(var.waf_managed_ruleset_ids) > 0 ? 1 : 0

  zone_id = var.cloudflare_zone_id
  name    = "SPMS WAF managed rules"
  kind    = "zone"
  phase   = "http_request_firewall_managed"

  rules = [
    for ruleset_id in var.waf_managed_ruleset_ids : {
      action      = "execute"
      enabled     = true
      description = "Execute managed ruleset ${ruleset_id}"
      expression  = "true"
      action_parameters = {
        id = ruleset_id
      }
    }
  ]
}

resource "cloudflare_ruleset" "rate_limit" {
  count = var.manage_rate_limiting && length(var.rate_limit_rules) > 0 ? 1 : 0

  zone_id = var.cloudflare_zone_id
  name    = "SPMS edge rate limiting"
  kind    = "zone"
  phase   = "http_ratelimit"

  rules = [
    for name, rule in var.rate_limit_rules : {
      action      = "block"
      enabled     = true
      description = "SPMS rate limit: ${name}"
      expression  = rule.expression
      ratelimit = {
        characteristics     = rule.characteristics
        period              = rule.period
        requests_per_period = rule.requests_per_period
        mitigation_timeout  = rule.mitigation_timeout
      }
    }
  ]
}
