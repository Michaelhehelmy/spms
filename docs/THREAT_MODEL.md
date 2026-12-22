# Threat Model — Hosted SPMS OS Cloud (multi-tenant SaaS)

**Status:** Living document
**Last updated:** 2026-12-22
**Scope:** The hosted deployment: tenants at `<tenant>.spmsos.com`, public
pages at `<tenant>.spmsos.com/public`, operator host `app.spmsos.com`, running
on one Oracle Cloud VM behind a Cloudflare tunnel.
**Out of scope:** Self-hosted/local installs (single trust domain) and the
static landing page, except where they share the same edge.

Related: [SECURITY.md](SECURITY.md), [web_authz_matrix.md](web_authz_matrix.md),
[PRODUCTION_READINESS_HOSTED.md](PRODUCTION_READINESS_HOSTED.md),
[ADR-001 tenancy](adr/ADR-001-tenancy.md), [BACKUP_RESTORE.md](BACKUP_RESTORE.md),
[OBSERVABILITY.md](OBSERVABILITY.md), [runbooks/INCIDENT_RESPONSE.md](runbooks/INCIDENT_RESPONSE.md).

---

## 1. System summary

```text
Internet
  |  HTTPS
  v
Cloudflare edge (TLS, WAF, rate limit, Access, Turnstile)
  |  tunnel (cloudflared) - origin has no public inbound ports
  v
Oracle Cloud VM - spms-web.service (uvicorn, --workers 1, 127.0.0.1:8000)
  |-- control DB: /var/lib/spms/property_manager.db  (registry + default tenant)
  |-- tenant DBs: /var/lib/spms/tenants/<slug>/property_manager.db (one per tenant)
  |-- exports/invoices per tenant, backups/<slug>/, shared assistant models
  v
R2 / S3-compatible object storage (backup uploads, media/artifact mirrors)
```

Key architectural property: **the tenant isolation boundary is a file, not a
row filter** ([ADR-001](adr/ADR-001-tenancy.md)). A request's tenant is resolved
before any connection is opened, and a tenant's queries physically cannot reach
another tenant's database file.

---

## 2. Assets

| Asset | Where | Impact if lost/leaked |
| --- | --- | --- |
| Tenant business data (reservations, guests, folios, payments, invoices, inventory, ledger) | per-tenant SQLite file | Critical: privacy breach, financial loss, tenant churn |
| Guest/contact PII and payment records | tenant DBs, invoices/exports | Critical: privacy/legal exposure |
| Tenant owner identity (email, password hash, MFA secrets, recovery codes) | control DB / tenant settings | High: account takeover |
| Control-plane registry (`saas_tenants`: status, plan, subscription, aliases, Access metadata) | control DB | High: routing/billing manipulation, tenant lockout |
| Backups (local + R2) | `/var/lib/spms/backups`, R2 `backups/` | Critical: full data exfiltration or destructive ransomware target |
| Secrets (`PM_WEB_SECRET_KEY`, R2 keys, Access AUDs, API tokens, SSH key) | `/etc/spms/spms.env`, GitHub environment, vaults | Critical: session forgery, storage access, host access |
| Plan/entitlement decisions and audit history | control DB metadata | Medium: revenue leakage, unfair quota |
| Logs/metrics (request ids, tenant events, aggregate counts) | journald / OCI Logging, Prometheus | Medium: operational intelligence, possible PII in messages |
| Availability of the single VM/process | Oracle VM | High: all tenants down at once |

## 3. Actors

| Actor | Trust | Goal |
| --- | --- | --- |
| Tenant owner/admin | Authenticated, per tenant | Manage own camp; may try to exceed plan or peek at others |
| Tenant staff | Authenticated, per tenant | Daily operations; least-trusted legitimate user |
| Guest / public visitor | Anonymous | Book, browse public pages, submit forms |
| Platform operator (you) | Full host access | Deploy, support, back up, restore, offboard |
| On-call / support | Partial, time-boxed | Diagnose without seeing guest PII where avoidable |
| External attacker | Untrusted | Data theft, ransomware, fraud, defacement, DoS |
| Malicious/compromised tenant | Authenticated but adversarial | Cross-tenant access, quota abuse, resource exhaustion |
| Insider (operator/support with access) | Privileged | Misuse of backups, tenant data, credentials |
| Supply-chain attacker | Upstream | Compromise a dependency, GitHub Action, or container image |

