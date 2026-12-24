# SaaS Beta Readiness (issue #150 phase 3.11)

Status of the hosted-beta checklist after signup, email verification, admin
approval, and owner password reset were implemented. Legal text below is an
**outline for counsel**, not legal advice or ready-to-publish policy. For the
current hosted launch state, SLOs and go/no-go gates see
[PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md).

## Implemented in the app

- **Signup**: `GET/POST /register` (control host, env-gated
  `SPMS_TENANT_REGISTRATION_ENABLED=1`), honeypot + Turnstile + per-IP limits.
- **Email verification**: `SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION=1` gates
  approval on a single-use emailed token (`/verify-email`).
- **Admin approval**: `/saas/tenants` UI (approve/reject/resend verification)
  plus the CLI (`scripts/approve_tenant.py`) and GitHub workflows.
- **Password reset**: `/forgot-password` → emailed single-use token →
  `/reset-password` (60 min TTL, disables MFA, rotates recovery codes).
- **Auto-approve switch**: `SPMS_TENANT_REGISTRATION_AUTO_APPROVE=0` forces
  manual review.
- **Support flows**: in-app support reports (`/support/report`), sanitized
  diagnostics, optional email delivery.
- **Entitlements/metering**: plan limits enforced in services; nightly usage
  reconciliation (`scripts/nightly_maintenance.py`).
- **Security**: unlock + super password, optional TOTP 2FA, progressive
  lockout, CSRF, rate limits, Turnstile, Cloudflare Access integration,
  encrypted (or explicitly signed-only) session cookies.

## Remaining before a public beta (mostly external/ops)

- [ ] **Legal documents reviewed by counsel**: drafts are in `docs/legal/`
      (`TERMS_OF_SERVICE.template.md`, `PRIVACY_POLICY.template.md`,
      `DATA_PROCESSING_AGREEMENT.template.md`); every `[BRACKET]` needs the
      operator's facts and a lawyer's review before publishing.
- [ ] **Billing records**: Paymob is an optional, env-gated integration
      (`PAYMOB_*`); when disabled, manual payments remain fallback. Define
      manual invoicing/collection and who can change `plan_name` (admins can
      now update a tenant's plan from `/saas/tenants`; changes are reflected
      in entitlement checks).
- [ ] **Abuse controls**: monitored registration limits, email-domain
      allow/deny if needed, takedown process.
- [ ] **Support SLA and channels**: published hours, escalation, status page.
- [ ] **Data retention/deletion policy**: tenant export, retention windows,
      deletion procedure and confirmation (`scripts/tenant_backup.py` export
      first; per-tenant data lives under `<DATA_DIR>/tenants/<slug>/`).
- [ ] **Production email**: configure SMTP (`PM_SMTP_*`); without it the app
      is honest that delivery is unavailable and admins share links manually.
- [ ] **Latency/capacity budget**: single-worker SQLite per tenant
      (ADR-001/ADR-004); define tenant-per-host limits before onboarding.
- [ ] **Incident process**: on-call, severity levels, postmortems
      (`docs/OBSERVABILITY.md` has alerts/SLOs and runbook links).

## Outline: Privacy Policy (counsel to complete)

1. Who we are (legal entity, contact, DPO if applicable).
2. Data we process: tenant account data (owner email, camp name, subdomain),
   business data the tenant enters (guests, reservations, payments records,
   inventory), usage metrics (aggregate counts), logs (request ids).
3. Purposes and legal bases; no sale of personal data; no ad tracking.
4. Sub-processors and locations (hosting provider, Cloudflare, email).
5. Retention and deletion; tenant export/backup; security measures.
6. Data subject rights and how to exercise them; complaint authority.
7. Cookies: strictly-necessary session cookie only (no analytics by default).

## Outline: Terms of Service (counsel to complete)

1. Service description (hosted SPMS OS Cloud vs self-hosted), account
   responsibility, acceptable use, no illegal use, content ownership.
2. Plans and fees, trial, renewal, refunds, taxes, manual invoicing.
3. Suspension/termination, data export window, deletion.
4. Availability target and support; maintenance windows; backups are not a
   substitute for the tenant's own exports (document RPO/RTO expectations).
5. Warranties disclaimer, limitation of liability, indemnity, governing law.

## Outline: DPA (counsel to complete)

Roles (tenant = controller, operator = processor), processing scope,
sub-processors, security measures (encryption in transit, per-tenant SQLite
files, access controls), breach notification, audit rights, deletion/return.
