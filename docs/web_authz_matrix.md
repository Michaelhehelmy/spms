# Web Authz/CSRF Matrix (`ui/web`)

Scope: authorization behavior of `ui/web/server.py`, `ui/web/deps.py`, `ui/web/routes/*.py`, and `ui/web/templates/**`.

## Accepted policy decision (RISK-1)
- **Decision:** For trusted/local/LAN/VPN or HTTPS-reverse-proxy deployments, selected **operational front-desk mutations may remain CSRF-only** (no web unlock gate at route layer) to preserve usability, while **sensitive/admin/financial/destructive mutations remain unlock-gated** and service-level proofs/checks remain enforced where required.
- **Compensating controls (required):** strong persistent `PM_WEB_SECRET_KEY`, secure cookies over HTTPS, `--workers 1`, least-privilege host/service permissions, trusted network exposure only (no public plain HTTP), firewall/reverse-proxy/VPN, per-browser timed unlock for sensitive ops, rate limiting, physical/device controls, and regular verified backups/restore drills.
- **Scope examples:** CSRF-only operational flows include reservation create/check-in/standard checkout/payment recording, POS cart/walk-in operations, and support-report file actions (service rules/transactions still apply). Unlock-gated flows include overrides, voids, refunds, cancels/no-shows/deletes/modifies, accounting/reporting/admin exports, settings/seed/demo/reset/rate-plan/room/branding/backup/label/update actions, protected downloads, and other sensitive mutations documented below. Any deployment with weaker trust boundaries or stricter role separation should tighten unlock/proof gating and revalidate parity/tests.

## Enforcement model

### CSRF
- **Active enforcement is centralized in server middleware** (`ui/web/server.py`) for all state-changing methods (`POST/PUT/PATCH/DELETE`) except `/health`, `/healthz`, and `/mcp*` (MCP authenticates with its own bearer token).
  - `application/json` or requests with an `x-csrf-token` header: header token is verified.
  - Form submissions (`application/x-www-form-urlencoded`, `multipart/form-data`, or empty content-type): form field `csrf` is verified.
  - Any other content type requires a header token (never skipped).
- Form bodies are cached on `request.state.cached_form` by middleware so route handlers can safely read them again via `deps.get_form(request)`.
- `deps.require_csrf_form(request)` and `deps.require_unlocked_form(request)` are helper utilities for cached-form access/explicit verification and unlock gating in handlers; they are not separate active CSRF enforcement paths and do not replace centralized middleware enforcement.
- **Template guarantee:** all mutating HTML forms in `ui/web/templates/**` include a hidden `csrf` token. CSRF is never optional on state-changing requests.

### Session/cookie hardening
- Signed cookie session (`pm_session`, `itsdangerous.URLSafeSerializer`) with `HttpOnly=True`, `SameSite=Lax`, `path=/`, and `max_age` aligned to the configured session timeout window (+grace). Server-side unlock expiry remains authoritative on every request.
- **`PM_WEB_COOKIE_SECURE`**: set to `1`/`true`/`yes`/`on` to enable the `Secure` cookie flag for HTTPS deployments (`deps.cookie_secure_enabled()`).
- **Secret requirements/warnings**:
  - `PM_WEB_SECRET_KEY` is required for non-local deployment (non-loopback host hint) unless `PM_WEB_ALLOW_INSECURE_DEV=1` is explicitly set (local/dev override only).
  - If unset in local/dev fallback, a loud warning is emitted and an insecure development secret is used.
  - If set but short (<32 chars), a warning is emitted recommending a strong random production secret.

### Per-browser web unlock and expiry
- Web authorization uses **per-browser signed-session unlock state** (`web_unlock_last` timestamp) with timeout/expiry; it does **not** rely on process-global `services._session` for authorization decisions.
- Timeout is sliding (touched on middleware for unlocked requests) using `services.get_setting("session_timeout_minutes")`, falling back to the legacy `session_timeout_min` key (minimum 1 minute). Expired sessions are treated as locked.
- `deps.is_unlocked(request)` / `deps.require_unlock(request)` gate protected/sensitive actions (redirect to `/unlock?next=...` when locked).
- `deps.unlock()` verifies the super password, records unlock time, clears unlock auth-failure counters, and performs best-effort in-process backend session alignment for legacy single-worker internals only (compatibility). `deps.lock()` clears browser unlock state and best-effort locks backend session.

