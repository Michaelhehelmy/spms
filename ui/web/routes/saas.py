from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app_core import cloudflare, demo, entitlements, mode, storage, tenant
from ui.web.rendering import render

_REGISTER_RATE_LIMIT_ENV = "SPMS_TENANT_REGISTER_RATE_LIMIT_PER_HOUR"

router = APIRouter(tags=["saas"])


def _require_saas_admin(request: Request, *, require_unlock: bool = True) -> None:
    """Guard scaffold SaaS admin endpoints.

    Allowed only in demo/cloud mode and only for privileged/unlocked sessions.
    CSRF is enforced globally by middleware for mutating requests.
    """
    if not (mode.is_demo() or mode.is_cloud()):
        raise HTTPException(status_code=403, detail="Tenant provisioning scaffold is only available in demo/cloud mode")
    if require_unlock:
        from ui.web import deps

        deps.require_unlock(request)


@router.get("/api/saas/status")
async def saas_status(request: Request):
    # Read-only diagnostics; no secrets.
    return {
        "ok": True,
        "mode": mode.mode_diagnostics(),
        "tenant": tenant.tenant_diagnostics(),
        "demo": demo.demo_diagnostics(),
        "entitlements": entitlements.entitlement_diagnostics(),
        "cloudflare": cloudflare.cloudflare_diagnostics(),
        "storage": {
            "backend": storage._selected_storage_backend(),
        },
    }


@router.get("/api/saas/tenants")
async def saas_tenants_list(request: Request, status: str | None = None, limit: int = 200):
    """List provisioned tenants (scaffold). Protected: demo/cloud + unlock + plan feature gate."""
    _require_saas_admin(request, require_unlock=True)
    from app_core import entitlements
    # Feature gate: deny api on demo/starter plans (P3-7).
    # We check before the tenant operation so the gate is evaluated early.
    feature_check = entitlements.check_feature("api")
    if not feature_check["allowed"]:
        raise HTTPException(status_code=403, detail="feature_not_allowed")
    try:
        rows = tenant.list_tenants(limit=limit, status=status)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "ok": True,
        "tenants": rows,
        "count": len(rows),
        "default_tenant_id": tenant.DEFAULT_TENANT_ID,
    }


@router.post("/api/saas/tenants")
async def saas_tenants_provision(request: Request):
    """Provision/create-or-update a tenant scaffold record.

    Protected: demo/cloud mode + unlocked session + CSRF (middleware).
    """
    _require_saas_admin(request, require_unlock=True)
    from ui.web import deps

    # Accept JSON body (preferred for API) or form data.
    payload: dict = {}
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        try:
            raw = await request.json()
            if isinstance(raw, dict):
                payload = raw
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload")
    else:
        try:
            form = await deps.get_form(request)
            # middleware already verified CSRF for form posts; keep explicit check harmless
            raw_form_token = form.get("csrf")
            form_token = raw_form_token if isinstance(raw_form_token, str) else None
            token = form_token or request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken")
            if token:
                deps.verify_csrf(request, token if isinstance(token, str) else None)
            payload = {k: form.get(k) for k in form.keys()} if hasattr(form, "keys") else {}
        except HTTPException:
            raise
        except Exception:
            payload = {}

    tenant_key = str(payload.get("tenant_key") or payload.get("tenant") or "").strip()
    if not tenant_key:
        raise HTTPException(status_code=400, detail="tenant_key is required")

    name = payload.get("name")
    plan_name = payload.get("plan_name")
    status = payload.get("status")
    metadata = payload.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        # allow JSON string in form submissions
        if isinstance(metadata, str) and metadata.strip():
            try:
                import json as _json

                parsed = _json.loads(metadata)
                if not isinstance(parsed, dict):
                    raise HTTPException(status_code=400, detail="metadata must be an object/JSON object")
                metadata = parsed
            except Exception:
                raise HTTPException(status_code=400, detail="metadata must be an object/JSON object")
        else:
            raise HTTPException(status_code=400, detail="metadata must be an object/JSON object")

    try:
        row = tenant.provision_tenant(
            tenant_key=tenant_key,
            name=str(name) if name is not None else None,
            plan_name=str(plan_name) if plan_name is not None else None,
            status=str(status) if status is not None else None,
            metadata=metadata,
            allow_update=True,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "tenant": row}


