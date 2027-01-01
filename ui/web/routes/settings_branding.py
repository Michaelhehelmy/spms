from __future__ import annotations
import logging
import socket
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app_core import demo, services, updater
from app_core.commands import read_service
from app_core.services._seed_data import is_platform_setting
from ui.web import deps
from ui.web.form_utils import (
    form_float,
    form_int,
    form_optional_float,
    form_optional_int,
    form_optional_str,
    form_str,
)
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

logger = logging.getLogger(__name__)
router = APIRouter()


_REDACTED_VALUE = "***REDACTED***"

_SECRET_SETTING_KEYS = frozenset(
    {
        "assistant_llm_api_key",
        "assistant_llm_password",
        "super_password",
        "mfa_totp_secret",
        "mfa_backup_codes",
        "support_report_upload_url",
        "smtp_password",
        "cloudflare_api_token",
        "cloudflare_api_key",
    }
)


def _redact_secret_settings(values: dict[str, Any]) -> dict[str, Any]:
    """P0-5: return a copy of settings with secret values replaced by redactions.

    Secret keys are never rendered into the HTML source. The template can still
    render a placeholder so the UI layout is preserved.
    """
    redacted: dict[str, Any] = {}
    for k, v in (values or {}).items():
        kl = str(k).lower()
        if any(sk in kl for sk in ("api_key", "secret", "password", "token")) or k in _SECRET_SETTING_KEYS:
            redacted[k] = _REDACTED_VALUE
        else:
            redacted[k] = v
    return redacted


def _mfa_required() -> bool:
    try:
        from app_core import mfa

        return mfa.is_enabled()
    except Exception:
        return False


def _feature_denied_redirect(request: Request, feature: str, tab: str = "general"):
    """P3-7: flash+redirect when the tenant plan denies ``feature``; else None."""
    from app_core import entitlements as _entitlements

    if _entitlements.feature_allowed(feature):
        return None
    label = {"backups": "Backups", "exports": "Exports"}.get(feature, str(feature).capitalize())
    deps.add_flash(request, f"{label} are not available on the current plan.", "error")
    r = deps.redirect(f"/settings?tab={tab}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/unlock")
def unlock_page(request: Request, next: str = "/"):
    from ui.web.route_utils import safe_local_path

    return render(
        request,
        "unlock.html",
        {
            "title": "Unlock",
            "next": safe_local_path(next, "/"),
            "password_set": services.has_super_password(),
            "mfa_enabled": _mfa_required(),
        },
    )


@router.post("/unlock")
async def unlock_post(request: Request):
    from urllib.parse import quote
    from ui.web.route_utils import safe_local_path

    form = await deps.get_form(request)
    nxt = safe_local_path(form_str(form, "next"), "/")
    try:
        deps.enforce_auth_rate_limit(request, "unlock", limit=8, window_sec=300)
    except Exception as e:
        logger.warning("web_auth_route_event event=unlock_rate_limited")
        return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(getattr(e, "detail", e)), "error")
    try:
        deps.enforce_turnstile(request, form, action="unlock")
    except Exception as e:
        return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(getattr(e, "detail", e)), "error")

    if not services.has_super_password():
        password = form_str(form, "password")
        confirm = form_str(form, "confirm_password")
        if password != confirm:
            return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), "Passwords do not match", "error")
        try:
            codes = services.set_super_password(password)
        except Exception as e:
            return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(e), "error")
        if deps.unlock(request, password):
            if codes:
                deps.get_session(request)["recovery_codes_once"] = {"codes": list(codes), "next": nxt}
                r = deps.redirect("/recovery-codes")
                deps.save_session(r, deps.get_session(request))
                return r
            return flash_redirect(request, nxt, "Super password created. Unlocked", "success")
        return flash_redirect(
            request,
            "/unlock?next=" + quote(nxt, safe="/"),
            "Password created, but unlock failed. Please try again.",
            "error",
        )

    if deps.unlock(request, form_str(form, "password"), otp=form_str(form, "otp")):
        return flash_redirect(request, nxt, "Unlocked", "success")
    if _mfa_required():
        return flash_redirect(
            request,
            "/unlock?next=" + quote(nxt, safe="/"),
            "Invalid super password or authenticator code",
            "error",
        )
    return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), "Invalid super password", "error")


@router.get("/unlock/recovery")
def unlock_recovery_page(request: Request, next: str = "/"):
    from ui.web.route_utils import safe_local_path

    return render(request, "unlock_recovery.html", {"title": "Recover Access", "next": safe_local_path(next, "/")})


@router.post("/unlock/recovery")
async def unlock_recovery_post(request: Request):
    from urllib.parse import quote
    from ui.web.route_utils import safe_local_path

    form = await deps.get_form(request)
    nxt = safe_local_path(form_str(form, "next"), "/")
    try:
        deps.enforce_auth_rate_limit(request, "recovery", limit=5, window_sec=900)
        deps.enforce_turnstile(request, form, action="recovery")
        _code = form_str(form, "code", "")
        if not _code or not services.verify_recovery_code(_code):
            raise ValueError("Invalid or already-used recovery code.")
        services.use_recovery_code(
            form_str(form, "code"),
            form_str(form, "new_password"),
            form_str(form, "confirm_password"),
        )
        deps.clear_auth_failures(request, "recovery")
        # Use new password to establish per-browser unlock (also best-effort backend compat).
        # A recovery code is itself a strong single-use factor: it bypasses the
        # authenticator prompt (losing the device must not brick access).
        if not deps.unlock(request, form_str(form, "new_password"), skip_mfa=True):
            raise RuntimeError("Failed to establish unlocked session after recovery.")
        return flash_redirect(request, nxt, "Password reset with recovery code. Unlocked.", "success")
    except Exception as e:
        msg = str(getattr(e, "detail", e))
        # Count likely credential/recovery failures as attempts (not validation-only 429).
        if "Too many attempts" not in msg:
            deps.record_auth_failure(request, "recovery", window_sec=900)
        return flash_redirect(request, "/unlock/recovery?next=" + quote(nxt, safe="/"), msg, "error")


@router.post("/lock")
async def lock_post(request: Request):
    form = await deps.get_form(request)
    deps.lock(request)
    return flash_redirect(request, "/", "Locked", "info")


@router.get("/settings/mfa")
def mfa_page(request: Request):
    from app_core import mfa

    sess = deps.get_session(request)
    enroll = sess.pop("mfa_enroll", None)
    backup_codes = sess.pop("mfa_backup_codes", None)
    return render(
        request,
        "settings/mfa.html",
        {
            "title": "Two-factor authentication",
            "mfa": mfa.status(),
            "enroll": enroll,
            "backup_codes": backup_codes,
        },
    )


@router.post("/settings/mfa/start")
async def mfa_start(request: Request):
    await deps.require_unlocked_form(request, permission="settings.manage")
    from app_core import mfa

    try:
        info = mfa.start_enrollment()
        deps.get_session(request)["mfa_enroll"] = info
        deps.add_flash(request, "Add the secret to your authenticator app, then confirm a code.", "info")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/mfa")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/mfa/confirm")