### App-wide and conditional gates
- **`SPMS_REQUIRE_UNLOCK_FOR_APP=1`** turns on the single-password app gate: every app page redirects to `/unlock` until unlocked (public paths exempt).
- `deps.require_unlock_if_auth_enforced(request)` gates legacy-public mutations (e.g. `POST /pos/scan-add`) only when the app-wide gate is on or `mode != local`; on a plain local install it is a no-op.
- **`GET /metrics`** is token-protected when `SPMS_METRICS_TOKEN` is set (Bearer or `x-metrics-token`); otherwise it requires an unlocked/privileged session whenever auth is enforced (app-wide gate or non-local mode), and stays public on a plain local install.

### RBAC/permission layer
- `deps.require_unlocked_form(request, permission=...)` enforces unlock and then `deps.require_permission(...)` for routes migrated to RBAC.
- Permission checks run in hybrid/strict auth modes; legacy mode keeps unlocked-session compatibility (`deps.has_permission` defaults), so the permission column below documents intent plus current enforcement.

### Brute-force / rate-limit safeguards (lightweight, in-process)
- Best-effort in-process attempt limiting for auth-sensitive endpoints (appropriate for `--workers 1` single-worker MVP; not distributed/persistent):
  - `POST /unlock`: limited (per client IP) with 429-style user feedback via flash+redirect.
  - `POST /unlock/recovery`: stricter limit/window; failed recovery attempts recorded; counter cleared on successful recovery.
- Successful unlock clears unlock failure counters. Sensitive admin actions remain CSRF-protected and unlock-gated; service-level password checks still apply where required.

### Service password/proof handling (no weakening)
- Routes that invoke `app_core.services` APIs requiring super-password proof must pass explicit password/proof supplied in the form where applicable; web unlock alone must not bypass service-level password checks.
- `deps.service_password(request, form, allow_session_sentinel=True)` centralizes resolution:
  - Prefers an explicit `form.password` value (never weakened/overridden).
  - Only when the browser is unlocked, no explicit password is provided, **and** the target service explicitly supports the `"__session__"` sentinel, it performs best-effort backend-session sync and passes `"__session__"` for single-worker compatibility.
  - Otherwise returns the provided value (possibly empty) so the service enforces its own requirements. A client-submitted `"__session__"` is always stripped.
- Sensitive/admin mutating forms were hardened to include explicit `password` (and any required confirmation) inputs where services/workflows require or may require proof. Unlock gates access, but required service proofs remain enforced by the backend.
- `deps.sync_backend_session_if_possible()` is a best-effort compatibility bridge for legacy single-worker internals and is **not** used for web authorization decisions.

### File download/upload/response handling
- `GET /files/{kind}/{name}`: requires unlock; confined access via `deps.safe_download_path` (`kind` allowlist `export|invoice`, rejects traversal/separators/NUL, resolves within approved base dir, requires existing regular file). Responses include `X-Content-Type-Options: nosniff` and attachment disposition.
- Seed config import (`POST /settings/seed/import`, unlock-gated): web-layer validation for uploaded filename extension (`.json`), allowed content-types, max size (5 MB), temp-file handling, and explicit confirmation+password passed to service. Service-layer semantics remain authoritative: a fresh DB is fully replaced, while a DB with operational data is merged safely (settings applied, catalog upserted, nothing deleted).

## Mutating route audit

All rows are CSRF-protected by middleware unless stated otherwise. "Unlock" means a route-level unlock/permission check (or an equivalent documented gate); "service proof" means a password/proof passed to `app_core.services`/`app_core.commands`.

