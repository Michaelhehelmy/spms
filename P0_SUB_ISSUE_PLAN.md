# P0 Deep Dive — Fail-Open Security Gates (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152 — "Enhancement plan: codebase review findings (security gates, data integrity, multi-tenancy, wiring, tests/CI)"
**Priority:** P0 (execute first)
**Status:** Proposed (not yet created on GitHub)
**Labels:** `enhancement`, `security`, `p0`

---

## 1. Summary

P0 covers security gates that **fail open**: an exception, missing config, or caller-supplied proof can silently disable authorization, MFA, unlock, or sandbox boundaries. There are **12 distinct findings** spanning authentication/unlock, information disclosure, configuration bypass, external trust spoofing, supply-chain/RCE, secrets in build images, missing HTTP security headers, and MCP auth.

**Acceptance criteria (from #152):**
- No security gate can be disabled by an exception or by caller-supplied proof data.

---

## 2. All P0 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P0-1 | MFA verification wrapped in `except Exception`; DB error during TOTP write falls through to **unlocked**. `mfa.py` reports DB failures as "MFA disabled". | Critical | `ui/web/deps.py:782-790`, `src/app_core/mfa.py:131-143` |
| P0-2 | Middleware `require_unlock` gate inside `try/except Exception: pass`; any non-HTTP error disables the gate for that request. | Critical | `ui/web/server.py:452-470` |
| P0-3 | `_unlock_satisfied` returns True for `ctx.confirmed`, then falls through to `_proof_key` with aliases, so an **unverified** password value satisfies unlock. `_PROOF_ALIASES` includes `service_password`/`password` for unlock proofs. | Critical | `src/app_core/commands.py:1310-1321`, `:39-55` |
| P0-4 | Pending-action proofs are caller-supplied (`ui_context["proofs"]`) and command context hard-codes `confirmed=True`. Web route passes `service_password=""` (not None) when locked, so `{"confirmed": True}` is still produced. MCP server forces confirmation itself. | Critical | `src/app_core/assistant/actions.py:1802-1809, :832-851`, `ui/web/routes/assistant.py:1132-1139`, `ui/web/deps.py:377-393`, `src/app_core/mcp_server.py:210,252-265` |
| P0-5 | `GET /settings` has no unlock gate in default config and renders every stored setting — including `assistant_llm_api_key` — into the HTML source. | High | `ui/web/routes/settings_branding.py:236`, `ui/web/templates/settings/index.html:661`, `src/app_core/_seed_data.py:160` |
| P0-6 | `POST /setup` has no "already configured" guard (GET checks `is_branding_configured()`, POST does not); anonymous rebranding with a CSRF token only. | High | `ui/web/routes/settings_branding.py:398-435` |
| P0-7 | Cloudflare Access silently downgrades to trusting `Cf-Access-*` headers when JWT/AUD/JWKS config is incomplete; headers are spoofable if reachable outside Cloudflare. | High | `src/app_core/cloudflare.py:353-403` |
| P0-8 | Configured assistant policy rules override built-in safety rules (last match wins; "Deny always wins" not implemented). `requires_unlock` rules are skipped exactly when locked. Policy errors fail open. | High | `src/app_core/assistant/policy.py:139-144,186-231,255`, `runtime.py:818-819`, `actions.py:748-749,2006-2008` |
| P0-9 | Model auto-pull at startup accepts plain `http`, verifies sha256 only if manifest provides one, applies paths even when some downloads failed; artifacts later loaded with `joblib.load`/`llama_cpp` → RCE chain from a compromised repo. Started unconditionally. | Critical | `src/app_core/assistant/model_pull.py:48-66,212-241,334-357`, `ui/web/server.py:270-276` |
| P0-10 | `COPY . /app` in Dockerfile ships `oracle.key` (real RSA private key in working tree; git-ignored at `.gitignore:84` but not docker-ignored). | Critical | `deploy/Dockerfile:23`, `.dockerignore`, `.gitignore:84` |
| P0-11 | No security headers at all (no CSP, X-Frame-Options/frame-ancestors, Referrer-Policy, HSTS). Clickjacking defeats CSRF tokens. | High | `ui/web/server.py` (whole file) |
| P0-12 | MCP HTTP auth optional when `SPMS_MCP_HTTP_TOKEN` unset and compares with `!=`; no ownership check on pending actions. Router not currently mounted but must be secure before mounting. | High | `src/app_core/mcp_server.py:448-462, :172-273` |

---

## 3. Implementation plan (by phase)

### Phase A — Authentication & unlock gates (P0-1, P0-2, P0-3, P0-4)

**Goal:** No unlock/MFA/pending-action gate can be bypassed by an exception or caller-supplied proof.

#### P0-1 — MFA check must not fail open
**Files:** `ui/web/deps.py:782-790`, `src/app_core/mfa.py:131-143`

Changes:
1. In `ui/web/deps.py` `unlock()`: replace the bare `except Exception: pass` around the MFA check. On MFA check failure/error, **deny unlock** (return `False` / raise `HTTPException(403)`), log at `warning` level, and do not set the unlock timestamp.
2. In `src/app_core/mfa.py:131-143`: ensure DB/backend failures during MFA verification are treated as "MFA unavailable → require MFA / deny", never as "MFA disabled". Add explicit `TenantResolutionError`/DB-error → `MFAUnavailable` path.

Verification:
- Unit test: MFA enabled + `verify_code` raises → `unlock()` returns False / raises 403.
- Unit test: MFA enabled + DB down → not treated as "MFA disabled".

Definition of done: MFA errors always deny; never silently unlock.

#### P0-2 — `require_unlock` middleware must not fail open
**Files:** `ui/web/server.py:452-470`

Changes:
1. Remove the outer `try/except Exception: pass` around the unlock gate (lines 452-470).
2. Let `require_unlock()` raise `HTTPException` (401/403) and propagate it to the response handler.
3. Keep tenant-token reset in the `HTTPException` branch, but do not swallow unrelated exceptions.

Verification:
- Test: middleware raises when `require_unlock` throws non-HTTP error.
- Test: request is rejected (401/redirect) when unlock gate errors, not served.

Definition of done: gate failure → request rejected; never passed through unlocked.

#### P0-3 — `_unlock_satisfied` must not accept unverified password as proof
**Files:** `src/app_core/commands.py:1310-1321`, `:39-55`

Changes:
1. In `_unlock_satisfied`: do not fall through to `_proof_key` with `service_password`/`password` aliases when the proof is merely `ctx.confirmed == True`. `confirmed` alone must not satisfy an unlock proof.
2. Remove `service_password` and `password` from the `PROOF_UNLOCK` alias tuple (`_PROOF_ALIASES` line 55) — these are authentication factors, not unlock proofs. Unlock must require an explicit `unlock`/`unlocked`/`unlock_proof` token that was issued after a successful password+MFA check.
3. Require `ctx.confirmed` to be backed by a server-issued unlock proof, not settable by the caller.

Verification:
- Test: `ctx.confirmed=True` alone does not satisfy unlock.
- Test: only server-issued unlock proof tokens satisfy `PROOF_UNLOCK`.

Definition of done: unverified password / caller-set confirmed cannot unlock.

#### P0-4 — Pending-action proofs must be server-validated, not caller-supplied
**Files:** `src/app_core/assistant/actions.py:1802-1809, :832-851`; `ui/web/routes/assistant.py:1132-1139`; `ui/web/deps.py:377-393`; `src/app_core/mcp_server.py:210,252-265`

Changes:
1. In `actions.py`: pending-action execution must validate proofs against server-issued proof records, not trust `ui_context["proofs"]` blindly. Reject caller-supplied `confirmed=True` without a matching server-side unlock/session proof.
2. Web route `assistant.py:1132-1139`: do not pass `service_password=""` as a substitute proof when locked. Pass `None` and require actual unlock.
3. `deps.py:377-393`: build `ui_context` proofs from the verified session, not from client input (`setdefault` for `unlocked`, `actor_role`, `actor`, `session_id` must be server-derived).
4. `mcp_server.py:210,252-265`: do not force confirmation; require valid actor/tenant context and ownership check on pending actions before execution.

Verification:
- Test: execution with caller-supplied `proofs={"confirmed": True}` but no server unlock → rejected.
- Test: web route with `service_password=""` when locked → not treated as confirmed.
- Test: MCP pending-action execution without ownership → rejected.

Definition of done: all write proposals require server-verified proofs; client context cannot substitute.

---

### Phase B — Information disclosure & configuration bypass (P0-5, P0-6)

#### P0-5 — `GET /settings` must be gated and must not render secrets
**Files:** `ui/web/routes/settings_branding.py:236`; `ui/web/templates/settings/index.html:661`; `src/app_core/_seed_data.py:160`

Changes:
1. Add unlock gate to `GET /settings` in default config (same as mutating routes).
2. Exclude secret fields (`assistant_llm_api_key`, any `*_key`, `*_secret`, `*_password`) from the rendered HTML/settings payload. Render only redacted placeholders or omit entirely.
3. Audit `_seed_data.py:160` and other seed/default settings to ensure no secrets are baked into templates.

Verification:
- Test: `GET /settings` without unlock → 401/redirect.
- Test: rendered HTML does not contain `assistant_llm_api_key` value.

Definition of done: settings page gated; no secrets in HTML source.

#### P0-6 — `POST /setup` must guard against re-configuration
**Files:** `ui/web/routes/settings_branding.py:398-435`

Changes:
1. Add "already configured" guard to `POST /setup` matching `GET`'s `is_branding_configured()` check. Return 409/400 if already configured.
2. Require authenticated admin/super-password for setup, not just CSRF token.

Verification:
- Test: second `POST /setup` when configured → rejected.
- Test: anonymous setup without auth → rejected.

Definition of done: anonymous rebranding not possible after initial config.

---

### Phase C — External trust & spoofing (P0-7, P0-8)

#### P0-7 — Cloudflare Access must not downgrade to spoofable headers
**Files:** `src/app_core/cloudflare.py:353-403`

Changes:
1. When JWT/AUD/JWKS config is incomplete, **deny** access instead of falling back to trusting `Cf-Access-*` headers.
2. Require explicit `SPMS_CLOUDFLARE_VERIFY=1` (or equivalent) to enable header-based trust; default to deny.
3. Validate JWT signature/audience against configured JWKS; reject missing/incomplete config.

Verification:
- Test: incomplete CF config + spoofed `Cf-Access-*` headers → denied.
- Test: valid JWT + valid config → allowed.

Definition of done: no silent downgrade to spoofable headers.

#### P0-8 — Assistant policy: deny-always-wins, no fail-open
**Files:** `src/app_core/assistant/policy.py:139-144,186-231,255`; `runtime.py:818-819`; `actions.py:748-749,2006-2008`

Changes:
1. Implement "Deny always wins": a `Deny` rule overrides any `Allow` regardless of match order.
2. `requires_unlock` rules must **not** be skipped when locked — they must be enforced (currently skipped at `:217-219`).
3. Policy evaluation errors must **fail closed** (deny), not fail open (`runtime.py:818-819`, `actions.py:748-749`, `:2006-2008`).
4. Built-in safety rules take precedence over configured rules; configured rules can only further restrict, never override safety denies.

Verification:
- Test: Deny rule after Allow rule → denied.
- Test: locked session + requires_unlock rule → enforced, not skipped.
- Test: policy error → deny, not allow.

Definition of done: policy fails closed; deny wins; unlock rules enforced when locked.

---

### Phase D — Supply chain & secrets (P0-9, P0-10)

#### P0-9 — Model auto-pull must be secure-by-default
**Files:** `src/app_core/assistant/model_pull.py:48-66,212-241,334-357`; `ui/web/server.py:270-276`

Changes:
1. Reject plain `http` model sources; require `https` (with optional allow-list for local dev behind a flag).
2. Require sha256 manifest verification; fail if manifest lacks a hash (do not skip verification).
3. Atomic download + verify: if any download/verification fails, abort entirely — do not apply partial paths.
4. Do not load artifacts with `joblib.load`/`llama_cpp` from unverified sources; sandbox or restrict to pinned, verified model files.
5. `server.py:270-276`: model pull should not start unconditionally at startup; gate behind explicit config flag.

Verification:
- Test: http source → rejected.
- Test: manifest without sha256 → pull aborted.
- Test: partial download failure → nothing applied, no partial model loaded.

Definition of done: model pull is https-only, hash-verified, atomic, and opt-in.

#### P0-10 — Do not ship private keys in Docker image
**Files:** `deploy/Dockerfile:23`; `.dockerignore`; `.gitignore:84`

Changes:
1. Add `oracle.key` (and any `*.key`, `*.pem`, `*.env`) to `.dockerignore`.
2. Change `COPY . /app` to a selective copy that excludes secrets, or copy only needed directories.
3. Remove `oracle.key` from the working tree or replace with a placeholder/generate at runtime.
4. Add `.env` and secret patterns to `.dockerignore`.

Verification:
- Test: `docker build` context does not include `oracle.key`.
- Test: image layers do not contain the private key.

Definition of done: no private keys in the Docker image.

---

### Phase E — Missing headers & MCP auth (P0-11, P0-12)

#### P0-11 — Add standard security headers
**Files:** `ui/web/server.py` (whole file)

Changes:
1. Add middleware to set: `Content-Security-Policy`, `X-Frame-Options: DENY` (or `frame-ancestors 'none'` via CSP), `Referrer-Policy: strict-origin-when-cross-origin`, `Strict-Transport-Security` (when HTTPS), `X-Content-Type-Options: nosniff`.
2. Apply to all HTML responses; exclude API JSON if needed but keep frame-ancestors.

Verification:
- Test: responses include CSP, X-Frame-Options, HSTS headers.
- Test: clickjacking protection present.

Definition of done: security headers present on all pages.

#### P0-12 — MCP HTTP auth must be required and ownership-checked
**Files:** `src/app_core/mcp_server.py:448-462, :172-273`

Changes:
1. Require `SPMS_MCP_HTTP_TOKEN`; reject requests without it (401). Do not allow optional auth.
2. Use constant-time comparison (`hmac.compare_digest`), not `!=`.
3. Add ownership check on pending actions: actor/tenant must own the action before execution (`:172-273`).
4. Before mounting the MCP HTTP router, ensure auth + ownership are enforced.

Verification:
- Test: missing token → 401.
- Test: `!=` replaced with constant-time compare.
- Test: cross-tenant pending-action execution → rejected.

Definition of done: MCP auth required, constant-time, ownership-checked.

---

## 4. Verification / exit criteria for P0

| Criterion | How to verify |
|-----------|---------------|
| No gate disabled by exception | P0-1, P0-2: exceptions → deny, never pass-through |
| No caller-supplied proof bypass | P0-3, P0-4: client context cannot unlock/execute |
| Settings secrets not exposed | P0-5: no API keys in HTML; page gated |
| Setup not re-configurable anonymously | P0-6: POST /setup guarded |
| No spoofable header fallback | P0-7: incomplete CF config → deny |
| Policy fails closed, deny wins | P0-8: error → deny; Deny overrides Allow |
| Model pull secure | P0-9: https-only, hash-verified, atomic, opt-in |
| No keys in image | P0-10: `.dockerignore` excludes `*.key` |
| Security headers present | P0-11: CSP, HSTS, X-Frame-Options on responses |
| MCP auth required | P0-12: token required, constant-time, ownership-checked |

**Suggested test file:** `tests/test_p0_security_gates.py` (or add to existing test modules per finding).

---

## 5. How to create this sub-issue on GitHub

Since I cannot write to the GitHub API, please:

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Use the "Linked issues" / "Sub-issues" feature (or create a new issue and link it with `parent: #152` in the body if sub-issues aren't available in your GitHub plan).
3. Copy the content above (Sections 1–5) into the new sub-issue body.
4. Add labels: `enhancement`, `security`, `p0`.
5. Reference it back in #152 so the P0 section points to this sub-issue for tracking.

Would you like me to start implementing any specific P0 finding (e.g., P0-1 MFA fail-open, or P0-10 Docker secret exclusion)?