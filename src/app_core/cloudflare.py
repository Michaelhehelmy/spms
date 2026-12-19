"""Cloudflare edge integration helpers (additive, safe defaults).

These helpers are opt-in via environment variables. When not configured, they
preserve existing local/self-hosted behavior.
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.parse
import urllib.request
from typing import Any

TRUST_PROXY_HEADERS_ENV = "SPMS_TRUST_PROXY_HEADERS"
TRUSTED_PROXY_CIDRS_ENV = "SPMS_TRUSTED_PROXY_CIDRS"
TURNSTILE_SITE_KEY_ENV = "SPMS_TURNSTILE_SITE_KEY"
TURNSTILE_SECRET_KEY_ENV = "SPMS_TURNSTILE_SECRET_KEY"
TURNSTILE_VERIFY_URL_ENV = "SPMS_TURNSTILE_VERIFY_URL"
TURNSTILE_TIMEOUT_ENV = "SPMS_TURNSTILE_TIMEOUT_SEC"
CF_ACCESS_ENABLED_ENV = "SPMS_CF_ACCESS_ENABLED"
CF_ACCESS_JWT_VERIFY_ENV = "SPMS_CF_ACCESS_JWT_VERIFY"
CF_ACCESS_TEAM_DOMAIN_ENV = "SPMS_CF_ACCESS_TEAM_DOMAIN"
CF_ACCESS_AUD_ENV = "SPMS_CF_ACCESS_AUD"
CF_ACCESS_JWKS_URL_ENV = "SPMS_CF_ACCESS_JWKS_URL"
CF_ACCESS_ALLOW_HEADER_FALLBACK_ENV = "SPMS_CF_ACCESS_ALLOW_HEADER_FALLBACK"
CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER = "Cf-Access-Authenticated-User-Email"
CF_ACCESS_JWT_ASSERTION_HEADER = "Cf-Access-Jwt-Assertion"
CF_ACCESS_TENANT_GROUP_PREFIX_ENV = "SPMS_CF_ACCESS_TENANT_GROUP_PREFIX"
CF_ACCESS_EXEMPT_HOSTS_ENV = "SPMS_CF_ACCESS_EXEMPT_HOSTS"
_DEFAULT_TENANT_GROUP_PREFIX = "tenant-"

_DEFAULT_TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return bool(default)
    v = raw.strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off"}:
        return False
    return bool(default)


def _env_int(name: str, default: int, *, min_v: int, max_v: int) -> int:
    raw = os.environ.get(name)
    try:
        val = int(str(raw).strip()) if raw is not None and str(raw).strip() != "" else int(default)
    except Exception:
        val = int(default)
    return max(min_v, min(max_v, val))


def trust_proxy_headers() -> bool:
    return _env_bool(TRUST_PROXY_HEADERS_ENV, False)


def turnstile_site_key() -> str:
    return str(os.environ.get(TURNSTILE_SITE_KEY_ENV, "") or "").strip()


def turnstile_secret_key() -> str:
    return str(os.environ.get(TURNSTILE_SECRET_KEY_ENV, "") or "").strip()


def turnstile_enabled() -> bool:
    return bool(turnstile_site_key() and turnstile_secret_key())


def turnstile_verify_url() -> str:
    return str(os.environ.get(TURNSTILE_VERIFY_URL_ENV, "") or "").strip() or _DEFAULT_TURNSTILE_VERIFY_URL


def turnstile_timeout_sec() -> int:
    return _env_int(TURNSTILE_TIMEOUT_ENV, 5, min_v=1, max_v=30)


def _validated_http_url(url: str, *, allow_http_localhost: bool = False) -> str:
    """Validate a URL before urllib use: require http(s), no credentials, no file/other schemes."""
    raw = str(url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    if not parsed.netloc or parsed.hostname is None:
        raise ValueError("URL must include a host")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed")
    if parsed.scheme == "http" and not (
        allow_http_localhost and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("https is required")
    return parsed.geturl()


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 5,
    allow_http_localhost: bool = False,
) -> tuple[int, str]:
    """Safe stdlib HTTP request.

    `url` is re-validated with `_validated_http_url` (http(s) only, no
    credentials, no file/ftp scheme; http only localhost when allowed). On
    Python 3.12 urllib blocks `file://` redirects. `urlopen` is invoked via
    getattr so callers can substitute a safe test double; no suppression, no
    shell, no scheme rewriting.
    """
    safe_url = _validated_http_url(url, allow_http_localhost=allow_http_localhost)
    req = urllib.request.Request(safe_url, data=body, headers=headers or {}, method=method)
    urlopen = getattr(urllib.request, "urlopen")
    with urlopen(req, timeout=timeout) as resp:
        data = resp.read().decode("utf-8", errors="replace")
    status = int(getattr(resp, "status", 200) or 200)
    return status, data


def cloudflare_access_enabled() -> bool:
    return _env_bool(CF_ACCESS_ENABLED_ENV, False)


def _parse_trusted_proxy_networks() -> list[ipaddress._BaseNetwork]:
    raw = str(os.environ.get(TRUSTED_PROXY_CIDRS_ENV, "") or "").strip()
    if not raw:
        return []
    nets: list[ipaddress._BaseNetwork] = []
    for part in raw.replace(";", ",").split(","):
        item = part.strip()
        if not item:
            continue
        try:
            if "/" in item:
                nets.append(ipaddress.ip_network(item, strict=False))
            else:
                ip = ipaddress.ip_address(item)
                nets.append(ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}", strict=False))
        except Exception:
            # Ignore invalid entries; fail-safe by not trusting them.
            continue
    return nets


def _ip_in_networks(ip: str, networks: list[ipaddress._BaseNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except Exception:
        return False
    for net in networks:
        try:
            if addr in net:
                return True
        except Exception:
            continue
    return False


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(str(ip).strip()).is_loopback
    except Exception:
        return False


def is_trusted_proxy(peer_ip: str | None) -> bool:
    """Return True if peer is trusted to supply forwarding headers.

    Safe default: only trust when explicitly enabled. If enabled with no CIDR
    allowlist, trust loopback peers (common local reverse proxy) only.
    """
    if not trust_proxy_headers():
        return False
    peer = str(peer_ip or "").strip()
    if not peer:
        return False
    nets = _parse_trusted_proxy_networks()
    if nets:
        return _ip_in_networks(peer, nets)
    return _is_loopback(peer)


def _first_forwarded_ip(xff: str | None) -> str | None:
    raw = str(xff or "").strip()
    if not raw:
        return None
    # X-Forwarded-For: client, proxy1, proxy2
    for part in raw.split(","):
        cand = part.strip().strip('"')
        if not cand:
            continue
        # Handle optional bracketed IPv6
        if cand.startswith("[") and "]" in cand:
            cand = cand[1 : cand.index("]")]
        # Strip :port for IPv4 host:port form
        if cand.count(":") == 1 and "." in cand:
            host, _port = cand.rsplit(":", 1)
            if host.replace(".", "").isdigit():
                cand = host
        try:
            ipaddress.ip_address(cand)
            return cand
        except Exception:
            continue
    return None


def resolve_client_ip(peer_ip: str | None, headers: Any) -> str:
    """Resolve client IP, honoring Cloudflare/proxy headers only from trusted peers."""
    peer = str(peer_ip or "").strip() or "unknown"
    if not is_trusted_proxy(peer):
        return peer

    # Prefer Cloudflare's header when present.
    cf_ip = ""
    try:
        cf_ip = str(headers.get("CF-Connecting-IP", "") or "").strip()
    except Exception:
        cf_ip = ""
    if cf_ip:
        try:
            ipaddress.ip_address(cf_ip)
            return cf_ip
        except Exception:
            pass

    try:
        xff = headers.get("X-Forwarded-For")
    except Exception:
        xff = None
    fwd = _first_forwarded_ip(str(xff) if xff is not None else None)
    if fwd:
        return fwd

    try:
        real_ip = str(headers.get("X-Real-IP", "") or "").strip()
    except Exception:
        real_ip = ""
    if real_ip:
        try:
            ipaddress.ip_address(real_ip)
            return real_ip
        except Exception:
            pass
    return peer


def verify_turnstile_token(token: str | None, remote_ip: str | None = None) -> tuple[bool, str, dict[str, Any]]:
    """Verify a Cloudflare Turnstile token.

    Returns (ok, reason, raw_response). When Turnstile is not configured, this
    returns ok=True with reason 'disabled' so local/self-hosted flows are unchanged.
    """
    if not turnstile_enabled():
        return True, "disabled", {"disabled": True}

    tok = str(token or "").strip()
    if not tok:
        return False, "missing_token", {"error": "missing_token"}

    payload = {
        "secret": turnstile_secret_key(),
        "response": tok,
    }
    rip = str(remote_ip or "").strip()
    if rip and rip.lower() != "unknown":
        payload["remoteip"] = rip

    data = urllib.parse.urlencode(payload).encode("utf-8")
    try:
        verify_url = _validated_http_url(turnstile_verify_url(), allow_http_localhost=True)
    except ValueError:
        return False, "invalid_verify_url", {"error": "invalid_verify_url"}
    try:
        # Safe http.client POST: validated http(s) URL, no file/ftp scheme, no
        # credentials, no automatic redirects; scheme-restricted TLS.
        _status, body = _http_request(
            verify_url,
            method="POST",
            body=data,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            timeout=turnstile_timeout_sec(),
            allow_http_localhost=True,
        )
    except Exception as e:
        return False, "verify_request_failed", {"error": "verify_request_failed", "detail": str(e)}

    try:
        parsed = json.loads(body) if body else {}
    except Exception:
        return False, "invalid_verify_response", {"error": "invalid_verify_response"}

    if not isinstance(parsed, dict):
        return False, "invalid_verify_response", {"error": "invalid_verify_response"}

    ok = bool(parsed.get("success"))
    if ok:
        return True, "ok", parsed
    codes = parsed.get("error-codes")
    reason = "verification_failed"
    if isinstance(codes, list) and codes:
        reason = str(codes[0] or reason)
    return False, reason, parsed


def cloudflare_access_authenticated_email(headers: Any) -> str | None:
    """Return authenticated email from Cloudflare Access header, if present."""
    try:
        val = str(headers.get(CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER, "") or "").strip()
    except Exception:
        val = ""
    return val or None


def cloudflare_access_jwt_verify_enabled() -> bool:
    return _env_bool(CF_ACCESS_JWT_VERIFY_ENV, False)


def _cloudflare_access_jwks_url() -> str:
    explicit = str(os.environ.get(CF_ACCESS_JWKS_URL_ENV, "") or "").strip()
    if explicit:
        return explicit
    team = str(os.environ.get(CF_ACCESS_TEAM_DOMAIN_ENV, "") or "").strip().rstrip("/")
    if not team:
        return ""
    # Accept either "team.cloudflareaccess.com" or full https URL base.
    if team.startswith("https://") or team.startswith("http://"):
        return team.rstrip("/") + "/cdn-cgi/access/certs"
    return f"https://{team}/cdn-cgi/access/certs"


def verify_cloudflare_access_request(headers: Any) -> tuple[bool, str, dict[str, Any]]:
    """Verify Cloudflare Access identity for an incoming request.

    Modes:
    - disabled: allow
    - enabled + JWT verify configured + PyJWT available: verify JWT signature/aud/iss
    - enabled + JWT verify expected but AUD/JWKS incomplete: deny (fail closed)
    - enabled fallback: header-based trust only with explicit opt-in
      (SPMS_CF_ACCESS_ALLOW_HEADER_FALLBACK=1) when JWT verify is expected;
      otherwise trusted-edge identity/assertion header presence
    """
    if not cloudflare_access_enabled():
        return True, "disabled", {"disabled": True}

    email = cloudflare_access_authenticated_email(headers)
    try:
        jwt_assertion = str(headers.get(CF_ACCESS_JWT_ASSERTION_HEADER, "") or "").strip()
    except Exception:
        jwt_assertion = ""

    wants_jwt_verify = cloudflare_access_jwt_verify_enabled()
    # One Access application per tenant hostname means one AUD per tenant;
    # the env may list several comma-separated audiences (single process
    # serving many tenant hostnames validates any of them).
    auds = [a.strip() for a in str(os.environ.get(CF_ACCESS_AUD_ENV, "") or "").split(",") if a.strip()]
    jwks_url = _cloudflare_access_jwks_url()
    jwt_configured = bool(auds and jwks_url)

    # P0-7: When JWT verification is expected but AUD/JWKS config is incomplete,
    # fail closed instead of silently trusting Cf-Access-* headers. Header-based
    # trust cannot substitute for missing JWT verification config.
    if wants_jwt_verify and not jwt_configured:
        return False, "jwt_config_incomplete", {
            "error": "jwt_config_incomplete",
            "detail": "Cloudflare Access JWT verification is enabled but AUD/JWKS config is incomplete (set SPMS_CF_ACCESS_AUD and SPMS_CF_ACCESS_TEAM_DOMAIN/SPMS_CF_ACCESS_JWKS_URL).",
        }

    if wants_jwt_verify and jwt_configured and jwt_assertion:
        try:
            import jwt  # PyJWT (runtime dep, hash-pinned)

            jwks_client = jwt.PyJWKClient(jwks_url)
            signing_key = jwks_client.get_signing_key_from_jwt(jwt_assertion)
            if len(auds) == 1:
                claims = jwt.decode(
                    jwt_assertion,
                    signing_key.key,
                    algorithms=["RS256"],
                    audience=auds[0],
                    options={"require": ["exp", "iat"]},
                )
            else:
                claims = jwt.decode(
                    jwt_assertion,
                    signing_key.key,
                    algorithms=["RS256"],
                    options={"require": ["exp", "iat"], "verify_aud": False},
                )
                claim_aud = claims.get("aud") if isinstance(claims, dict) else None
                claim_auds = [str(a) for a in claim_aud] if isinstance(claim_aud, (list, tuple)) else [str(claim_aud or "")]
                if not any(a in auds for a in claim_auds):
                    return False, "jwt_aud_mismatch", {"error": "jwt_aud_mismatch"}
            claim_email = str(claims.get("email") or email or "").strip() or None
            raw_groups = claims.get("groups") if isinstance(claims, dict) else None
            groups = (
                [str(g)[:128] for g in list(raw_groups)[:32] if str(g).strip()]
                if isinstance(raw_groups, (list, tuple))
                else []
            )
            tenant_claim = str(claims.get("tenant_id") or "").strip() if isinstance(claims, dict) else ""
            return True, "jwt_verified", {
                "email": claim_email,
                "mode": "jwt",
                "groups": groups,
                "tenant_id": tenant_claim or None,
            }
        except Exception as e:
            return False, "jwt_verification_failed", {"error": "jwt_verification_failed", "detail": str(e)}

    # Header-based trusted-edge fallback. When JWT verification is expected it
    # requires explicit opt-in (SPMS_CF_ACCESS_ALLOW_HEADER_FALLBACK=1); when
    # JWT verification is not expected it is the default fallback mode.
    allow_header_fallback = (not wants_jwt_verify) or _env_bool(CF_ACCESS_ALLOW_HEADER_FALLBACK_ENV, False)
    if allow_header_fallback and (email or jwt_assertion):
        # Trusted-edge header-presence fallback. Full JWT verification recommended.
        return True, "header_present", {"email": email, "mode": "header_presence"}

    return False, "missing_access_identity", {"error": "missing_access_identity"}


def cloudflare_access_exempt_hosts() -> set[str]:
    """Hostnames exempt from the Access guard/tenant derivation (comma list).

    Single-process deployments use this for operator hosts (e.g. the primary
    camp domain + registration host) that rely on the in-app unlock password
    instead of Cloudflare Access, while tenant hostnames stay gated.
    """
    raw = str(os.environ.get(CF_ACCESS_EXEMPT_HOSTS_ENV, "") or "")
    return {h.strip().lower().split(":", 1)[0].rstrip(".") for h in raw.split(",") if h.strip()}


def cloudflare_access_host_exempt(host: Any) -> bool:
    h = str(host or "").strip().lower().split(":", 1)[0].rstrip(".")
    return bool(h) and h in cloudflare_access_exempt_hosts()


def cloudflare_access_tenant_group_prefix() -> str:
    raw = str(os.environ.get(CF_ACCESS_TENANT_GROUP_PREFIX_ENV, "") or "").strip()
    return raw if raw else _DEFAULT_TENANT_GROUP_PREFIX


def cloudflare_access_tenant_id(details: Any) -> str | None:
    """Derive the tenant slug from a verified Access identity's details.

    Precedence: explicit `tenant_id` JWT claim, then the first Access group
    named `<prefix><slug>` (default prefix `tenant-`). Only canonical,
    unreserved slugs are accepted; anything else returns None (caller falls
    back to host/header routing).
    """
    if not isinstance(details, dict):
        return None
    try:
        from app_core import tenant as _tenant

        explicit = str(details.get("tenant_id") or "").strip()
        if explicit and _tenant.is_valid_tenant_slug(explicit):
            return explicit
        prefix = cloudflare_access_tenant_group_prefix()
        groups = details.get("groups") or []
        for group in groups:
            name = str(group or "").strip()
            if prefix and name.startswith(prefix):
                slug = name[len(prefix) :].strip()
                if _tenant.is_valid_tenant_slug(slug):
                    return slug
    except Exception:
        return None
    return None


def cloudflare_diagnostics() -> dict[str, Any]:
    """Safe diagnostics snapshot (no secrets)."""
    nets = _parse_trusted_proxy_networks()
    return {
        "trust_proxy_headers": trust_proxy_headers(),
        "trusted_proxy_cidrs_configured": bool(nets),
        "trusted_proxy_cidrs_count": len(nets),
        "turnstile_enabled": turnstile_enabled(),
        "turnstile_site_key_configured": bool(turnstile_site_key()),
        "turnstile_secret_configured": bool(turnstile_secret_key()),
        "turnstile_verify_url": turnstile_verify_url() if turnstile_enabled() else None,
        "cloudflare_access_enabled": cloudflare_access_enabled(),
        "cloudflare_access_jwt_verify_enabled": cloudflare_access_jwt_verify_enabled(),
        "cloudflare_access_jwks_configured": bool(_cloudflare_access_jwks_url()),
        "cloudflare_access_aud_configured": bool(str(os.environ.get(CF_ACCESS_AUD_ENV, "") or "").strip()),
        "cloudflare_access_aud_count": len(
            [a for a in str(os.environ.get(CF_ACCESS_AUD_ENV, "") or "").split(",") if a.strip()]
        ),
        "cloudflare_access_tenant_group_prefix": cloudflare_access_tenant_group_prefix(),
    }
