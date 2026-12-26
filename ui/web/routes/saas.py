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


def _api_feature_denied() -> JSONResponse | None:
    """P3-7: gate the SaaS developer API on the tenant plan's ``api`` feature.

    Local mode and unlimited plans are unrestricted; a tenant on a plan without
    ``api`` (demo/starter) gets a 403 with the standard API error shape.
    """
    if entitlements.feature_allowed("api"):
        return None
    return JSONResponse(
        {"ok": False, "error": "feature_not_allowed", "feature": "api"},
        status_code=403,
    )


@router.get("/api/saas/tenants")
async def saas_tenants_list(request: Request, status: str | None = None, limit: int = 200):
    """List provisioned tenants (scaffold). Protected: demo/cloud + unlock."""
    denied = _api_feature_denied()
    if denied is not None:
        return denied
    _require_saas_admin(request, require_unlock=True)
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
    denied = _api_feature_denied()
    if denied is not None:
        return denied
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


def _current_tenant_key() -> str:
    return tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID


def _workspace_url(tenant_key: str) -> str:
    """Canonical app URL for a tenant (``https://<tenant>.spmsos.com``)."""
    base = tenant.tenant_base_domain()
    if not base:
        return ""
    key = str(tenant_key or "").strip()
    if key and key != tenant.DEFAULT_TENANT_ID:
        return f"https://{key}.{base}"
    return f"https://{base}"


def _tenant_domains(tenant_key: str, row: dict | None = None) -> list[str]:
    """Every hostname serving a tenant: slug host, registry hosts and aliases."""
    key = str(tenant_key or "").strip()
    domains: list[str] = []
    base = tenant.tenant_base_domain()
    if key and key != tenant.DEFAULT_TENANT_ID and base:
        domains.append(f"{key}.{base}")
    meta = (row or {}).get("metadata") if isinstance(row, dict) else None
    for raw in list((meta or {}).get("hostnames") or []):
        host = str(raw or "").strip().lower()
        if host and host not in domains:
            domains.append(host)
    try:
        for host, owner in tenant.tenant_alias_map().items():
            if owner == key and host not in domains:
                domains.append(host)
    except Exception:
        pass
    return domains


def _registry_row(tenant_key: str) -> dict | None:
    """Registry row read from the control DB, independent of the request host."""
    key = str(tenant_key or "").strip()
    if not key:
        return None
    try:
        with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
            return tenant.get_tenant(key)
    except Exception:
        return None


def _saas_actor(request: Request) -> dict:
    try:
        from ui.web import deps

        return dict(deps.current_actor(request) or {})
    except Exception:
        return {}


@router.get("/saas/tenants")
def saas_tenants_page(request: Request, status: str = ""):
    """Admin approval UI for tenant registrations (demo/cloud + unlock).

    Each row also carries its plan/subscription payload and a usage snapshot
    (limits vs current; ``None`` limits render as unlimited and unknown counts
    as ``?``) so operators can see the whole tenant lifecycle on one page.
    """
    _require_saas_admin(request, require_unlock=True)
    rows = tenant.list_tenants(limit=200, status=status or None)
    tenants: list[dict] = []
    for row in rows:
        item = dict(row)
        slug = str(item.get("tenant_key") or "")
        try:
            item["plan_info"] = tenant.get_tenant_plan(slug)
        except Exception as e:
            item["plan_info"] = {}
            item["plan_error"] = str(e)
        try:
            item["usage_info"] = tenant.tenant_usage(slug)
        except Exception as e:
            item["usage_info"] = {"warning": str(e), "usage": {}, "limits": {}}
        tenants.append(item)
    return render(
        request,
        "saas/tenants.html",
        {
            "title": "Tenant registrations",
            "tenants": tenants,
            "filter_status": status,
            "auto_approve": tenant.tenant_registration_auto_approve(),
            "require_verification": tenant.tenant_require_email_verification(),
            "plans": [
                {"name": name, "label": str(defn.get("label") or name), "unlimited": bool(defn.get("unlimited"))}
                for name, defn in sorted(entitlements.PLAN_DEFINITIONS.items())
            ],
            "subscription_statuses": list(entitlements.SUBSCRIPTION_STATUSES),
            "registration_rate_limit": tenant.registration_rate_limit_settings(),
        },
    )


@router.post("/saas/tenants/{slug}/approve")
async def saas_tenant_approve(request: Request, slug: str):
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        tenant.approve_tenant_registration(slug)
        deps.add_flash(request, f"Tenant {slug} approved and provisioned.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/reject")