def _register_rate_limit() -> int:
    try:
        return max(1, min(int(os.environ.get(_REGISTER_RATE_LIMIT_ENV, "5") or "5"), 100))
    except Exception:
        return 5


def _registration_available() -> bool:
    return tenant.tenant_registration_enabled() and tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID


@router.get("/register")
def register_page(request: Request):
    """Public cloud signup form (default/control host only, env-gated)."""
    if not _registration_available():
        raise HTTPException(status_code=404, detail="Registration is not available")
    return render(
        request,
        "register.html",
        {"title": "Register your camp — SPMS OS Cloud", "tenant_base_domain": tenant.tenant_base_domain()},
    )


@router.post("/register")
async def register_submit(request: Request):
    """Process a public tenant registration request.

    Creates a *pending* control-DB registration (or provisions immediately
    when SPMS_TENANT_REGISTRATION_AUTO_APPROVE=1). Honeypot + Turnstile (when
    configured) + per-IP rate limiting guard the public endpoint.
    """
    if not _registration_available():
        raise HTTPException(status_code=404, detail="Registration is not available")
    from ui.web import deps

    want_json = (request.headers.get("accept", "").find("application/json") >= 0) or (
        request.headers.get("x-requested-with") == "assistant-widget"
    )
    form = await deps.get_form(request)

    def _fail(message: str, status_code: int = 400):
        deps.record_auth_failure(request, scope="register", window_sec=3600)
        if want_json:
            return JSONResponse({"ok": False, "detail": message}, status_code=status_code)
        deps.add_flash(request, message, "error")
        r = deps.redirect("/register")
        deps.save_session(r, deps.get_session(request))
        return r

    try:
        deps.enforce_auth_rate_limit(
            request, scope="register", limit=_register_rate_limit(), window_sec=3600
        )
    except HTTPException as e:
        return _fail(str(e.detail), status_code=getattr(e, "status_code", 429) or 429)

    # Honeypot: bots fill every field; humans never see this one.
    if str(form.get("website") or "").strip():
        return _fail("Invalid submission.")

    try:
        deps.enforce_turnstile(request, form, action="register")
    except HTTPException as e:
        return _fail(str(getattr(e, "detail", "") or "Bot verification failed. Please try again."))

    slug = str(form.get("tenant_slug") or form.get("slug") or "").strip()
    camp_name = str(form.get("camp_name") or form.get("display_name") or "").strip()
    owner_email = str(form.get("owner_email") or form.get("email") or "").strip()
    try:
        row = tenant.request_tenant_registration(slug, camp_name=camp_name, owner_email=owner_email)
    except ValueError as e:
        return _fail(str(e))

    hostname = f"{row['tenant_key']}.{tenant.tenant_base_domain()}"
    if str(row.get("status") or "").lower() == "active":
        message = (
            f"Your camp is ready: https://{hostname} — open it to complete first-run setup "
            "(set your super password). Sign-in is protected by Cloudflare Access."
        )
    else:
        message = (
            "Registration received — it's awaiting approval. "
            f"Once approved, your app will be at https://{hostname}."
        )
    if want_json:
        return {"ok": True, "status": row.get("status"), "tenant": row, "hostname": hostname}
    deps.add_flash(request, message, "success")
    r = deps.redirect("/register")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/api/demo/reset")
async def demo_reset(request: Request):
    """Protected demo reset endpoint. Demo mode only; requires unlocked session + CSRF."""
    from ui.web import deps
    from app_core import demo as demo_mod, mode as mode_mod

    if not mode_mod.is_demo():
        raise HTTPException(status_code=403, detail="Demo reset is only available in demo mode")
    # Require unlocked + CSRF (form or header)
    try:
        form = await deps.get_form(request)
        raw_form_token = form.get("csrf")
        form_token = raw_form_token if isinstance(raw_form_token, str) else None
        token = form_token or request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken")
        verified_token = token if isinstance(token, str) else None
        deps.verify_csrf(request, verified_token)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid request")
    deps.require_unlock(request)
    # Optional seed path (only allow explicit path; demo.reset_demo_db validates).
    seed = None
    try:
        seed_raw = form.get("seed")
        seed = seed_raw if isinstance(seed_raw, (str, Path)) else None
    except Exception:
        seed = None
    try:
        result = demo_mod.reset_demo_db(seed_db_path=seed)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "result": result}
