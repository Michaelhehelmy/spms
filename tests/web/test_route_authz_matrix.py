"""Route authorization matrix: every web route must be explicitly classified.

Policy vocabulary
-----------------
- ``public``: the handler has no unlock/permission gate of its own.  (The
  opt-in app-wide gate ``SPMS_REQUIRE_UNLOCK_FOR_APP=1`` in
  ``ui/web/server.py`` is an additional layer on top and is off by default.)
- ``unlock``: the handler requires a per-browser unlocked session
  (``deps.require_unlock`` / ``deps.is_unlocked`` / ``_assistant_allowed``).
- ``permission:<name>``: the handler requires an RBAC permission
  (``deps.require_permission``).
- ``unlock+permission:<name>``: ``deps.require_unlocked_form(..., permission=...)``
  enforces unlock first, then the permission.

The first test is the important one: a newly added route fails this module
until it is classified here.  The second test spot-checks anonymous access
behavior for a representative subset (GET routes without path params plus a
few param routes) against the declared policy.
"""

from __future__ import annotations

import re

# Every (method, path) served by the app, with its declared policy.
# Path templates are exactly the ones registered on the FastAPI app.
ROUTE_POLICY: dict[tuple[str, str], str] = {
    # ── Framework/system routes ──────────────────────────────────────────
    ("GET", "/docs"): "public",
    ("GET", "/docs/oauth2-redirect"): "public",
    ("GET", "/openapi.json"): "public",
    ("GET", "/redoc"): "public",
    ("GET", "/favicon.ico"): "public",
    ("GET", "/manifest.webmanifest"): "public",
    ("GET", "/health"): "public",
    ("GET", "/healthz"): "public",
    ("GET", "/readyz"): "public",
    ("GET", "/metrics"): "public",
    ("GET", "/v1/models"): "public",
    # ── Dashboard / read pages (no handler-level gate) ──────────────────
    ("GET", "/"): "public",
    ("GET", "/reservations"): "public",
    ("GET", "/reservations/groups"): "public",
    ("GET", "/reservations/groups/{gid}/folio"): "public",
    ("GET", "/reservations/{rid}"): "public",
    ("GET", "/guests"): "public",
    ("GET", "/guests/{gid}"): "public",
    ("GET", "/pos"): "public",
    ("GET", "/inventory/scan"): "public",
    ("GET", "/housekeeping"): "public",
    ("GET", "/accounting"): "public",
    ("GET", "/reports"): "public",
    ("GET", "/settings"): "unlock",
    ("GET", "/settings/custom-domains"): "unlock",
    ("GET", "/settings/custom_domains"): "unlock",
    ("GET", "/settings/domains"): "unlock",
    ("POST", "/settings/custom-domains/add"): "unlock",
    ("POST", "/settings/custom-domains/delete"): "unlock",
    ("POST", "/settings/custom-domains/register"): "unlock",
    ("POST", "/settings/custom-domains/remove"): "unlock",
    ("POST", "/settings/custom-domains/verify"): "unlock",
    ("POST", "/settings/custom_domains/add"): "unlock",
    ("POST", "/settings/custom_domains/remove"): "unlock",
    ("POST", "/settings/custom_domains/verify"): "unlock",
    ("GET", "/settings/mfa"): "unlock",
    ("GET", "/settings/rate-plans"): "unlock",
    ("GET", "/settings/vouchers"): "unlock",
    ("GET", "/settings/service-catalog"): "unlock",
    ("GET", "/settings/packages"): "unlock",
    ("GET", "/assistant"): "public",  # renders a locked page; its APIs are gated
    # ── Auth/bootstrap pages ────────────────────────────────────────────
    ("GET", "/unlock"): "public",
    ("GET", "/unlock/recovery"): "public",
    ("GET", "/setup"): "public",
    ("GET", "/recovery-codes"): "unlock",
    # ── Public storefront / tenant pages ────────────────────────────────
    ("GET", "/public"): "public",
    ("GET", "/public/rooms/{slug}"): "public",
    ("GET", "/robots.txt"): "public",
    ("GET", "/sitemap.xml"): "public",
    ("GET", "/api/public/catalog"): "public",
    ("GET", "/api/public/calendar"): "public",
    ("GET", "/api/public/availability"): "public",
    ("GET", "/public/booking/{reference}.ics"): "public",
    ("GET", "/public/booking/{reference}"): "public",
    ("GET", "/media/{key:path}"): "public",
    ("GET", "/public/catalog"): "public",
    ("GET", "/public/catalog/{product_id}"): "public",
    ("GET", "/api/public/products"): "public",
    ("GET", "/public/cart"): "public",
    ("GET", "/public/checkout"): "public",
    ("GET", "/public/order/{order_number}"): "public",
    # ── Public registration / recovery / support pages ──────────────────
    ("GET", "/register"): "public",
    ("GET", "/verify-email"): "public",
    ("GET", "/forgot-password"): "public",
    ("GET", "/reset-password"): "public",
    ("GET", "/reset-password/done"): "public",
    ("GET", "/api/saas/status"): "public",
    ("GET", "/support/report"): "public",
    # ── Public mutations (CSRF-protected; no unlock gate) ───────────────
    ("POST", "/reservations/quote"): "public",
    ("POST", "/reservations/create"): "public",
    ("POST", "/reservations/{rid}/checkin"): "public",
    ("POST", "/reservations/{rid}/checkout"): "public",
    ("POST", "/reservations/{rid}/quote-modify"): "public",
    ("POST", "/reservations/{rid}/pay"): "public",
    ("POST", "/reservations/{rid}/services/add"): "public",
    ("POST", "/reservations/{rid}/discounts/apply"): "public",
    ("POST", "/reservations/{rid}/packages/apply"): "public",
    ("POST", "/pos/cart/add"): "public",
    ("POST", "/pos/scan-add"): "public",
    ("POST", "/pos/cart/remove"): "public",
    ("POST", "/pos/cart/clear"): "public",
    ("POST", "/pos/walkin"): "public",
    ("POST", "/assistant/clear"): "public",  # clears own session data only
    ("POST", "/unlock"): "public",
    ("POST", "/unlock/recovery"): "public",
    ("POST", "/lock"): "public",
    ("POST", "/setup"): "public",
    ("POST", "/settings/data-contribution/dismiss"): "public",
    ("POST", "/settings/users/login"): "public",
    ("POST", "/settings/users/logout"): "public",
    ("POST", "/settings/updates/check"): "public",
    ("POST", "/updates/dismiss"): "public",
    ("POST", "/public/book"): "public",
    ("POST", "/public/booking/{reference}/cancel"): "public",
    ("POST", "/public/cart/add"): "public",
    ("POST", "/public/cart/update"): "public",
    ("POST", "/public/cart/remove"): "public",
    ("POST", "/public/checkout"): "public",
    ("POST", "/paymob/checkout"): "unlock",
    ("POST", "/api/paymob/webhook"): "public",
    ("POST", "/register"): "public",
    ("POST", "/forgot-password"): "public",
    ("POST", "/reset-password"): "public",
    ("POST", "/support/report/send"): "public",
    ("POST", "/support/report/delete"): "public",
    ("POST", "/support/report/clear"): "public",
    # ── Unlock-gated pages/downloads ────────────────────────────────────
    ("GET", "/orders"): "unlock",
    ("GET", "/orders/{order_id}"): "unlock",
    ("GET", "/files/{kind}/{name:path}"): "unlock",
    ("GET", "/booking-requests"): "unlock",
    ("GET", "/booking-requests/export.csv"): "unlock",
    ("GET", "/settings/printers"): "unlock",
    ("GET", "/settings/health"): "unlock",
    ("GET", "/settings/users"): "unlock",
    ("GET", "/settings/approvals"): "unlock",
    # SaaS admin scaffold: unlock-gated, and mode-gated (403 outside demo/cloud).
    ("GET", "/saas/tenants"): "unlock",
    ("GET", "/api/saas/tenants"): "unlock",
    # Platform operator console (admin host): every route requires unlock.
    ("GET", "/admin"): "unlock",
    ("GET", "/admin/tenants"): "unlock",
    ("GET", "/admin/tenants/{slug}"): "unlock",
    ("GET", "/admin/tenants/{slug}/domains"): "unlock",
    ("GET", "/admin/domains"): "unlock",
    ("GET", "/admin/payments"): "unlock",
    ("GET", "/admin/commission"): "unlock",
    # ── Unlock-gated mutations (no RBAC permission attached) ───────────
    ("POST", "/api/saas/tenants"): "unlock",
    ("POST", "/api/demo/reset"): "unlock",
    ("POST", "/reports/run"): "unlock",
    ("POST", "/reports/analytics-export"): "unlock",
    ("POST", "/settings/seed/export"): "unlock",
    ("POST", "/settings/seed/import"): "unlock",
    ("POST", "/settings/seed/export-inventory-csv"): "unlock",
    ("POST", "/updates/apply-now"): "unlock",
    # ── Assistant API (gated by _assistant_allowed = unlock by default) ─
    ("GET", "/assistant/state"): "unlock",
    ("GET", "/assistant/training/sources"): "unlock",
    ("GET", "/assistant/smart/status"): "unlock",
    ("GET", "/assistant/playbooks"): "unlock",
    ("GET", "/assistant/playbooks/{playbook_id}"): "unlock",
    ("GET", "/assistant/policy/audit"): "unlock",
    ("GET", "/assistant/models/catalog"): "unlock",
    ("GET", "/assistant/policy/effective"): "unlock",
    ("GET", "/assistant/training/datasets"): "unlock",
    ("GET", "/assistant/training/datasets/{dataset_id}"): "unlock",
    ("GET", "/assistant/models/jobs"): "unlock",
    ("GET", "/assistant/models/jobs/{job_id}"): "unlock",
    ("POST", "/assistant/writes-toggle"): "unlock",
    ("POST", "/assistant/ask"): "unlock",
    ("POST", "/assistant/feedback"): "unlock",
    ("POST", "/assistant/action/confirm"): "unlock",
    ("POST", "/assistant/action/cancel"): "unlock",
    ("POST", "/assistant/training/estimate"): "unlock",
    ("POST", "/assistant/training/start"): "unlock",
    ("POST", "/assistant/models/select"): "unlock",
    ("POST", "/assistant/models/eval"): "unlock",
    ("POST", "/assistant/models/rollback"): "unlock",
    ("POST", "/assistant/policy/validate"): "unlock",
    ("POST", "/assistant/models/upsert"): "unlock",
    ("POST", "/assistant/models/delete"): "unlock",
    ("POST", "/assistant/models/verify"): "unlock",
    ("POST", "/assistant/models/install"): "unlock",
    ("POST", "/assistant/models/pull-bundle"): "unlock",
    ("POST", "/assistant/training/build-dataset"): "unlock",
    ("POST", "/assistant/models/jobs/{job_id}/cancel"): "unlock",
    ("POST", "/assistant/models/jobs/{job_id}/fail"): "unlock",
    ("POST", "/assistant/models/finetune"): "unlock",
    ("POST", "/assistant/models/pull-bundle-job"): "unlock",
    # ── Reservation mutations: unlock + reservations.manage ────────────
    ("POST", "/reservations/groups/create"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/groups/{gid}/add"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/groups/{gid}/remove/{rid}"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/groups/{gid}/update"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/checkout-override"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/cancel"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/noshow"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/delete"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/modify"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/invoice"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/book-activity"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/services/{service_line_id}/void"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/discounts/{discount_id}/void"): "unlock+permission:reservations.manage",
    ("POST", "/reservations/{rid}/packages/{reservation_package_id}/void"): "unlock+permission:reservations.manage",
    ("POST", "/orders/{order_id}/status"): "unlock+permission:reservations.manage",
    ("POST", "/booking-requests/{reference}/confirm"): "unlock+permission:reservations.manage",
    ("POST", "/booking-requests/{reference}/reject"): "unlock+permission:reservations.manage",
    # ── Payments ────────────────────────────────────────────────────────
    ("POST", "/reservations/groups/{gid}/payment"): "unlock+permission:payments.record",
    ("POST", "/reservations/{rid}/payments/{payment_id}/void"): "unlock+permission:payments.manage",
    ("POST", "/reservations/{rid}/refund"): "unlock+permission:payments.manage",
    ("POST", "/orders/{order_id}/pay"): "unlock+permission:payments.manage",
    # ── POS / inventory ────────────────────────────────────────────────
    ("POST", "/pos/add"): "unlock+permission:pos_inventory.manage",
    ("POST", "/pos/void/{pos_id}"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/restock"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/add"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/{item_id}/edit"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/{item_id}/delete"): "unlock+permission:pos_inventory.manage",
    ("POST", "/recipes/set"): "unlock+permission:pos_inventory.manage",
    ("POST", "/recipes/clear"): "unlock+permission:pos_inventory.manage",
    ("POST", "/meals/save"): "unlock+permission:pos_inventory.manage",
    ("POST", "/meals/delete"): "unlock+permission:pos_inventory.manage",
    ("POST", "/activities/create"): "unlock+permission:pos_inventory.manage",
    ("POST", "/activities/{aid}/edit"): "unlock+permission:pos_inventory.manage",
    ("POST", "/activities/{aid}/toggle"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/batch/receive"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/label/item/{item_id}"): "unlock+permission:pos_inventory.manage",
    ("POST", "/inventory/label/batch/{batch_id}"): "unlock+permission:pos_inventory.manage",
    # ── Housekeeping ───────────────────────────────────────────────────
    ("POST", "/housekeeping/tasks/create"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/tasks/{task_id}/status"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/tasks/{task_id}/edit"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/tasks/generate"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/blocks/create"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/blocks/{block_id}/resolve"): "unlock+permission:housekeeping.manage",
    ("POST", "/housekeeping/rooms/{room_id}/status"): "unlock+permission:housekeeping.manage",
    # ── Accounting ─────────────────────────────────────────────────────
    ("POST", "/accounting/expense"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/expense/{eid}/void"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/payment"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/refund"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/shifts/open"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/shifts/{shift_id}/movement"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/shifts/{shift_id}/close"): "unlock+permission:accounting.manage",
    ("POST", "/accounting/night-audit/run"): "unlock+permission:accounting.manage",
    # ── Guests ─────────────────────────────────────────────────────────
    ("POST", "/guests/{gid}/update"): "unlock+permission:guests.manage",
    ("POST", "/guests/merge"): "unlock+permission:guests.manage",
    # ── Approvals ──────────────────────────────────────────────────────
    ("POST", "/settings/approvals/request"): "unlock+permission:approvals.manage",
    ("POST", "/settings/approvals/{approval_id}/decide"): "unlock+permission:approvals.manage",
    ("POST", "/settings/approvals/{approval_id}/execute"): "unlock+permission:approvals.manage",
    # ── Settings / admin ──────────────────────────────────────────────
    ("POST", "/settings/mfa/start"): "unlock+permission:settings.manage",
    ("POST", "/settings/mfa/confirm"): "unlock+permission:settings.manage",
    ("POST", "/settings/mfa/disable"): "unlock+permission:settings.manage",
    ("POST", "/settings/branding"): "unlock+permission:settings.manage",
    ("POST", "/settings/save"): "unlock+permission:settings.manage",
    ("POST", "/settings/backup"): "unlock+permission:settings.manage",
    ("POST", "/settings/assistant-bundle/select"): "unlock+permission:settings.manage",
    ("POST", "/settings/public-page/toggle"): "unlock+permission:settings.manage",
    ("POST", "/settings/training-share/consent"): "unlock+permission:settings.manage",
    ("POST", "/settings/training-share/upload-now"): "unlock+permission:settings.manage",
    ("POST", "/settings/demo-preset"): "unlock+permission:settings.manage",
    ("POST", "/settings/reset"): "unlock+permission:settings.manage",
    ("POST", "/settings/rate-plans/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/rate-plans/{plan_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/rate-plans/{plan_id}/delete"): "unlock+permission:settings.manage",
    ("POST", "/settings/rate-rules/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/rate-rules/{rule_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/users/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/users/{user_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/room-types/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/room-types/{type_id}/deactivate"): "unlock+permission:settings.manage",
    ("POST", "/settings/room-types/{type_id}/delete"): "unlock+permission:settings.manage",
    ("POST", "/settings/rooms/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/rooms/{room_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/rooms/{room_id}/delete"): "unlock+permission:settings.manage",
    ("POST", "/settings/rooms/{room_id}/public"): "unlock+permission:settings.manage",
    ("POST", "/settings/test-label"): "unlock+permission:settings.manage",
    ("POST", "/settings/updates/apply"): "unlock+permission:settings.manage",
    ("POST", "/settings/vouchers/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/vouchers/{voucher_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/service-catalog/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/service-catalog/{item_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/packages/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/packages/{package_id}/edit"): "unlock+permission:settings.manage",
    ("POST", "/settings/packages/{package_id}/items/add"): "unlock+permission:settings.manage",
    ("POST", "/settings/packages/items/{item_id}/delete"): "unlock+permission:settings.manage",
    ("POST", "/settings/public-media/upload"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/approve"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/reject"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/resend-verification"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/plan"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/subscription"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/suspend"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/resume"): "unlock+permission:settings.manage",
    ("POST", "/saas/tenants/{slug}/offboard"): "unlock+permission:settings.manage",
    ("POST", "/admin/tenants/{slug}/plan"): "unlock",
    ("POST", "/admin/tenants/{slug}/subscription"): "unlock",
    ("POST", "/admin/tenants/{slug}/suspend"): "unlock",
    ("POST", "/admin/tenants/{slug}/resume"): "unlock",
    ("POST", "/admin/tenants/{slug}/backup"): "unlock",
    ("POST", "/admin/commission/{invoice_id}/bill"): "unlock",
    ("POST", "/admin/payouts/request"): "unlock",
    ("POST", "/api/paymob/webhook/payout"): "public",
    ("POST", "/admin/tenants/{slug}/approve"): "unlock",
    ("POST", "/admin/tenants/{slug}/reject"): "unlock",
    ("POST", "/admin/tenants/{slug}/domains"): "unlock",
    ("POST", "/admin/tenants/{slug}/domains/{hostname}/verify"): "unlock",
    ("POST", "/admin/tenants/{slug}/domains/{hostname}/provision"): "unlock",
    ("POST", "/admin/tenants/{slug}/domains/{hostname}/remove"): "unlock",
    ("GET", "/settings/subscription"): "unlock",
    ("POST", "/settings/subscription"): "unlock+permission:settings.manage",
    ("POST", "/settings/subscription/billing-email"): "unlock+permission:settings.manage",
    ("POST", "/settings/subscription/plan"): "unlock+permission:settings.manage",
    ("POST", "/settings/subscription/upgrade"): "unlock+permission:settings.manage",
    ("POST", "/verify-email"): "public",
    ("GET", "/settings/payouts"): "unlock",
    ("POST", "/settings/payouts"): "unlock+permission:settings.manage",
    ("GET", "/settings/high-risk"): "unlock",
    ("POST", "/settings/high-risk/change-admin-email"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/delete-tenant"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/delete-admin-user"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/rotate-api-key"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/change-subscription-plan"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/delete-all-data"): "unlock+permission:settings.manage",
    ("POST", "/settings/high-risk/change-password"): "unlock+permission:settings.manage",
    ("POST", "/settings/test-print"): "unlock+permission:settings.manage",
    ("POST", "/settings/export-settings-json"): "unlock",
    ("POST", "/settings/import-settings-json"): "unlock",
}


# ── Inventory helpers ────────────────────────────────────────────────────
def _iter_routes(routes):
    """Yield (route, path_format) recursively, unwrapping lazy included routers.

    FastAPI >= 0.165 keeps ``include_router`` results as ``_IncludedRouter``
    wrappers whose children are only visible via ``effective_route_contexts``;
    older versions expose flat ``APIRoute`` objects directly.
    """
    for route in routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            for ctx in contexts():
                yield getattr(ctx, "original_route", None), getattr(ctx, "path_format", None)
        else:
            yield route, None


# Sentinels guard against a silently collapsed inventory (e.g. a FastAPI
# change hiding included routers again): the matrix would otherwise pass
# trivially while covering almost nothing.
_INVENTORY_SENTINELS = [
    ("GET", "/"),
    ("GET", "/files/{kind}/{name:path}"),
    ("POST", "/reservations/create"),
    ("POST", "/pos/cart/add"),
    ("POST", "/settings/save"),
    ("GET", "/public"),
]


def full_route_inventory(route_inventory, web_app) -> list[tuple[str, str]]:
    """Complete (method, path) inventory: fixture entries + unwrapped routers."""
    found = set(route_inventory)
    for route, path_format in _iter_routes(web_app.routes):
        path = str(getattr(route, "path", "") or path_format or "")
        if not path.startswith("/"):
            continue
        for method in sorted(getattr(route, "methods", None) or []):
            if method in ("HEAD", "OPTIONS"):
                continue
            found.add((method, path))
    missing = [key for key in _INVENTORY_SENTINELS if key not in found]
    assert not missing, f"route inventory is incomplete (included routers not expanded): {missing}"
    return sorted(found)


def concrete_path(path: str) -> str:
    """Fill path params with values valid for both int and str converters."""
    values = {"kind": "export", "name": "x.txt"}
    return re.sub(
        r"\{([^}:]+)(?::[^}]+)?\}",
        lambda m: values.get(m.group(1), "1"),
        path,
    )


# ── Tests ────────────────────────────────────────────────────────────────
def test_every_route_is_classified(route_inventory, web_app):
    inventory = full_route_inventory(route_inventory, web_app)
    missing = [f"{method} {path}" for method, path in inventory if (method, path) not in ROUTE_POLICY]
    assert not missing, (
        "Unclassified web route(s). Add each to ROUTE_POLICY in "
        "tests/web/test_route_authz_matrix.py with its real policy "
        "(public / unlock / permission:<name> / unlock+permission:<name>):\n  "
        + "\n  ".join(missing)
    )


def test_policy_vocabulary_is_valid():
    for key, policy in ROUTE_POLICY.items():
        assert policy in {"public", "unlock"} or policy.startswith(
            ("permission:", "unlock+permission:")
        ), f"{key}: invalid policy {policy!r}"
        if policy.startswith(("permission:", "unlock+permission:")):
            assert policy.split(":", 1)[1].strip(), f"{key}: empty permission name"


# Routes deliberately not exercised in the anonymous subset (documented, not silent).
ANON_SUBSET_EXCLUDE: dict[tuple[str, str], str] = {
    ("GET", "/register"): (
        "tenant registration is env-gated (tenant_registration_enabled); default "
        "deployment returns 404 for a disabled feature, which says nothing about authz"
    ),
}

# A few path-param GETs included on purpose (public redirect vs unlock gate).
ANON_PARAM_ROUTES: list[tuple[str, str]] = [
    ("GET", "/guests/{gid}"),
    ("GET", "/reservations/{rid}"),
    ("GET", "/orders/{order_id}"),
    ("GET", "/files/{kind}/{name:path}"),
    ("GET", "/assistant/models/jobs/{job_id}"),
]


def _gate_matches(response) -> bool:
    """True when the response is an auth gate: /unlock redirect, 401 or 403 JSON."""
    status = response.status_code
    if status in (401, 403):
        return True
    if 300 <= status < 400:
        return "/unlock" in str(response.headers.get("location") or "")
    return False


def test_anonymous_get_access_matches_policy(client, route_inventory, web_app, monkeypatch):
    # The app-wide single-password gate is opt-in; this matrix asserts the
    # handler-level policy, so make sure an ambient env var cannot mask it.
    monkeypatch.delenv("SPMS_REQUIRE_UNLOCK_FOR_APP", raising=False)
    from app_core import services

    # Public pages are opt-in too; enable them so public GETs exercise their
    # real (non-404) path in this isolated DB.
    services.set_setting("public_page_enabled", "true")

    inventory = full_route_inventory(route_inventory, web_app)
    targets = [(m, p) for m, p in inventory if m == "GET" and "{" not in p]
    targets += ANON_PARAM_ROUTES
    targets = sorted(set(targets))

    failures: list[str] = []
    for method, path in targets:
        if (method, path) in ANON_SUBSET_EXCLUDE:
            continue
        policy = ROUTE_POLICY[(method, path)]
        url = concrete_path(path)
        response = client.request(method, url)
        status = response.status_code
        if policy == "public":
            location = str(response.headers.get("location") or "")
            # 400 is acceptable for public endpoints rejecting missing query
            # data (e.g. /api/public/calendar?month=); a redirect to /unlock is not.
            if 300 <= status < 400 and "/unlock" in location:
                failures.append(f"{method} {url} [{policy}] unexpectedly gated -> {status} {location}")
            elif not (status < 400 or status == 400):
                failures.append(f"{method} {url} [{policy}] expected <400/400, got {status}")
        else:
            if not _gate_matches(response):
                failures.append(
                    f"{method} {url} [{policy}] expected unlock gate, got {status} "
                    f"location={response.headers.get('location')!r}"
                )
    assert not failures, "Anonymous access does not match ROUTE_POLICY:\n  " + "\n  ".join(failures)
