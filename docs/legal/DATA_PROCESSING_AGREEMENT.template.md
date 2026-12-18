# Data Processing Agreement (TEMPLATE)

> **Template only.** Not legal advice. For tenants processing their guests'
> personal data in the hosted Service; counsel must review before signature.
> Last structure review: 2026-12-18.

This Data Processing Agreement ("DPA") forms part of the Terms of Service
between **[LEGAL ENTITY NAME]** ("Processor") and **[CUSTOMER LEGAL NAME]**
("Controller") for the SPMS OS Cloud service.

## 1. Definitions

"Personal Data", "Processing", "Data Subject", "Controller", "Processor",
"Sub-processor" have the meanings of applicable data protection law (e.g.
GDPR Art. 4; equivalent local law).

## 2. Roles and scope

2.1 Controller determines purposes; Processor processes Personal Data only
to provide the Service and on documented instructions (the Terms, this DPA,
and configuration choices in the app).
2.2 Categories: guest/contact details, reservation and order records,
payment records entered by Controller, staff user data.
2.3 Duration: the term of the subscription plus the deletion period.

## 3. Processor obligations

3.1 Process only on instructions; promptly inform Controller if an
instruction appears unlawful.
3.2 Confidentiality: personnel authorized and bound.
3.3 Security measures (Annex A): encryption in transit, per-tenant
isolation, access control, verified backups, monitoring.
3.4 Assist with data-subject requests, DPIAs, and prior consultations
(reasonable effort; the app provides export and search tooling).
3.5 Breach notification without undue delay, no later than **[48] hours**
after becoming aware, with the information required by law.
3.6 Return or delete Personal Data on termination (export window [30]
days); backups age out within [BACKUP RETENTION].

## 4. Sub-processors

4.1 Authorized list: [HOSTING PROVIDER], Cloudflare, Inc., [EMAIL PROVIDER].
4.2 Processor gives [30] days' notice of additions; Controller may object on
reasonable grounds and terminate the affected service if unresolved.

## 5. International transfers

Where Personal Data is transferred outside [REGION], the parties rely on
[SCCs module 2 / adequacy] and Annex A supplementary measures.

## 6. Audits

Processor makes available documentation and answers security questionnaires;
on-site audits on [15] days' notice, no more than once a year, at
Controller's cost, under confidentiality.

## 7. Liability

Liability is subject to the limitations in the Terms, except where law
requires otherwise.

## Annex A: Technical and organizational measures

- Network: TLS 1.2+, Cloudflare edge (WAF/Access/Turnstile when enabled).
- Isolation: one SQLite database file per tenant under the tenant directory
  (ADR-001), tenant-scoped storage keys for artifacts.
- Access: single super password per tenant, optional TOTP 2FA, progressive
  lockout, CSRF protection, rate limiting, RBAC permission scaffold.
- Backups: nightly verified snapshot with SHA-256 sidecar; per-tenant R2
  upload/restore scripts; quarterly restore rehearsal.
- Logging/monitoring: request/trace ids, Prometheus metrics, alert rules.

## Signatures

Controller: ______________________ Date: ______
Processor: ______________________ Date: ______