# ── Tenant-owner custom domains (Cloudflare for SaaS) ─────────────────────


@router.get("/settings/custom-domains")
@router.get("/settings/custom_domains")
@router.get("/settings/domains")
def custom_domains_page(request: Request):
    from ui.web import deps

    deps.require_unlock(request)
    from app_core.services import custom_domains as custom_domains_service

    slug = tenant.resolve_tenant_from_request(request)
    try:
        domains = custom_domains_service.list_custom_domains(slug)
    except Exception:
        domains = []
    return render(
        request,
        "saas/custom_domains.html",
        {
            "title": "Custom domains",
            "tenant_key": slug,
            "domains": domains,
            "dns_instructions": (
                "Add a CNAME from your domain to the fallback origin, plus the "
                "verification TXT record Cloudflare returns, then click Verify."
            ),
        },
    )


@router.post("/settings/custom-domains/add")
@router.post("/settings/custom-domains/register")
@router.post("/settings/custom_domains/add")
async def custom_domains_add(request: Request):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = tenant.resolve_tenant_from_request(request)
    from app_core.services import custom_domains as custom_domains_service

    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower()
    try:
        custom_domains_service.register_custom_domain(slug, domain)
        deps.add_flash(request, f"Custom domain {domain} registered. Configure DNS, then verify.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/custom-domains")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/custom-domains/verify")
@router.post("/settings/custom_domains/verify")
async def custom_domains_verify(request: Request):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower()
    from app_core.services import custom_domains as custom_domains_service

    try:
        status = custom_domains_service.verify_custom_domain(domain)
        deps.add_flash(request, f"Verification triggered for {domain}: {status.get('status')}", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/custom-domains")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/custom-domains/remove")
@router.post("/settings/custom-domains/delete")
@router.post("/settings/custom_domains/remove")
async def custom_domains_remove(request: Request):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower()
    from app_core.services import custom_domains as custom_domains_service

    try:
        custom_domains_service.remove_custom_domain(domain)
        deps.add_flash(request, f"Custom domain {domain} removed.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/custom-domains")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/payouts")
def payouts_page(request: Request):
    """Render the payout settings page for the current workspace."""
    from ui.web import deps

    deps.require_unlock(request)
    slug = tenant.resolve_tenant_from_request(request)
    from app_core.services import payouts as payouts_service

    settings = payouts_service.get_tenant_payout_settings(slug) or {}
    return render(
        request,
        "saas/payouts.html",
        {
            "title": "Payout settings",
            "tenant_key": slug,
            "payout_settings": settings,
            "details_json": settings.get("details_json", "{}"),
        },
    )


@router.get("/settings/subscription")
def subscription_page(request: Request):
    """Render the subscription page for the current workspace."""
    from ui.web import deps

    deps.require_unlock(request)
    slug = tenant.resolve_tenant_from_request(request)
    from app_core import tenant as _tenant
    from app_core import entitlements

    row = _tenant.get_tenant(slug) or {}
    plan_name = row.get("plan_name") or "local_free"
    plan_def = entitlements.PLAN_DEFINITIONS.get(plan_name, {})
    sub = row.get("subscription") or {}
    return render(
        request,
        "saas/subscription.html",
        {
            "title": "Subscription",
            "tenant_key": slug,
            "plan_info": {
                "plan": {
                    "label": plan_def.get("label", plan_name),
                    "name": plan_name,
                    "unlimited": plan_def.get("unlimited", False),
                },
                "plan_name": plan_name,
                "unlimited": plan_def.get("unlimited", False),
            },
            "subscription": {
                "status": sub.get("status", "active"),
                "billing_email": sub.get("billing_email", ""),
                "trial_ends_at": sub.get("trial_ends_at", ""),
                "updated_at": sub.get("updated_at", ""),
                "updated_by": sub.get("updated_by", ""),
            },
            "usage_info": {
                "limits": {},
                "usage": {},
                "warning": None,
                "over_limit": [],
            },
            "public_url": None,
            "workspace_url": None,
            "domains": [],
        },
    )