async def saas_tenant_reject(request: Request, slug: str):
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        tenant.reject_tenant_registration(slug)
        deps.add_flash(request, f"Tenant {slug} rejected.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resend-verification")
async def saas_tenant_resend_verification(request: Request, slug: str):
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        info = tenant.issue_email_verification(slug)
        from ui.web.routes import public_auth as _pa

        sent = _pa._send_verification_email(request, info)
        if sent.get("sent"):
            deps.add_flash(request, f"Verification email sent to {info.get('email')}.", "success")
        else:
            deps.add_flash(
                request,
                "Email delivery is not configured; share this link manually: " + str(sent.get("path") or ""),
                "info",
            )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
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


# ── Owner password reset (email token, phase 3.11) ──────────────────────


def _send_reset_email(request: Request, info: dict) -> dict:
    from app_core import emailer

    base = f"{request.url.scheme}://{request.headers.get('host') or ''}".rstrip("/")
    url = f"{base}{info.get('path') or ''}"
    result = emailer.send_email(
        str(info.get("email") or ""),
        "Reset your SPMS OS Cloud password",
        "A password reset was requested for your SPMS OS Cloud account.\n\n"
        f"Open this link within 60 minutes to choose a new super password:\n\n{url}\n\n"
        "This link works once. If you did not request it, ignore this email.\n",
    )
    result["path"] = info.get("path")
    return result


@router.post("/saas/tenants/{slug}/plan")
async def saas_tenant_plan(request: Request, slug: str):
    """Set a tenant's plan (manual billing/entitlement administration)."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    plan = str(form.get("plan_name") or "").strip().lower()
    reason = str(form.get("reason") or "").strip()
    try:
        if plan not in entitlements.PLAN_DEFINITIONS:
            raise ValueError(f"Unknown plan: {plan!r}")
        actor = _saas_actor(request)
        tenant.set_tenant_plan(
            slug,
            plan,
            actor=str(actor.get("actor") or ""),
            reason=reason,
        )
        deps.add_flash(request, f"Plan for {slug} set to {plan}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/subscription")
async def saas_tenant_subscription(request: Request, slug: str):
    """Update subscription status/billing fields for one tenant."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    status = str(form.get("status") or "").strip() or None
    billing_email = form.get("billing_email")
    trial_ends_at = form.get("trial_ends_at")
    reason = str(form.get("reason") or "").strip()
    try:
        actor = _saas_actor(request)
        tenant.set_tenant_subscription(
            slug,
            status=status,
            billing_email=None if billing_email is None else str(billing_email).strip(),
            trial_ends_at=None if trial_ends_at is None else str(trial_ends_at).strip(),
            actor=str(actor.get("actor") or ""),
            reason=reason,
        )
        deps.add_flash(request, f"Subscription for {slug} updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/suspend")
async def saas_tenant_suspend(request: Request, slug: str):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        tenant.suspend_tenant(slug, reason=str(form.get("reason") or "").strip() or None)
        deps.add_flash(request, f"Tenant {slug} suspended (data kept).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resume")
