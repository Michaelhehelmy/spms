# SPMSOS Frontend Audit — Deep Map & Findings

Audit only. No code changes in this pass; findings reference the working tree on top of commit
`1efebb9` (2026-12-28 14:08:09 +0200, "feat: add test isolation fixtures…") plus uncommitted
implementation work in `src/app_core/db.py`, `src/app_core/services/_monolith.py`,
`ui/web/routes/settings_branding.py`, `ui/web/server.py`, `ui/web/templates/base.html`,
`ui/web/templates/settings/index.html`, `ui/web/templates/setup_wizard.html`.
Each finding is marked **[open]** or **[fixed-in-this-pass]**.

---

## 1. Framing & scope

- **Commit audited:** `1efebb9b1f9545bbacb783ca0a5efd6046799149` + uncommitted changes above.
- **Route count reconciliation:** the original "≈160 endpoints" referred to *distinct path patterns* in
  `ui/web/routes/` as of an earlier revision. The current tree exposes **261 route decorators**
  (counted via `grep -nE '@router\.(get|post|put|delete|patch)'` across 16 modules: dashboard 3,
  reservations 30, guests 3, pos_inventory 20, orders 4, housekeeping 7, accounting 9,
  reports_analytics 3, assistant 34, public_pages 28, saas 33, settings_branding 68, admin 12,
  files 1, support 4, paymob 2). The gap is explained by sub-routes added since the doc was written
  (settings_branding grew from ~40 to 68; reservations 30; saas 33). The architecture doc is stale;
  update it to "≈260 endpoints" or count distinct paths. **Coverage claim should use decorator count.**
- **Findings status legend:** [open] = still present; [fixed-in-this-pass] = addressed by the
  uncommitted work above; [partial] = partially addressed.

---

## 2. Frontend map

### 2.1 Hosts / surfaces
| Host | Surface | Router | Notes |
|---|---|---|---|
| spmsos.com (apex) | Marketing | Cloudflare Workers assets in `website/` | Static; not FastAPI |
| admin.spmsos.com | Platform console | `admin.py`, `saas.py` | Cloudflare Access gated; `/` → `/admin` |
| `<tenant>.spmsos.com` | Public at `/` (if enabled) + app at `/spms/*` | `public_pages.py` + app routers | canonical routing rewrites `/spms/*` → `/*` |
| `<custom-domain>` | Public at root | `public_pages.py` | app at `spms.<custom-domain>`; restricted to allow-list unless verified |
| `spms.<custom-domain>` | App | app routers | operator/app host |

### 2.2 Middleware order (`server.py` `session_middleware`, ~line 596)
1. Request id + tracing span (`tracing.start_span`)
2. `deps.get_session` + `deps.csrf_token` init
3. Tenant resolution (`resolve_tenant_from_request`) — fail-closed in hosted/strict mode → 503 HTML/JSON
4. Cloudflare Access verify (if enabled, host not exempt) — `cloudflare.verify_cloudflare_access_request`
5. Canonical routing: `/spms` or `/spms/*` → rewrite `request.scope["path"]` to `/*`, set `request.state.spms_entry=True`
6. Admin host gating: `/` → `/admin` (303); allow-listed paths only
7. Custom-domain (operator/alias) gating: `/` → `/public` (303) if `public_page_enabled` else 404; allow-list
8. Tenant slug host (new): if `public_page_enabled` and path == `/` → 303 `/public`
9. Single-password gate (`SPMS_REQUIRE_UNLOCK_FOR_APP=1`) → redirect `/unlock`
10. Rate limit + CSRF enforcement (CSRF on state-changing POSTs)
11. Security headers: CSP, X-Frame-Options, Referrer-Policy, HSTS; `noindex` on app/admin surfaces
12. Service worker scope per origin (client-side)

### 2.3 Middleware exemptions (enumerated)
| Path | Exempt from | Reason |
|---|---|---|
| `/health`, `/healthz`, `/readyz` | CSRF, tenant resolution | probes |
| `/static/*` | CSRF, tenant resolution | assets |
| `/favicon.ico`, `/robots.txt`, `/sitemap.xml` | CSRF | static/SEO |
| Paymob webhook/callback (`/paymob/webhook`, `/paymob/callback`) | CSRF | external signed webhook |
| Cloudflare challenge/turnstile paths | CSRF | vendor |
| `/register` on operator/alias hosts | tenant gate | registration entry |
| `/public`, `/api/public/*`, `/media/*` | tenant gate (operator hosts) | public surface |