## 4. Trust boundaries

| # | Boundary | What changes across it | Primary controls |
| --- | --- | --- | --- |
| TB1 | Browser ↔ Cloudflare edge | Untrusted input becomes TLS-terminated traffic | Cloudflare TLS, WAF, rate limits, Turnstile, Access |
| TB2 | Edge ↔ tunnel ↔ origin VM | Cloudflare-proxied identity vs. origin-local trust | Tunnel-only ingress, no public origin ports, `SPMS_TRUST_PROXY_HEADERS` + `SPMS_TRUSTED_PROXY_CIDRS` (`src/app_core/cloudflare.py`) |
| TB3 | HTTP request ↔ tenant context | Host/Access identity selects which DB file is opened | `tenant.resolve_tenant_from_request`, `db.effective_db_path`, strict refusal (`src/app_core/tenant.py`, `src/app_core/db.py`) |
| TB4 | App process ↔ tenant DB files | One OS user can read every tenant file | Filesystem permissions, hardened systemd unit, host access control |
| TB5 | App ↔ R2 | Local data becomes remote objects | Least-privilege tokens, object lock/versioning, TLS |
| TB6 | CI/GitHub ↔ production VM | Code and secrets become a running service | Environment protection, SSH deploy key, hash-pinned deps, no secret in argv/logs |
| TB7 | Operator ↔ host/secrets | Human access to everything | SSH key-only, sudoers limited to service restarts, root-only env file |
| TB8 | Tenant host ↔ tenant host | Requests for different tenants share one process | File-per-tenant routing + Access group/host match + 403 on mismatch |

---

## 5. Threats and mitigations

Format: **T-n** threat -> mitigation (with code/doc references) -> residual risk.

### A. Tenant escape / cross-tenant data exposure

- **T-A1: One tenant reads another tenant's rows.**
  Mitigation: file-per-tenant isolation; the tenant is resolved before
  connecting and `effective_db_path()` returns only the tenant's file
  (`src/app_core/db.py`); connection cache is keyed by effective path
  ([ADR-001](adr/ADR-001-tenancy.md)); cross-tenant tests
  (`tests/test_tenant_isolation_matrix.py`, `tests/test_p3_tenant_isolation.py`).
  Residual: a code path that opens `DB_PATH` directly or copies data between
  tenants could still leak; the boundary protects queries, not arbitrary code.
- **T-A2: Unprovisioned/unknown tenant silently served the default tenant's data.**
  Mitigation: strict mode refuses the fallback with `RuntimeError`
  (`db._tenant_fallback_strict`, `SPMS_TENANT_STRICT=1` in hosted env);
  host routing 404s unprovisioned hosts (`tenant.resolve_tenant_from_host`);
  web request fails closed (`ui/web/server.py`).
  Residual: an operator who sets `SPMS_TENANT_STRICT=0` restores legacy fallback.
- **T-A3: Tenant slug path traversal writes outside `tenants/`.**
  Mitigation: slug validation (`tenant.safe_tenant_slug`,
  `is_valid_tenant_slug`, reserved list) before the slug becomes a path
  component; offboard re-checks the resolved directory is under `PM_DATA_DIR`
  (`tenant.deprovision_tenant`).
  Residual: low; depends on validation staying on every new entry point.
- **T-A4: Access identity says tenant B but Host says tenant A.**
  Mitigation: Access-derived tenant outranks host; mismatch returns
  `403 Access tenant does not match tenant host` (`ui/web/server.py`),
  group prefix mapping in `cloudflare.cloudflare_access_tenant_id`.
  Residual: depends on Access app/group configuration being correct per host.

### B. Host/header spoofing and tenant confusion

- **T-B1: Attacker sends `X-SPMS-Tenant: victim` to reach another tenant.**
  Mitigation: host routing takes precedence; the header is consulted only when
  host routing is disabled or nothing matched, and it is opt-in
  (`tenant.tenant_header_enabled`, `resolve_tenant_from_request` docs the
  precedence). Access identity, when enabled, outranks both.
  Residual: if `SPMS_TENANT_HOST_ROUTING=0` and header mode is enabled, the
  header is authoritative - not the hosted configuration.
