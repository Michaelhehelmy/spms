# Security notes

## CSP strategy
Option C: public surfaces (/ and /public/*) are not shared-cached (private, no-store) because they
carry a per-request CSP nonce; shared caching a nonce-bearing page would ship a stale nonce and
break inline scripts. /spms/*, /admin/*, checkout, unlock remain private no-store as before.
Trade-off: / loses edge caching (SEO/lightness cost accepted).

## Unlock gate (`SPMS_REQUIRE_UNLOCK_FOR_APP`)
The single-password gate is surface-aware: middleware classifies every
request once via `determine_surface()` (`public` / `app` / `admin` / `apex` /
`unknown`, stored on `request.state.surface`) and the gate applies only to
the app surface. The public surface — storefront at `/` on public-enabled
slug hosts, root-served public paths (`/catalog`, ...), `/public/*`, and the
verified custom-domain apex — is never gated, regardless of lock state.
This replaced the old path-only exemption list, which predated the
`/public` → `/` surface move and locked visitors out of the public root.
Non-public paths keep their explicit exemptions in `_app_unlock_exempt()`
(`/unlock`, setup, registration/recovery flows, `/static/*`, health,
`/assistant/state`, metrics/MCP/Paymob when configured). Admin host
behavior is unchanged (Cloudflare Access at the edge plus admin gating);
apex registration paths stay reachable.

## Unlock TTL
Sliding TTL: unlock expires N minutes after the last authenticated activity
(`web_unlock_last` is touched on non-polling requests; `/assistant/state`
polling does not slide it). The expiry time is shown in the nav footer
("Unlocked until HH:MM"). Demo mode caps the configured timeout at 30 minutes.

## High-risk actions (re-prompt even when unlocked)
change_admin_email, delete_tenant, change_payout_account, delete_admin_user,
rotate_api_key, change_subscription_plan, delete_all_data, seed_import_overwrite

Status: all 8 wired. change_payout_account (POST /settings/payouts) and
seed_import_overwrite (POST /settings/seed/import) require an explicit super
password; the other six have dedicated password-form routes under
/settings/high-risk/* (change-admin-email, delete-tenant, delete-admin-user,
rotate-api-key, change-subscription-plan, delete-all-data), all enforced via
deps.require_high_risk_password (the __session__ sentinel is rejected).
Changing admin email, deleting a tenant, changing payout account, deleting/disabling another admin user,
rotating API keys, changing subscription plan, deleting all data / backup restore, seed import overwrite.

These actions must not accept the `__session__` unlock sentinel; they require the super password explicitly.

## Env flags
- `TENANT_REQUIRE_EMAIL_VERIFICATION`: when true, registration creates a pending_verification tenant
  and requires email verification before access. Production must set this to true.
- Demo mode: caps unlock TTL at 30 minutes; other effects: (none additional documented).
"""