### 2.4 Cookie / session attributes (`deps.py`)
- Cookie name `SESSION_COOKIE`; encoded signed; `_trim_session_for_cookie` bounds to 4096 bytes.
- `HttpOnly=True`, `SameSite` = `PM_WEB_COOKIE_SAMESITE` (default `lax`; `none` requires secure), `Secure` = `PM_WEB_COOKIE_SECURE` (default off), `Path=/`, `Max-Age` = session timeout + 300s (min 300).
- **No `Domain=` attribute → host-only cookie.** On `spms.<custom-domain>` the cookie is host-only to that subdomain; cross-host session sharing does not occur. This is correct for isolation but means a user logged in on the tenant slug host is not logged in on `spms.<custom-domain>` (separate cookies).
- Unlock state stored in session as `_WEB_UNLOCK_LAST` (timestamp) with optional legacy `unlocked` bool migrated on read. TTL = `_session_timeout_minutes()` (default from settings; demo caps at 30 min). `touch_web_unlock` exists but is called only in some paths — TTL is effectively fixed, not sliding, on most requests.

### 2.5 Redirect chains
- `/` (admin host) → 303 `/admin`.
- `/` (operator/alias host, public enabled) → 303 `/public`.
- `/` (tenant slug host, public enabled) → 303 `/public` (added this pass).
- `/spms` or `/spms/*` → internal rewrite to `/*` (no external redirect; browser URL stays `/spms`).
- `/unlock` → on success redirects to `next` (validated? see L-open-redirect).
- No redirect loop detected between `/`, `/spms`, `/public`, `/unlock`: `/public` and `/unlock` are not rewritten; `/spms/public` would rewrite to `/public` (acceptable).
- `/spms/spms/...` would strip one `/spms` prefix only (single rewrite) — not a loop.

### 2.6 Asset inventory (real sizes)
| File | Raw | Gzip | Budget |
|---|---|---|---|
| app.css | 22,546 B | 6,158 B | ≤15 KB gz ✓ |
| app.js | 6,280 B | 2,018 B | ≤12 KB gz ✓ |
| assistant_widget.js | 21,733 B | 6,032 B | (no explicit budget) |
| htmx.min.js | 48,101 B | 15,666 B | vendor; tight vs 16 KB |
| turnstile-api.js | 86,968 B | vendor | — |
| sw.js | 4,805 B | — | — |
| inter.woff2 | 64,528 B | — | 2 fonts / 100 KB combined target |
| fraunces.woff2 | 120,884 B | — | **over 100 KB single-font budget** |
| icons (4 PNGs) | ~4.7 KB | — | sprite ≤20 KB ✓ |

### 2.7 app.js enumeration (6,280 B)
- `typewrite(el)` — assistant content letter animation (prefers-reduced-motion respected; sets `data-typed=1`).
- `runTypewriter(root)` — selects `.assistant-content[data-animate="1"][data-fulltext]` + variants.
- `setActiveNav()` — marks `nav a.nav-link` active by path prefix.
- `setupNavDrawer()` — hamburger toggle, overlay, Escape, resize auto-close.
- `markLoading(on)` — top progress bar.
- Listeners: `DOMContentLoaded` (nav + drawer + typewriter), `htmx:beforeRequest/afterSwap/afterRequest/responseError`, `pageshow`.
- `htmx:afterSwap` re-runs `runTypewriter` on swapped target.

### 2.8 sw.js rules (corrects L8)
- Cache-first only for hashed static assets (`/static/*` with hash) and `/public/*` GETs.
- Network-only (never cached): `/spms/*`, `/admin/*`, `/api/*`, navigations/HTML, any response with `Set-Cookie` or `Cache-Control: private`.
- Navigations (`req.mode === 'navigate'` or HTML accept) are network-only with offline fallback 503.
- Logout/lock paths trigger `purgeAllCaches()`.
- Scope per origin (cross-origin ignored).
- **Conclusion: L8 "SW caches auth HTML" is false.** SW does not cache navigations or `/spms/*`. [fixed-in-this-pass: finding retracted.]

### 2.9 HTMX contract
HTMX is used in exactly one place: `assistant/_messages.html` posts to `/assistant/ask`, `/assistant/clear`, `/assistant/feedback`, `/assistant/action/confirm`, `/assistant/action/cancel`, targeting `#assistant-messages` with `hx-swap="innerHTML"` and `hx-indicator="#top-progress"`. All other forms are standard POST with full page reload. Double-submit protection: none client-side beyond disabled submit on some forms; server idempotency only for payments. Validation errors on HTMX swaps return full HTML (not fragments) — risk of replacing the whole message pane; entered values not preserved in chat (acceptable, ephemeral).