| Route group/module | Mutations | CSRF | Unlock | Sensitivity / proof-form / service-proof notes |
|---|---|---|---|---|
| `accounting.py` | `POST /accounting/expense`, `/expense/{eid}/void`, `/payment`, `/refund`, `/shifts/open`, `/shifts/{shift_id}/movement`, `/shifts/{shift_id}/close`, `/night-audit/run` | Yes | Yes (`accounting.manage`) | Financial/admin operations. `void`/`refund` pass `deps.service_password(...)`; expense/payment/shift/night-audit rely on unlock+CSRF plus backend validation. |
| `assistant.py` (chat) | `POST /assistant/writes-toggle`, `/assistant/ask`, `/assistant/feedback`, `/assistant/action/confirm`, `/assistant/action/cancel` | Yes | Conditional: assistant access gate (`assistant_require_unlock`, default on); no separate `require_unlock` | `writes-toggle` flips `assistant_writes_enabled` (proposal-only). `confirm` passes server-derived proofs (`confirmed`, `unlock`, optional password) to `execute_pending_action`, which re-validates, re-evaluates policy, and executes idempotently; `cancel` clears the pending action. |
| `assistant.py` (training/models/policy) | `POST /assistant/training/*`, `/assistant/models/*`, `/assistant/policy/validate` | Yes (middleware; some handlers also verify explicitly) | Yes — middleware requires unlock + `settings.manage` for `/assistant/training*`, `/assistant/models*`, `/assistant/smart*`, `/assistant/eval*`, `/assistant/bundles*`, `/assistant/policy*` (in addition to the assistant access gate) | Mutates training datasets and model configuration. |
| `assistant.py` (history) | `POST /assistant/clear` | Yes | No (CSRF-only) | Clears chat history, pending action, and session memory; non-destructive to business data. |
| `dashboard.py` | none | n/a | n/a | Read-only. |
| `files.py` | none (downloads) | n/a | Yes (`GET /files/{kind}/{name}`) | Protected downloads confined to export/invoice dirs with traversal/symlink-escape prevention and nosniff headers. |
| `guests.py` | `POST /guests/{gid}/update` | Yes | Yes (`guests.manage`) | Sensitive profile modification. Explicit super-password field; route passes `deps.service_password(request, form)` to `services.update_guest`. |
| `housekeeping.py` | `POST /housekeeping/tasks/create`, `/tasks/{task_id}/status`, `/tasks/{task_id}/edit`, `/tasks/generate`, `/blocks/create`, `/blocks/{block_id}/resolve` | Yes | Yes (`housekeeping.manage`) | Operational admin mutations; no service password is passed. |
| `orders.py` | `POST /orders/{order_id}/status`, `/orders/{order_id}/pay` | Yes | Yes (`reservations.manage` / `payments.manage`) | Staff order lifecycle and manual payment recording; `GET /orders*` also requires unlock. |
| `pos_inventory.py` (cart/walk-in) | `POST /pos/cart/add`, `/pos/cart/remove`, `/pos/cart/clear`, `/pos/walkin` | Yes | No (CSRF-only, operational front-desk) | Session cart and atomic walk-in checkout. `walkin` passes `unlocked=` into the canonical `ActionContext` but does not gate on unlock; service rules/transactions still apply. |
| `pos_inventory.py` (`/pos/scan-add`) | `POST /pos/scan-add` | Yes (`x-csrf-token`) | Conditional (`deps.require_unlock_if_auth_enforced`) | Scanner writes to a reservation folio; enforced only when the app-wide gate is on or `mode != local` (401 `unlock_required` otherwise). |
| `pos_inventory.py` (admin/inventory) | `POST /pos/add`, `/pos/void/{pos_id}`, `/inventory/restock`, `/inventory/add`, `/recipes/set`, `/recipes/clear`, `/meals/save`, `/meals/delete`, `/activities/create`, `/activities/{aid}/toggle`, `/inventory/batch/receive`, `/inventory/label/item/{item_id}`, `/inventory/label/batch/{batch_id}` | Yes | Yes (`pos_inventory.manage`) | Admin/financial/inventory-sensitive mutations. Routes pass explicit proofs to password-gated service calls where required (`void_pos_item`, `add_inventory_item`, recipes/meals, etc.); `restock` and `batch/receive` allow the `"__session__"` sentinel only when unlocked, supported, and no explicit password was provided. `activities/{aid}/toggle` is unlock-gated without a service password. |
| `public_pages.py` (public booking/storefront) | `POST /public/book`, `/public/booking/{reference}/cancel`, `/public/cart/add`, `/public/cart/update`, `/public/cart/remove`, `/public/checkout` | Yes | No (public, unauthenticated by design) | Customer-facing booking and storefront flows. CSRF is still enforced by middleware; rate limiting/Turnstile apply where configured. |
| `public_pages.py` (manager media/booking requests) | `POST /settings/public-media/upload`; `POST /booking-requests/{reference}/confirm`, `/reject` | Yes | Yes (`settings.manage`; `reservations.manage` for booking requests) | Media upload is unlock-gated; booking-request decisions pass `deps.service_password(..., allow_session_sentinel=True)`. |
| `reports_analytics.py` | `POST /reports/run`, `/reports/analytics-export` | Yes | Yes (`require_unlock`, no permission argument) | Sensitive reporting/data-export operations. |
| `reservations.py` (operational front desk) | `POST /reservations/quote`, `/reservations/create`, `/{rid}/checkin`, `/{rid}/checkout`, `/{rid}/quote-modify`, `/{rid}/pay` | Yes | No (CSRF-only, operational front-desk) | Standard front-desk flows; `create`/`pay` go through `execute_action` with `ActionContext(unlocked=..., confirmed=True)`. Standard checkout separately blocks override cases per backend rules. |
| `reservations.py` (groups) | `POST /reservations/groups/create`, `/groups/{gid}/add`, `/groups/{gid}/remove/{rid}`, `/groups/{gid}/update`; `/groups/{gid}/payment` | Yes | Yes (`reservations.manage`; `payments.record` for payment) | Group folio coordination; payment executes `record_payment` through the canonical command layer. |
| `reservations.py` (destructive/financial) | `POST /reservations/{rid}/checkout-override`, `/{rid}/cancel`, `/{rid}/noshow`, `/{rid}/delete`, `/{rid}/modify`, `/{rid}/refund`, `/{rid}/payments/{payment_id}/void`, `/{rid}/invoice`, `/{rid}/book-activity` | Yes | Yes (`reservations.manage`; `payments.manage` for refund/payment void) | Destructive/financial/admin-sensitive actions. Routes pass explicit proofs where collected/required (`checkout_reservation` override, `record_refund`, `cancel_reservation`/`mark_no_show` when payments exist). Invoice/activity booking are unlock-gated without a service password. |
| `reservations.py` (folio services/discounts/packages) | `POST /reservations/{rid}/services/add`, `/{rid}/services/{service_line_id}/void`, `/{rid}/discounts/apply`, `/{rid}/discounts/{discount_id}/void`, `/{rid}/packages/apply`, `/{rid}/packages/{reservation_package_id}/void` | Yes | Yes (`reservations.manage`, via `_require_folio_unlock` redirecting to the folio) | Adds are unlock-gated; voids pass `deps.service_password(...)`. |
| `saas.py` (public auth) | `POST /register`, `/forgot-password`, `/reset-password` | Yes | No (public) | Tenant registration and password recovery; rate-limited/validated by service logic. |
| `saas.py` (admin) | `POST /api/saas/tenants`, `/saas/tenants/{slug}/approve`, `/reject`, `/resend-verification`, `/plan`, `/api/demo/reset` | Yes | Yes (`require_unlock`; `/api/saas/*` mutations and `GET /saas/tenants` also require demo/cloud mode) | Admin/tenant-management operations; `/saas/tenants/{slug}/*` use `require_unlocked_form(permission="settings.manage")`. |
| `settings_branding.py` (auth/session) | `POST /unlock`, `/unlock/recovery`, `/lock` | Yes | No (auth/session flows) | Session bootstrap/recovery/lock; CSRF-protected, rate-limited (in-process) for unlock/recovery, validated by auth/service logic. |
| `settings_branding.py` (setup/bootstrap) | `POST /setup` | Yes | No (first-run bootstrap) | Initial branding/setup mutation via `services.apply_branding_settings(...)` in the guarded first-run flow. |
| `settings_branding.py` (MFA) | `POST /settings/mfa/start`, `/settings/mfa/confirm`, `/settings/mfa/disable` | Yes | Yes (`settings.manage`) | MFA enrollment/disable for the current session. |
| `settings_branding.py` (admin/settings) | `POST /settings/branding`, `/settings/save`, `/settings/backup`, `/settings/assistant-bundle/select`, `/settings/training-share/consent`, `/settings/training-share/upload-now`, `/settings/demo-preset`, `/settings/reset`, `/settings/rate-plans/add`, `/settings/rate-plans/{plan_id}/edit`, `/settings/rate-plans/{plan_id}/delete`, `/settings/rate-rules/add`, `/settings/rate-rules/{rule_id}/edit`, `/settings/rooms/add`, `/settings/rooms/{room_id}/delete`, `/settings/rooms/{room_id}/public`, `/settings/test-label`, `/settings/updates/apply` | Yes | Yes (`settings.manage`) | Admin/destructive/config/data-management actions. Routes pass `deps.service_password(...)` for password-gated service calls (`save_settings`, demo preset/reset, rate-plan CRUD, room public toggle, etc.). Branding/backup/rooms/test-label/updates apply are unlock-gated without a service password. |
| `settings_branding.py` (data & misc) | `POST /settings/data-contribution/dismiss`, `/settings/updates/check`, `/updates/dismiss`; `POST /settings/seed/export`, `/settings/seed/import`, `/settings/seed/export-inventory-csv`, `/updates/apply-now` | Yes | Mixed: CSRF-only for dismiss/update-check; unlock for seed export/import/CSV and `updates/apply-now` | Seed import passes `deps.service_password(...)` plus explicit confirmation; exports are unlock-gated because they can contain business data. |
| `settings_branding.py` (user identity) | `POST /settings/users/login`, `/settings/users/logout` | Yes (explicit `require_csrf_form`) | No (identity flow) | Login establishes the optional local web identity; logout clears it. Not an unlock substitute. |
| `settings_branding.py` (vouchers/service catalog/packages/approvals) | `POST /settings/vouchers/add`, `/{voucher_id}/edit`; `/settings/service-catalog/add`, `/{item_id}/edit`; `/settings/packages/add`, `/{package_id}/edit`, `/items/add`, `/packages/items/{item_id}/delete`; `/settings/approvals/request`, `/{approval_id}/decide`, `/{approval_id}/execute` | Yes | Yes (`settings.manage`; `approvals.manage` for approvals) | Master-data changes; service-catalog/package mutations pass `deps.service_password(...)` where the service requires it. Approvals are the admin approval workflow. |
| `support.py` | `POST /support/report/send`, `/support/report/delete`, `/support/report/clear` | Yes | No (CSRF-only) | Local diagnostic-report file operations (plus optional upload with Turnstile/entitlement checks); no business-data mutation. |

