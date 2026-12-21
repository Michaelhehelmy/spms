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


@router.get("/api/saas/status")
async def saas_status(request: Request):
    denied = _api_feature_denied()
    if denied is not None:
        return denied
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

    Provisions the tenant immediately by default (auto-approve). Set
    SPMS_TENANT_REGISTRATION_AUTO_APPROVE=0 to create a *pending* registration
    that requires manual approval. Honeypot + Turnstile (when configured) +
    per-IP rate limiting guard the public endpoint.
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
    verification_sent = None
    if str(row.get("status") or "").lower() == "pending_verification":
        try:
            info = tenant.issue_email_verification(row["tenant_key"])
            verification_sent = _send_verification_email(request, info)
        except Exception:
            verification_sent = {"sent": False, "reason": "issue_failed"}
        message = (
            "Registration received. Verify your email address, then wait for approval. "
            f"Your app will be at https://{hostname} once approved."
        )
        if not (verification_sent or {}).get("sent"):
            message += " (Email delivery is not configured on this server; an administrator must verify/approve manually.)"
    elif str(row.get("status") or "").lower() == "active":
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
        return {
            "ok": True,
            "status": row.get("status"),
            "tenant": row,
            "hostname": hostname,
            "verification": verification_sent,
        }
    deps.add_flash(request, message, "success")
    r = deps.redirect("/register")
    deps.save_session(r, deps.get_session(request))
    return r


def _send_verification_email(request: Request, info: dict) -> dict:
    """Email a verification link (no-op when SMTP is unconfigured)."""
    from app_core import emailer

    base = f"{request.url.scheme}://{request.headers.get('host') or ''}".rstrip("/")
    url = f"{base}{info.get('path') or ''}"
    result = emailer.send_email(
        str(info.get("email") or ""),
        "Verify your SPMS OS Cloud email",
        "Open this link to verify your account:\n\n"
        f"{url}\n\n"
        "If you did not request this, ignore the email.\n",
    )
    result["path"] = info.get("path")
    return result


@router.get("/verify-email")
def verify_email_page(request: Request, tenant: str = "", token: str = ""):
    """Consume an owner-email verification link (public, control host)."""
    from app_core import tenant as tenant_mod

    ok = False
    message = "This verification link is invalid or expired."
    activated = False
    try:
        result = tenant_mod.verify_tenant_email(tenant, token)
        ok = True
        activated = bool(result.get("activated"))
        message = (
            "Email verified. Your camp is ready to set up."
            if activated
            else "Email verified. Your registration is awaiting approval."
        )
    except ValueError as e:
        message = str(e)
    except LookupError:
        message = "Unknown registration for this link."
    return render(
        request,
        "verify_email.html",
        {
            "title": "Verify email",
            "ok": ok,
            "activated": activated,
            "message": message,
            "tenant_key": tenant,
            "tenant_base_domain": tenant_mod.tenant_base_domain(),
        },
    )


@router.get("/saas/tenants")
def saas_tenants_page(request: Request, status: str = ""):
    """Admin approval UI for tenant registrations (demo/cloud + unlock)."""
    _require_saas_admin(request, require_unlock=True)
    rows = tenant.list_tenants(limit=200, status=status or None)
    return render(
        request,
        "saas/tenants.html",
        {
            "title": "Tenant registrations",
            "tenants": rows,
            "filter_status": status,
            "auto_approve": tenant.tenant_registration_auto_approve(),
            "require_verification": tenant.tenant_require_email_verification(),
            "plans": sorted(entitlements.PLAN_DEFINITIONS),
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
    r = deps.redirect("/saas/tenants")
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
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resend-verification")
async def saas_tenant_resend_verification(request: Request, slug: str):
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        info = tenant.issue_email_verification(slug)
        sent = _send_verification_email(request, info)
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
    r = deps.redirect("/saas/tenants")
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


@router.get("/forgot-password")
def forgot_password_page(request: Request):
    return render(
        request,
        "forgot_password.html",
        {"title": "Forgot password", "tenant_base_domain": tenant.tenant_base_domain()},
    )


@router.post("/forgot-password")
async def forgot_password_submit(request: Request):
    from ui.web import deps

    form = await deps.get_form(request)
    try:
        deps.enforce_auth_rate_limit(request, scope="password-reset", limit=5, window_sec=900)
    except HTTPException as e:
        deps.add_flash(request, str(getattr(e, "detail", "") or "Too many attempts."), "error")
        r = deps.redirect("/forgot-password")
        deps.save_session(r, deps.get_session(request))
        return r
    slug = str(form.get("tenant_slug") or form.get("slug") or "").strip()
    email = str(form.get("owner_email") or form.get("email") or "").strip().lower()
    sent = None
    try:
        row = tenant.get_tenant(slug)
        owner = str(((row or {}).get("metadata") or {}).get("owner_email") or "").strip().lower()
        if row is not None and owner and owner == email:
            info = tenant.issue_password_reset(slug)
            sent = _send_reset_email(request, info)
    except Exception:
        sent = None
    # Same answer whether or not the account exists (no account enumeration).
    message = "If that camp and email match a registration, a reset link has been sent."
    if sent is not None and not sent.get("sent"):
        message += " (Email delivery is not configured; contact the administrator.)"
        deps.add_flash(request, message, "info")
        r = deps.redirect("/forgot-password")
    else:
        deps.add_flash(request, message, "success")
        r = deps.redirect("/forgot-password")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/reset-password")
def reset_password_page(request: Request, tenant: str = "", token: str = ""):
    return render(
        request,
        "reset_password.html",
        {"title": "Reset password", "tenant_slug": tenant, "token": token, "done": False, "recovery_codes": []},
    )


@router.post("/reset-password")
async def reset_password_submit(request: Request):
    from ui.web import deps

    form = await deps.get_form(request)
    slug = str(form.get("tenant_slug") or "").strip()
    token = str(form.get("token") or "").strip()
    password = str(form.get("new_password") or "")
    confirm = str(form.get("confirm_password") or "")
    if password != confirm:
        deps.add_flash(request, "Passwords do not match.", "error")
        r = deps.redirect(f"/reset-password?tenant={slug}&token={token}")
        deps.save_session(r, deps.get_session(request))
        return r
    try:
        result = tenant.reset_tenant_owner_password(slug, token, password)
        deps.get_session(request)["reset_recovery_codes"] = result.get("recovery_codes") or []
        deps.add_flash(request, "Password reset. Store the new recovery codes shown next.", "success")
        r = deps.redirect("/reset-password/done")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect(f"/reset-password?tenant={slug}&token={token}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/reset-password/done")
def reset_password_done(request: Request):
    from ui.web import deps

    codes = deps.get_session(request).pop("reset_recovery_codes", None) or []
    return render(
        request,
        "reset_password.html",
        {"title": "Password reset", "tenant_slug": "", "token": "", "done": True, "recovery_codes": codes},
    )


@router.post("/saas/tenants/{slug}/plan")
async def saas_tenant_plan(request: Request, slug: str):
    """Set a tenant's plan (manual billing/entitlement administration)."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    plan = str(form.get("plan_name") or "").strip()
    try:
        if plan not in entitlements.PLAN_DEFINITIONS:
            raise ValueError(f"Unknown plan: {plan!r}")
        tenant.provision_tenant(slug, plan_name=plan)
        deps.add_flash(request, f"Plan for {slug} set to {plan}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r