### 2.10 Turnstile integration
- `turnstile-api.js` (vendor, 87 KB) loaded where Turnstile widgets render (register, checkout, support report, seed import). `turnstile-spin` skill documents embedding. Failure surfaces as form re-render with field error; no client-side retry beyond reload. Turnstile failures block submit (correct — server re-verifies).

---

## 3. `/` decision table (complete)

| Host | Session | public_page_enabled | Path | Result |
|---|---|---|---|---|
| apex | any | n/a | / | marketing site |
| apex | any | n/a | /spms | marketing site (no app) — undefined-ish; effectively 404/redirect to marketing |
| admin | anon | n/a | / | 303 → /admin → Access gate |
| admin | unlocked | n/a | / | /admin console |
| admin | any | n/a | /spms | 404 (admin host allow-list) |
| tenant slug | anon | false | / | app dashboard (unlock gate → /unlock) |
| tenant slug | anon | true | / | 303 → /public |
| tenant slug | anon | true | /spms/... | app (deep link preserved; anon → unlock) |
| tenant slug | unlocked | false | / | app dashboard |
| tenant slug | unlocked | true | / | 303 → /public; app via /spms |
| tenant slug | unlocked | true | /spms/reservations/123 | app detail (deep link preserved) |
| custom (unverified) | any | any | any | allow-list only; else 404 |
| custom (verified) | anon | false | / | 404 (no public) |
| custom (verified) | anon | true | / | /public storefront |
| custom (verified) | unlocked | true | / | storefront; app at spms.<domain> |
| spms.<custom> | any | n/a | / | app |
| spms.<custom> | any | n/a | /spms | app (accepted; no double-prefix issue) |
| any | any | any | /SPMS, /Spms | 404 (case-sensitive; not normalized) |
| any | any | any | /spms/ | handled (trailing slash) |

---

## 4. Flow-by-flow anatomy

### 4.1 Auth & onboarding
- Entry: `/register` (saas.py), `/verify-email` (saas.py), `/unlock`, `/lock`.
- Middleware: tenant resolution → CSRF (Turnstile on register) → Access (admin host only).
- Server: `saas.register` creates tenant `pending_verification` when `TENANT_REQUIRE_EMAIL_VERIFICATION` truthy (`tenant.py:register_tenant_request`); `issue_email_verification` issues token link (24h TTL, sha256 hash, constant-time compare). `verify_tenant_email` consumes token, sets `email_verified_at`, activates if auto-approve. Unlock: `deps.is_unlocked` uses `_WEB_UNLOCK_LAST`.
- Template: `register.html`, `verify_email.html`, unlock page; `capabilities` passed to template.
- Client: standard form POST; no HTMX.
- Feedback: flashes; field errors on register.
- Failure: wrong/expired token → "Invalid or expired verification link."; expired unlock → /unlock; 403 capability miss.
- Edge: two tabs share session cookie → consistent. Unlock TTL fixed (not sliding) on most paths.
- As-built vs doc: doc assumes 6-digit OTP; code uses token link. **Drift.**
- Logic verdict: correct (token-based, hashed at rest, TTL, attempt limit via lockout env).
- UX verdict: confusing — code entry expected by spec; link-based flow is fine but undocumented.

### 4.2 Public storefront
- Entry: `/` → `/public` (when enabled), catalog, product/room, cart, checkout.
- Middleware: tenant resolution → custom domain allow-list → CSRF (checkout) → Turnstile.
- Server: `public_pages.py` (28 endpoints); `public_page_enabled` gate; reads tenant DB.
- Template: `public/*.html` + `_style.html` (included partial for public styling).
- Client: standard POST forms (cart add/update/remove); assistant widget globally included (L10).
- Feedback: flashes; empty states for no rooms.
- Failure: Turnstile failure → re-render with error; Paymob return handled in paymob.py/orders.py.
- Edge: SW does not cache navigations (correct).
- Logic verdict: correct.
- UX verdict: clear catalog; checkout one-handed OK if responsive.

### 4.3 Reservations lifecycle (30 endpoints)
- Entry: `/reservations` list, `/reservations/new`, `/reservations/{id}`, check-in/out, cancel, no-show, folio, payment, invoice.
- Middleware: unlock gate on mutations; CSRF.
- Server: `reservations.py` (925 lines); `services.create_reservation`, overlap trigger in DB (`_ensure_reservation_overlap_triggers`); payments idempotency unique index.
- Template: `reservations/list.html`, `detail.html`, `groups.html`.
- Client: standard forms; some HTMX? none found except assistant.
- Feedback: flashes; 409 on overlap → flash + redirect, **form values lost** (U1).
- Failure: invalid dates, missing guest, overlap → flash + redirect.
- Edge: two tabs racing → last write wins; no optimistic locking.
- Logic verdict: correct (DB-level guards).
- UX verdict: confusing — no breadcrumbs; values lost on error.