- **T-B2: Spoofed `CF-Connecting-IP` / `X-Forwarded-For` bypasses rate limits or
  poisons logs.**
  Mitigation: proxy headers are honored only from trusted peers
  (`cloudflare.is_trusted_proxy`, `_parse_trusted_proxy_networks`,
  `resolve_client_ip`); hosted env trusts only loopback (cloudflared is local).
  Residual: if the origin were reachable directly, a spoofed header from an
  untrusted peer is ignored - but direct origin reachability itself is the risk,
  so keep the tunnel-only ingress.
- **T-B3: Attacker bypasses Cloudflare and hits the origin directly.**
  Mitigation: origin binds `127.0.0.1`; tunnel-only ingress; no inbound 80/443.
  Residual: operator firewall mistakes; verify security lists on every launch.

### C. Identity, session and token theft

- **T-C1: Stolen session cookie impersonates a tenant user.**
  Mitigation: signed `pm_session` cookie with `HttpOnly`, `SameSite=Lax`,
  `Secure` when `PM_WEB_COOKIE_SECURE=1`, server-side unlock expiry checked
  every request; strong `PM_WEB_SECRET_KEY` (`ui/web/deps.py`,
  [web_authz_matrix.md](web_authz_matrix.md) §Session/cookie hardening).
  Residual: no server-side session revocation list; rotating the secret
  invalidates all sessions.
- **T-C2: Credential stuffing / brute force on unlock or login.**
  Mitigation: in-process rate limits on `/unlock`, `/unlock/recovery`,
  login; progressive lockout; Turnstile on auth forms; optional TOTP 2FA
  (`app_core.mfa`, `deps.unlock`); Cloudflare edge rate limiting.
  Residual: in-process limits are per process and reset on restart; edge rules
  are the durable control.
- **T-C3: Password-reset / email-verification token intercepted or replayed.**
  Mitigation: single-use tokens stored hashed (`tenant._token_hash`), TTL
  (60 min reset), reset disables MFA and rotates recovery codes
  (`tenant.reset_tenant_owner_password`); email delivery is the weak link.
  Residual: mailbox compromise remains account takeover; production email
  security (SPF/DKIM/DMARC) is an operator duty.
- **T-C4: Cloudflare Access assertion forged.**
  Mitigation: `cloudflare.verify_cloudflare_access_request` checks
  `Cf-Access-Jwt-Assertion` with JWKS/AUD when
  `SPMS_CF_ACCESS_JWT_VERIFY=1`; otherwise header presence is trusted **only**
  from the trusted edge (`cloudflare_access_enabled` guard in
  `ui/web/server.py`). Fails closed on errors when JWT verification is on.
  Residual: with JWT verification off, anyone who can reach the origin and set
  headers can impersonate - acceptable only because the tunnel is the sole path;
  prefer `JWT_VERIFY=1`.

### D. Authorization / CSRF bypass

- **T-D1: Cross-site request forgery on state-changing actions.**
  Mitigation: centralized CSRF middleware for POST/PUT/PATCH/DELETE
  (`ui/web/server.py`), form and header tokens, cached-form reuse, matrix audit
  ([web_authz_matrix.md](web_authz_matrix.md)).
  Residual: accepted RISK-1 - selected front-desk operations are CSRF-only and
  rely on trusted deployment and service validation.
- **T-D2: Unauthenticated user reaches admin/settings actions.**
  Mitigation: unlock gates + RBAC permissions on sensitive routes; `/saas/*`
  admin requires demo/cloud mode + unlock (`ui/web/routes/saas.py`).
  Residual: the matrix lists known gaps (assistant training/model admin routes,
  some settings GET pages) to tighten before a less-trusted deployment.
- **T-D3: Path traversal in downloads/uploads.**
  Mitigation: `deps.safe_download_path` (kind allowlist, no separators/NUL,
  resolves under export/invoice dirs, regular file only), `nosniff`,
  attachment disposition ([web_authz_matrix.md](web_authz_matrix.md) §File
  handling).
  Residual: OS permissions still protect the data directory.