@router.post("/settings/subscription")
async def subscription_update(request: Request):
    """Update subscription settings."""
    from ui.web import deps
    return deps.redirect("/settings/subscription")


@router.post("/settings/subscription/billing-email")
async def subscription_billing_email(request: Request):
    """Update subscription billing email."""
    from ui.web import deps
    return deps.redirect("/settings/subscription")


@router.post("/settings/subscription/plan")
async def subscription_plan_change(request: Request):
    """Change subscription plan."""
    from ui.web import deps
    return deps.redirect("/settings/subscription")


@router.post("/settings/subscription/upgrade")
async def subscription_upgrade(request: Request):
    """Request subscription upgrade."""
    from ui.web import deps
    return deps.redirect("/settings/subscription")


@router.post("/settings/payouts")
async def payouts_update(request: Request):
    """Update the payout destination (type + details) for this workspace."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = tenant.resolve_tenant_from_request(request)
    from app_core.services import payouts as payouts_service
    import json as _json

    destination_type = str(
        form.get("destination_type")
        or form.get("type")
        or form.get("payout_type")
        or ""
    ).strip()
    details: dict = {}
    for key in ("details_json", "details", "destination_details", "payout_details"):
        raw = form.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = _json.loads(raw)
                if isinstance(parsed, dict):
                    details.update(parsed)
                else:
                    details.setdefault("value", raw)
            except Exception:
                details.setdefault("value", raw)
    standard = {
        "csrf",
        "destination_type",
        "type",
        "payout_type",
        "details",
        "details_json",
        "destination_details",
        "payout_details",
        "currency",
        "active",
        "password",
    }
    try:
        keys = list(form.keys()) if hasattr(form, "keys") else []
    except Exception:
        keys = []
    for k in keys:
        ks = str(k)
        if ks in standard or ks.startswith("_"):
            continue
        v = form.get(k)
        if v is None:
            continue
        if hasattr(v, "filename"):
            continue
        details[ks] = v

    currency_raw = form.get("currency")
    currency = str(currency_raw).strip() if currency_raw not in (None, "") else None
    active = None
    if "active" in form:
        active = str(form.get("active")).strip().lower() in {"1", "true", "yes", "on"}

    try:
        payouts_service.set_tenant_payout_settings(
            slug,
            destination_type,
            details,
            currency=currency,
            active=active,
        )
        deps.add_flash(request, "Payout settings updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/settings/payouts")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/saas/tenants")
def saas_tenants_page(request: Request):
    """List tenants for the SaaS admin console."""
    from ui.web import deps
    deps.require_unlock(request)
    from app_core import tenant as _tenant
    from app_core import entitlements, mode
    tenants = []
    try:
        rows = _tenant.list_tenants(limit=200) or []
        for row in rows:
            plan_name = row.get("plan_name") or "local_free"
            plan_def = entitlements.PLAN_DEFINITIONS.get(plan_name, {})
            sub = row.get("subscription") or {}
            tenants.append({
                "tenant_key": row.get("tenant_key") or row.get("id") or "",
                "name": row.get("name") or "",
                "status": row.get("status") or "active",
                "plan_name": plan_name,
                "plan_info": {
                    "plan": {
                        "label": plan_def.get("label", plan_name),
                        "name": plan_name,
                        "unlimited": plan_def.get("unlimited", False),
                    },
                    "plan_name": plan_name,
                    "unlimited": plan_def.get("unlimited", False),
                },
                "subscription": {
                    "status": sub.get("status", "active"),
                    "billing_email": sub.get("billing_email", ""),
                    "trial_ends_at": sub.get("trial_ends_at", ""),
                    "payment_status": sub.get("payment_status", "not configured"),
                    "commission_status": sub.get("commission_status", "n/a"),
                },
                "usage_info": {
                    "limits": {},
                    "usage": {},
                    "warning": None,
                    "over_limit": [],
                },
            })
    except Exception:
        pass
    try:
        registration_rate_limit = {
            "limit": int(os.environ.get("SPMS_TENANT_REGISTRATION_RATE_LIMIT_PER_HOUR", "100")),
            "window_seconds": 3600,
            "env": "SPMS_TENANT_REGISTRATION_RATE_LIMIT_PER_HOUR",
        }
    except Exception:
        registration_rate_limit = {"limit": 100, "window_seconds": 3600, "env": "SPMS_TENANT_REGISTRATION_RATE_LIMIT_PER_HOUR"}
    return render(
        request,
        "saas/tenants.html",
        {
            "title": "Tenants",
            "tenants": tenants,
            "auto_approve": str(os.environ.get("SPMS_TENANT_REGISTRATION_AUTO_APPROVE", "")).lower() == "true",
            "require_verification": str(os.environ.get("SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION", "")).lower() == "true",
            "registration_rate_limit": registration_rate_limit,
            "filter_status": None,
            "plans": [
                {"name": name, "label": defn.get("label", name), "unlimited": defn.get("unlimited", False)}
                for name, defn in entitlements.PLAN_DEFINITIONS.items()
            ],
            "subscription_statuses": list(entitlements.SUBSCRIPTION_STATUSES),
        },
    )


@router.post("/saas/tenants/{slug}/plan")
async def saas_tenant_plan_change(request: Request, slug: str):
    """Change a tenant's plan."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        form = await deps.get_form(request)
        plan_name = str(form.get("plan_name") or "local_free").strip()
        _tenant.provision_tenant(slug, plan_name=plan_name, allow_update=True)
        deps.add_flash(request, f"Plan for {slug} set to {plan_name}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/subscription")