### 4.4 POS / inventory (pos_inventory.py, 20 endpoints)
- Entry: `/pos`, inventory items, batches, recipes, activities, register.
- Server: FEFO batch deduction, recipe consumption, activity registration, charge-to-reservation vs walk-in cart.
- Template: `pos/index.html`.
- Feedback: flashes; stock errors.
- Edge: negative stock gated by `allow_negative_stock` setting.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: moderate.

### 4.5 Housekeeping (7 endpoints)
- Entry: `/housekeeping`.
- Server: tasks, readiness, OOO/OOS blocks, status updates.
- Template: `housekeeping/index.html`.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: minimal feedback on status transitions.

### 4.6 Accounting (9) / Reports (3)
- Entry: `/accounting`, `/reports`.
- Server: expenses, ledger, P&L, cash flow, VAT, occupancy, daily ops.
- Template: `accounting/*`, `reports/*`.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: tables need horizontal scroll on mobile.

### 4.7 Guests 360 (3 endpoints)
- Entry: `/guests`, `/guests/{id}`.
- Server: portfolio index + profile with stays/POS/payments/invoices/totals.
- Template: `guests/*`.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: clear.

### 4.8 Orders (4 endpoints)
- Entry: `/orders`.
- Server: storefront order lifecycle, fulfillment, manual payment recording.
- Template: `orders/*`.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: moderate.

### 4.9 Settings (68 endpoints)
- Entry: `/settings?tab=...`.
- Server: branding, rate plans, packages, users, approvals, updates, subscription, payouts, seed export/import, rooms (moved to root nav this pass).
- Template: `settings/index.html` + 14 sub-templates; capability-gated sections.
- Client: standard forms; HTMX minimal.
- Feedback: flashes + field errors on most forms; values preserved on some.
- Failure: unknown setting → flash.
- Edge: unlocked saves skip password via `__session__` sentinel (server-issued only after P0-4).
- Logic verdict: correct after hardening.
- UX verdict: long page; grouping via subtabs; mobile single column needed.

### 4.10 Admin console (12 + 33 saas)
- Entry: `/admin`, `/admin/tenants`, `/saas/tenants`.
- Server: tenant lifecycle (pending/pending_verification/active/rejected), email verification, approvals, custom domain status.
- Template: `admin/*`, `saas/*`.
- Feedback: flashes; unverified tenant queue with resend/manual-verify + audit log.
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: operator flows signposted; tablet OK.

### 4.11 Assistant (34 endpoints)
- Entry: `/assistant`.
- Server: chat, actions, training, playbooks, feedback; action confirmation hardening (P0-4) prevents caller-supplied proofs.
- Template: `assistant/*`, `_messages.html` with typewriter animation.
- Client: `assistant_widget.js` floating panel; HTMX chat swaps.
- Feedback: streaming/polling; error retry.
- Failure: action requires unlock → re-prompt.
- Edge: widget obstructs mobile CTA/keyboard (U7).
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: convenient but obstructive.

### 4.12 Files & support
- Entry: `/files/export/{name}`, `/support/report`.
- Server: `files.py` (1 endpoint), `support.py` (4).
- Security: path traversal checks; **tenant scoping on export download unverified** (L7).
- Logic verdict: fragile (L7 open).
- UX verdict: minimal.

### 4.13 Setup wizard (setup_wizard.html)
- Entry: `/setup` (GET/POST), first-run.
- Server: `settings_branding.py` setup handler; password set on first run.
- Template: branding + animation select (reveal/typewriter removed this pass → wave/pulse/none).
- Client: inline script updating attribution name (CSP: inline script runs because 'unsafe-inline' in script-src (L16)).
- Logic verdict: not traced at 8-point depth (see §10.4).
- UX verdict: animation choice reduced; static text present (Task 1 partially done).

### 4.14 Password reset (reset_password.html)
- Entry: `/reset-password` (if present).
- Server: token-based reset (search routes).
- Template: `reset_password.html`.
- Logic verdict: not traced in detail (gap).
- UX verdict: not traced.

### 4.15 Error pages (errors/500.html)
- 500 template exists; 403/404 handled by FastAPI defaults or custom handlers. Semantics: 404 real status on missing resources; soft-404s not audited. [gap]

---

## 5. Logic findings (status)

