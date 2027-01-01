# Support runbook — tenant custom domains

White-glove path: the operator can fully manage a tenant's custom domain
from the admin console (`admin.spmsos.com`), using the same provisioning
service as the tenant-side Settings → Domains flow.

## Tenant reports a pending domain

1. Open `admin.spmsos.com/admin/tenants/<tenant>` → **Custom Domains**.
2. Check the badge:
   - `active` — both hostnames verified; slug host 301-redirects.
   - `provisioning` — same-account auto-DNS was created; certificates are
     still issuing. Click **Verify now** to re-poll Cloudflare.
   - `manual_dns_required` — the domain is not in the platform account.
     The panel lists the exact DNS records to add; tell the tenant to add
     them at their provider, then click **Verify now**.
3. **Verify now** re-polls by stored Cloudflare hostname ID and stamps
   `verified_at` as soon as both hostnames report active.

## Domain stuck or added before provisioning existed

Click **Re-provision** on the domain row. This re-checks whether the zone
is now in the platform Cloudflare account (e.g. it was transferred),
recreates missing DNS records idempotently, registers any missing custom
hostnames, and polls status.

## Adding a domain for a tenant (zero tenant work when same-account)

Tenant detail → **Custom Domains** → enter the domain → **Add custom
domain**. If the domain is a zone in the platform's Cloudflare account,
DNS records and both custom hostnames are created automatically and the
status flips to verified once certificates issue (usually minutes). The
tenant does nothing. For domains elsewhere, the tenant adds the listed
DNS records; verification polling (page load or Verify button) completes
activation.

## Removing a domain

**Remove** on the domain row (confirmation required) deletes the
Cloudflare custom hostnames and the local alias rows; the slug host
serves normally again. Cross-tenant effects are impossible: domain
actions are scoped to the tenant in the URL and 404 for domains that
belong to another tenant.

## Audit trail

Every admin action writes a `custom_domain_*` entry to the control-DB
audit log (actor `platform-admin`, target = tenant key, details include
the domain and outcome, including failures).

Cross-tenant status at a glance: `GET /admin/domains` (JSON) lists every
custom domain with tenant, status, and provision mode.
