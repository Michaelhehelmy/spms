# Privacy Policy (TEMPLATE)

> **Template only.** Not legal advice. Counsel must review, and the operator
> must verify the facts (sub-processors, retention, legal bases) before
> publishing. Last structure review: 2026-12-18.

**Version:** [VERSION] · **Effective:** [DATE]
**Controller:** [LEGAL ENTITY NAME], [ADDRESS] ("we")
**Contact / DPO:** [PRIVACY EMAIL]

This policy explains how we handle personal data for **SPMS OS Cloud**
(hosted) and, where applicable, self-hosted deployments operated by our
customers.

## 1. Roles

- For **tenant account data** (owner email, camp name, sub-domain, billing
  contact), we are the controller.
- For **business data entered by tenants** (guests, reservations, payments
  records, customer contacts), the tenant is the controller and we are the
  processor acting on documented instructions (see the DPA template).

## 2. Data we collect

| Category | Examples | Purpose |
| --- | --- | --- |
| Account data | owner name/email, camp name, sub-domain, plan | registration, access, support |
| Customer Data | guests, reservations, orders, inventory, payment records entered by the tenant | providing the Service |
| Usage metrics | aggregate request counts, order counts, plan usage counters | capacity, billing, abuse prevention |
| Logs | request id, trace id, path, status, coarse timing, tenant key | security, debugging |
| Optional email | SMTP delivery of order/verification/reset emails | communication you request |

We do **not** use advertising trackers or sell personal data. The public
storefront sets no analytics cookies by default; the only cookie is the
strictly-necessary session cookie (HttpOnly, SameSite, Secure on HTTPS).

## 3. Legal bases (EEA/UK, if applicable)

Contract (account and Service), legitimate interests (security, abuse
prevention, product metrics), legal obligation (tax/records), consent
(optional training-data sharing or marketing, where required).

## 4. Retention

- Account data: while the tenant is active + [30] days after termination.
- Customer Data: active + [30]-day grace period after termination, then
  deleted; backups age out within [BACKUP RETENTION].
- Logs: [30] days. Usage counters: [24] months.
- Legal/tax records: as required by law ([X] years).

## 5. Sub-processors

| Provider | Service | Location |
| --- | --- | --- |
| [HOSTING PROVIDER] | app hosting | [REGION] |
| Cloudflare, Inc. | edge/tunnel/DNS/R2/Turnstile/Access | global edge |
| [EMAIL PROVIDER] | transactional email (optional) | [REGION] |

Tenants are notified of changes to the sub-processor list ([MECHANISM]) and
may object as described in the DPA.

## 6. Security

HTTPS/TLS in transit, per-tenant SQLite data files, access controls, signed or
encrypted session cookies, rate limiting, optional 2FA, verified backups. No
system is perfectly secure; see `docs/SECURITY.md` for the threat model.

## 7. Your rights

Access, rectification, erasure, restriction, portability, objection (where
applicable), and complaint to a supervisory authority. Tenant users should
contact their tenant administrator first; requests to us: [PRIVACY EMAIL]
(we respond within [30] days).

## 8. International transfers

Where data leaves the EEA/UK we rely on [SCCs / adequacy decision] with
supplementary measures described in the DPA.

## 9. Children

The Service is for businesses and is not directed at children under [16].

## 10. Changes

We post changes here and notify tenants of material changes by email/in-app
at least [30] days in advance.