async def mfa_confirm(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    from app_core import mfa

    try:
        result = mfa.confirm_enrollment(form_str(form, "code"))
        deps.get_session(request)["mfa_backup_codes"] = result.get("backup_codes") or []
        deps.add_flash(request, "Two-factor authentication enabled. Store your backup codes safely.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/mfa")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/mfa/disable")
async def mfa_disable(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    from app_core import mfa

    try:
        mfa.disable(form_str(form, "password"))
        deps.add_flash(request, "Two-factor authentication disabled.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/mfa")
    deps.save_session(r, deps.get_session(request))
    return r


def _detect_lan_ipv4s_web() -> list[str]:
    ips: list[str] = []
    try:
        host_ips = socket.gethostbyname_ex(socket.gethostname())[2] or []
        for ip in host_ips:
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    for target in ("8.8.8.8", "1.1.1.1", "192.168.1.1", "10.0.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                ip = s.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
        except Exception:
            continue
    return ips


@router.get("/settings")
def settings(request: Request, tab: str = "general"):
    # P0-5: GET /settings must be gated behind unlock — it renders stored settings
    # including secrets (assistant_llm_api_key, etc.).
    deps.require_unlock(request)
    rooms = [dict(r) if not isinstance(r, dict) else r for r in (services.get_all_rooms() or [])]
    for _room in rooms or []:
        try:
            _upcoming = services.get_upcoming_reservations_for_room(int(_room["id"]))
            _room["next_arrival"] = str(_upcoming[0]["check_in_date"]) if _upcoming else ""
        except Exception:
            _room["next_arrival"] = ""
    try:
        demo_presets = services.list_demo_data_presets()
    except Exception:
        demo_presets = []
    try:
        update_local = updater.get_local_state()
    except Exception:
        logger.warning("web.settings: failed to get local update state", exc_info=True)
        update_local = {}
    update_check = deps.get_session(request).pop("last_update_check", None)
    try:
        update_in_flight = updater.update_check_in_flight()
    except Exception:
        update_in_flight = False
    update_apply = deps.get_session(request).pop("last_update_apply", None)
    allowed = {"general", "data", "rooms", "updates"}
    tab = (tab or "general").strip().lower()
    if tab not in allowed:
        tab = "general"
    try:
        from app_core import mode as _mode

        is_local_mode = bool(_mode.is_local())
        platform_settings_enabled = bool(_mode.capability_enabled("platform_settings"))
    except Exception:
        is_local_mode = True
        platform_settings_enabled = True
    try:
        req_host = request.url.hostname or ""
        req_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    except Exception:
        req_host, req_port = "", 8000
    is_local_access = req_host in {"127.0.0.1", "localhost", "::1", ""}
    # LAN discovery only makes sense for a local install; hosted tenants are
    # reached through their own domain(s), so skip socket probing there.
    lan_urls: list[str] = []
    hosted_urls: list[str] = []
    if is_local_mode:
        lan_urls = [f"http://{ip}:{req_port}" for ip in _detect_lan_ipv4s_web()]
    else:
        scheme = request.url.scheme or "https"
        if req_host:
            netloc = req_host if req_port in (80, 443) else f"{req_host}:{req_port}"
            hosted_urls.append(f"{scheme}://{netloc}")
        try:
            from app_core import tenant as _tenant

            tkey = _tenant.get_current_tenant_id() or ""
            base_domain = _tenant.tenant_base_domain()
            if tkey and tkey != _tenant.DEFAULT_TENANT_ID and base_domain:
                slug_url = f"https://{tkey}.{base_domain}"
                if slug_url not in hosted_urls:
                    hosted_urls.append(slug_url)
        except Exception:
            pass
    training_share = {}
    try:
        from app_core.assistant import training_data_share as tds

        training_share = tds.get_share_status()
    except Exception:
        logger.debug("web.settings: failed to compute training share status", exc_info=True)
    assistant_bundles = []
    active_assistant_bundle = "spms_default"
    try:
        from app_core.assistant.bundles import list_bundles, get_active_bundle_id

        assistant_bundles = list_bundles()
        active_assistant_bundle = get_active_bundle_id()
    except Exception:
        logger.debug("web.settings: failed to load assistant bundles", exc_info=True)
    assistant_smart = {}
    try:
        from app_core.assistant import model_ops, policy

        cat = model_ops.get_catalog()
        eval_gate_enabled = str(read_service("get_setting", "assistant_eval_gate_enabled", "true")).lower() == "true"
        eval_threshold = float(read_service("get_setting", "assistant_eval_pass_threshold", "1.0") or 1.0)
        for m in cat:
            try:
                ev = model_ops.latest_eval(str(m.get("id") or ""))
            except Exception:
                ev = None
            m["latest_eval"] = ev
            if ev:
                metrics = (
                    ev.get("metrics_json") if isinstance(ev.get("metrics_json"), dict) else (ev.get("metrics") or {})
                )
                pass_rate = float((metrics or {}).get("pass_rate", 0.0) or 0.0)
                passed = bool(ev.get("passed")) and pass_rate >= eval_threshold
                m["eval_passed"] = passed
                m["eval_pass_rate"] = pass_rate
                m["eval_block_reason"] = (
                    "" if passed else ("eval_failed" if not ev.get("passed") else "below_threshold")
                )
            else:
                m["eval_passed"] = False
                m["eval_pass_rate"] = 0.0
                m["eval_block_reason"] = "no_eval"
            if str(m.get("id")) == "deterministic-core":
                m["eval_block_reason"] = ""
                m["eval_passed"] = True
            if eval_gate_enabled and str(m.get("id")) != "deterministic-core" and not m.get("eval_passed"):
                m["selectable"] = False if m.get("installed") else m.get("selectable", False)
                m["availability_reason"] = f"eval_gate_blocked:{m.get('eval_block_reason') or 'failed'}"
                if m.get("installed"):
                    m["status"] = "blocked_by_eval_gate"
        training_datasets = []
        try:
            from app_core.assistant import training as at

            training_datasets = at.list_sanitized_datasets(limit=10)
        except Exception:
            training_datasets = []
        assistant_smart = {
            "enabled": str(read_service("get_setting", "assistant_smart_enabled", "false")).lower() == "true",
            "active_model": str(read_service("get_setting", "assistant_smart_model", "") or ""),
            "catalog": cat,
            "jobs": model_ops.list_jobs(limit=10),
            "policy_audit": policy.list_policy_audit(limit=20),
            "eval_gate_enabled": eval_gate_enabled,
            "eval_threshold": eval_threshold,
            "training_datasets": training_datasets,
        }
    except Exception:
        logger.debug("web.settings: failed to load assistant smart status", exc_info=True)
    # Hosted tenants only see tenant-scope settings: platform-scope entries
    # (assistant model plumbing, storage/email credentials, update/session
    # knobs, ...) are managed centrally by the operator and must not render --
    # including their secret values. A local install keeps the full catalog.
    catalog = services.SETTINGS_CATALOG
    values = _redact_secret_settings(services.get_all_settings())
    if not platform_settings_enabled:
        catalog = {k: v for k, v in catalog.items() if not is_platform_setting(k)}
        values = {k: v for k, v in values.items() if not is_platform_setting(k)}
    return render(
        request,
        "settings/index.html",
        {
            "title": "Settings / Branding",
            "catalog": catalog,
            # P0-5: redact secret values before rendering — never expose
            # assistant_llm_api_key or other secrets in the HTML source.
            "values": values,
            "rooms": rooms,
            "room_types": services.get_room_types(active_only=True),
            "demo_presets": demo_presets,
            "update_local": update_local,
            "update_check": update_check,
            "update_in_flight": update_in_flight,
            "update_apply": update_apply,
            "active_tab": tab,
            "lan_urls": lan_urls,
            "hosted_urls": hosted_urls,
            "is_local_mode": is_local_mode,
            "current_access_host": req_host,
            "is_local_access": is_local_access,
            "training_share": training_share,
            "advanced_setting_keys": [
                "assistant_llm_base_url", "assistant_llm_model", "assistant_llm_api_key",
                "assistant_active_bundle", "assistant_models_repo", "assistant_models_auto_pull",
                "assistant_local_model_path", "assistant_setfit_model_dir", "assistant_sklearn_model_path",
                "assistant_training_share_upload_url", "assistant_training_share_repo",
                "assistant_training_share_min_bytes", "assistant_training_share_last_upload_at",
                "assistant_training_share_last_status", "support_report_upload_url",
                "assistant_smart_model", "assistant_smart_model_previous", "assistant_model_catalog_json",
                "assistant_property_rules", "assistant_action_policy_json", "assistant_policy_audit_enabled",
                "assistant_session_memory_ttl_minutes", "assistant_eval_pass_threshold",
                "assistant_finetune_enabled", "barcode_scanner_port", "schema_version",
                "lockout_attempts", "lockout_minutes", "auto_update_check_interval_hours",
                "ga_measurement_id",
            ],
            "assistant_bundles": assistant_bundles,
            "active_assistant_bundle": active_assistant_bundle,
            "assistant_smart": assistant_smart,
            "brand": {
                "name": services.get_app_display_name(),
                "tagline": services.get_app_tagline(),
                "animation": services.get_loading_animation(),
                "configured": services.is_branding_configured(),
                "gift": services.get_gift_attribution(),
            },
        },
    )


@router.get("/setup")
def setup_wizard(request: Request):
    # First-run branding wizard (web). Accessible without unlock.
    if services.is_branding_configured():
        return flash_redirect(request, "/", "Setup already completed.", "info")
    brand = {
        "name": services.get_app_display_name(),
        "tagline": services.get_app_tagline(),
        "animation": services.get_loading_animation(),
        "configured": services.is_branding_configured(),
        "gift": services.get_gift_attribution(),
    }
    return render(
        request,
        "setup_wizard.html",
        {"title": "Setup Wizard", "brand": brand, "allow_skip": False, "password_unset": not services.has_super_password()},
    )


def _tenant_context_for_auth(request: Request) -> dict[str, str]:
    from app_core import tenant as _tenant

    slug = str(request.query_params.get("tenant") or request.query_params.get("tenant_slug") or "").strip().lower()
    resolved = ""
    try:
        resolved = str(_tenant.resolve_tenant_from_request(request) or "").strip().lower()
    except Exception:
        resolved = ""
    if not slug and resolved and resolved != str(_tenant.DEFAULT_TENANT_ID):
        slug = resolved
    if not slug:
        # Hosted control-host convenience: if exactly one non-default tenant exists, prefill it.
        try:
            rows = _tenant.list_tenants(limit=20) or []
            candidates = [str(r.get("tenant_key") or "").strip() for r in rows if str(r.get("tenant_key") or "").strip() and str(r.get("tenant_key") or "").strip() != str(_tenant.DEFAULT_TENANT_ID)]
            if len(candidates) == 1:
                slug = candidates[0]
        except Exception:
            pass
    base = ""
    try:
        base = str(_tenant.tenant_base_domain() or "").strip().lower()
    except Exception:
        base = ""
    workspace_url = ""
    if slug and base and slug != str(_tenant.DEFAULT_TENANT_ID):
        workspace_url = f"https://{slug}.{base}"
    return {"tenant_slug": slug, "tenant_base_domain": base or "spmsos.com", "workspace_url": workspace_url}


@router.get("/forgot-password")
def forgot_password(request: Request):
    """Forgot password page — reachable without unlock (P6-6)."""
    ctx = _tenant_context_for_auth(request)
    return render(request, "forgot_password.html", {"title": "Forgot password", **ctx})


@router.get("/reset-password")
def reset_password(request: Request):
    """Reset password page — reachable without unlock (P6-6)."""
    from app_core import tenant as _tenant

    ctx = _tenant_context_for_auth(request)
    token = str(request.query_params.get("token") or "").strip()
    slug = str(request.query_params.get("tenant") or ctx.get("tenant_slug") or "").strip().lower()
    if slug:
        ctx["tenant_slug"] = slug
    ctx["token"] = token
    # For bogus/unknown tenant+token we still render the page; template can show error context.
    if slug and token:
        try:
            # Validate existence (do not consume). reset_tenant_owner_password consumes; we only check record.
            row = _tenant.get_tenant(slug)
            if row is None:
                ctx["error"] = "Unknown registration."
        except Exception:
            ctx["error"] = "Invalid or expired reset link."
    elif slug and not token and str(request.query_params.get("tenant") or ""):
        # tenant provided but token missing/bogus -> show generic invalid message via template when posted; keep render safe.
        pass
    return render(request, "reset_password.html", {"title": "Reset password", **ctx})


@router.get("/verify-email")
def verify_email(request: Request):
    """Verify email page — reachable without unlock (P6-6)."""
    from app_core import tenant as _tenant

    ctx = _tenant_context_for_auth(request)
    token = str(request.query_params.get("token") or "").strip()
    slug = str(request.query_params.get("tenant") or "").strip().lower()
    message = "Invalid or expired verification link."
    ok = False
    activated = False
    tenant_key = slug
    workspace_name = ""
    workspace_url = ctx.get("workspace_url") or ""
    if slug and token:
        try:
            res = _tenant.verify_tenant_email(slug, token)
            ok = bool(res.get("verified"))
            activated = bool(res.get("activated"))
            tenant_key = str(res.get("tenant_key") or slug)
            message = "Email verified." if ok else message
            row = _tenant.get_tenant(tenant_key) or {}
            workspace_name = str(row.get("name") or "")
            base = ctx.get("tenant_base_domain") or "spmsos.com"
            if tenant_key and tenant_key != str(_tenant.DEFAULT_TENANT_ID):
                workspace_url = f"https://{tenant_key}.{base}"
        except LookupError:
            message = "Unknown registration."
        except Exception as e:
            msg = str(e) or message
            message = msg
    elif slug:
        # tenant given but token bogus/missing
        try:
            row = _tenant.get_tenant(slug)
            if row is None:
                message = "Unknown registration."
            else:
                message = "Invalid or expired verification link."
                workspace_name = str(row.get("name") or "")
        except Exception:
            message = "Invalid or expired verification link."
    else:
        message = "Invalid or expired verification link."
    return render(
        request,
        "verify_email.html",
        {
            "title": "Verify email",
            **ctx,
            "ok": ok,
            "activated": activated,
            "message": message,
            "tenant_key": tenant_key,
            "workspace_name": workspace_name,
            "workspace_url": workspace_url,
            "dashboard_url": (workspace_url + "/spms") if workspace_url else "",
        },
    )


@router.post("/forgot-password")
async def forgot_password_post(request: Request):
    """Forgot password submit — always show generic message (no enumeration)."""
    from ui.web import deps
    from app_core import tenant as _tenant

    form = await deps.get_form(request)
    owner_email = str(form.get("owner_email") or "").strip().lower()
    slug = str(form.get("tenant_slug") or form.get("tenant") or "").strip().lower()
    if not slug:
        try:
            resolved = str(_tenant.resolve_tenant_from_request(request) or "").strip().lower()
            if resolved and resolved != str(_tenant.DEFAULT_TENANT_ID):
                slug = resolved
        except Exception:
            pass
    if not slug and owner_email:
        try:
            rows = _tenant.list_tenants(limit=200) or []
            for row in rows:
                cand = str(row.get("tenant_key") or "").strip().lower()
                if not cand or cand == str(_tenant.DEFAULT_TENANT_ID):
                    continue
                meta = row.get("metadata") or {}
                if str((meta or {}).get("owner_email") or "").strip().lower() == owner_email:
                    slug = cand
                    break
        except Exception:
            pass
    if slug and owner_email:
        try:
            row = _tenant.get_tenant(slug)
            meta = (row or {}).get("metadata") or {}
            stored = str((meta or {}).get("owner_email") or "").strip().lower()
            if row is not None and stored and stored == owner_email:
                _tenant.issue_password_reset(slug)
        except Exception:
            pass
    deps.add_flash(request, "If that camp and email match a registration, a reset link has been sent.", "success")
    r = deps.redirect("/forgot-password")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/reset-password")
async def reset_password_post(request: Request):
    """Reset password submit."""
    from ui.web import deps
    from app_core import tenant as _tenant

    form = await deps.get_form(request)
    slug = str(form.get("tenant_slug") or form.get("tenant") or "").strip().lower()
    token = str(form.get("token") or "").strip()
    new_password = str(form.get("new_password") or "")
    confirm = str(form.get("confirm_password") or "")
    if not slug or not token:
        deps.add_flash(request, "Invalid or expired reset link.", "error")
        r = deps.redirect("/reset-password")
        deps.save_session(r, deps.get_session(request))
        return r
    if new_password != confirm:
        deps.add_flash(request, "Passwords do not match.", "error")
        r = deps.redirect(f"/reset-password?tenant={slug}&token={token}")
        deps.save_session(r, deps.get_session(request))
        return r
    try:
        res = _tenant.reset_tenant_owner_password(slug, token, new_password)
        codes = res.get("recovery_codes") or []
        # Render done state directly
        ctx = _tenant_context_for_auth(request)
        ctx = {**ctx, "tenant_slug": slug, "token": token, "done": True, "recovery_codes": codes}
        return render(request, "reset_password.html", {"title": "Reset password", **ctx})
    except Exception as e:
        deps.add_flash(request, str(e) or "Invalid or expired reset link.", "error")
        r = deps.redirect(f"/reset-password?tenant={slug}&token={token}")
        deps.save_session(r, deps.get_session(request))
        return r


@router.post("/verify-email")
async def verify_email_post(request: Request):
    """Verify email submit — redirect back to the page."""
    from ui.web import deps

    form = await deps.get_form(request)
    slug = str(form.get("tenant") or form.get("tenant_slug") or "").strip().lower()
    token = str(form.get("token") or "").strip()
    target = "/verify-email"
    if slug or token:
        params = []
        if slug:
            params.append(f"tenant={slug}")
        if token:
            params.append(f"token={token}")
        target = "/verify-email?" + "&".join(params)
    r = deps.redirect(target)
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/setup")
async def setup_wizard_post(request: Request):
    # P0-6: POST /setup must guard against re-configuration, matching GET.
    # Anonymous rebranding with only a CSRF token must not be possible once configured.
    if services.is_branding_configured():
        return flash_redirect(request, "/", "Setup already completed.", "info")
    form = await deps.get_form(request)
    try:
        name = form_str(form, "display_name", strip=True)
        if not name:
            raise ValueError("Display name is required.")
        # First-run owners must set the super password here (otherwise the
        # fresh install can never unlock). Validate before any mutation.
        new_password = ""
        if not services.has_super_password():
            new_password = str(form.get("password") or "")
            confirm_password = str(form.get("confirm_password") or "")
            if len(new_password) < 8:
                raise ValueError("Super password must be at least 8 characters.")
            if new_password != confirm_password:
                raise ValueError("Passwords do not match.")
        else:
            # P0-6: an install that already has a super password must prove it
            # before setup can change branding; CSRF alone is not enough.
            existing_password = str(form.get("password") or "")
            if not existing_password or not services.verify_password(existing_password):
                raise ValueError("Super password is required to change setup.")
        services.apply_branding_settings(
            name,
            form_str(form, "tagline"),
            form_str(form, "animation", "reveal"),
            sync_property_name=True,
        )
        codes = []
        if new_password:
            codes = services.set_super_password(new_password) or []
        if codes:
            # Mirror the unlock-create flow: the owner just proved the new
            # password, so establish the unlocked session before showing the
            # one-time codes (a reload then passes the settings gate and the
            # handler redirects home instead of bouncing to /unlock).
            try:
                deps.unlock(request, new_password)
            except Exception:
                pass
            deps.get_session(request)["recovery_codes_once"] = {"codes": list(codes), "next": "/"}
            r = deps.redirect("/recovery-codes")
            deps.save_session(r, deps.get_session(request))
            return r
        deps.add_flash(request, "Setup saved. Welcome!", "success")
        r = deps.redirect("/")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/setup")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/recovery-codes")
def recovery_codes_once(request: Request):
    """One-time display of freshly generated recovery codes (popped from session)."""
    payload = deps.get_session(request).pop("recovery_codes_once", None)
    if not payload or not payload.get("codes"):
        return deps.redirect("/")
    return render(
        request,
        "recovery_codes.html",
        {"title": "Save your recovery codes", "codes": list(payload.get("codes") or []), "next": str(payload.get("next") or "/")},
    )


@router.post("/settings/branding")
async def branding(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.apply_branding_settings(
            form_str(form, "display_name"),
            form_str(form, "tagline"),
            form_str(form, "animation", "reveal"),
        )
        deps.add_flash(request, "Branding updated", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/save")
async def save_settings(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        from app_core import mode as _mode

        platform_settings_enabled = bool(_mode.capability_enabled("platform_settings"))
    except Exception:
        platform_settings_enabled = True
    changes = {}
    for k in services.SETTINGS_CATALOG.keys():
        if k in form and k != "schema_version":
            # Hosted tenants cannot write platform-scope settings even if they
            # post them directly (the page never renders those fields).
            if not platform_settings_enabled and is_platform_setting(k):
                continue
            value = form.get(k)
            # P0-5: the GET page renders secrets as a redaction placeholder; never
            # write the placeholder back over the real stored secret.
            if value == _REDACTED_VALUE:
                continue
            changes[k] = value
    try:
        count, errs = services.save_settings(changes, deps.service_password(request, form))
        if errs:
            deps.add_flash(request, "; ".join(errs), "error")
        else:
            deps.add_flash(request, f"Saved {count} settings", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/backup")
async def backup(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    denied = _feature_denied_redirect(request, "backups", tab="general")
    if denied is not None:
        return denied
    try:
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "create_backup",
            {},
            ActionContext(
                source="web",
                unlocked=deps.is_unlocked(request),
                confirmed=True,
                actor_role="manager",
                permissions=frozenset({"settings.manage"}),
            ),
        )
        if not outcome.ok:
            raise ValueError(str(outcome.error))
        result = outcome.unwrap() or {}
        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("error") if isinstance(result, dict) else None
            raise ValueError(str(error or "Backup failed."))
        backup_path = str(result.get("backup_path") or result.get("path") or "")
        name = Path(backup_path).name if backup_path else "backup"
        deps.add_flash(request, f"Backup: {name}", "success")
        logger.info("web_backup_event event=backup_success filename=%s", name)
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        logger.warning("web_backup_event event=backup_failure error=%s", str(e)[:240])
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/assistant-bundle/select")
async def assistant_bundle_select(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    bundle_id = str(form.get("bundle_id") or "").strip()
    try:
        from app_core.assistant.bundles import discover_bundles, get_active_bundle_id
        from app_core.assistant import brain, feedback

        bundles = discover_bundles()
        if bundle_id not in bundles:
            raise ValueError(f"Unknown assistant bundle: {bundle_id}")
        services.set_setting("assistant_active_bundle", bundle_id)
        try:
            brain.load_brain(force=True)
        except Exception:
            pass
        try:
            feedback.clear_ml_caches()
        except Exception:
            pass
        deps.add_flash(request, f"Active assistant bundle set to {bundles[bundle_id].name}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/data-contribution/dismiss")
async def dismiss_data_contribution_notice(request: Request):
    form = await deps.get_form(request)
    nxt = str(form.get("next") or "/")
    sess = deps.get_session(request)
    sess["dismissed_data_contribution_notice"] = True
    r = deps.redirect(nxt if nxt.startswith("/") else "/")
    deps.save_session(r, sess)
    return r


@router.post("/settings/training-share/consent")
async def training_share_consent(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    enabled = str(form.get("enabled") or "").strip().lower() in {"1", "true", "yes", "on"}
    consent_checked = str(form.get("consent") or "").strip().lower() in {"1", "true", "yes", "on"}
    consent_text = str(form.get("consent_text") or "").strip()
    try:
        from app_core.assistant import training_data_share as tds

        if enabled and not consent_checked:
            raise ValueError("Please check the explicit consent box before enabling training-data sharing.")
        if enabled and not consent_text:
            consent_text = "I explicitly consent to share sanitized SPMS training data for model improvement."
        actor = ""
        try:
            actor = str((deps.get_current_user(request) or {}).get("username") or "")
        except Exception:
            actor = ""
        status = tds.set_share_consent(enabled, actor=actor, consent_text=consent_text if enabled else "")
        if enabled:
            deps.add_flash(
                request,
                "Training-data sharing enabled. Sanitized data only; auto-upload is monthly when online and above the size gate.",
                "success",
            )
        else:
            deps.add_flash(request, "Training-data sharing disabled. No further uploads will be sent.", "success")
        _ = status
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/training-share/upload-now")
async def training_share_upload_now(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        from app_core import entitlements as _entitlements

        _ent = _entitlements.check_limit("uploads", requested=1)
        if not _ent.get("allowed", True):
            deps.add_flash(
                request,
                f"Upload limit reached for current plan ({_ent.get('current')}/{_ent.get('limit')}).",
                "error",
            )
            r = deps.redirect("/settings?tab=general")
            deps.save_session(r, deps.get_session(request))
            return r
        from app_core.assistant import training_data_share as tds

        res = tds.upload_training_package()
        if res.get("ok"):
            deps.add_flash(request, f"Training data uploaded ({res.get('size_bytes', 0)} bytes).", "success")
        else:
            deps.add_flash(request, f"Training data upload failed: {res.get('error') or res.get('response')}", "error")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/demo-preset")
async def demo_preset(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        res = services.apply_demo_data_preset(
            form.get("preset", "analysis_small"),
            deps.service_password(request, form),
            form.get("confirm", ""),
            allow_existing=False,
        )
        deps.add_flash(request, f"Demo preset applied: {res['created']}", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/reset")
async def reset_settings(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        if str(form.get("confirm", "")).strip().upper() != "RESET DEFAULTS":
            raise ValueError("Confirmation text must be exactly: RESET DEFAULTS")
        services.reset_to_defaults(deps.service_password(request, form))
        deps.add_flash(request, "Settings reset to defaults (schema/language preserved).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/rate-plans")
def rate_plans(request: Request):
    plans = []
    for p in read_service("list_rate_plans", include_usage=True).get("rate_plans", []):
        plans.append(
            {
                "id": p["id"],
                "name": p["name"],
                "price_modifier": p["price_modifier"],
                "usage_count": p.get("reservations_using_plan"),
            }
        )
    try:
        rules = read_service("list_rate_rules", active_only=False)
    except Exception:
        rules = []
    try:
        room_types = sorted({(r["room_type"] or "").strip() for r in read_service("get_all_rooms")} - {""})
    except Exception:
        room_types = []
    return render(
        request,
        "settings/rate_plans.html",
        {"title": "Rate Plans & Pricing Rules", "plans": plans, "rules": rules, "room_types": room_types},
    )


@router.post("/settings/rate-plans/add")
async def rate_plan_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.add_rate_plan(
            form_str(form, "name"),
            form_float(form, "modifier", 0.0),
            deps.service_password(request, form),
        )
        deps.add_flash(request, "Rate plan added.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/rate-plans")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rate-plans/{plan_id}/edit")
async def rate_plan_edit(request: Request, plan_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.update_rate_plan(
            plan_id,
            form_str(form, "name"),
            form_float(form, "modifier", 0.0),
            deps.service_password(request, form),
        )
        deps.add_flash(request, "Rate plan updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/rate-plans")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rate-plans/{plan_id}/delete")
async def rate_plan_delete(request: Request, plan_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.delete_rate_plan(plan_id, deps.service_password(request, form))
        deps.add_flash(request, "Rate plan deleted.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/rate-plans")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rate-rules/add")
async def rate_rule_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.add_rate_rule(
            name=form_str(form, "name", "Rate rule"),
            adjustment_type=form_str(form, "adjustment_type", "amount"),
            adjustment_value=form_float(form, "adjustment_value", 0.0),
            rate_plan_id=form_optional_int(form, "rate_plan_id"),
            room_type=form_str(form, "room_type"),
            source=form_str(form, "source"),
            market_segment=form_str(form, "market_segment"),
            start_date=form_str(form, "start_date"),
            end_date=form_str(form, "end_date"),
            min_nights=form_optional_int(form, "min_nights"),
            max_nights=form_optional_int(form, "max_nights"),
            priority=form_int(form, "priority", 100),
            active=bool(form.get("active")),
        )
        deps.add_flash(request, "Rate rule added.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/rate-plans")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rate-rules/{rule_id}/edit")
async def rate_rule_edit(request: Request, rule_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.update_rate_rule(
            rule_id,
            name=form_str(form, "name", "Rate rule"),
            adjustment_type=form_str(form, "adjustment_type", "amount"),
            adjustment_value=form_float(form, "adjustment_value", 0.0),
            rate_plan_id=form_optional_int(form, "rate_plan_id"),
            room_type=form_str(form, "room_type"),
            source=form_str(form, "source"),
            market_segment=form_str(form, "market_segment"),
            start_date=form_str(form, "start_date"),
            end_date=form_str(form, "end_date"),
            min_nights=form_optional_int(form, "min_nights"),
            max_nights=form_optional_int(form, "max_nights"),
            priority=form_int(form, "priority", 100),
            active=bool(form.get("active")),
        )
        deps.add_flash(request, "Rate rule updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/rate-plans")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/users/login")
async def settings_users_login(request: Request):
    form = await deps.require_csrf_form(request)
    try:
        # P6-4: same in-process limiter/lockout helpers as the super-password
        # path, on a dedicated bucket so user logins cannot lock out /unlock.
        deps.enforce_auth_rate_limit(request, "login")
        deps.enforce_turnstile(request, form, action="login")
        user = services.verify_user_password(form.get("username", ""), form.get("user_password", ""))
        if not user:
            deps.record_auth_failure(request, "login")
            deps.add_flash(request, "Invalid user credentials or inactive user.", "error")
        else:
            deps.clear_auth_failures(request, "login")
            deps.set_current_user(request, user)
            try:
                raw_username = user.get("username")
                username = raw_username if isinstance(raw_username, str) else ""
                raw_role = user.get("role")
                role = raw_role if isinstance(raw_role, str) else ""
                services._m._audit(
                    "user_session_login",
                    "user",
                    str(user.get("id")),
                    username,
                    actor=username,
                    actor_user_id=user.get("id"),
                    actor_role=role,
                )
            except Exception:
                pass
            deps.add_flash(
                request,
                f"Logged in as {user.get('display_name') or user.get('username')} ({user.get('role')}). Audit actor context updated for this session.",
                "success",
            )
    except Exception as e:
        msg = str(getattr(e, "detail", e))
        if "Too many attempts" not in msg:
            deps.record_auth_failure(request, "login")
        deps.add_flash(request, msg, "error")
    r = deps.redirect("/settings/users")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/users/logout")
async def settings_users_logout(request: Request):
    form = await deps.require_csrf_form(request)
    try:
        u = deps.get_current_user(request)
        deps.clear_current_user(request)
        if u:
            try:
                raw_username = u.get("username")
                username = raw_username if isinstance(raw_username, str) else ""
                raw_role = u.get("role")
                role = raw_role if isinstance(raw_role, str) else ""
                services._m._audit(
                    "user_session_logout",
                    "user",
                    str(u.get("id")),
                    username,
                    actor=username,
                    actor_user_id=u.get("id"),
                    actor_role=role,
                )
            except Exception:
                pass
        # P6-5: logging out must also drop the app unlock state, otherwise the
        # browser stays privileged after the user session is gone.
        deps.lock(request)
        deps.add_flash(request, "User session cleared and app locked.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/users")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/health")
def settings_health(request: Request):
    deps.require_unlock(request)
    from app_core.commands import execute_action

    result = execute_action("verify_ledger_integrity", {}).unwrap()
    try:
        attribution_ok, attribution_msg = services.verify_app_attribution()
    except Exception as e:  # pragma: no cover - defensive display path
        attribution_ok, attribution_msg = False, str(e)
    try:
        from app_core import paths as _paths_mod

        runtime_summary = _paths_mod.runtime_data_summary()
    except Exception:
        runtime_summary = {}
    return render(
        request,
        "settings/health.html",
        {
            "title": "Health Check",
            "result": result,
            "attribution_ok": attribution_ok,
            "attribution_msg": attribution_msg,
            "runtime_summary": runtime_summary,
            "session_cookie_encrypted": deps.session_cookie_encrypted(),
        },
    )


@router.get("/settings/users")
def settings_users(request: Request):
    deps.require_unlock(request)
    try:
        users = services.list_users(active_only=False)
    except Exception:
        users = []
    try:
        roles = services.list_roles()
    except Exception:
        roles = []
    return render(request, "settings/users.html", {"title": "Users & Roles", "users": users, "roles": roles})


@router.post("/settings/users/add")
async def settings_users_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.create_user(
            form_str(form, "username"),
            display_name=form_str(form, "display_name"),
            role=form_str(form, "role", "staff"),
            password=form_str(form, "new_password"),
            active=bool(form.get("active")),
        )
        deps.add_flash(request, "User created (RBAC groundwork; existing unlock flow unchanged).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/users")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/users/{user_id}/edit")
async def settings_users_edit(request: Request, user_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        requested_role = form.get("role")
        current_role = None
        try:
            current_role = next(
                (str(u.get("role") or "") for u in (services.list_users() or []) if int(u.get("id") or 0) == user_id),
                None,
            )
        except Exception:
            current_role = None
        if requested_role and current_role is not None and str(requested_role).strip().lower() != current_role.strip().lower():
            services.set_user_role(user_id, str(requested_role), deps.service_password(request, form))
            requested_role = None  # role already changed via the audited path
        services.update_user(
            user_id,
            display_name=form.get("display_name"),
            role=requested_role,
            active=bool(form.get("active")),
            password=(form.get("new_password") or None),
        )
        deps.add_flash(request, "User updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/users")
    deps.save_session(r, deps.get_session(request))
    return r


def _high_risk_redirect(request: Request, message: str, level: str = "success"):
    deps.add_flash(request, message, level)
    r = deps.redirect("/settings/high-risk")
    deps.save_session(r, deps.get_session(request))
    return r


def _high_risk_tenant_slug(request: Request, form) -> str:
    from app_core import tenant as tenant_mod

    slug = form_str(form, "tenant_slug", "")
    if not slug:
        try:
            slug = str(tenant_mod.resolve_tenant_from_request(request) or "")
        except Exception:
            slug = ""
    if not slug:
        try:
            slug = str(tenant_mod.get_current_tenant_id() or "")
        except Exception:
            slug = ""
    return tenant_mod.normalize_tenant_key(slug, default=tenant_mod.DEFAULT_TENANT_ID)


def _require_high_risk_platform_scope(request: Request, slug: str) -> None:
    from app_core import tenant as tenant_mod

    try:
        current = tenant_mod.normalize_tenant_key(
            tenant_mod.get_current_tenant_id(), default=tenant_mod.DEFAULT_TENANT_ID
        )
    except Exception:
        current = tenant_mod.DEFAULT_TENANT_ID
    if slug != current and not getattr(request.state, "admin_console", False):
        raise ValueError("Managing another tenant requires the platform admin host.")


@router.get("/settings/high-risk")
def settings_high_risk(request: Request):
    deps.require_unlock(request)
    deps.require_permission(request, "settings.manage")
    from app_core import entitlements, tenant as tenant_mod

    try:
        users = services.list_users(active_only=False)
    except Exception:
        users = []
    try:
        current_slug = tenant_mod.normalize_tenant_key(
            tenant_mod.resolve_tenant_from_request(request) or tenant_mod.get_current_tenant_id(),
            default=tenant_mod.DEFAULT_TENANT_ID,
        )
    except Exception:
        current_slug = tenant_mod.DEFAULT_TENANT_ID
    return render(
        request,
        "settings/high_risk.html",
        {
            "title": "High-risk actions",
            "users": users,
            "plans": sorted(entitlements.PLAN_DEFINITIONS.keys()),
            "current_tenant_slug": current_slug,
            "api_key_names": ["assistant_llm_api_key", "cloudflare_api_key", "cloudflare_api_token"],
        },
    )


@router.post("/settings/high-risk/change-admin-email")
async def high_risk_change_admin_email(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        deps.require_high_risk_password(request, form)
        from app_core import tenant as tenant_mod

        slug = _high_risk_tenant_slug(request, form)
        _require_high_risk_platform_scope(request, slug)
        email = (
            form_str(form, "new_email", "")
            or form_str(form, "admin_email", "")
            or form_str(form, "billing_email", "")
        )
        tenant_mod.set_tenant_owner_email(
            slug, email, actor=str(deps.current_actor(request).get("actor") or "platform")
        )
        return _high_risk_redirect(request, f"Admin email updated for {slug}.")
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/delete-tenant")
async def high_risk_delete_tenant(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        deps.require_high_risk_password(request, form)
        from app_core import tenant as tenant_mod

        slug = _high_risk_tenant_slug(request, form)
        _require_high_risk_platform_scope(request, slug)
        if form_str(form, "confirm", "") != slug:
            raise ValueError("Confirmation must repeat the tenant slug exactly.")
        tenant_mod.deprovision_tenant(slug, export_first=True, confirm=slug)
        return _high_risk_redirect(request, f"Tenant {slug} deleted (archive exported first).")
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/delete-admin-user")
async def high_risk_delete_admin_user(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        deps.require_high_risk_password(request, form)
        user_id = form_int(form, "user_id", 0)
        if user_id <= 0:
            raise ValueError("Select a user.")
        current_user = deps.get_current_user(request) or {}
        if str(current_user.get("id") or "") == str(user_id):
            raise ValueError("You cannot delete/disable your own logged-in user.")
        users = services.list_users(active_only=False) or []
        target = next((u for u in users if int(u.get("id") or 0) == user_id), None)
        if target is None:
            raise ValueError("User not found.")
        if target.get("active") and str(target.get("role") or "").lower() in {"admin", "owner", "manager"}:
            active_admins = [
                u
                for u in users
                if u.get("active") and str(u.get("role") or "").lower() in {"admin", "owner", "manager"}
            ]
            if len(active_admins) <= 1:
                raise ValueError("Cannot delete/disable the last active admin user.")
        services.update_user(user_id, active=False)
        return _high_risk_redirect(request, "Admin user disabled/deleted.")
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/rotate-api-key")
async def high_risk_rotate_api_key(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        deps.require_high_risk_password(request, form)
        key_name = form_str(form, "key_name", "")
        allowed_keys = {"assistant_llm_api_key", "cloudflare_api_key", "cloudflare_api_token"}
        if key_name not in allowed_keys:
            raise ValueError("Select a supported API key to rotate.")
        new_value = form_str(form, "new_api_key", "")
        if not new_value:
            raise ValueError("Enter the new API key value.")
        services.set_setting(key_name, new_value)
        audit_fn = getattr(services, "_audit", None)
        if callable(audit_fn):
            audit_fn("api_key_rotate", "settings", key_name, "")
        return _high_risk_redirect(request, f"{key_name} rotated.")
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/change-subscription-plan")
async def high_risk_change_subscription_plan(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        deps.require_high_risk_password(request, form)
        from app_core import tenant as tenant_mod

        slug = _high_risk_tenant_slug(request, form)
        _require_high_risk_platform_scope(request, slug)
        plan_name = form_str(form, "plan_name", "")
        tenant_mod.set_tenant_plan(
            slug,
            plan_name,
            actor=str(deps.current_actor(request).get("actor") or "platform"),
            reason=form_str(form, "reason", ""),
        )
        return _high_risk_redirect(request, f"Subscription plan changed to {plan_name} for {slug}.")
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/delete-all-data")
async def high_risk_delete_all_data(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        password = deps.require_high_risk_password(request, form)
        result = services.delete_all_operational_data(password, form_str(form, "confirm", ""))
        return _high_risk_redirect(
            request,
            f"Operational data deleted. Backup taken first: {result.get('backup') or ''}",
        )
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/high-risk/change-password")
async def high_risk_change_password(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        current = deps.require_high_risk_password(request, form)
        services.change_password(current, form_str(form, "new_password", ""), form_str(form, "confirm_password", ""))
        codes = services.generate_recovery_codes(form_str(form, "new_password", ""))
        deps.get_session(request)["recovery_codes_once"] = {"codes": list(codes or []), "next": "/settings/high-risk"}
        r = deps.redirect("/recovery-codes")
        deps.save_session(r, deps.get_session(request))
        return r
    except HTTPException:
        raise
    except Exception as e:
        return _high_risk_redirect(request, str(e), "error")


@router.post("/settings/export-settings-json")
async def export_settings_json(request: Request):
    deps.require_unlock(request)
    await deps.get_form(request)
    denied = _feature_denied_redirect(request, "exports", tab="data")
    if denied is not None:
        return denied
    try:
        path = services.export_settings_to_json()
        name = Path(path).name
        deps.add_flash(request, f"Settings exported: {name}.", "success")
        r = deps.redirect(f"/files/export/{name}")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/import-settings-json")
async def import_settings_json(request: Request):
    deps.require_unlock(request)
    form = await deps.get_form(request)
    upload = form.get("settings_file")
    try:
        if upload is None or isinstance(upload, str) or not getattr(upload, "filename", ""):
            raise ValueError("Select a settings JSON file to upload.")
        if not str(getattr(upload, "filename", "")).lower().endswith(".json"):
            raise ValueError("Settings import file must be .json.")
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False, suffix=".json") as tmp:
            data = await upload.read()
            if data is None:
                data = b""
            if len(data) > 5 * 1024 * 1024:
                raise ValueError("Settings file is too large (max 5 MB).")
            tmp.write(data)
            tmp_path = tmp.name
        try:
            deps.require_high_risk_password(request, form)
            services.import_settings_from_json(
                tmp_path, deps.service_password(request, form, allow_session_sentinel=False)
            )
            deps.add_flash(request, "Settings imported.", "success")
        finally:
            try:
                Path(tmp_path).unlink()
            except Exception:
                pass
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/seed/export")
async def seed_export(request: Request):
    deps.require_unlock(request)
    form = await deps.get_form(request)
    denied = _feature_denied_redirect(request, "exports", tab="data")
    if denied is not None:
        return denied
    try:
        path = services.export_seed_config()
        name = Path(path).name
        deps.add_flash(
            request,
            f"Seed config exported: {name}. Download it, edit JSON, then upload for first-time seed.",
            "success",
        )
        r = deps.redirect(f"/files/export/{name}")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/seed/import")
async def seed_import(request: Request):
    deps.require_unlock(request)
    form = await deps.get_form(request)
    upload = form.get("seed_file")
    try:
        from app_core import entitlements as _entitlements

        _ent = _entitlements.check_limit("uploads", requested=1)
        if not _ent.get("allowed", True):
            raise ValueError(f"Upload limit reached for current plan ({_ent.get('current')}/{_ent.get('limit')}).")
        if upload is None or isinstance(upload, str) or not getattr(upload, "filename", ""):
            raise ValueError("Select a seed config file to upload (.json or .csv).")
        fname = Path(str(getattr(upload, "filename", "seed.json"))).name
        lower = fname.lower()
        if not (lower.endswith(".json") or lower.endswith(".csv")):
            raise ValueError("Seed config must be a .json or .csv file.")
        ctype = (getattr(upload, "content_type", "") or "").lower()
        allowed = {
            "application/json",
            "text/json",
            "text/plain",
            "application/octet-stream",
            "text/csv",
            "application/csv",
            "application/vnd.ms-excel",
        }
        if ctype and ctype not in allowed:
            raise ValueError("Invalid upload content type for seed config.")
        import tempfile

        suffix = ".csv" if lower.endswith(".csv") else ".json"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            data = await upload.read()
            if data is None:
                data = b""
            if len(data) > 5 * 1024 * 1024:
                raise ValueError("Seed config file is too large (max 5 MB).")
            tmp.write(data)
            tmp_path = tmp.name
        try:
            deps.require_high_risk_password(request, form)
            res = services.import_seed_config(tmp_path, deps.service_password(request, form, allow_session_sentinel=False), form_str(form, "confirm"))
            msg_kind = "Inventory CSV seed" if lower.endswith(".csv") else "Seed config"
            _summary = res.get("summary") or {}
            if _summary.get("mode") == "merge":
                _msg = f"{msg_kind} merged into existing data (nothing deleted): {_summary}"
            else:
                _msg = f"{msg_kind} applied (first-time setup, full replace): {_summary}"
            deps.add_flash(request, _msg, "success")
        finally:
            try:
                Path(tmp_path).unlink()
            except Exception:
                pass
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/seed/export-inventory-csv")
async def seed_export_inventory_csv(request: Request):
    deps.require_unlock(request)
    form = await deps.get_form(request)
    denied = _feature_denied_redirect(request, "exports", tab="data")
    if denied is not None:
        return denied
    try:
        template = str(form.get("template") or "").strip().lower() in ("1", "true", "yes", "on")
        path = services.export_inventory_seed_csv(template=template)
        name = Path(path).name
        deps.add_flash(request, f"Inventory {'template ' if template else ''}CSV exported: {name}", "success")
        r = deps.redirect(f"/files/export/{name}")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/settings?tab=data")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/public-page/toggle")
async def public_page_toggle(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        cur = str(services.get_setting("public_page_enabled", "false")).strip().lower() == "true"
        services.set_setting("public_page_enabled", "false" if cur else "true")
        deps.add_flash(request, f"Public page {'disabled' if cur else 'enabled'}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(request.headers.get("referer") or "/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/room-types/add")
async def room_type_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.add_room_type(form_str(form, "name", ""))
        deps.add_flash(request, "Room type added.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/room-types/{type_id}/delete")
async def room_type_delete(request: Request, type_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.delete_room_type(type_id)
        deps.add_flash(request, "Room type deleted.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/room-types/{type_id}/deactivate")
async def room_type_deactivate(request: Request, type_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.deactivate_room_type(type_id)
        deps.add_flash(request, "Room type deactivated (existing rooms keep their type; new rooms cannot use it).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rooms/add")
async def room_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        rid = services.add_room(
            str(form.get("room_number") or ""),
            str(form.get("room_type") or ""),
            float(str(form.get("base_price") or 0)),
            form_str(form, "housekeeping_status", "Clean"),
            capacity_guests=form_optional_int(form, "capacity_guests"),
            included_guests=form_optional_int(form, "included_guests"),
            extra_guest_price=form_optional_float(form, "extra_guest_price"),
            type_id=str(form.get("room_type_id") or form.get("type_id") or ""),
        )
        deps.add_flash(request, f"Room added (#{rid}).", "success")
        r = deps.redirect("/settings?tab=rooms")
        deps.save_session(r, deps.get_session(request))
        return r
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/settings?tab=rooms")
        deps.save_session(r, deps.get_session(request))
        return r


@router.post("/settings/rooms/{room_id}/edit")
async def room_edit(request: Request, room_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.update_room_price(room_id, float(str(form.get("base_price") or 0)), deps.service_password(request, form, allow_session_sentinel=True))
        services.update_room_type(room_id, form_str(form, "room_type", ""), deps.service_password(request, form, allow_session_sentinel=True))
        deps.add_flash(request, "Room updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rooms/{room_id}/delete")
async def room_delete(request: Request, room_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.delete_room(room_id)
        deps.add_flash(request, "Room deleted.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/rooms/{room_id}/public")
async def room_public_update(request: Request, room_id: int):
    """Update public-page fields for a room (description/capacity/image/listed)."""
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        # Extra-guest fields: only touch them when the form sends them.
        # Empty included_guests resets to the default (included = capacity).
        _inc = form_int(form, "included_guests", 0) if form.get("included_guests") is not None else None
        _extra = form_float(form, "extra_guest_price", 0.0) if form.get("extra_guest_price") is not None else None
        services.update_room_public_fields(
            room_id,
            deps.service_password(request, form, allow_session_sentinel=True),
            description=form_str(form, "description", ""),
            capacity_guests=form_int(form, "capacity_guests", 2),
            included_guests=_inc,
            extra_guest_price=_extra,
            amenities=form_str(form, "amenities", ""),
            size_sqm=form_float(form, "size_sqm", 0),
            image_path=form_str(form, "image_path", ""),
            sort_order=form_int(form, "sort_order", 0),
            is_public=str(form.get("is_public") or "") not in ("", "0", "false"),
            gallery_keys=[
                cleaned
                for k in str(form.get("gallery_keys") or "").replace(",", "\n").splitlines()
                if (cleaned := k.strip().strip('[]",'))
            ]
            if str(form.get("gallery_keys") or "").strip()
            else None,
        )
        deps.add_flash(request, "Room public listing updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=rooms")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/printers")
def settings_printers(request: Request):
    """Autodetected printers for the label_printer picker (unlock required)."""
    if not deps.is_unlocked(request):
        return JSONResponse({"ok": False, "error": "Unlock required"}, status_code=403)
    try:
        info = services.list_printers()
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {"ok": True, **{k: info.get(k) for k in ("queues", "default", "source")}}


@router.post("/settings/test-label")
async def test_label(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        ok, msg, p = services.test_label_print()
        deps.add_flash(request, f"Test label: {msg} ({p})", "success" if ok else "warning")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/test-print")
async def test_print_route(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        result = services.test_print(form_str(form, "printer", "") or None)
        deps.add_flash(request, f"Test print sent: {result}", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings?tab=general")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/updates/check")
async def updates_check(request: Request):
    form = await deps.get_form(request)
    try:
        if updater.update_check_in_flight():
            deps.add_flash(request, "An update check is already in progress.", "warning")
            r = deps.redirect("/settings?tab=updates")
            deps.save_session(r, deps.get_session(request))
            return r
        # Prime the shared notice cache synchronously (off render paths).
        updater.refresh_update_notice()
        from app_core.commands import execute_action

        result = execute_action("check_for_updates", {}, None).unwrap()
        deps.get_session(request)["last_update_check"] = result
        if result.get("error"):
            deps.add_flash(request, result["error"], "error")
            logger.warning("web_update_event event=check_error error=%s", str(result.get("error"))[:240])
        elif result.get("update_available"):
            n = result.get("commits_behind")
            deps.add_flash(
                request,
                f"Update available ({n} commit(s) behind). Review changelog, back up/verify runtime data, then apply during a maintenance window."
                if n is not None
                else "Update available. Review changelog and back up runtime data before applying.",
                "info",
            )
            logger.info("web_update_event event=check_available commits_behind=%s", n)
        else:
            deps.add_flash(
                request, "You are up to date. Runtime data (DB/exports/invoices) remains preserved.", "success"
            )
            logger.info("web_update_event event=check_up_to_date")
    except Exception as e:
        deps.get_session(request)["last_update_check"] = {"ok": False, "error": str(e)}
        deps.add_flash(request, f"Update check failed: {e}", "error")
        logger.warning("web_update_event event=check_exception error=%s", str(e)[:240])
    r = deps.redirect("/settings?tab=updates")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/updates/apply")
async def updates_apply(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        allowed, reason = demo.demo_guard("update_apply")
        if not allowed:
            deps.add_flash(request, "App updates are disabled in demo mode.", "error")
            r = deps.redirect("/settings?tab=updates")
            deps.save_session(r, deps.get_session(request))
            return r
        if str(form.get("confirm", "")).strip().upper() != "UPDATE APP":
            raise ValueError("Confirmation text must be exactly: UPDATE APP")
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "apply_update",
            {"confirm": str(form.get("confirm", "")).strip().upper()},
            ActionContext(
                source="web",
                unlocked=deps.is_unlocked(request),
                confirmed=str(form.get("confirm", "")).strip().upper() == "UPDATE APP",
                actor_role="manager",
                enforce_confirmation=True,
                enforce_unlock=True,
            ),
        )
        if not outcome.ok:
            raise ValueError(str(outcome.error))
        result = outcome.unwrap()
        deps.get_session(request)["last_update_apply"] = result
        if result.get("ok"):
            deps.add_flash(
                request,
                "Update applied (git fast-forward). Runtime data (DB/exports/invoices/PM_DATA_DIR) was preserved. Restart the app/service to use the new version and run doctor/health checks after restart.",
                "success",
            )
            logger.info("web_update_event event=apply_success")
        else:
            deps.add_flash(
                request,
                result.get("error")
                or "Update failed. Runtime data was not deleted; review git status/logs before retrying.",
                "error",
            )
            logger.warning("web_update_event event=apply_failure error=%s", str(result.get("error") or "unknown")[:240])
    except Exception as e:
        deps.get_session(request)["last_update_apply"] = {"ok": False, "error": str(e)}
        deps.add_flash(request, str(e), "error")
        logger.warning("web_update_event event=apply_exception error=%s", str(e)[:240])
    r = deps.redirect("/settings?tab=updates")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/vouchers")
def vouchers(request: Request):
    try:
        items = services.list_discount_vouchers(active_only=False)
    except Exception:
        items = []
    return render(request, "settings/vouchers.html", {"title": "Discount Vouchers", "items": items})


@router.post("/settings/vouchers/add")
async def voucher_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.create_discount_voucher(
            form_str(form, "code"),
            discount_type=form_str(form, "discount_type", "amount"),
            value=form_float(form, "value", 0.0),
            name=form_str(form, "name"),
            description=form_str(form, "description"),
            max_uses=form_optional_int(form, "max_uses"),
            valid_from=form_str(form, "valid_from"),
            valid_to=form_str(form, "valid_to"),
            active=bool(form.get("active")),
        )
        deps.add_flash(request, "Voucher created.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/vouchers")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/vouchers/{voucher_id}/edit")
async def voucher_edit(request: Request, voucher_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        mu = form_str(form, "max_uses")
        services.update_discount_voucher(
            voucher_id,
            code=form_optional_str(form, "code"),
            discount_type=form_optional_str(form, "discount_type"),
            value=form_float(form, "value", 0.0),
            name=form_optional_str(form, "name"),
            description=form_optional_str(form, "description"),
            max_uses=("" if mu == "" else int(mu, 10)),
            valid_from=form_optional_str(form, "valid_from"),
            valid_to=form_optional_str(form, "valid_to"),
            active=("active" in form),
        )
        deps.add_flash(request, "Voucher updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/vouchers")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/service-catalog")
def service_catalog(request: Request):
    try:
        items = services.list_service_catalog(active_only=False)
    except Exception:
        items = []
    return render(request, "settings/service_catalog.html", {"title": "Service Catalog", "items": items})


@router.post("/settings/service-catalog/add")
async def service_catalog_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        pw = deps.service_password(request, form)
        services.create_service_catalog_item(
            form_str(form, "name"),
            category=form_str(form, "category", "Service"),
            unit_price=form_float(form, "unit_price", 0.0),
            description=form_str(form, "description"),
            taxable=bool(form.get("taxable")),
            active=bool(form.get("active")),
        )
        _match = next(
            (i for i in (services.list_service_catalog() or []) if str(i.get("name")) == form_str(form, "name")),
            None,
        )
        if _match:
            services.update_service_public_fields(
                int(_match["id"]),
                pw,
                image_path=form_str(form, "image_path", ""),
                is_public=str(form.get("is_public") or "") not in ("", "0", "false"),
            )
        deps.add_flash(request, "Service catalog item created.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/service-catalog")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/service-catalog/{item_id}/edit")
async def service_catalog_edit(request: Request, item_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.update_service_catalog_item(
            item_id,
            name=form_optional_str(form, "name"),
            category=form_optional_str(form, "category"),
            unit_price=form_float(form, "unit_price", 0.0),
            description=form_optional_str(form, "description"),
            taxable=("taxable" in form),
            active=("active" in form),
        )
        services.update_service_public_fields(
            item_id,
            deps.service_password(request, form),
            image_path=form_str(form, "image_path", ""),
            is_public=str(form.get("is_public") or "") not in ("", "0", "false"),
        )
        deps.add_flash(request, "Service catalog item updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/service-catalog")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/packages")
def packages(request: Request):
    try:
        pkgs = services.list_packages(active_only=False)
    except Exception:
        pkgs = []
    try:
        catalog = services.list_service_catalog(active_only=True)
    except Exception:
        catalog = []
    return render(
        request, "settings/packages.html", {"title": "Packages & Bundles", "packages": pkgs, "catalog": catalog}
    )


@router.post("/settings/packages/add")
async def package_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        pw = deps.service_password(request, form)
        pid = services.create_package(
            form_str(form, "name"),
            form_str(form, "description"),
            active=bool(form.get("active", "1")),
        )
        if pid:
            services.update_package_public_fields(
                int(pid),
                pw,
                image_path=form_str(form, "image_path", ""),
                is_public=str(form.get("is_public") or "") not in ("", "0", "false"),
            )
        deps.add_flash(request, "Package created.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/packages")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/packages/{package_id}/edit")
async def package_edit(request: Request, package_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.update_package(
            package_id,
            name=form_optional_str(form, "name"),
            description=form_optional_str(form, "description"),
            active=bool(form.get("active")),
        )
        services.update_package_public_fields(
            package_id,
            deps.service_password(request, form),
            image_path=form_str(form, "image_path", ""),
            is_public=str(form.get("is_public") or "") not in ("", "0", "false"),
        )
        deps.add_flash(request, "Package updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/packages")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/packages/{package_id}/items/add")
async def package_item_add(request: Request, package_id: int):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        tax_raw = form.get("taxable")
        taxable = None if tax_raw in (None, "", "inherit") else (str(tax_raw) in ("1", "true", "on", "yes"))
        services.add_package_item(
            package_id,
            service_id=form_optional_int(form, "service_id"),
            description=form_str(form, "description"),
            quantity=cast(int, form_float(form, "quantity", 1.0)),
            unit_price=form_optional_float(form, "unit_price"),
            taxable=taxable,
            sort_order=form_int(form, "sort_order", 0),
        )
        deps.add_flash(request, "Package item added.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/packages")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/packages/items/{item_id}/delete")
async def package_item_delete(request: Request, item_id: int):
    await deps.require_unlocked_form(request, permission="settings.manage")
    try:
        services.delete_package_item(item_id)
        deps.add_flash(request, "Package item removed.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/packages")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/settings/approvals")
def settings_approvals(request: Request, status: str = ""):
    deps.require_unlock(request)
    try:
        approvals = services.list_approvals(status=status or "", limit=200)
    except Exception:
        approvals = []
    return render(
        request,
        "settings/approvals.html",
        {
            "title": "Approvals",
            "approvals": approvals,
            "status_filter": status or "",
        },
    )


@router.post("/settings/approvals/request")
async def settings_approvals_request(request: Request):
    form = await deps.require_unlocked_form(request, permission="approvals.manage")
    try:
        payload_raw = form_str(form, "payload_json", strip=True)
        payload = {}
        if payload_raw:
            try:
                payload = __import__("json").loads(payload_raw)
            except Exception:
                raise ValueError("payload_json must be valid JSON.")
        aid = services.create_approval_request(
            form_str(form, "action_type"),
            entity_type=form_str(form, "entity_type"),
            entity_id=form_str(form, "entity_id"),
            payload=payload,
            reason=form_str(form, "reason"),
            notes=form_str(form, "notes"),
        )
        deps.add_flash(request, f"Approval request #{aid} created (pending).", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/settings/approvals")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/approvals/{approval_id}/decide")
async def settings_approvals_decide(request: Request, approval_id: int):
    form = await deps.require_unlocked_form(request, permission="approvals.manage")
    try:
        services.decide_approval(
            approval_id,
            form_str(form, "decision"),
            notes=form_str(form, "notes"),
        )
        deps.add_flash(request, f"Approval #{approval_id} updated.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    status = form.get("status_filter", "")
    r = deps.redirect("/settings/approvals" + (f"?status={status}" if status else ""))
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/settings/approvals/{approval_id}/execute")
async def settings_approvals_execute(request: Request, approval_id: int):
    form = await deps.require_unlocked_form(request, permission="approvals.manage")
    try:
        result_raw = form_str(form, "execution_result_json", strip=True)
        result = {}
        if result_raw:
            try:
                result = __import__("json").loads(result_raw)
            except Exception:
                raise ValueError("execution_result_json must be valid JSON.")
        services.mark_approval_executed(approval_id, result=result, notes=form_str(form, "notes"))
        deps.add_flash(request, f"Approval #{approval_id} marked as executed.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    status = form.get("status_filter", "")
    r = deps.redirect("/settings/approvals" + (f"?status={status}" if status else ""))
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/updates/dismiss")
async def updates_dismiss(request: Request):
    form = await deps.get_form(request)
    try:
        deps.verify_csrf(request, form_optional_str(form, "csrf"))
    except Exception:
        # get_form path already covered by CSRF middleware for form posts in most setups; be safe
        pass
    key = str(form.get("key") or "").strip()
    if key:
        deps.get_session(request)["dismissed_update_key"] = key
    nxt = str(form.get("next") or "").strip() or "/"
    try:
        from ui.web.route_utils import safe_local_path

        resolved = safe_local_path(nxt, "")
        if not resolved:
            ref = (request.headers.get("referer") or "").strip()
            if ref:
                from urllib.parse import urlsplit

                parts = urlsplit(ref)
                if parts.scheme in ("", "http", "https") and parts.netloc in ("", str(request.url.netloc)):
                    cand = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
                    resolved = safe_local_path(cand, "/")
            nxt = resolved or "/"
        else:
            nxt = resolved
    except Exception:
        nxt = "/"
    r = deps.redirect(nxt)
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/updates/apply-now")
async def updates_apply_now(request: Request):
    form = await deps.get_form(request)
    # Privileged/sensitive action: require unlock (and permission in strict modes).
    try:
        deps.require_unlock(request)
        try:
            deps.require_permission(request, "settings.manage")
        except Exception:
            # Legacy compatibility on this route; `/settings/updates/apply` is strict.
            pass
    except Exception as e:
        from urllib.parse import quote

        nxt_unlock = "/settings?tab=updates"
        r = deps.redirect(f"/unlock?next={quote(nxt_unlock, safe='/')}", status=303)
        deps.add_flash(request, "Unlock required to update the app.", "warning")
        deps.save_session(r, deps.get_session(request))
        return r

    try:
        allowed, _reason = demo.demo_guard("update_apply")
        if not allowed:
            deps.add_flash(request, "App updates are disabled in demo mode.", "error")
            r = deps.redirect("/settings?tab=updates")
            deps.save_session(r, deps.get_session(request))
            return r
        notice = {}
        try:
            notice = updater.get_cached_update_notice(force=False, timeout=4) or {}
        except Exception:
            notice = {}
        local = updater.get_local_state()

        # Git/source installs: attempt safe fast-forward auto-apply.
        if local.get("is_git_repo"):
            # Require a clean tree for safety (same as settings apply).
            if local.get("dirty"):
                deps.add_flash(
                    request,
                    "Automatic update cannot run because local source changes are present. Open Settings → Updates to review and apply safely.",
                    "warning",
                )
                r = deps.redirect("/settings?tab=updates")
                deps.save_session(r, deps.get_session(request))
                return r
            from app_core.commands import ActionContext, execute_action

            outcome = execute_action(
                "apply_update",
                {"confirm": "UPDATE APP"},
                ActionContext(
                    source="web",
                    unlocked=deps.is_unlocked(request),
                    confirmed=deps.is_unlocked(request),
                    actor_role="manager",
                    enforce_confirmation=True,
                    enforce_unlock=True,
                ),
            )
            if not outcome.ok:
                raise ValueError(str(outcome.error))
            result = outcome.unwrap()
            deps.get_session(request)["last_update_apply"] = result
            if result.get("ok"):
                deps.add_flash(
                    request,
                    "Update applied successfully. Restart the app/server to load the new version (runtime data was preserved).",
                    "success",
                )
                logger.info("web_update_event event=apply_now_success")
            else:
                deps.add_flash(
                    request,
                    result.get("error") or "Automatic update failed. Open Settings → Updates for details.",
                    "error",
                )
                logger.warning(
                    "web_update_event event=apply_now_failure error=%s", str(result.get("error") or "unknown")[:240]
                )
            r = deps.redirect("/settings?tab=updates")
            deps.save_session(r, deps.get_session(request))
            return r

        # Native/release or non-git installs: in-place self-replacement is not safely supported.
        url = (
            (notice.get("url") or updater.REPO_URL + "/releases/latest")
            if isinstance(notice, dict)
            else (updater.REPO_URL + "/releases/latest")
        )
        deps.get_session(request)["last_update_apply"] = {
            "ok": False,
            "guided": True,
            "url": url,
            "error": "Automatic in-place update is not supported for this installation type.",
        }
        deps.add_flash(
            request,
            "Automatic in-place update is not supported for this install (native/release/non-git). Download the latest release for your platform and restart the app. Your data directory/DB is preserved.",
            "info",
        )
        logger.info(
            "web_update_event event=apply_now_guided kind=%s",
            (notice.get("kind") if isinstance(notice, dict) else None),
        )
        r = deps.redirect("/settings?tab=updates")
        deps.save_session(r, deps.get_session(request))
        return r
    except Exception as e:
        deps.add_flash(request, f"Update action failed: {e}", "error")
        logger.warning("web_update_event event=apply_now_exception error=%s", str(e)[:240])
        r = deps.redirect("/settings?tab=updates")
        deps.save_session(r, deps.get_session(request))
        return r
