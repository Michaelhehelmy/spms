"""Web dependencies: sessions, CSRF, auth, flash messages, safe file paths.

Session cookie formats (P6-16):
- ``v2.<fernet token>``: signed *and* encrypted, used whenever the optional
  ``cryptography`` package is installed (key derived from the web secret).
- legacy ``<itsdangerous token>``: signed only. Still accepted on read so
  existing sessions survive the upgrade; the next response rewrites them in
  the v2 format. Without ``cryptography`` the legacy format stays in use and a
  clear warning is logged at startup (HttpOnly/Secure/HTTPS still apply).
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeSerializer

from app_core import paths, services

try:
    from app_core import mode as _app_mode
except Exception:
    _app_mode = None
try:
    from app_core import cloudflare as _cloudflare
except Exception:
    _cloudflare = None

SESSION_COOKIE = "pm_session"
logger = logging.getLogger(__name__)
# Secret/cookie hardening
_SECRET_ENV = "PM_WEB_SECRET_KEY"
_ALLOW_INSECURE_ENV = "PM_WEB_ALLOW_INSECURE_DEV"
SECRET_KEY = os.environ.get(_SECRET_ENV)
_insecure_dev = False
if not SECRET_KEY:
    host_hint = os.environ.get("HOST") or os.environ.get("PM_WEB_HOST") or "127.0.0.1"
    non_local = host_hint not in ("127.0.0.1", "localhost", "::1")
    allow_insecure = os.environ.get(_ALLOW_INSECURE_ENV) == "1"
    if non_local and not allow_insecure:
        raise RuntimeError(
            "PM_WEB_SECRET_KEY must be set for non-local web deployment. "
            "Set PM_WEB_ALLOW_INSECURE_DEV_SECRET=1 only for explicit local/dev override."
        )
    # Never use a hardcoded fallback secret. Generate an ephemeral per-process
    # secret (sessions invalidate on restart) for local/dev and explicit override cases.
    SECRET_KEY = secrets.token_urlsafe(48)
    _insecure_dev = True
    if allow_insecure:
        stderr_msg = (
            "[pm-web] WARNING: using an insecure ephemeral development web session key (explicit local/dev override)."
        )
        warn_code = "insecure_dev_session_override"
    else:
        stderr_msg = "[pm-web] WARNING: web session key not configured; using an ephemeral per-process development key."
        warn_code = "insecure_dev_session"
    print(stderr_msg, file=sys.stderr)
    logger.warning(
        "web_session_config_warning code=%s host_scope=%s ephemeral=%s",
        warn_code,
        "non_local" if non_local else "local",
        True,
    )
elif len(SECRET_KEY) < 32:
    _insecure_dev = True
    print(
        "[pm-web] WARNING: configured web session key is short; use a strong random key in production.",
        file=sys.stderr,
    )
    logger.warning("web_session_config_warning code=short_session_key")

_serializer = URLSafeSerializer(SECRET_KEY, salt="pm-session")
_SESSION_V2_PREFIX = "v2."


def _session_fernet():
    """Fernet for cookie payload encryption, or None when cryptography is absent.

    ``itsdangerous`` signs but does not encrypt: without encryption the session
    JSON (unlock timestamp, cart, assistant history) is readable by the client.
    We therefore encrypt with a key derived from SECRET_KEY when the optional
    ``cryptography`` package is installed, and keep the signed-only format as a
    documented fallback (HttpOnly + Secure + HTTPS remain mandatory).
    """
    try:
        import base64
        import hashlib

        from cryptography.fernet import Fernet

        key = base64.urlsafe_b64encode(hashlib.sha256((SECRET_KEY or "").encode("utf-8")).digest())
        return Fernet(key)
    except Exception:
        return None


_fernet = _session_fernet()
if _fernet is None:
    # Explicit, loud degradation (P6-16): a signed-only cookie is readable by
    # the client. HttpOnly/Secure/HTTPS still apply, but install `cryptography`
    # for cookie confidentiality.
    print(
        "[pm-web] WARNING: 'cryptography' is not installed; the session cookie is signed but NOT encrypted "
        "(its payload is readable by the client). Install cryptography for encrypted session cookies.",
        file=sys.stderr,
    )
    logger.warning("web_session_cookie_unencrypted reason=cryptography_missing")


def session_cookie_encrypted() -> bool:
    """True when the session cookie payload is encrypted (not just signed)."""
    return _fernet is not None


def _encode_session(data: dict[str, Any]) -> str:
    if _fernet is not None:
        import json

        token = _fernet.encrypt(json.dumps(data, separators=(",", ":"), default=str).encode("utf-8"))
        return _SESSION_V2_PREFIX + token.decode("ascii")
    return _serializer.dumps(data)


def _decode_session(raw: str) -> dict[str, Any]:
    if raw.startswith(_SESSION_V2_PREFIX):
        if _fernet is None:
            return {}
        import json

        try:
            payload = _fernet.decrypt(raw[len(_SESSION_V2_PREFIX):].encode("ascii"))
            data = json.loads(payload)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    try:
        data = _serializer.loads(raw)
        return data if isinstance(data, dict) else {}
    except BadSignature:
        return {}


def _env_int(name: str, default: int, *, min_v: int = 1, max_v: int = 100000) -> int:
    try:
        v = int(os.environ.get(name, str(default)))
        return max(min_v, min(max_v, v))
    except Exception:
        return default


def rate_limit_config(scope: str = "unlock") -> tuple[int, int]:
    """(limit, window_sec) configurable via env for in-process best-effort throttling."""
    s = (scope or "unlock").lower()
    demo_mode = False
    try:
        demo_mode = bool(_app_mode and _app_mode.is_demo())
    except Exception:
        demo_mode = False
    if s == "recovery":
        lim = _env_int("PM_WEB_RECOVERY_RATE_LIMIT", 5, min_v=1, max_v=1000)
        win = _env_int("PM_WEB_RECOVERY_RATE_WINDOW_SEC", 900, min_v=10, max_v=86400)
        if demo_mode:
            lim = min(lim, 3)
        return (lim, win)
    if s == "sensitive":
        lim = _env_int("PM_WEB_SENSITIVE_RATE_LIMIT", 20, min_v=1, max_v=5000)
        win = _env_int("PM_WEB_SENSITIVE_RATE_WINDOW_SEC", 300, min_v=10, max_v=86400)
        if demo_mode:
            lim = min(lim, 10)
        return (lim, win)
    if s == "login":
        # Local user login (P6-4): its own bucket, separate from /unlock so a
        # user-login flood cannot lock the super-password path (and vice versa).
        lim = _env_int("PM_WEB_LOGIN_RATE_LIMIT", 10, min_v=1, max_v=1000)
        win = _env_int("PM_WEB_LOGIN_RATE_WINDOW_SEC", 300, min_v=10, max_v=86400)
        if demo_mode:
            lim = min(lim, 5)
        return (lim, win)
    lim = _env_int("PM_WEB_UNLOCK_RATE_LIMIT", 8, min_v=1, max_v=1000)
    win = _env_int("PM_WEB_UNLOCK_RATE_WINDOW_SEC", 300, min_v=10, max_v=86400)
    if demo_mode:
        lim = min(lim, 5)
    return (lim, win)


_WEB_UNLOCK_LAST = "web_unlock_last"
_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_SENSITIVE_ATTEMPTS: dict[str, list[float]] = {}


def cookie_secure_enabled() -> bool:
    """PM_WEB_COOKIE_SECURE=1/true/yes/on enables Secure cookie flag (required for HTTPS)."""
    return os.environ.get("PM_WEB_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")


def cookie_samesite() -> str:
    """PM_WEB_COOKIE_SAMESITE=lax|strict|none (defaults to lax). 'none' requires Secure."""
    v = os.environ.get("PM_WEB_COOKIE_SAMESITE", "lax").strip().lower()
    if v not in ("lax", "strict", "none"):
        v = "lax"
    if v == "none" and not cookie_secure_enabled():
        # Avoid invalid/insecure cookie config in browsers; fall back safely.
        return "lax"
    return v


def _load_session(request: Request) -> dict[str, Any]:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return {}
    return _decode_session(raw)


_SESSION_COOKIE_MAX = 3600  # stay safely under the 4096-byte browser cookie limit


def _trim_session_for_cookie(data: dict[str, Any]) -> dict[str, Any]:
    """Bound the serialized session so browsers never silently drop the cookie.

    Assistant history/pending payloads (previews, prechecks, verification
    blobs) can push the signed cookie past 4096 bytes, after which browsers
    discard the newest state (lost confirmations/history). Heavy per-entry
    fields are stripped here; the durable pending store remains the source
    of truth for full pending actions (refreshed by action_id on read).
    """
    try:
        if len(_encode_session(data)) <= _SESSION_COOKIE_MAX:
            return data
    except Exception:
        return data
    out = dict(data)
    # Pending action -> pointer only (durable store holds the full payload).
    pending = out.get("assistant_pending_action")
    if isinstance(pending, dict):
        keep = (
            "action_id",
            "id",
            "type",
            "action_type",
            "status",
            "summary",
            "policy",
            "expires_at",
            "expires_at_ts",
            "requires_password",
            "requires_confirmation",
        )
        out["assistant_pending_action"] = {k: pending.get(k) for k in keep if k in pending}
    # History -> newest entries, heavy sub-payloads stripped.
    hist = out.get("assistant_history")
    if isinstance(hist, list):
        trimmed = []
        for entry in hist[-12:]:
            if not isinstance(entry, dict):
                continue
            e = dict(entry)
            pa = e.get("proposed_action")
            if isinstance(pa, dict):
                e["proposed_action"] = {
                    k: pa.get(k)
                    for k in ("action_id", "id", "type", "action_type", "summary", "status", "policy")
                    if k in pa
                }
            ar = e.get("action_result")
            if isinstance(ar, dict):
                e["action_result"] = {
                    k: ar.get(k)
                    for k in ("ok", "status", "answer", "message", "error", "action_type", "execute_action_type")
                    if k in ar
                }
            trimmed.append(e)
        out["assistant_history"] = trimmed
    try:
        if len(_encode_session(out)) <= _SESSION_COOKIE_MAX:
            return out
    except Exception:
        return out
    # Last resort: progressively drop oldest history entries and truncate
    # remaining message bodies until the cookie fits. This must ALWAYS fit:
    # a dropped (oversized) cookie silently loses unlock state mid-session.
    hist = out.get("assistant_history") if isinstance(out.get("assistant_history"), list) else []
    while hist:
        hist = hist[1:]
        out["assistant_history"] = hist
        try:
            if len(_encode_session(out)) <= _SESSION_COOKIE_MAX:
                return out
        except Exception:
            return out
    # History exhausted and still over: truncate bulky fields, then pending.
    for entry in list(out.get("assistant_history") or []):
        if isinstance(entry, dict) and isinstance(entry.get("content"), str):
            entry["content"] = entry["content"][:200]
    pend = out.get("assistant_pending_action")
    if isinstance(pend, dict):
        out["assistant_pending_action"] = {k: pend.get(k) for k in ("action_id", "id", "type", "action_type") if k in pend}
    flashes = out.get("flashes")
    if isinstance(flashes, list) and len(flashes) > 2:
        out["flashes"] = flashes[-2:]
    return out


def save_session(response, data: dict[str, Any]) -> None:
    # HttpOnly always; SameSite/Secure configurable for HTTPS deployments.
    # max_age aligns cookie lifetime with unlock/session timeout window (+grace) while
    # server-side expiry is still enforced on each request from web_unlock_last.
    try:
        max_age = max(300, _session_timeout_minutes() * 60 + 300)
    except Exception:
        max_age = 3600
    response.set_cookie(
        SESSION_COOKIE,
        _encode_session(_trim_session_for_cookie(data)),
        httponly=True,
        samesite=cookie_samesite(),
        secure=cookie_secure_enabled(),
        max_age=max_age,
        path="/",
    )


def get_session(request: Request) -> dict[str, Any]:
    if not hasattr(request.state, "session"):
        request.state.session = _load_session(request)
    return request.state.session


def add_flash(request: Request, message: str, level: str = "info") -> None:
    sess = get_session(request)
    flashes = list(sess.get("flashes") or [])
    flashes.append({"level": level, "message": str(message)})
    sess["flashes"] = flashes[-6:]


def pop_flashes(request: Request) -> list[dict[str, str]]:
    sess = get_session(request)
    flashes = list(sess.get("flashes") or [])
    sess["flashes"] = []
    return flashes


def csrf_token(request: Request) -> str:
    sess = get_session(request)
    tok = sess.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        sess["csrf"] = tok
    return tok


def verify_csrf(request: Request, token: str | None) -> None:
    sess = get_session(request)
    ok = token and sess.get("csrf") and secrets.compare_digest(str(token), str(sess.get("csrf")))
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid CSRF token")


async def get_form(request: Request):
    """Return parsed form, reusing middleware-cached form when available."""
    cached = getattr(request.state, "cached_form", None)
    if cached is not None:
        return cached
    try:
        form = await request.form()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid form submission")
    request.state.cached_form = form
    return form


async def require_csrf_form(request: Request):
    """Centralized form CSRF verification helper. Returns parsed form."""
    form = await get_form(request)
    token = form.get("csrf")
    verify_csrf(request, token if isinstance(token, str) else None)
    return form


async def require_unlocked_form(request: Request, permission: str | None = None):
    """Return cached/parsed form and enforce per-browser unlock for sensitive mutations.

    CSRF for browser form posts is enforced centrally by middleware; this helper
    normalizes unlock+form access for route handlers.

    Optional permission enables incremental RBAC enforcement for migrated routes
    (legacy unlocked behavior remains compatible via has_permission defaults).
    """
    form = await get_form(request)
    require_unlock(request)
    if permission:
        require_permission(request, permission)
    return form


HIGH_RISK_ACTIONS = frozenset({
    "change_admin_email",
    "delete_tenant",
    "change_payout_account",
    "delete_admin_user",
    "rotate_api_key",
    "change_subscription_plan",
    "delete_all_data",
    "seed_import_overwrite",
})


def require_high_risk_unlock(request: Request) -> None:
    """High-risk actions always require the password, even when unlocked.

    This checks the per-browser unlock gate. Callers handling a form must
    also call :func:`require_high_risk_password` so the ``__session__``
    sentinel is never accepted as proof for these actions.
    """
    require_unlock(request)


def service_password(request: Request, form, *, allow_session_sentinel: bool = False) -> str:
    """Resolve password/proof for app_core service calls.

    - Prefer an explicit password supplied by the form (never weakened).
    - P0-4: a client-supplied "__session__" is always stripped. The sentinel is
      only issued server-side, and only when the per-browser session is unlocked
      and the caller opts in via ``allow_session_sentinel``.
    - Otherwise return the provided value (possibly empty) so the service enforces
      its own password requirements.
    """
    pw = str(form.get("password") or "")
    # A client-submitted "__session__" is never trusted: the sentinel may only be
    # issued below, server-side, when the per-browser session is actually unlocked.
    if pw == "__session__":
        pw = ""
    if pw:
        return pw
    if allow_session_sentinel and is_unlocked(request):
        sync_backend_session_if_possible()
        return "__session__"
    return pw


def require_high_risk_password(request: Request, form) -> str:
    """Return an explicit super password for a high-risk action.

    Unlike ordinary unlock-gated mutations, high-risk actions must not
    accept the server-issued ``__session__`` sentinel: the browser must
    submit the super password in the form and it is verified here.
    """
    require_high_risk_unlock(request)
    pw = service_password(request, form, allow_session_sentinel=False)
    if not pw or pw == "__session__":
        raise HTTPException(
            status_code=400,
            detail="Super password required for this high-risk action.",
        )
    try:
        verified = bool(services.verify_password(pw))
    except Exception:
        verified = False
    if not verified:
        raise HTTPException(
            status_code=400,
            detail="Invalid super password for this high-risk action.",
        )
    return pw


_WEB_USER_KEY = "auth_user"


def get_current_user(request: Request) -> dict[str, Any] | None:
    """Optional local user identity (RBAC groundwork). Independent from unlock gate."""
    try:
        sess = get_session(request)
        u = sess.get(_WEB_USER_KEY)
        if isinstance(u, dict) and u.get("id") and u.get("username"):
            # normalize minimal shape
            return {
                "id": u.get("id"),
                "username": u.get("username"),
                "display_name": u.get("display_name") or u.get("username"),
                "role": u.get("role") or "staff",
            }
    except Exception:
        return None
    return None


def set_current_user(request: Request, user: dict[str, Any]) -> None:
    sess = get_session(request)
    sess[_WEB_USER_KEY] = {
        "id": user.get("id"),
        "username": user.get("username"),
        "display_name": user.get("display_name") or user.get("username"),
        "role": user.get("role") or "staff",
    }


def clear_current_user(request: Request) -> None:
    try:
        sess = get_session(request)
        sess.pop(_WEB_USER_KEY, None)
    except Exception:
        pass


def current_actor(request: Request) -> dict[str, Any]:
    u = get_current_user(request)
    if u:
        return {
            "actor": (u.get("username") or "user"),
            "actor_user_id": u.get("id"),
            "actor_role": u.get("role") or "",
            "display_name": u.get("display_name") or u.get("username"),
        }
    # preserve existing behavior: unlocked/admin-equivalent manager context
    return {
        "actor": "manager",
        "actor_user_id": None,
        "actor_role": "admin" if is_unlocked(request) else "",
        "display_name": "Manager",
    }


# --- RBAC/auth migration scaffolding (P4, additive, non-breaking defaults) ---


def web_auth_mode() -> str:
    """Auth enforcement mode for migration path.
    - legacy (default): preserve existing unlock/session behavior.
    - hybrid: prefer user identity/roles when present, keep unlock fallback.
    - strict/rbac: intended for stricter enforcement (opt-in; route adoption incremental).
    """
    v = os.environ.get("PM_WEB_AUTH_MODE", "legacy").strip().lower()
    if v in ("strict", "rbac", "enforce"):
        return "strict"
    if v in ("hybrid", "mixed"):
        return "hybrid"
    return "legacy"


def is_strict_rbac() -> bool:
    return web_auth_mode() == "strict"


def is_privileged_user(request: Request) -> bool:
    u = get_current_user(request)
    if not u:
        return False
    role = (u.get("role") or "").strip().lower()
    return role in ("admin", "owner", "manager")


def require_authenticated_user(request: Request) -> None:
    """Strict-mode helper (not enforced globally by default)."""
    if get_current_user(request):
        return
    if is_strict_rbac():
        raise HTTPException(status_code=403, detail="Authenticated user session required (strict auth mode)")
    # legacy/hybrid: no-op


def has_permission(request: Request, permission: str) -> bool:
    """RBAC scaffold/migration helper. Defaults preserve existing unlock behavior.
    - Legacy unlocked session without user identity remains admin-equivalent.
    - Logged-in privileged roles (admin/owner/manager) are allowed.
    - In strict auth mode, logged-in non-privileged users are evaluated against a
      minimal role capability map for common permission namespaces; unknown permissions
      remain allowed to avoid accidental lockout during incremental migration.
    - In legacy/hybrid modes, behavior remains permissive for compatibility.
    """
    try:
        u = get_current_user(request)
        if is_unlocked(request) and not u:
            return True
        if not u:
            # no explicit user; rely on existing unlock gates elsewhere
            return True
        role = (u.get("role") or "").strip().lower()
        if role in ("admin", "owner", "manager"):
            return True
        if not is_strict_rbac():
            # permissive groundwork in legacy/hybrid for backward compatibility
            return True
        # strict-mode minimal capability map (incremental, non-exhaustive)
        perm = (permission or "").strip().lower()
        caps = {
            "front_desk": {"reservations", "guests", "housekeeping.read", "reports.read", "pos.read"},
            "housekeeping": {"housekeeping", "reservations.read", "rooms.read"},
            "accounting": {"accounting", "reports.read", "payments", "reservations.read"},
            "staff": {"reservations.read", "reports.read", "housekeeping.read"},
        }.get(role, set())
        if not perm or "*" in caps:
            return True
        try:
            if services.permission_matches(sorted(caps), perm):
                return True
        except Exception:
            pass
        # allow if namespace/action prefix matches
        for c in caps:
            if (
                perm == c
                or perm.startswith(c.rstrip("*"))
                or (c.endswith(".*") and perm.startswith(c[:-1]))
                or (c.endswith(".read") and perm == c)
            ):
                return True
        # also allow generic read-only checks to be safe
        if perm.endswith(".read") or perm.endswith(":read"):
            return True
        # unknown/unsupported permission in strict mode for non-privileged role: deny
        return False
    except Exception:
        return True


def require_permission(request: Request, permission: str) -> None:
    # groundwork: keep behavior compatible; only block if future strict checks deny
    if not has_permission(request, permission):
        raise HTTPException(status_code=403, detail="Permission denied")


def _session_timeout_minutes() -> int:
    try:
        # P6-1: the settings catalog defines `session_timeout_minutes`; older
        # installs/configs still use the singular `session_timeout_min`. Prefer
        # the catalog key, fall back to the legacy one for backward compat.
        raw = services.get_setting("session_timeout_minutes", "")
        if raw in (None, ""):
            raw = services.get_setting("session_timeout_min", "5")
        timeout = int(raw)
        timeout = max(1, timeout)
    except Exception:
        timeout = 5
    try:
        if _app_mode and _app_mode.is_demo():
            # Demo sessions should be short-lived.
            timeout = min(timeout, 30)
    except Exception:
        pass
    return timeout


def touch_web_unlock(request: Request) -> None:
    """Slide per-browser web unlock expiry on activity."""
    sess = get_session(request)
    if sess.get(_WEB_UNLOCK_LAST):
        sess[_WEB_UNLOCK_LAST] = int(time.time())


def is_unlocked(request: Request) -> bool:
    """Per-browser web unlock state with timeout/expiry (no global services._session)."""
    sess = get_session(request)
    last = sess.get(_WEB_UNLOCK_LAST)
    if not last:
        # Backward compat: honor legacy boolean flag but migrate to timed model.
        if sess.get("unlocked"):
            sess[_WEB_UNLOCK_LAST] = int(time.time())
            sess.pop("unlocked", None)
            last = sess[_WEB_UNLOCK_LAST]
        else:
            return False
    try:
        last_i = int(last)
    except Exception:
        sess.pop(_WEB_UNLOCK_LAST, None)
        sess.pop("unlocked", None)
        return False
    if (int(time.time()) - last_i) > (_session_timeout_minutes() * 60):
        sess.pop(_WEB_UNLOCK_LAST, None)
        sess.pop("unlocked", None)
        return False
    return True


def _client_ip(request: Request) -> str:
    peer = "unknown"
    try:
        if request.client and request.client.host:
            peer = str(request.client.host)
    except Exception:
        peer = "unknown"
    try:
        if _cloudflare is not None:
            return str(_cloudflare.resolve_client_ip(peer, request.headers))
    except Exception:
        pass
    return peer


def _prune_attempts(bucket: dict[str, list[float]], key: str, window_sec: int) -> list[float]:
    now = time.time()
    arr = [t for t in bucket.get(key, []) if now - t <= window_sec]
    bucket[key] = arr
    return arr


def check_rate_limit(bucket: dict[str, list[float]], key: str, *, limit: int, window_sec: int) -> tuple[bool, int]:
    """Return (allowed, retry_after_seconds). Lightweight in-process limiter (--workers 1)."""
    arr = _prune_attempts(bucket, key, window_sec)
    if len(arr) >= limit:
        retry = max(1, int(window_sec - (time.time() - arr[0])) + 1)
        return False, retry
    return True, 0


def record_attempt(bucket: dict[str, list[float]], key: str, window_sec: int) -> None:
    arr = _prune_attempts(bucket, key, window_sec)
    arr.append(time.time())
    bucket[key] = arr


def clear_attempts(bucket: dict[str, list[float]], key: str) -> None:
    bucket.pop(key, None)


def enforce_auth_rate_limit(
    request: Request, scope: str = "unlock", *, limit: int | None = None, window_sec: int | None = None
) -> None:
    """Mitigate brute-force on auth/unlock-sensitive endpoints (best-effort, in-process, configurable)."""
    d_limit, d_window = rate_limit_config(scope)
    lim = d_limit if limit is None else max(1, int(limit))
    win = d_window if window_sec is None else max(10, int(window_sec))
    key = f"{scope}:{_client_ip(request)}"
    bucket = _LOGIN_ATTEMPTS if scope in ("unlock", "recovery") else _SENSITIVE_ATTEMPTS
    ok, retry = check_rate_limit(bucket, key, limit=lim, window_sec=win)
    if not ok:
        logger.warning(
            "web_rate_limit_block scope=%s path=%s retry_after_s=%s",
            scope,
            getattr(getattr(request, "url", None), "path", ""),
            retry,
        )
        raise HTTPException(status_code=429, detail=f"Too many attempts. Try again in about {retry}s.")


def record_auth_failure(request: Request, scope: str = "unlock", *, window_sec: int | None = None) -> None:
    if window_sec is None:
        try:
            window_sec = rate_limit_config(scope)[1]
        except Exception:
            window_sec = 300
    key = f"{scope}:{_client_ip(request)}"
    bucket = _LOGIN_ATTEMPTS if scope in ("unlock", "recovery") else _SENSITIVE_ATTEMPTS
    record_attempt(bucket, key, window_sec)


def clear_auth_failures(request: Request, scope: str = "unlock") -> None:
    key = f"{scope}:{_client_ip(request)}"
    bucket = _LOGIN_ATTEMPTS if scope in ("unlock", "recovery") else _SENSITIVE_ATTEMPTS
    clear_attempts(bucket, key)


def require_unlock_for_app_enabled() -> bool:
    """Single-password gate mode: app pages require an unlocked session.

    Opt-in via SPMS_REQUIRE_UNLOCK_FOR_APP=1. When on, the super password set
    in the first-run wizard is the only gate (no Cloudflare Access needed):
    every app page redirects to /unlock until unlocked (per-shift timeout
    still applies). Public paths remain exempt (see server middleware).
    """
    return str(os.environ.get("SPMS_REQUIRE_UNLOCK_FOR_APP", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def turnstile_enabled() -> bool:
    try:
        return bool(_cloudflare and _cloudflare.turnstile_enabled())
    except Exception:
        return False


def turnstile_site_key() -> str:
    try:
        return str(_cloudflare.turnstile_site_key()) if _cloudflare else ""
    except Exception:
        return ""


def enforce_turnstile(request: Request, form: Any = None, *, action: str = "auth") -> None:
    """Verify Cloudflare Turnstile token when configured.

    No-op when Turnstile is not configured. Raises HTTPException(400) on failure.
    """
    if not _cloudflare or not turnstile_enabled():
        return
    token = ""
    try:
        if form is not None:
            raw_token = form.get("cf-turnstile-response", "")
            token = raw_token if isinstance(raw_token, str) else ""
    except Exception:
        token = ""
    if not token:
        token = str(request.headers.get("CF-Turnstile-Response", "") or "").strip()
    ok, reason, _raw = _cloudflare.verify_turnstile_token(token, remote_ip=_client_ip(request))
    if ok:
        return
    logger.warning(
        "web_turnstile_failed action=%s reason=%s path=%s",
        action,
        reason,
        getattr(getattr(request, "url", None), "path", ""),
    )
    raise HTTPException(status_code=400, detail="Bot verification failed. Please try again.")


def has_privileged_access(request: Request) -> bool:
    """Privilege check for sensitive actions with safe migration behavior.
    - legacy: unlocked session required (current behavior)
    - hybrid/strict: authenticated privileged user (admin/owner/manager) OR unlocked session
      provides privileged access, enabling login-session integration without breaking unlock flows.
    """
    if is_unlocked(request):
        return True
    mode = web_auth_mode()
    if mode in ("hybrid", "strict") and is_privileged_user(request):
        return True
    return False


def require_unlock(request: Request) -> None:
    if not has_privileged_access(request):
        method = (getattr(request, "method", "GET") or "GET").upper()
        if method in ("GET", "HEAD"):
            # Return to the same page after unlock (preserve query string).
            path = str(getattr(getattr(request, "url", None), "path", "") or "/")
            query = str(getattr(getattr(request, "url", None), "query", "") or "")
            nxt_raw = path + (("?" + query) if query else "")
        else:
            # For unsafe methods, redirecting back to the same endpoint would be replayed as GET (405).
            # Prefer same-origin referer page; fall back to home so the user can retry the action.
            nxt_raw = "/"
            ref = (request.headers.get("referer") or "").strip() if getattr(request, "headers", None) else ""
            if ref:
                try:
                    from urllib.parse import urlsplit

                    parts = urlsplit(ref)
                    req_netloc = str(getattr(getattr(request, "url", None), "netloc", "") or "")
                    if parts.scheme in ("", "http", "https") and parts.netloc in ("", req_netloc):
                        cand = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
                        if cand.startswith("/") and not cand.startswith("//"):
                            nxt_raw = cand
                except Exception:
                    nxt_raw = "/"
        if not nxt_raw.startswith("/") or nxt_raw.startswith("//"):
            nxt_raw = "/"
        nxt = quote(nxt_raw, safe="/")
        raise HTTPException(status_code=303, headers={"Location": f"/unlock?next={nxt}"})


def require_unlock_if_auth_enforced(request: Request) -> None:
    """Unlock gate for legacy-public mutations (P6-9).

    The local default install is documented as unauthenticated (see
    ``tests/web/test_route_authz_matrix.py``), so these gates enforce whenever
    the deployment actually has auth in front of the app: the single-password
    app gate is enabled, or the app runs in a non-local mode. In a plain local
    install this is a no-op, exactly like the rest of the app-wide gate.
    """
    enforced = require_unlock_for_app_enabled()
    if not enforced:
        try:
            from app_core import mode as _mode

            enforced = _mode.get_mode() != "local"
        except Exception:
            enforced = False
    if enforced:
        require_unlock(request)


def sync_backend_session_if_possible() -> None:
    """Best-effort compatibility for single-worker flows that may consult process-global
    session state internally. Web authorization decisions MUST NOT rely on this."""
    try:
        services.touch_session()
    except Exception:
        pass


def unlock(request: Request, password: str, otp: str | None = None, skip_mfa: bool = False) -> bool:
    if services.verify_password(password):
        if not skip_mfa:
            try:
                from app_core import mfa as _mfa

                if _mfa.is_enabled() and not _mfa.verify_code(str(otp or "")):
                    record_auth_failure(request, "unlock")
                    logger.warning("web_auth_event event=unlock_mfa_failure scope=unlock")
                    return False
            except Exception:
                # P0-1: MFA check errors must fail closed — deny unlock rather than
                # silently skipping MFA when the TOTP backend is unavailable.
                logger.warning("web_auth_event event=unlock_mfa_error scope=unlock", exc_info=True)
                return False
        sess = get_session(request)
        sess[_WEB_UNLOCK_LAST] = int(time.time())
        sess.pop("unlocked", None)
        clear_auth_failures(request, "unlock")
        # Best-effort in-process alignment for legacy service internals (single-worker MVP).
        try:
            if not services.unlock_session(password):
                services.touch_session()
        except Exception:
            pass
        logger.info("web_auth_event event=unlock_success scope=unlock")
        return True
    record_auth_failure(request, "unlock")
    logger.warning("web_auth_event event=unlock_failure scope=unlock")
    return False


def lock(request: Request) -> None:
    sess = get_session(request)
    sess.pop(_WEB_UNLOCK_LAST, None)
    sess.pop("unlocked", None)
    # P6-5: locking must also suspend a logged-in identity. In hybrid/strict
    # auth a privileged user keeps access via the user record, so popping only
    # the unlock timestamp would leave an admin "locked but privileged".
    sess.pop(_WEB_USER_KEY, None)
    try:
        services.lock_session()
    except Exception:
        pass
    logger.info("web_auth_event event=lock")


def artifact_base_dir(kind: str) -> Path:
    """Tenant-scoped exports/invoices base dir for the current tenant.

    Mirrors ``services._exports_dir()``/``_invoices_dir()``: non-default
    tenants store artifacts under ``tenants/<slug>/exports|invoices``, so
    downloads must resolve there — never the shared default directories.
    """
    base = paths.EXPORT_DIR if kind == "export" else paths.INVOICE_DIR
    try:
        from app_core import tenant as _tenant

        key = _tenant.normalize_tenant_key(
            _tenant.get_current_tenant_id(), default=_tenant.DEFAULT_TENANT_ID
        )
        if key != _tenant.DEFAULT_TENANT_ID:
            slug = _tenant.safe_tenant_slug(key)
            return paths.tenant_export_dir(slug) if kind == "export" else paths.tenant_invoice_dir(slug)
    except Exception:
        pass
    return base


def safe_download_path(kind: str, name: str) -> Path:
    # Confine downloads to approved directories and prevent traversal/symlink escape.
    # Supports confined relative subpaths (e.g. "analytics/report.txt") used by
    # analytics exports; every segment is strictly validated and the resolved
    # candidate must stay under the kind base directory.
    import re as _re

    if kind not in ("export", "invoice"):
        raise HTTPException(status_code=400, detail="Invalid file")
    raw_name = str(name or "")
    if (
        not raw_name
        or raw_name in {".", ".."}
        or "\\" in raw_name
        or "\x00" in raw_name
        or raw_name.startswith("/")
        or Path(raw_name).is_absolute()
    ):
        raise HTTPException(status_code=400, detail="Invalid file")
    parts = raw_name.split("/")
    for part in parts:
        if part in ("", ".", "..") or not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", part):
            raise HTTPException(status_code=400, detail="Invalid file")
    # Subpaths are only allowed for app-generated analytics exports
    # (exports/analytics/<file>); arbitrary nested paths stay rejected.
    if len(parts) > 1 and not (kind == "export" and len(parts) == 2 and parts[0] == "analytics"):
        raise HTTPException(status_code=400, detail="Invalid file")
    base = artifact_base_dir(kind)
    base_r = base.resolve()
    candidate = (base_r.joinpath(*parts)).resolve()
    try:
        if os.path.commonpath([str(base_r), str(candidate)]) != str(base_r):
            raise HTTPException(status_code=400, detail="Invalid file")
        candidate.relative_to(base_r)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid file")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return candidate


def redirect(url: str, status: int = 303) -> RedirectResponse:
    """Redirect to a same-origin/local path. External/unsafe targets fall back to '/'."""
    import re as _re
    from urllib.parse import urlsplit

    ref = str(url or "").strip()
    # Allow only app-local absolute paths (no scheme/netloc/backslashes/control chars)
    parts = urlsplit(ref)
    safe_path = "/"
    if (
        ref
        and not parts.scheme
        and not parts.netloc
        and not ref.startswith("//")
        and "\\" not in ref
        and ref.startswith("/")
    ):
        path = parts.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        # Reject traversal and disallowed characters to avoid unsafe redirects.
        segments = [seg for seg in path.split("/") if seg not in ("", ".")]
        if ".." not in segments and all(ch >= " " and ch != "\x7f" for ch in ref):
            candidate = path
            if parts.query:
                candidate += "?" + parts.query
            if parts.fragment:
                candidate += "#" + parts.fragment
            if _re.fullmatch(r"/[A-Za-z0-9._~\-/%?=&#,+@:;!]*", candidate):
                safe_path = candidate
    return RedirectResponse(
        url=safe_path, status_code=status
    )  # codeql[py/url-redirection] local path allowlist/sanitized