## Gated GET routes (read-only)

| Route | Gate |
|---|---|
| `GET /settings`, `/settings/health`, `/settings/users`, `/settings/approvals` | Unlock (`deps.require_unlock`) |
| `GET /settings/printers` | Unlock (JSON 403 when locked) |
| `GET /files/{kind}/{name}` | Unlock + confined export/invoice path |
| `GET /orders`, `/orders/{order_id}` | Unlock (redirect to `/unlock?next=...`) |
| `GET /booking-requests`, `/booking-requests/export.csv` | Unlock (redirect to `/unlock?next=...`) |
| `GET /metrics` (`server.py`) | `SPMS_METRICS_TOKEN` bearer/`x-metrics-token` if set; otherwise unlock when auth is enforced; public on a plain local install |
| `GET /assistant/state` | Assistant access gate (`assistant_require_unlock`, default on); `GET /assistant` renders a locked state rather than redirecting |
| `GET /assistant/training*`, `/assistant/models*`, `/assistant/smart*`, `/assistant/eval*`, `/assistant/bundles*`, `/assistant/policy*` | Middleware unlock + `settings.manage` (strict RBAC) |
| `GET /settings/rate-plans`, `/settings/vouchers`, `/settings/service-catalog`, `/settings/packages`, `/settings/mfa`, `/recovery-codes` | Middleware unlock + `settings.manage` (strict RBAC); HTML redirects to `/unlock`, JSON gets 403 |