### E. Backup exfiltration, destruction and ransomware

- **T-E1: Stolen R2 credentials read every tenant's backups.**
  Mitigation: least-privilege tokens, separate write-only backup vs read-only
  restore tokens ([BACKUP_RESTORE.md](BACKUP_RESTORE.md) §10); bucket not public.
  Residual: a token with read access sees all tenants' backup prefixes - scope
  per tenant if the provider allows it.
- **T-E2: Bad script or compromised key deletes backups.**
  Mitigation: R2 versioning + object lock on `backups/`, lifecycle longer than
  the lock window (§10); `tenant_backup.py` writes sha256 sidecars and a
  manifest; restore drill refuses scratch dirs inside `DATA_DIR`
  (`scripts/restore_drill.py`).
  Residual: unlocked prefixes or over-broad lifecycle rules can still expire data.
- **T-E3: Exfiltrated backup discloses all tenant data at once.**
  Mitigation: R2 encryption at rest (SSE), TLS in transit, restricted tokens.
  Residual: backup is a plain SQLite snapshot; anyone with the object can read
  all its tenants' data. Consider client-side encryption or per-tenant buckets
  for stronger isolation.

### F. Supply chain

- **T-F1: Malicious dependency or compromised package.**
  Mitigation: hash-pinned requirement lockfiles installed with
  `--require-hashes` (`.github/workflows/oracle-provision.yml`,
  `requirements/`), `pip-audit`, `dependency-review`, `trivy`, `sbom` and
  `scorecard` workflows; `gitleaks` for secret leaks.
  Residual: zero-days and maintainer compromise are possible; upgrades need
  review.
- **T-F-GH: Compromised GitHub Action or repository.**
  Mitigation: Actions pinned by commit SHA in workflows; `permissions:
  contents: read`; deploy gated by the `oracle` environment and SSH secrets;
  `main`-only deploy after green CI.
  Residual: account compromise of the GitHub org or environment secrets.

### G. Insider and operator misuse

- **T-G1: Operator reads or copies tenant data/backups.**
  Mitigation: root-only env file (`chmod 600`), SSH key-only access, sudoers
  limited to restarting `spms-web`/`cloudflared` (`.github/workflows/
  oracle-provision.yml`), deploy user not root; offboarding writes an auditable
  archive (`tenant.deprovision_tenant`).
  Residual: a host-level operator can read every SQLite file; separation of
  duties and access logging are organizational controls.
- **T-G2: Silent plan/quota change.**
  Mitigation: `set_tenant_plan`/`set_tenant_subscription` record actor, reason
  and bounded `plan_history`/`subscription_history` in control metadata;
  admin UI unlock-gated.
  Residual: the audit trail is in the same DB the operator controls.

### H. Secrets compromise

- **T-H1: Secret leaks via git, logs, process args or chat.**
  Mitigation: `.gitignore` for `.env`/keys; `gitleaks`; deploy passes optional
  secrets over SSH stdin to a root-only staging file, never argv/logs
  (`oracle-provision.yml`); app redacts sensitive values in logs
  (`paths.redact_sensitive`).
  Residual: manual `sudoedit` mistakes; rotate on suspicion.

### I. Availability / resource exhaustion

- **T-I1: Single VM or process failure takes down all tenants.**
  Mitigation: `Restart=always`; health probes; alerts (`SPMSDown`);
  documented VM rebuild/restore. Residual: no HA - accepted for the current
  scale; RTO 1 h.
- **T-I2: Disk full or WAL growth breaks SQLite writes.**
  Mitigation: disk/WAL metrics and alerts (`SPMSDiskHigh`, `SPMSWalGrowing`),
  backup retention/lifecycle, `--workers 1`.
  Residual: a tenant with a runaway export can still fill the disk; quotas are
  per-plan counts, not hard disk quotas.
- **T-I3: Abuse of public registration/booking floods the service.**
  Mitigation: registration rate limit + honeypot + Turnstile + approval gate
  (`tenant.request_tenant_registration`), edge rate limits.
  Residual: in-process counters reset on restart; edge rules required.

### J. Web application attacks

- **T-J1: SQL injection.** Mitigation: parameterized SQL throughout services;
  `bandit`/`semgrep`/`codeql` workflows. Residual: reviewed per PR.
