# P6 Deep Dive — Web/UI Robustness (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P6 (execute after P5)
**Status:** Proposed
**Labels:** `enhancement`, `web`, `ui`, `security`, `p6`

---

## 1. Summary

P6 covers web/UI robustness and security: session timeout mismatch (configured timeout has no effect), sliding unlock refreshed by assistant widget poll (idle never fires), CSRF bypass for non-JSON content types, no login rate limit/lockout, `/lock` not locking privileged users, logout not clearing unlock, password flows blocked when unlock required, email verification tokens never expiring, password reset consuming token before DB write (lockout risk), TOTP replay/backup-code races, folio/POS/walk-in writes without unlock gate, SMTP unverified TLS, report upload accepting http/redirects, malformed Prometheus + unauthenticated `/metrics`, page renders blocking on git/network checks, in-app update mutating tree without backup/lock, service worker replaying stale authenticated HTML, session cookie only signed/unencrypted.

**Acceptance criteria (from #152):**
- (Inherited from P0/P1/P3) No security gate disabled by exception or caller-supplied data; tenant isolation enforced; data integrity preserved.

---

## 2. All P6 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P6-1 | `session_timeout_min` read but catalog key is `session_timeout_minutes`; configured timeout has no effect. | Medium | `ui/web/deps.py:549`, `_seed_data.py:118` |
| P6-2 | Sliding unlock refreshed even by assistant widget poll; idle timeout never fires with a tab open. | Medium | `ui/web/server.py:472-473` |
| P6-3 | CSRF middleware skips content types other than JSON/form/multipart/empty when no header token; `/pos/scan-add` and `/support/report/send` parse JSON regardless. | High | `ui/web/server.py:518-529` |
| P6-4 | No rate limit/lockout on user login (unlike super-password path). | High | `ui/web/routes/settings_branding.py:790-825` |
| P6-5 | `/lock` doesn't lock logged-in privileged users; logout doesn't clear unlock. | High | `ui/web/deps.py:731-736,808-816` |
| P6-6 | `/forgot-password`, `/reset-password`, `/verify-email` blocked when `SPMS_REQUIRE_UNLOCK_FOR_APP=1`. | Medium | `ui/web/server.py:187-205` |
| P6-7 | Email verification tokens never expire; password reset consumes token before tenant DB write (failure = owner locked out). | High | `src/app_core/tenant.py:742-767,856-887` |
| P6-8 | TOTP replay/backup-code consumption races (read outside write transaction). | High | `src/app_core/mfa.py:205-229` |
| P6-9 | Folio service add (arbitrary `unit_price`), discount apply, package apply have no unlock gate; `/pos/scan-add` writes to folio without unlock; walk-in trusts client price. | Critical | `ui/web/routes/reservations.py:813-895`, `ui/web/routes/pos_inventory.py:246-339` |
| P6-10 | SMTP uses unverified TLS context. | Medium | `src/app_core/emailer.py:67-79` |
| P6-11 | Report upload accepts plain http and follows redirects. | Medium | `src/app_core/support.py:419-431` |
| P6-12 | Malformed Prometheus exposition (histogram `_sum`/`_count` as standalone counters); `/metrics` unauthenticated. | Medium | `src/app_core/metrics.py:168-186`, `ui/web/server.py:786-791` |
| P6-13 | Every page render can block on git/network update checks, including async handlers. | Medium | `ui/web/rendering.py:89-96`, `src/app_core/updater.py:252-311` |
| P6-14 | In-app update mutates running tree with no maintenance lock, no enforced backup, unredacted git output. | High | `src/app_core/updater.py:466-523`, `:91-101` |
| P6-15 | Service worker caches `/` and can replay stale authenticated HTML after lock/logout; registration likely fails without `Service-Worker-Allowed`. | Medium | `ui/web/static/sw.js:7-16,42-44` |
| P6-16 | Session cookie only signed; unencrypted when `cryptography` is absent. | High | `ui/web/deps.py:76-97` |

---

## 3. Implementation plan

### P6-1 — Fix session timeout key mismatch
**Files:** `ui/web/deps.py:549`, `_seed_data.py:118`

Changes:
1. Align the read key (`session_timeout_min`) with the catalog key (`session_timeout_minutes`).
2. Apply the configured timeout to session expiry.

Verification:
- Test: configured `session_timeout_minutes` actually expires sessions.

Definition of done: session timeout config takes effect.

### P6-2 — Assistant widget poll should not slide unlock
**Files:** `ui/web/server.py:472-473`

Changes:
1. Exclude assistant widget poll endpoints from sliding the unlock activity timestamp.
2. Only genuine user interaction should reset idle timeout.

Verification:
- Test: widget poll does not extend idle timeout.

Definition of done: idle timeout fires even with a tab open.

### P6-3 — CSRF protection for all content types
**Files:** `ui/web/server.py:518-529`

Changes:
1. Require CSRF token for all state-changing requests regardless of content type.
2. Ensure `/pos/scan-add` and `/support/report/send` (and any JSON endpoint) are protected.

Verification:
- Test: state-changing JSON request without CSRF token → rejected.

Definition of done: CSRF covers all content types.

### P6-4 — Login rate limit / lockout
**Files:** `ui/web/routes/settings_branding.py:790-825`

Changes:
1. Add rate limiting and account/IP lockout after N failed login attempts.
2. Match super-password path protections.

Verification:
- Test: N failed logins → lockout/rate limit.

Definition of done: login cannot be brute-forced.

### P6-5 — `/lock` locks privileged users; logout clears unlock
**Files:** `ui/web/deps.py:731-736,808-816`

Changes:
1. `/lock` must lock all users including privileged ones.
2. Logout must clear the unlock state.

Verification:
- Test: privileged user can be locked.
- Test: logout clears unlock.

Definition of done: lock and logout work for all users.

### P6-6 — Password flows not blocked by unlock requirement
**Files:** `ui/web/server.py:187-205`

Changes:
1. Allow `/forgot-password`, `/reset-password`, `/verify-email` even when `SPMS_REQUIRE_UNLOCK_FOR_APP=1` (they are pre-auth flows).

Verification:
- Test: password flows accessible when unlock required.

Definition of done: pre-auth flows not blocked.

### P6-7 — Email verification tokens expire; reset token consumed after DB write
**Files:** `src/app_core/tenant.py:742-767,856-887`

Changes:
1. Add expiry to email verification tokens.
2. In password reset, perform the tenant DB write first, then consume/invalidate the token (so failure doesn't lock the owner out).

Verification:
- Test: expired verification token rejected.
- Test: reset failure doesn't consume token / lock owner.

Definition of done: tokens expire; reset is atomic and safe.

### P6-8 — TOTP/backup-code consumption in write transaction
**Files:** `src/app_core/mfa.py:205-229`

Changes:
1. Read and consume TOTP/backup codes inside a single write transaction (no read-then-write race).
2. Prevent replay of consumed codes.

Verification:
- Test: concurrent TOTP use → only one succeeds.
- Test: backup code consumed once.

Definition of done: no TOTP/backup-code race.

### P6-9 — Unlock gate on folio/POS/walk-in writes; server-validated prices
**Files:** `ui/web/routes/reservations.py:813-895`, `ui/web/routes/pos_inventory.py:246-339`

Changes:
1. Add unlock gate to folio service add, discount apply, package apply.
2. Gate `/pos/scan-add` with unlock.
3. Walk-in: validate price server-side (catalog), do not trust client price.

Verification:
- Test: folio/POS writes without unlock → rejected.
- Test: walk-in client price override rejected unless server-authorized.

Definition of done: all folio/POS writes gated and price-validated.

### P6-10 — SMTP verified TLS
**Files:** `src/app_core/emailer.py:67-79`

Changes:
1. Use verified TLS context for SMTP (validate certificate).

Verification:
- Test: SMTP uses verified TLS.

Definition of done: email transport encrypted and verified.

### P6-11 — Report upload: https only, no redirect following
**Files:** `src/app_core/support.py:419-431`

Changes:
1. Reject plain http URLs for report upload.
2. Do not follow redirects (or follow only to same-origin https).

Verification:
- Test: http report upload rejected.
- Test: redirects not blindly followed.

Definition of done: report upload secure.

### P6-12 — Fix Prometheus exposition; authenticate `/metrics`
**Files:** `src/app_core/metrics.py:168-186`, `ui/web/server.py:786-791`

Changes:
1. Emit histogram `_sum`/`_count` correctly (not as standalone counters).
2. Protect `/metrics` with authentication.

Verification:
- Test: `/metrics` requires auth.
- Test: Prometheus output parses correctly.

Definition of done: metrics correct and authenticated.

### P6-13 — Non-blocking update checks
**Files:** `ui/web/rendering.py:89-96`, `src/app_core/updater.py:252-311`

Changes:
1. Move git/network update checks off the render path (background/async, cached).
2. Page renders must never block on network.

Verification:
- Test: page render does not block on git/network.

Definition of done: renders never block on updates.

### P6-14 — Safe in-app update (maintenance lock, backup, redaction)
**Files:** `src/app_core/updater.py:466-523`, `:91-101`

Changes:
1. Require a maintenance lock before in-app update.
2. Enforce a backup before mutating the tree.
3. Redact remote credentials in git output everywhere.

Verification:
- Test: update takes backup + lock; credentials redacted.

Definition of done: updates safe and auditable.

### P6-15 — Service worker: no stale authenticated HTML; proper scope
**Files:** `ui/web/static/sw.js:7-16,42-44`

Changes:
1. Do not cache `/` (authenticated HTML) in the service worker, or cache with short TTL and clear on lock/logout.
2. Set `Service-Worker-Allowed` header; ensure registration works.

Verification:
- Test: after logout, SW does not serve stale authenticated page.

Definition of done: SW doesn't replay stale auth HTML.

### P6-16 — Encrypted session cookie
**Files:** `ui/web/deps.py:76-97`

Changes:
1. Encrypt the session cookie (not just signed) when `cryptography` is available; require it or degrade safely.
2. Never leave the cookie unencrypted in production.

Verification:
- Test: session cookie encrypted.

Definition of done: session cookie confidentiality.

---

## 4. Verification / exit criteria for P6

| Criterion | How to verify |
|-----------|---------------|
| Session timeout works | P6-1: configured minutes expire sessions |
| Idle timeout fires despite tab open | P6-2: widget poll doesn't slide |
| CSRF on all content types | P6-3: JSON state-changing needs token |
| Login lockout | P6-4: N failures → lockout |
| Lock/logout for all users | P6-5: privileged lockable; logout clears |
| Pre-auth flows work | P6-6: forgot/reset accessible when unlock on |
| Tokens expire; reset atomic | P6-7: expired token rejected; reset safe |
| No TOTP race | P6-8: single consumption |
| Folio/POS gated + price validated | P6-9: writes require unlock; server price |
| SMTP verified TLS | P6-10: cert validated |
| Report upload https/no-redirect | P6-11: http rejected |
| `/metrics` auth + correct format | P6-12: authenticated, parses |
| Non-blocking renders | P6-13: no network block on render |
| Safe updates | P6-14: lock + backup + redaction |
| No stale SW HTML | P6-15: logout clears cache |
| Encrypted session cookie | P6-16: cookie encrypted |

**Suggested test file:** `tests/test_p6_web_robustness.py`.

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `web`, `ui`, `security`, `p6`
5. Reference it back in #152 under the P6 section