## Public / unauthenticated routes

- Health/readiness probes: `GET /health`, `/healthz`, `/readyz`; static assets and `/favicon.ico`.
- Bootstrap/auth pages: `/unlock`, `/unlock/recovery`, `/setup`. `/recovery-codes` is unlock-gated and shows a one-time session payload.
- SaaS auth: `/register`, `/verify-email`, `/forgot-password`, `/reset-password`, `/reset-password/done`, `GET /api/saas/status`.
- Public booking/storefront (`public_pages.py`): `/public`, `/public/rooms/{slug}`, `/robots.txt`, `/sitemap.xml`, `/api/public/catalog`, `/api/public/calendar`, `/api/public/availability`, `POST /public/book`, `/public/booking/{reference}` (`.ics`, cancel), `/media/{key}`, `/public/catalog*`, `/api/public/products`, `/public/cart*`, `GET/POST /public/checkout`, `/public/order/{order_number}`.
- `GET /metrics` on a plain local install (see above).

## Residual limitations
- Accepted RISK-1: operational front-desk mutations listed above may be CSRF-only by route policy; this relies on trusted deployment, network controls, and service-layer validation/transactions. Reassess for shared/untrusted environments.
- Assistant training/model/policy admin endpoints require unlock + `settings.manage` at the middleware layer (in addition to the assistant access gate and CSRF).
- Support-report file actions (`send`/`delete`/`clear`) are CSRF-only; the upload path adds Turnstile/entitlement checks when configured.
- Public booking/storefront writes are unauthenticated by design; CSRF is still enforced, and rate limiting/Turnstile are configuration-dependent.
- Settings GET pages (rate plans, vouchers, service catalog, packages, MFA, recovery codes) require unlock at the middleware layer.
- Signed cookie sessions store state client-side; server enforces unlock expiry per request. Model remains aligned with the single-worker localhost MVP (`--workers 1`). In-process rate limiting is per-process and not shared across workers/instances.
- Middleware parses/caches unsafe form bodies for centralized CSRF enforcement; handlers must reuse cached forms to avoid double-consume.
- Unlock-helper style may vary (`require_unlocked_form` vs `require_unlock` + `get_form` vs `_require_folio_unlock`) in handlers; CSRF remains centrally enforced and unlock checks must be present for gated routes. Normalize incrementally if desired.
- Service-password sentinel fallback (`"__session__"`) is used only for explicitly supported service paths (e.g. inventory restock/batch receive as wired) and only when unlocked with no explicit password provided. Other password-gated service APIs require explicit proofs; where backend APIs accept no password parameter, unlock+CSRF gating is the web-layer control and explicit proof fields may be accepted but not consumed.
- Some sensitive routes collect/pass proof values while the underlying service API may enforce policy/state without password verification (or accept no password parameter). Treat unlock+CSRF as the web control in those cases and keep UI/docs accurate; tighten service enforcement only with explicit policy decision and tests.
- Not all legacy minor admin forms were exhaustively redesigned for UX, but hardening focused on CSRF/unlock/proof routing and adding explicit proof inputs for sensitive flows.
- Invoice/receipt/report text generation and deep portfolio assembly live in `app_core.services` (out of this document's scope); web routes/templates render/download generated artifacts and present available traceability with safe handling of missing data.