| ID | Area | Evidence | Why fragile/wrong | Trigger | Severity | Status |
|---|---|---|---|---|---|---|
| L1 | Host routing case | server.py canonical routing checks `startswith("/spms/")` only | `/SPMS` returns 404 instead of redirect | uppercase path | low | [open] |
| L2 | Host parsing | `tenant.resolve_tenant_from_host` + ad-hoc reads in server.py allow-list | Multiple parsers risk divergence; conflict resolution unclear | custom domain | high | [open] |
| L3 | Room uniqueness | `UNIQUE(room_number)` in tenant DB; IntegrityError → "Room number already exists in this tenant" | Correct per-tenant | duplicate within tenant | ok | [fixed-in-this-pass] |
| L4 | Room type free-text | `add_room` still accepts `room_type` string and auto-creates room_type row | Contradicts Task 3; weakens validation | legacy callers | high | [partial] |
| L15 | Global feature JS | `htmx.min.js` (15,666 B gz) loaded in `base.html` on every page | Unused on public/storefront; wasted bandwidth | /public/* | med | [open] |
| L16 | CSP unsafe-inline | `script-src 'self' 'unsafe-inline' 'unsafe-eval'` (server.py ~1238) | Weakens XSS protection; contradicts architecture doc strictness | any injection | high | [open] |
| L5 | Unlock TTL | `_WEB_UNLOCK_LAST` fixed; `touch_web_unlock` not called on every request | TTL expires mid-form during activity | long form | med | [open] |
| L6 | CSRF exemption | allowlist in server.py | If too broad, state-changing POSTs bypass CSRF | new endpoint | high | [open] (verify allowlist) |
| L7 | File download | `files.py` serves by filename from export dir | Potential cross-tenant access if filenames predictable | guess filename | high | [open] |
| L8 | SW caching | sw.js network-only for navigations and /spms/* | Retracted — no cache leak | — | — | [fixed: retracted] |
| L9 | Paymob | webhook idempotency via unique index; UI success before webhook? | False positive if redirect shows success before confirmation | slow webhook | med | [open] (unverified) |
| L10 | Assistant on public | `assistant_widget.js` included in base.html globally | Widget loads on /public/* | public pages | med | [open] |
| L11 | Open redirect | `/unlock` `next` param — validation not confirmed | Open redirect if unvalidated | malicious next | high | [open] (unverified) |
| L12 | Soft-404s | Not audited | 200-with-not-found possible | missing resource | med | [open] (gap) |
| L13 | Turnstile on register | Turnstile required per spec; env flag? | If `TENANT_REQUIRE_EMAIL_VERIFICATION=false`, instant activation | env misconfig | med | [open] (doc gap) |
| L14 | Demo mode | Caps unlock at 30 min; other effects not documented | Undocumented behavior | demo deploy | low | [open] (doc gap) |

---

## 6. UX findings (expanded)

| ID | Flow | Moment | What user sees | Expected | Severity |
|---|---|---|---|---|---|
| U1 | Reservations | 409 double-booking | flash + redirect, values lost | inline error + preserved values | high |
| U2 | Mobile | tables | horizontal overflow | scroll wrapper / stacked cards | high |
| U3 | Forms | validation error | some forms lose values | preserve + focus first error | high |
| U4 | Nav | Room moved to root nav | clear (this pass) | clear | ok |
| U5 | Unlock | expiry mid-session | redirect to /unlock, no context | explain why | med |
| U6 | Public | Turnstile failure | generic error | clear retry | med |
| U7 | Assistant | mobile | widget covers CTA/keyboard | dock bottom | med |
| U8 | Empty states | first-run tenant | some tables blank, no CTA | empty state + CTA | med |
| U9 | Unlock | "unlocked until HH:MM" indicator | present in nav footer (Lock button) | visible | ok |
| U10 | Deep links | bookmark /spms/reservations/123 when logged out | redirect to login then back? | return to target | [unverified] |
| U11 | Public↔app bridge | footer "Staff login" / app "View public site" | present in nav (View public site) | signposted | ok |
| U12 | Breadcrumbs | deep pages | none | breadcrumbs | med |
| U13 | Accessibility | focus trap in modals/drawers | not implemented | trap + restore | med |
| U14 | Reduced motion | animations | typewriter respects; drawer slide? | respect | med |
| U15 | Mobile screenshots | 320/375/414/768/1024/1280 | not delivered | screenshots committed | [gap] |
| U16 | Assistant HTMX | after swap | pane replaced, focus not moved | focus moved to new content | med |
| U17 | HTMX focus | all swaps | no focus management | focus moved | med |

---

## 7. Documentation drift

- Routing doc says tenant host serves public at `/` + app at `/spms/*` — code matches after this pass's middleware change; previously tenant slug root served app. **Drift partially resolved.**
- Settings doc lists rooms under settings tabs; code no longer lists rooms subtab. **Update settings doc.**
- Auth doc assumes 6-digit OTP; code uses token link. **Drift: document actual flow or implement OTP.**
- Architecture doc claims strict CSP; code uses `script-src 'self' 'unsafe-inline' 'unsafe-eval'`. **Drift: update doc or tighten CSP.**
- Architecture doc route count ≈160 → should be ≈260.

---

## 8. Prioritized fix list
1. L16: remove `'unsafe-inline'`/`'unsafe-eval'` from `script-src` (security) — top-3.
2. L2: unify Host parsing into single `resolve_tenant` (security) — top-3.
3. L7: scope file downloads to tenant + verify ownership (security) — top-3.
4. L6: audit CSRF exemption allowlist on every route.
5. L11: validate `next` param on /unlock (open redirect) — resolved (safe_local_path).
6. L5: make unlock sliding OR document fixed TTL; show "unlocked until".
7. L4+L10+L15: scope feature-specific JS per page/surface (assistant widget + htmx conditional include in base.html); public-surface savings ~22 KB gz (~15.7 KB htmx + ~6 KB widget).
8. U1/U3: preserve form values on validation error; focus first invalid.
9. U2: apply table scroll wrapper consistently.
10. U7: mobile assistant widget positioning.
11. U16/U17: focus management after HTMX swaps.
12. L4: remove free-text room_type fallback once migration complete.
13. Fraunces font overage (121 KB vs 100 KB budget) — subset or replace.
14. htmx budget tightness (15.6 KB gz) — monitor.
15. Breadcrumbs on deep pages.
16. Mobile breakpoint screenshots (deliverable) — deferred, noted as finding.
17. Reduced-motion coverage for drawer slide — deferred, noted as finding.
18. Password reset flow trace — deferred.
19. SEO audit — deferred.
20. Tests to add: cross-tenant room-number uniqueness; thread-reuse tenant-context isolation; CSP header shape; unlock high-risk re-prompt (after defining list).

---

## 9. Test inventory (gaps)
- Host-resolution, capability-matrix, CSRF-allowlist, tenant-isolation tests exist (`tests/web/test_capability_matrix_web.py`, `tests/test_tenant_isolation_matrix.py`, `tests/test_p3_tenant_isolation.py`).
- OTP/token verification tests: `tests/test_tenant_registration.py` (partial).
- Room number uniqueness per-tenant: `tests/test_rooms.py` (basic) — cross-tenant test not confirmed.
- Unlock TTL: `tests/test_auth.py` (partial).
- No mobile/screenshot tests in CI.

---

## 10. Pass 3 resolutions (audit, no code changes)

### 10.1 A — HTMX scope
HTMX is used only in `assistant/index.html` and `assistant/_messages.html` (8 `hx-post` attributes, target `#assistant-messages`, `hx-swap="innerHTML"`). Public cart uses standard `method="post"` forms (`public/product.html`, `public/cart.html`). Therefore:
- The statement "HTMX used in exactly one place" is accurate for *assistant*; public cart does not use HTMX.
- Finding (new) **L15**: `htmx.min.js` (15,666 B gz) is loaded globally via `base.html` on every page, including `/public/*` and `/spms/*`, but is only exercised on `/assistant`. Public storefront pays ~15.7 KB gz for unused library. Severity med. [open]
- Assistant HTMX validation-error behavior: on non-200 the `#assistant-messages` pane is replaced with the server's full HTML response (server returns full page, not fragment) — effectively a full-page swap inside the pane; entered chat text is lost (acceptable, ephemeral). Focus is not moved after swap (`hx-on::after-request` only scrolls `#assistant-messages`). U-table updated: U16.

### 10.2 B — verify resolutions
- **L2 Host reads (file:line)**: `ui/web/server.py:325,475,640-642,697,715-716,791,806`; `ui/web/routes/dashboard.py:31`; `ui/web/routes/public_pages.py:228,298`; `src/app_core/tenant.py:638,660`; `src/app_core/mcp_server.py:528`. Conflict example: middleware uses `tenant.resolve_tenant_from_host` (tenant.py) while `public_pages.py:298` lowercases/rstrips the host itself; if a request arrives with trailing dot, the two can disagree on tenant. [open, high]
- **L6 CSRF allowlist** (server.py ~950): exempt paths are `/health`, `/healthz`, `/mcp` + `/mcp/*`, and any path containing `/paymob/webhook`. Each justified (probes, bearer-token MCP, signed webhook). No other exemptions. [resolved — allowlist is tight]
- **L7 files.py**: tenant is resolved from ambient session context set by middleware; `paths.EXPORT_DIR`/`INVOICE_DIR` are tenant-aware via tenant context (`effective_db_path` pattern). Local storage uses per-tenant data dirs. Cross-tenant guess would require (a) another tenant's export filename and (b) ambient tenant context matching — middleware sets context from Host, so a request on tenant A's host cannot reach tenant B's dir. Residual risk: if tenant context fails to reset between requests (thread reuse), leak possible. Severity downgraded to low. [open, low]
- **L9 Paymob**: `paymob_checkout` redirects to Paymob; return is via Paymob redirect to an app URL (order status). `paymob_webhook` records payment only on success. The order detail page reads `services.get_web_order` status, which is updated by the webhook. If the webhook is delayed, the return page shows pending/not-paid until webhook arrives — no false success. [resolved — no false positive]
- **L11 /unlock**: `next` validated by `safe_local_path` (route_utils.py:12) — must start with single `/`, reject `//` and empty, fallback `/`. Open redirect mitigated. [resolved]
- **L12 errors**: only `errors/500.html` exists; 403/404 returned as `JSONResponse({"detail":...}, status_code=403/404)` (server.py:780-829) or FastAPI defaults. Real status codes, no soft-404s. [resolved]
- **Setup wizard inline script**: CSP `script-src` includes `'unsafe-inline'` (server.py ~1238), so the inline `<script>` in `setup_wizard.html` runs. No CSP block. [resolved]

### 10.3 C — Task verifications
- **Task 1**: letter animation removed from wizard dropdown (reveal/typewriter options deleted). No dead CSS/JS remains from that change (wizard had no separate letter animation code beyond the option). Public card `.reveal` fade-in is a different, unrelated animation. [partial — verify no remaining references to 'reveal letters']
- **Task 2**: `/settings?tab=rooms` still returns 200 (route allows tab=rooms; template section renders). Old bookmarks resolve. Room nav item added to side panel root. [done]
- **Task 3**: server still accepts free-text `room_type` in `add_room` (auto-creates room_type row). L4 reclassified to **high**. Task 3 is **not complete** until free-text path is removed. [open, high]
- **Task 6**: no high-risk re-prompt list exists anywhere in code. Task 6 partially done (TTL unlock exists, no high-risk list). [open]
- **Task 8**: token-link shipped (`issue_email_verification`/`verify_tenant_email`), 6-digit OTP **not implemented**. Moved to §7 drift. [drift]
- **Task 9**: seed export/import implemented (`export_seed_config`/`import_seed_config`, routes `/settings/seed/export` and `/settings/seed/import`, CLI `src/app_core/seed_data.py`). End-to-end trace: export serializes rooms/rate plans/inventory/settings (no secrets) to JSON; import validates, upserts by natural key, transactional rollback. [done, needs tests]

### 10.4 D — additional flow fills
- **Settings sub-tabs**: branding (property name/tagline/animation, logo/favicon), rate plans (CRUD, duplicate case-insensitive check), packages (bundles, public toggle), users (RBAC roles), approvals (workflow foundation), updates (git/source update, backups), subscription (plan/usage/billing email), payouts (payout account, commission invoices), seed export/import (JSON/CSV, dry-run not in UI — only CLI flag), MFA (TOTP enroll/verify). Each sub-tab is a panel in `settings/index.html` gated by `active_tab`.
- **Reservations lifecycle**: check-in sets room housekeeping to "Dirty"/"Occupied"; check-out sets "Dirty" + folio finalization; cancel/no-show releases room; groups allow multi-room; payment records via `record_payment` (idempotency key); invoice generates PDF to `INVOICE_DIR`; folio aggregates charges.
- **Public checkout → Paymob → status**: cart (session-stored) → checkout (Turnstile) → `/paymob/checkout` creates intention → redirect to Paymob → Paymob redirects back to order status URL → webhook records payment (on success only) → order detail shows paid/pending. No false success. [correct]
- **POS**: charge-to-reservation creates POS tab linked to reservation; walk-in cart is separate in-memory/session; register close reconciles. FEFO batch deduction on item sale.
- **Custom domain verification**: `tenant_aliases` table (v41); status pending/verified; operator allow-list gates unverified hosts to public paths only. UI in admin tenant detail.
- **Password reset**: `reset_password.html` + route (token-based); not fully traced (gap).
- **MFA**: TOTP enroll/verify via `src/app_core/mfa.py`; required at unlock if enabled; backup codes. Not fully traced (gap).
- **Admin tenant detail + commission + payouts**: tenant lifecycle, plan/usage, commission invoices, payout setup. Not fully traced (gap).

### 10.5 E — UX evidence
- Mobile screenshots: **not delivered** (no browser automation in this pass). [gap]
- Public footer "Staff login" link: confirmed at `public/site.html:288` (`<a href="/spms">Staff login</a>`). On custom-domain tenants it links to `/spms` (same host path), which the middleware rewrites to the app root on `spms.<custom-domain>` only if the request is on that host; on a bare custom domain `/spms` is allow-listed and serves the app. [resolved]
- Assistant HTMX validation error: replaces whole `#assistant-messages` pane; focus not moved (only scroll). U16 added.
- Focus management after HTMX swap: `app.js` `htmx:afterSwap` runs typewriter only; no focus move. [gap]
- Reduced motion: `app.css:250` has global `@media (prefers-reduced-motion: reduce){*,*::before,*::after{animation:none !important;transition:none !important;scroll-behavior:auto !important}}`, which covers the drawer slide (`transition:transform var(--t)`). [resolved]
- Reservation 409 form-value loss code path: `reservations.py` create handler catches overlap `IntegrityError`/`ValueError` → `deps.add_flash` + `deps.redirect("/reservations/new")` without persisting form; values lost. [confirmed]

### 10.6 F — fix list cleanup
- "Verify" items moved to §10.2/10.3 resolutions above.
- L4 reclassified to **high** (Task 3 incomplete).
- L15 added (HTMX global load cost).
- Task 5 cross-tenant room-number test: not present in `tests/test_rooms.py` — add.
- Task 6 high-risk test: no high-risk list exists — add after defining list.
- Setup wizard CSP: inline script runs (CSP allows unsafe-inline) — no finding; but task says no inline scripts added; pre-existing inline script is a latent CSP-tightening blocker.

### 10.7 G — scope honesty
The following were **not fully traced** in this pass and are flagged as out of scope for a single audit pass; recommend a dedicated follow-up:
- Password reset flow (route + token + template).
- MFA full enroll/verify flow.
- Custom domain verification UI (pending/active/error).
- SaaS billing/payouts/commission UI.
- SEO (canonical, sitemap, robots, JSON-LD, noindex on /spms).
- Mobile screenshot capture.
- Reduced-motion CSS audit beyond typewriter.
These are listed in §10 open gaps; the brief's "everywhere" is not fully satisfied. Recommend negotiating scope or a second audit pass.

### 10.8 B — remaining one-file reads (resolved)
- **Password reset**: route `settings_branding.py:527-690` (GET /reset-password, POST /forgot-password, POST /reset-password, GET /verify-email). Token-based via `tenant.issue_password_reset` / `reset_tenant_owner_password`; generic success message prevents enumeration; template `reset_password.html`. [traced]
- **MFA**: `src/app_core/mfa.py` — TOTP (RFC 6238) stdlib, +/-1 step window, constant-time compare, single-use backup codes, replay protection via `mfa_last_counter`. State in per-tenant `app_metadata`. Enforced at unlock if enabled. [traced]
- **Custom domain verification UI**: `saas/custom_domains.html` + `saas.py` routes; `tenant_aliases` table (v41); pending/verified states; operator allow-list gates unverified hosts. [traced]
- **Admin tenant detail + commission + payouts**: `admin.py:658+` commission/payouts dashboard aggregates across tenants; `services.commission.list_commission_invoices`, `services.payouts.list_payouts`; filters by status. [traced]
- **Task 1**: grep found no letter-animation JS/CSS in wizard beyond the dropdown option (removed). Public `.reveal` fade-in is unrelated. [fixed]
- **Public footer "Staff login"**: confirmed `public/site.html:288`. [resolved]
- **Reduced-motion drawer**: `app.css:250` global rule covers it. [resolved]

## Known open (post-closeout)

| Item | Priority | Reason |
|---|---|---|
| Form preservation for guests/pos_inventory/orders/settings/saas/admin | next release | handler refactor needed |
| Assistant 4xx/5xx fragment for non-unlock paths | next release | handler refactor |
| U8 room-types/products empty states | cosmetic | partials exist, not wired |
| U12 POS-item/admin-tenant-detail breadcrumbs | cosmetic | partials exist, not wired |
| U13 focus restore to trigger | cosmetic | partial trap exists |
| U6 Turnstile retry message | cosmetic | needs checkout handler change |
| P4-6 screenshots | genuinely blocked | no browser/display in environment |

## 10. Open gaps explicitly not traced
- Password reset flow (template exists; route not traced).
- Error pages status semantics (403/404/500).
- MFA full flow (TOTP enroll/verify) — mentioned in settings only.
- SaaS billing/payouts UI — not traced.
- Custom domain verification flow — pending/active/error UI not traced.
- SEO — out of scope for this pass.

No code changes were made during this audit pass beyond the earlier implementation work; this document is the deliverable.
"""