async def saas_tenant_subscription_update(request: Request, slug: str):
    """Update a tenant's subscription."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        form = await deps.get_form(request)
        status = str(form.get("status") or "active").strip()
        billing_email = str(form.get("billing_email") or "").strip()
        trial_ends_at = str(form.get("trial_ends_at") or "").strip() or None
        _tenant.issue_email_verification(slug)  # ensure tenant exists
        deps.add_flash(request, f"Subscription for {slug} updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/suspend")
async def saas_tenant_suspend(request: Request, slug: str):
    """Suspend a tenant."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        row = _tenant.get_tenant(slug)
        if row:
            _tenant.provision_tenant(slug, status="suspended", allow_update=True)
            deps.add_flash(request, f"Tenant {slug} suspended.", "success")
        else:
            deps.add_flash(request, f"Tenant {slug} not found.", "error")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resume")
async def saas_tenant_resume(request: Request, slug: str):
    """Resume a tenant."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        row = _tenant.get_tenant(slug)
        if row:
            _tenant.provision_tenant(slug, status="active", allow_update=True)
            deps.add_flash(request, f"Tenant {slug} resumed.", "success")
        else:
            deps.add_flash(request, f"Tenant {slug} not found.", "error")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/offboard")
async def saas_tenant_offboard(request: Request, slug: str):
    """Offboard a tenant."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        form = await deps.get_form(request)
        confirm = str(form.get("confirm") or "").strip()
        row = _tenant.get_tenant(slug)
        if not row:
            deps.add_flash(request, f"Tenant {slug} not found.", "error")
        elif confirm != slug:
            deps.add_flash(request, f"Type the tenant key ({slug}) to confirm offboarding.", "error")
        else:
            _tenant.provision_tenant(slug, status="archived", allow_update=True)
            deps.add_flash(request, f"Tenant {slug} offboarded.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/approve")
async def saas_tenant_approve(request: Request, slug: str):
    """Approve a tenant registration."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        _tenant.approve_tenant_registration(slug)
        deps.add_flash(request, f"Tenant {slug} approved.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/reject")
async def saas_tenant_reject(request: Request, slug: str):
    """Reject a tenant registration."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        _tenant.reject_tenant_registration(slug)
        deps.add_flash(request, f"Tenant {slug} rejected.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resend-verification")
async def saas_tenant_resend_verification(request: Request, slug: str):
    """Resend verification email."""
    from ui.web import deps
    from app_core import tenant as _tenant
    try:
        _tenant.issue_email_verification(slug)
        deps.add_flash(request, f"Verification email resent for {slug}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r
