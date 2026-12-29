# Security notes

## CSP strategy
Option C: public surfaces (/ and /public/*) are not shared-cached (private, no-store) because they
carry a per-request CSP nonce; shared caching a nonce-bearing page would ship a stale nonce and
break inline scripts. /spms/*, /admin/*, checkout, unlock remain private no-store as before.
Trade-off: / loses edge caching (SEO/lightness cost accepted).

## Unlock TTL
Fixed TTL (Option B): unlock expires N minutes after the last password entry,
regardless of activity. The expiry time is shown in the nav footer ("Unlocked until HH:MM").

## High-risk actions (re-prompt even when unlocked)
change_admin_email, delete_tenant, change_payout_account, delete_admin_user,
rotate_api_key, change_subscription_plan, delete_all_data, seed_import_overwrite

Status: 2 of 8 wired (change_payout_account via payouts_update; seed_import_overwrite
via seed/import). 6 pending — no dedicated web route with a password form exists for:
change_admin_email, delete_tenant, delete_admin_user, rotate_api_key,
change_subscription_plan, delete_all_data. These are admin-console operations gated
by require_unlock; high-risk re-prompt not yet implemented for them.
Changing admin email, deleting a tenant, changing payout account, deleting/disabling another admin user,
rotating API keys, changing subscription plan, deleting all data / backup restore, seed import overwrite.

These actions must not accept the `__session__` unlock sentinel; they require the super password explicitly.

## Env flags
- `TENANT_REQUIRE_EMAIL_VERIFICATION`: when true, registration creates a pending_verification tenant
  and requires email verification before access. Production must set this to true.
- Demo mode: caps unlock TTL at 30 minutes; other effects: (none additional documented).
"""