async def saas_tenant_resume(request: Request, slug: str):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        row = tenant.resume_tenant(slug, reason=str(form.get("reason") or "").strip() or None)
        warning = str((row or {}).get("warning") or "")
        deps.add_flash(
            request,
            f"Tenant {slug} resumed." + (f" Warning: {warning}" if warning else ""),
            "success" if not warning else "warning",
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/offboard")
async def saas_tenant_offboard(request: Request, slug: str):
    """Offboard a tenant: typed confirmation + optional verified archive first."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    confirm = str(form.get("confirm") or "").strip()
    export_first = str(form.get("export_first") or "").strip().lower() in {"1", "true", "yes", "on"}
    if confirm != slug:
        deps.add_flash(request, f"Type the tenant key ({slug}) to confirm offboarding.", "error")
    elif slug == tenant.get_current_tenant_id():
        deps.add_flash(request, "Refusing to offboard the tenant serving this request.", "error")
    else:
        try:
            result = tenant.deprovision_tenant(slug, export_first=export_first, confirm=confirm)
            archive = str(result.get("archive") or "")
            deps.add_flash(
                request,
                f"Tenant {slug} offboarded." + (f" Archive: {archive}" if archive else " No archive was written."),
                "success",
            )
        except Exception as e:
            deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


# ── Tenant-owner subscription page ──────────────────────────────────────


@router.get("/settings/subscription")
def subscription_page(request: Request):
    """Owner-facing plan, limits, usage and billing details for this workspace."""
    from ui.web import deps

    deps.require_unlock(request)
    slug = _current_tenant_key()
    is_default_tenant = slug == tenant.DEFAULT_TENANT_ID
    plan_error = ""
    plan_info: dict = {}
    try:
        plan_info = tenant.get_tenant_plan(slug)
    except Exception as e:
        plan_error = str(e)
    usage_info: dict = {}
    try:
        usage_info = tenant.tenant_usage(slug)
    except Exception as e:
        usage_info = {"warning": str(e), "usage": {}, "limits": {}}
    row = _registry_row(slug)
    workspace_url = _workspace_url(slug)
    return render(
        request,
        "saas/subscription.html",
        {
            "title": "Subscription & plan",
            "tenant_key": slug,
            "is_default_tenant": is_default_tenant,
            "plan_info": plan_info,
            "plan_error": plan_error,
            "usage_info": usage_info,
            "workspace_url": workspace_url,
            "public_url": (workspace_url + "/public") if workspace_url else "",
            "domains": _tenant_domains(slug, row),
            "plans": [
                {"name": name, "label": str(defn.get("label") or name), "unlimited": bool(defn.get("unlimited"))}
                for name, defn in sorted(entitlements.PLAN_DEFINITIONS.items())
            ],
            "subscription_statuses": list(entitlements.SUBSCRIPTION_STATUSES),
        },
    )


@router.post("/settings/subscription/billing-email")
async def subscription_billing_email(request: Request):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _current_tenant_key()
    email = str(form.get("billing_email") or "").strip()
    try:
        actor = _saas_actor(request)
        tenant.set_tenant_subscription(
            slug,
            billing_email=email,
            actor=str(actor.get("actor") or ""),
            reason="owner billing email update",
        )
        deps.add_flash(request, "Billing email updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/settings/subscription")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/subscription/upgrade")
async def subscription_upgrade_request(request: Request):
    """Record an upgrade request (audit + flash). No payment is taken online."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _current_tenant_key()
    requested = str(form.get("plan_name") or "").strip().lower()
    note = str(form.get("note") or "").strip()
    try:
        if requested and requested not in entitlements.PLAN_DEFINITIONS:
            raise ValueError(f"Unknown plan: {requested!r}")
        from app_core import services

        actor = _saas_actor(request)
        services._m._audit(
            "subscription_upgrade_request",
            "tenant",
            slug,
            f"requested_plan={requested or '(current)'} note={note}"[:500],
            actor=str(actor.get("actor") or "manager"),
            actor_user_id=actor.get("actor_user_id"),
            actor_role=str(actor.get("actor_role") or ""),
        )
        deps.add_flash(
            request,
            "Upgrade request recorded. An operator will follow up by email; no payment was taken.",
            "success",
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/settings/subscription")
    deps.save_session(r, deps.get_session(request))
    return r


# ── Tenant-owner payout settings page ───────────────────────────────


@router.get("/settings/payouts")
def payouts_page(request: Request):
    """Owner-facing payout destination settings for this workspace."""
    from ui.web import deps

    deps.require_unlock(request)
    from app_core.services import payouts as payouts_service

    slug = _current_tenant_key()
    settings = payouts_service.get_tenant_payout_settings(slug)
    details = (settings or {}).get("details") or {}
    try:
        import json as _json

        details_json = _json.dumps(details, sort_keys=True)
    except Exception:
        details_json = "{}"
    return render(
        request,
        "saas/payouts.html",
        {
            "title": "Payout settings",
            "tenant_key": slug,
            "payout_settings": settings or {},
            "payout": settings or {},
            "details_json": details_json,
        },
    )


# ── Tenant-owner custom domains (Cloudflare for SaaS) ─────────────────────


@router.get("/settings/custom-domains")
@router.get("/settings/custom_domains")
@router.get("/settings/domains")
def custom_domains_page(request: Request):
    from ui.web import deps

    deps.require_unlock(request)
    from app_core.services import custom_domains as custom_domains_service

    slug = _current_tenant_key()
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
    slug = _current_tenant_key()
    from app_core.services import custom_domains as custom_domains_service

    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower()
    try:
        custom_domains_service.register_custom_domain(slug, domain)
        deps.add_flash(request, f"Custom domain {domain} registered. Configure DNS, then verify.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/spms/settings/custom-domains")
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
    r = deps.redirect("/spms/settings/custom-domains")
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
    r = deps.redirect("/spms/settings/custom-domains")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/payouts")
async def payouts_update(request: Request):
    """Update the payout destination (type + details) for this workspace."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _current_tenant_key()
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