- **T-J2: XSS in tenant-branded/public pages.** Mitigation: Jinja autoescaping
  in templates, CSP/served content review in `ui/web/server.py`; never mark
  tenant-supplied strings safe. Residual: template-by-template review needed.
- **T-J3: SSRF via Turnstile verify URL or webhooks.** Mitigation:
  `cloudflare._validated_http_url` restricts the verification endpoint
  (HTTPS, localhost only for dev). Residual: low; no generic fetch endpoint.
- **T-J4: Public pages leak private tenant data.** Mitigation: public route
  allowlist (`/public*`, `/api/public/*`, `/media/*`, `/register`, health/static)
  on operator hosts (`ui/web/server.py`); public pages read explicitly public
  entities only. Residual: a mislabeled public flag on a room/product is a data
  disclosure; operators should review public settings.

### K. Logging and privacy

- **T-K1: Logs contain secrets or guest PII.** Mitigation: structured logs with
  redaction (`paths.redact_sensitive`), metrics are aggregate-only with no
  tenant labels ([OBSERVABILITY.md](OBSERVABILITY.md) §1). Residual: exception
  messages can still embed user input; review before shipping logs off-host.
- **T-K2: Support reports include sensitive data.** Mitigation: sanitized
  diagnostics by design, review/edit before download/send
  ([SECURITY.md](SECURITY.md) §5). Residual: user-entered free text.

### L. Legal / data lifecycle

- **T-L1: Data kept forever or deleted without export.** Mitigation: documented
  retention/deletion policy (pending), offboard exports first then deletes,
  backups retained deliberately (`deprovision_tenant`), tenant backups and
  lifecycle rules. Residual: policy and legal review are not done yet.

---

## 6. Mitigation coverage summary

| Category | In-repo mitigation | Operational mitigation |
| --- | --- | --- |
| Tenant isolation | File-per-tenant routing, strict refusal, tests | Verify hosted config; manual cross-tenant probe |
| Header spoofing | Precedence rules, trusted-proxy parsing | Tunnel-only ingress, firewall lists |
| Token theft | Signed/secure cookies, expiry, 2FA, hashed tokens | Edge rate limits, email security |
| Backup exfiltration | Least-privilege guidance, sha256, drills | R2 versioning/object lock, token scoping |
| Supply chain | Hash pins, SHA-pinned Actions, scanners | Review updates, protect environments |
| Insider | Env perms, sudoers limits, audit metadata | Separation of duties, access reviews |
| Availability | Restart policy, probes, alerts | HA decision, capacity ceiling |

## 7. Residual risks (accepted or to fix)

1. **Header-trust fallback for Access** unless JWT verification is enabled.
   *Fix:* set `SPMS_CF_ACCESS_JWT_VERIFY=1`.
2. **Shared OS user reads all tenant DBs.** *Fix (future):* per-tenant service
   users/DB encryption, or stronger host isolation.
3. **Backups are unencrypted at the application layer.** *Fix (optional):*
   client-side encryption before R2 upload.
4. **Single VM/process - no HA.** Accepted for launch; VM rebuild + restore must
   be drilled.
5. **In-process rate limiting is reset by restarts.** Edge rules are the
   durable control.
6. **Accepted RISK-1 CSRF-only front-desk mutations.** Reassess if tenants
   become less trusted.
7. **Assistant admin endpoints lack unlock/permission gating.** Tighten before
   exposing to non-owners ([web_authz_matrix.md](web_authz_matrix.md)).
8. **No pentest yet.** Treat unverified assumptions as such until one is done.
9. **Legal/data-retention policy not finalized.**

## 8. Invariants that must not regress

- Every request/job resolves a tenant before opening a DB connection, and
  hosted strict mode never falls back to the default DB.
- Tenant slugs are validated before becoming path components.
- Proxy/client-IP headers are trusted only from configured proxy networks.
- Access identity, when present, must agree with the requested tenant host.
- Backups are verified before restore; restore is manual/offline and never
  touches a live data directory.
- Secrets stay out of git, argv, and logs; `/etc/spms/spms.env` stays `600`.
- `--workers 1` while SQLite is the datastore.
