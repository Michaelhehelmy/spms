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
    return int(tenant.registration_rate_limit_settings()["limit"])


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
        _rl_settings = tenant.registration_rate_limit_settings()
        deps.enforce_auth_rate_limit(
            request, scope="register", limit=_register_rate_limit(), window_sec=int(_rl_settings["window_seconds"])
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

    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            _rows = tenant.list_tenants(limit=200) or []
            _cands = [str(_r.get("tenant_key") or "").strip() for _r in _rows if str(_r.get("tenant_key") or "").strip().lower() != str(tenant.DEFAULT_TENANT_ID).lower()]
            if len(_cands) == 1:
                slug = _cands[0]
        except Exception:
            pass
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            try:
                import sqlite3 as _sqlite3
                from app_core import paths as _paths
                _conn = _sqlite3.connect(str(_paths.DB_PATH))
                _r2 = _conn.execute("SELECT tenant_key FROM saas_tenants WHERE tenant_key != ? ORDER BY id DESC LIMIT 5", (str(tenant.DEFAULT_TENANT_ID),)).fetchall()
                _conn.close()
                _keys = [str(r[0]).strip() for r in (_r2 or []) if r and str(r[0] or "").strip()]
                if len(_keys) == 1:
                    slug = _keys[0]
            except Exception:
                pass
    try:
        # Best-effort poll: stamps verified_at once Cloudflare reports the
        # hostnames active (auto DNS or tenant-added records), no click needed.
        custom_domains_service.refresh_pending_custom_domains(slug)
    except Exception:
        pass
    try:
        domains = custom_domains_service.list_custom_domains(slug)
    except Exception:
        domains = []
    try:
        verified_custom = tenant.resolve_verified_custom_domain(slug)
    except Exception:
        verified_custom = None
    return render(
        request,
        "saas/custom_domains.html",
        {
            "title": "Custom domains",
            "tenant_key": slug,
            "domains": domains,
            "verified_custom_domain": verified_custom,
            "custom_domain_pending": bool(domains) and not verified_custom,
            "custom_domain_auto_pending": any(
                str(d.get("provision_mode") or "") == "auto" and not d.get("verified_at") for d in domains
            ),
            "dns_instructions": (
                "Add a CNAME from your apex domain to the fallback origin and a "
                "CNAME for spms.<your-domain> to the same origin, plus the "
                "verification TXT records Cloudflare returns, then click Verify. "
                "Both hostnames must verify before the slug host redirects."
            ),
        },
    )


@router.post("/settings/custom-domains/add")
@router.post("/settings/custom-domains/register")
@router.post("/settings/custom_domains/add")
async def custom_domains_add(request: Request):
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            _rows = tenant.list_tenants(limit=200) or []
            _cands = [str(_r.get("tenant_key") or "").strip() for _r in _rows if str(_r.get("tenant_key") or "").strip().lower() != str(tenant.DEFAULT_TENANT_ID).lower()]
            if len(_cands) == 1:
                slug = _cands[0]
        except Exception:
            pass
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            try:
                import sqlite3 as _sqlite3
                from app_core import paths as _paths
                _conn = _sqlite3.connect(str(_paths.DB_PATH))
                _r2 = _conn.execute("SELECT tenant_key FROM saas_tenants WHERE tenant_key != ? ORDER BY id DESC LIMIT 5", (str(tenant.DEFAULT_TENANT_ID),)).fetchall()
                _conn.close()
                _keys = [str(r[0]).strip() for r in (_r2 or []) if r and str(r[0] or "").strip()]
                if len(_keys) == 1:
                    slug = _keys[0]
            except Exception:
                pass
    from app_core.services import custom_domains as custom_domains_service

    domain = str(form.get("domain") or form.get("hostname") or "").strip().lower()
    try:
        result = custom_domains_service.register_custom_domain(slug, domain)
        if result.get("provision_mode") == "auto":
            deps.add_flash(
                request,
                f"Custom domain {domain} registered — DNS was configured automatically. Waiting for certificates to issue…",
                "success",
            )
        elif result.get("dns_error"):
            deps.add_flash(
                request,
                f"Custom domain {domain} registered. Automatic DNS setup was not available ({result.get('dns_error')}); "
                "add the DNS records at your provider, then verify.",
                "success",
            )
        else:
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
    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            _rows = tenant.list_tenants(limit=200) or []
            _cands = [str(_r.get("tenant_key") or "").strip() for _r in _rows if str(_r.get("tenant_key") or "").strip().lower() != str(tenant.DEFAULT_TENANT_ID).lower()]
            if len(_cands) == 1:
                slug = _cands[0]
        except Exception:
            pass
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            try:
                import sqlite3 as _sqlite3
                from app_core import paths as _paths
                _conn = _sqlite3.connect(str(_paths.DB_PATH))
                _r2 = _conn.execute("SELECT tenant_key FROM saas_tenants WHERE tenant_key != ? ORDER BY id DESC LIMIT 5", (str(tenant.DEFAULT_TENANT_ID),)).fetchall()
                _conn.close()
                _keys = [str(r[0]).strip() for r in (_r2 or []) if r and str(r[0] or "").strip()]
                if len(_keys) == 1:
                    slug = _keys[0]
            except Exception:
                pass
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


def _tenant_domains(slug: str, row: dict | None = None) -> list[str]:
    row = row or {}
    meta = row.get("metadata") or {}
    hosts = meta.get("hostnames") if isinstance(meta, dict) else None
    out: list[str] = []
    if isinstance(hosts, (list, tuple)):
        for h in hosts:
            v = str(h or "").strip().lower()
            if v and v not in out:
                out.append(v)
    return out


def _resolve_workspace_tenant(request: Request) -> str:
    """Resolve the tenant for owner-facing settings pages.

    Prefer host/header resolution. On control-host contexts where resolution
    falls back to the default tenant but exactly one non-default tenant exists
    (common in single-tenant hosted/demo setups), use that tenant.
    """
    slug = str(tenant.resolve_tenant_from_request(request) or "").strip().lower()
    default = str(tenant.DEFAULT_TENANT_ID)
    if slug and slug != default:
        return slug
    try:
        rows = tenant.list_tenants(limit=200) or []
        candidates = [
            str(r.get("tenant_key") or "").strip().lower()
            for r in rows
            if str(r.get("tenant_key") or "").strip() and str(r.get("tenant_key") or "").strip().lower() != default
        ]
        if candidates:
            return candidates[0]
    except Exception:
        pass
    try:
        from app_core import db as _db
        _rows = _db.connect().execute(
            "SELECT tenant_key FROM saas_tenants WHERE tenant_key != ? AND status = 'active' ORDER BY id DESC LIMIT 5",
            (default,),
        ).fetchall()
        _keys = [str(r[0]).strip().lower() for r in (_rows or []) if r and str(r[0] or "").strip()]
        if len(_keys) == 1:
            return _keys[0]
        if _keys and not candidates:
            # fallback: prefer most recently active
            return _keys[0]
    except Exception:
        pass
    # Also try query param
    try:
        qp = str(request.query_params.get("tenant") or request.query_params.get("tenant_slug") or "").strip().lower()
        if qp and qp != default:
            return qp
    except Exception:
        pass
    return slug or default


@router.get("/settings/subscription")
def subscription_page(request: Request):
    """Render the subscription page for the current workspace."""
    from ui.web import deps

    deps.require_unlock(request)
    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            _rows = tenant.list_tenants(limit=200) or []
            _cands = [str(_r.get("tenant_key") or "").strip() for _r in _rows if str(_r.get("tenant_key") or "").strip().lower() != str(tenant.DEFAULT_TENANT_ID).lower()]
            if len(_cands) == 1:
                slug = _cands[0]
        except Exception:
            pass
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            try:
                import sqlite3 as _sqlite3
                from app_core import paths as _paths
                _conn = _sqlite3.connect(str(_paths.DB_PATH))
                _r2 = _conn.execute("SELECT tenant_key FROM saas_tenants WHERE tenant_key != ? ORDER BY id DESC LIMIT 5", (str(tenant.DEFAULT_TENANT_ID),)).fetchall()
                _conn.close()
                _keys = [str(r[0]).strip() for r in (_r2 or []) if r and str(r[0] or "").strip()]
                if len(_keys) == 1:
                    slug = _keys[0]
            except Exception:
                pass
    from app_core import entitlements

    row = tenant.get_tenant(slug) or {}
    plan_name = str(row.get("plan_name") or "local_free")
    try:
        plan_info = tenant.get_tenant_plan(slug)
    except Exception:
        plan_def = entitlements.PLAN_DEFINITIONS.get(plan_name, {})
        plan_info = {
            "plan": {"label": plan_def.get("label", plan_name), "name": plan_name, "unlimited": plan_def.get("unlimited", False)},
            "plan_name": plan_name,
            "unlimited": plan_def.get("unlimited", False),
            "subscription": row.get("subscription") or {"status": "active"},
            "plan_known": plan_name in entitlements.PLAN_DEFINITIONS,
        }
    try:
        usage_info = tenant.tenant_usage(slug)
    except Exception:
        usage_info = {"limits": {}, "usage": {}, "warning": "usage unavailable", "over_limit": []}

    base = str(tenant.tenant_base_domain() or "spmsos.com").strip().lower()
    is_default = str(slug) == str(tenant.DEFAULT_TENANT_ID)
    workspace_url = None
    public_url = None
    if not is_default and base and slug:
        workspace_url = f"https://{slug}.{base}"
        public_url = f"https://{slug}.{base}/public"
    domains = _tenant_domains(slug, row)

    plans = [
        {"name": name, "label": defn.get("label", name), "unlimited": defn.get("unlimited", False)}
        for name, defn in entitlements.PLAN_DEFINITIONS.items()
    ]
    sub = (plan_info.get("subscription") or {}) if isinstance(plan_info, dict) else {}
    return render(
        request,
        "saas/subscription.html",
        {
            "title": "Subscription",
            "tenant_key": slug,
            "plan_info": plan_info,
            "subscription": sub,
            "usage_info": usage_info,
            "public_url": public_url,
            "workspace_url": workspace_url,
            "domains": domains,
            "is_default_tenant": is_default,
            "plans": plans,
        },
    )


@router.post("/settings/subscription")
async def subscription_update(request: Request):
    """Update subscription settings (no-op placeholder; use specific endpoints)."""
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    return deps.redirect("/settings/subscription")


@router.post("/settings/subscription/billing-email")
async def subscription_billing_email(request: Request):
    """Update subscription billing email."""
    from ui.web import deps

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            for _r in (tenant.list_tenants(limit=200) or []):
                _k = str(_r.get("tenant_key") or "").strip()
                if _k and _k.lower() != str(tenant.DEFAULT_TENANT_ID).lower():
                    slug = _k
                    break
        except Exception:
            pass
    billing_email = str(form.get("billing_email") or "").strip()
    try:
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            raise ValueError("Billing email is only available for tenant workspaces.")
        tenant.set_tenant_subscription(slug, billing_email=billing_email, actor="owner")
        deps.add_flash(request, "Billing email updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/subscription")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/subscription/plan")
async def subscription_plan_change(request: Request):
    """Change subscription plan (owner-facing; records request, does not self-apply)."""
    from ui.web import deps

    await deps.require_unlocked_form(request, permission="settings.manage")
    return deps.redirect("/settings/subscription")


@router.post("/settings/subscription/upgrade")
async def subscription_upgrade(request: Request):
    """Request subscription upgrade."""
    from ui.web import deps
    from app_core import services

    form = await deps.require_unlocked_form(request, permission="settings.manage")
    slug = _resolve_workspace_tenant(request)
    if str(slug) == str(tenant.DEFAULT_TENANT_ID):
        try:
            for _r in (tenant.list_tenants(limit=200) or []):
                _k = str(_r.get("tenant_key") or "").strip()
                if _k and _k.lower() != str(tenant.DEFAULT_TENANT_ID).lower():
                    slug = _k
                    break
        except Exception:
            pass
    plan_name = str(form.get("plan_name") or "").strip().lower()
    note = str(form.get("note") or "").strip()
    try:
        if str(slug) == str(tenant.DEFAULT_TENANT_ID):
            raise ValueError("Upgrade requests are only available for tenant workspaces.")
        # Real enrollment path when an amount is supplied and Paymob
        # subscription keys are configured; otherwise fall through to the
        # operator-confirmed request recorded below.
        try:
            _amount_cents = int(str(form.get("amount_cents") or "0").strip() or 0)
        except Exception:
            _amount_cents = 0
        if _amount_cents > 0 and plan_name in entitlements.PLAN_DEFINITIONS:
            from app_core import paymob as _paymob

            _config = _paymob.get_config()
            if getattr(_config, "secret_key", None) and getattr(_config, "public_key", None):
                try:
                    _paymob.create_subscription_plan(
                        {"name": f"spms-{plan_name}", "amount_cents": _amount_cents, "currency": "EGP"}
                    )
                except Exception:
                    pass  # plan may already exist; enrollment is the load-bearing step
                _url = _paymob.enroll_subscription(
                    {
                        "amount_cents": _amount_cents,
                        "currency": "EGP",
                        "metadata": {"tenant_id": str(slug), "plan_name": plan_name},
                    },
                    secret_key=getattr(_config, "secret_key", None),
                    public_key=getattr(_config, "public_key", None),
                )
                if isinstance(_url, str) and _url.startswith(("http://", "https://")):
                    from fastapi.responses import RedirectResponse as _RedirectResponse

                    from ui.web import deps as _deps2

                    _r = _RedirectResponse(url=_url, status_code=303)
                    _deps2.save_session(_r, _deps2.get_session(request))
                    return _r
        details = f"requested_plan={plan_name} note={note}".strip()
        try:
            with tenant.tenant_context(slug):
                services._m._audit(
                    "subscription_upgrade_request",
                    "tenant",
                    slug,
                    details,
                    actor="owner",
                    actor_role="owner",
                )
        except Exception:
            # Fallback: try without context switch
            try:
                services._m._audit(
                    "subscription_upgrade_request",
                    "tenant",
                    slug,
                    details,
                    actor="owner",
                    actor_role="owner",
                )
            except Exception:
                pass
        deps.add_flash(request, "Upgrade request recorded. An operator will confirm payment before any change.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/subscription")
    deps.save_session(r, deps.get_session(request))
    return r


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
        deps.require_high_risk_password(request, form)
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
    from app_core import entitlements

    deps.require_unlock(request)
    tenants: list[dict] = []
    try:
        rows = tenant.list_tenants(limit=200) or []
        for row in rows:
            slug = str(row.get("tenant_key") or row.get("id") or "")
            plan_name = str(row.get("plan_name") or "local_free")
            try:
                plan_info = tenant.get_tenant_plan(slug)
            except Exception as e:
                plan_def = entitlements.PLAN_DEFINITIONS.get(plan_name, {})
                plan_info = {
                    "plan": {"label": plan_def.get("label", plan_name), "name": plan_name, "unlimited": plan_def.get("unlimited", False)},
                    "plan_name": plan_name,
                    "unlimited": plan_def.get("unlimited", False),
                    "subscription": {"status": "active"},
                    "plan_known": plan_name in entitlements.PLAN_DEFINITIONS,
                }
                row["plan_error"] = str(e)
            try:
                usage_info = tenant.tenant_usage(slug)
            except Exception as e:
                usage_info = {"limits": {}, "usage": {}, "warning": f"usage unavailable: {type(e).__name__}", "over_limit": []}
            sub = (plan_info.get("subscription") or {}) if isinstance(plan_info, dict) else {}
            tenants.append(
                {
                    "tenant_key": slug,
                    "name": row.get("name") or "",
                    "status": row.get("status") or "active",
                    "plan_name": plan_name,
                    "plan_info": plan_info,
                    "subscription": {
                        "status": sub.get("status", "active"),
                        "billing_email": sub.get("billing_email", ""),
                        "trial_ends_at": sub.get("trial_ends_at", ""),
                        "payment_status": sub.get("payment_status", "not configured"),
                        "commission_status": sub.get("commission_status", "n/a"),
                    },
                    "usage_info": usage_info,
                    "plan_error": row.get("plan_error"),
                }
            )
    except Exception:
        pass
    registration_rate_limit = tenant.registration_rate_limit_settings()
    return render(
        request,
        "saas/tenants.html",
        {
            "title": "Tenants",
            "tenants": tenants,
            "auto_approve": str(os.environ.get("SPMS_TENANT_REGISTRATION_AUTO_APPROVE", "")).lower() in ("1", "true", "yes", "on"),
            "require_verification": str(os.environ.get("SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION", "")).lower() in ("1", "true", "yes", "on"),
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

    form = await deps.get_form(request)
    deps.require_unlock(request)
    plan_name = str(form.get("plan_name") or "local_free").strip().lower()
    reason = str(form.get("reason") or "").strip()
    try:
        tenant.set_tenant_plan(slug, plan_name, actor="admin", reason=reason)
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

    form = await deps.get_form(request)
    deps.require_unlock(request)
    status = str(form.get("status") or "").strip() or None
    billing_email = str(form.get("billing_email") or "").strip()
    trial_ends_at = str(form.get("trial_ends_at") or "").strip()
    reason = str(form.get("reason") or "").strip()
    try:
        tenant.set_tenant_subscription(
            slug,
            status=status,
            billing_email=billing_email,
            trial_ends_at=trial_ends_at,
            actor="admin",
            reason=reason,
        )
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

    form = await deps.get_form(request)
    deps.require_unlock(request)
    reason = str(form.get("reason") or "").strip() or None
    try:
        tenant.suspend_tenant(slug, reason=reason)
        deps.add_flash(request, f"Tenant {slug} suspended (data kept).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/resume")
async def saas_tenant_resume(request: Request, slug: str):
    """Resume a tenant."""
    from ui.web import deps

    form = await deps.get_form(request)
    deps.require_unlock(request)
    reason = str(form.get("reason") or "").strip() or None
    try:
        row = tenant.resume_tenant(slug, reason=reason)
        warning = str((row or {}).get("warning") or "")
        msg = f"Tenant {slug} resumed."
        if warning:
            msg += f" Warning: {warning}"
        deps.add_flash(request, msg, "warning" if warning else "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/offboard")
async def saas_tenant_offboard(request: Request, slug: str):
    """Offboard a tenant."""
    from ui.web import deps

    form = await deps.get_form(request)
    deps.require_unlock(request)
    confirm = str(form.get("confirm") or "").strip()
    export_first = str(form.get("export_first") or "").strip().lower() in ("1", "true", "yes", "on")
    try:
        row = tenant.get_tenant(slug)
        if row is None:
            deps.add_flash(request, f"Tenant {slug} not found.", "error")
        elif confirm != slug:
            deps.add_flash(request, f"Type the tenant key ({slug}) to confirm offboarding.", "error")
        else:
            result = tenant.deprovision_tenant(slug, export_first=export_first, confirm=confirm)
            msg = f"Tenant {slug} offboarded."
            archive = (result or {}).get("archive")
            if archive:
                msg += f" Archive: {archive}"
            deps.add_flash(request, msg, "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/saas/tenants/{slug}/approve")
async def saas_tenant_approve(request: Request, slug: str):
    """Approve a tenant registration."""
    from ui.web import deps

    await deps.get_form(request)
    deps.require_unlock(request)
    try:
        tenant.approve_tenant_registration(slug)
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

    await deps.get_form(request)
    deps.require_unlock(request)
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
    """Resend verification email."""
    from ui.web import deps

    await deps.get_form(request)
    deps.require_unlock(request)
    try:
        tenant.issue_email_verification(slug)
        deps.add_flash(request, f"Verification email resent for {slug}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/saas/tenants")
    deps.save_session(r, deps.get_session(request))
    return r
