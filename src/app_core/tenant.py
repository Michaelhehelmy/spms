"""Tenant context scaffold (additive, local-default).

Provides a request-scoped tenant identifier via contextvars so future
multi-tenant work can thread tenant context without changing local behavior.

Also provides opt-in request-header tenant resolution and basic tenant
provisioning helpers backed by the `saas_tenants` table.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Iterator, Mapping

DEFAULT_TENANT_ID = "local-default"
TENANT_HEADER_NAME = "X-SPMS-Tenant"
TENANT_HEADER_ENABLED_ENV = "SPMS_TENANT_HEADER_ENABLED"
TENANT_ID_ENV = "SPMS_TENANT_ID"
TENANT_BASE_DOMAIN_ENV = "SPMS_TENANT_BASE_DOMAIN"
TENANT_HOST_ROUTING_ENV = "SPMS_TENANT_HOST_ROUTING"
TENANT_HOST_ALIASES_ENV = "SPMS_TENANT_HOST_ALIASES"
TENANT_REGISTRATION_ENABLED_ENV = "SPMS_TENANT_REGISTRATION_ENABLED"
TENANT_REGISTRATION_AUTO_APPROVE_ENV = "SPMS_TENANT_REGISTRATION_AUTO_APPROVE"
TENANT_REQUIRE_EMAIL_VERIFICATION_ENV = "SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION"
TENANT_REGISTRATION_RATE_LIMIT_ENV = "SPMS_TENANT_REGISTER_RATE_LIMIT_PER_HOUR"
# Label-wise match: every repetition is anchored by a literal separator and the
# classes exclude those separators, so matching is linear-time (ReDoS-safe).
# Possessive quantifiers (++) are avoided for Python 3.10 compatibility.
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+")
DEFAULT_TENANT_BASE_DOMAIN = "spmsos.com"
RESERVED_TENANT_SLUGS = frozenset(
    {
        "www",
        "app",
        "api",
        "admin",
        "support",
        "mail",
        "status",
        "tunnel",
        "login",
        "signup",
        "billing",
        "dashboard",
        "static",
        "assets",
        "health",
        "localhost",
    }
)
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
# DNS label: 1-63 chars, alnum/hyphen, no leading/trailing hyphen.
_HOST_LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")

logger = logging.getLogger(__name__)

_current_tenant_id: ContextVar[str] = ContextVar("spms_current_tenant_id", default=DEFAULT_TENANT_ID)


def _truthy_env(name: str) -> bool:
    return str(os.environ.get(name, "") or "").strip().lower() in {"1", "true", "yes", "on"}


def tenant_header_enabled() -> bool:
    """Return True only when explicit header-based tenant resolution is enabled."""
    return _truthy_env(TENANT_HEADER_ENABLED_ENV)


def normalize_tenant_key(value: Any, *, default: str = DEFAULT_TENANT_ID) -> str:
    """Normalize tenant key to a safe, stable string identifier.

    The result may still contain ``.``, ``_`` or ``:`` - it is NOT a path
    component. Use ``safe_tenant_slug``/``is_canonical_tenant_key`` before
    mapping a key to a filesystem directory.
    """
    raw = str(value or "").strip()
    if not raw:
        return default
    # Keep conservative: allow alnum, dot, underscore, colon, dash.
    cleaned = []
    for ch in raw:
        if ch.isalnum() or ch in "._:-":
            cleaned.append(ch)
        else:
            cleaned.append("-")
    key = "".join(cleaned).strip("-_.:")
    # Collapse repeated separators lightly
    while "--" in key:
        key = key.replace("--", "-")
    return key or default


def safe_tenant_slug(value: Any) -> str:
    """Filesystem-safe tenant slug: lowercase alnum/underscore/dash, collapsed.

    The result is always a single path component (no separators or traversal).
    Returns "" when nothing usable remains.

    This sanitizer is intentionally lossy: ``a:b``, ``a.b`` and ``a-b`` all
    become ``a-b``. Never use it alone to map a tenant key to a directory;
    check ``is_canonical_tenant_key`` first (``paths.tenant_data_dir`` does).
    """
    key = normalize_tenant_key(value, default="").lower()
    key = re.sub(r"[^a-z0-9_-]+", "-", key)
    key = re.sub(r"-{2,}", "-", key).strip("-_")
    return key


def is_canonical_tenant_key(value: Any) -> bool:
    """True when value already is its own filesystem slug (round-trip stable).

    Canonical keys use lowercase letters, digits, underscore and single
    dashes (``[a-z0-9_-]``, already stripped/collapsed). For those keys the
    tenant→directory mapping is the identity and therefore injective: two
    different keys can never share a tenant directory. Keys containing
    ``.``, ``:``, uppercase letters or other separators are rejected because
    ``safe_tenant_slug`` would rewrite them ambiguously (``a:b`` and ``a-b``
    both become ``a-b``).
    """
    raw = str(value or "").strip()
    if not raw:
        return False
    return safe_tenant_slug(raw) == raw


def is_valid_tenant_slug(value: Any) -> bool:
    """True when value is a canonical, registrable tenant slug."""
    slug = str(value or "")
    return bool(slug) and slug == safe_tenant_slug(slug) and bool(_SLUG_RE.fullmatch(slug)) and slug not in RESERVED_TENANT_SLUGS


def get_current_tenant_id() -> str:
    """Return the current tenant id for this context (defaults to local-default).

    When no non-default tenant was set in this context, `SPMS_TENANT_ID`
    (CLI/worker processes) pins the tenant for the process.
    """
    value = str(_current_tenant_id.get() or "").strip()
    if not value or value == DEFAULT_TENANT_ID:
        env_tenant = str(os.environ.get(TENANT_ID_ENV, "") or "").strip()
        if env_tenant:
            return normalize_tenant_key(env_tenant, default=DEFAULT_TENANT_ID)
    return value or DEFAULT_TENANT_ID


@contextmanager
def tenant_context(tenant_id: Any) -> Iterator[str]:
    """Temporarily set the current tenant for this context (reset on exit)."""
    token = set_current_tenant_id(tenant_id)  # noqa: F821 - defined below at runtime
    try:
        yield get_current_tenant_id()
    finally:
        reset_current_tenant_id(token)


def set_current_tenant_id(tenant_id: str | None) -> Token[str]:
    """Set the current tenant id for this context; returns a reset token."""
    value = normalize_tenant_key(tenant_id, default=DEFAULT_TENANT_ID)
    return _current_tenant_id.set(value)


def reset_current_tenant_id(token: Token[str]) -> None:
    """Reset tenant context using a token from set_current_tenant_id."""
    try:
        _current_tenant_id.reset(token)
    except Exception:
        # Best-effort: never break request handling on context reset.
        _current_tenant_id.set(DEFAULT_TENANT_ID)


def resolve_tenant_from_headers(headers: Mapping[str, Any] | None = None) -> str:
    """Resolve tenant from request headers/config.

    Header resolution is opt-in only: when `SPMS_TENANT_HEADER_ENABLED` is not
    explicitly enabled, this always returns the local default tenant. When enabled,
    reads `X-SPMS-Tenant`; invalid/empty values fall back to local default.
    """
    if not tenant_header_enabled():
        return DEFAULT_TENANT_ID
    hdrs = headers or {}
    try:
        # Mapping-like (Starlette Headers are case-insensitive)
        raw = hdrs.get(TENANT_HEADER_NAME)
        if raw is None:
            raw = hdrs.get(TENANT_HEADER_NAME.lower())
    except Exception:
        raw = None
    return normalize_tenant_key(raw, default=DEFAULT_TENANT_ID)


def tenant_host_routing_enabled() -> bool:
    """Return True when `<tenant>.<base-domain>` host routing is enabled."""
    return _truthy_env(TENANT_HOST_ROUTING_ENV)


def tenant_base_domain() -> str:
    raw = str(os.environ.get(TENANT_BASE_DOMAIN_ENV, "") or "").strip().lower()
    for sep in ("://", "/", ":"):
        if sep in raw:
            raw = raw.split(sep, 1)[-1] if sep == "://" else raw.split(sep, 1)[0]
    return raw.strip(".") or DEFAULT_TENANT_BASE_DOMAIN


def resolve_tenant_from_host(host: Any) -> str | None:
    """Resolve tenant slug from a Host header value, or None.

    Only single-label subdomains of the configured base domain qualify
    (`<tenant>.spmsos.com`); reserved labels never resolve to a tenant.
    """
    h = str(host or "").strip().lower().split(":", 1)[0].rstrip(".")
    base = tenant_base_domain()
    if not h or not base or not h.endswith("." + base):
        return None
    slug = h[: -(len(base) + 1)]
    if not slug or "." in slug or slug in RESERVED_TENANT_SLUGS:
        return None
    if not _SLUG_RE.fullmatch(slug):
        return None
    return slug


def _normalize_hostname(value: Any) -> str:
    return str(value or "").strip().lower().split(":", 1)[0].rstrip(".")


class _TenantResolution(dict):
    """Dict-like resolution descriptor supporting attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


def _env_alias_map() -> dict[str, str]:
    """Explicit hostname → tenant aliases from `SPMS_TENANT_HOST_ALIASES`.

    Format: comma-separated `host=tenant` pairs, e.g.
    `acacia.spmsos.com=local-default,spmsos.acaciacamp.com=local-default`.
    Aliases let several hostnames (including other zones) serve one tenant.
    """
    raw = str(os.environ.get(TENANT_HOST_ALIASES_ENV, "") or "")
    out: dict[str, str] = {}
    for part in raw.split(","):
        host, sep, tid = part.partition("=")
        if not sep:
            continue
        h = _normalize_hostname(host)
        t = normalize_tenant_key(tid, default="")
        if h and t:
            out[h] = t
    return out


def _db_alias_map() -> dict[str, dict[str, Any]]:
    """Hostname -> descriptor from the `tenant_aliases` table (control DB)."""
    result: dict[str, dict[str, Any]] = {}
    conn = None
    try:
        control = _control_db_path()
        if control.exists():
            conn = sqlite3.connect(str(control), timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT hostname, tenant_id, surface, type, verified_at FROM tenant_aliases"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for row in rows or []:
                try:
                    host = _normalize_hostname(row["hostname"])
                except Exception:
                    host = _normalize_hostname(row[0] if row else None)
                if not host:
                    continue
                tid_raw = None
                surface_raw = None
                type_raw = None
                verified_raw = None
                try:
                    tid_raw = row["tenant_id"]
                    surface_raw = row["surface"]
                    type_raw = row["type"]
                    verified_raw = row["verified_at"]
                except Exception:
                    try:
                        tid_raw = row[1]
                        surface_raw = row[2]
                        type_raw = row[3]
                        verified_raw = row[4]
                    except Exception:
                        continue
                t = normalize_tenant_key(tid_raw, default="")
                if not t:
                    continue
                result[host] = {
                    "tenant_id": t,
                    "surface": str(surface_raw or "").strip() or "public",
                    "type": str(type_raw or "").strip() or "alias",
                    "verified_at": verified_raw,
                }
    except Exception:
        result = {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return result


# (timestamp, map); None means "never populated". The timestamp must not be
# 0.0: freshness uses time.monotonic() (seconds since boot), so on a machine
# that has just booted an empty 0.0-stamped cache would look fresh for the
# first 60 seconds and silently disable registry aliases.
_alias_cache: tuple[float | None, dict[str, str]] = (None, {})
_alias_entries_cache: tuple[float | None, dict[str, dict[str, Any]]] = (None, {})
_resolve_tenant_cache: dict[str, tuple[float, Any]] = {}


def _invalidate_alias_cache() -> None:
    global _alias_cache, _alias_entries_cache
    _alias_cache = (None, {})
    _alias_entries_cache = (None, {})
    _resolve_tenant_cache.clear()


def _registry_alias_map() -> dict[str, str]:
    """Hostname → tenant aliases from active control-DB registry metadata.

    Tenants declare custom domains via metadata["hostnames"] at provisioning;
    this lets any tenant zone (including other Cloudflare accounts proxied
    through the tunnel/SaaS fallback) resolve without env edits per tenant.
    Rows are read in tenant id order so a duplicate host always resolves to
    the same (oldest) tenant; duplicates are logged, never silently dropped.
    Cached for 60s; invalidated on every registry write (provision_tenant).
    """
    global _alias_cache
    import time as _time

    now = _time.monotonic()
    ts, cached = _alias_cache
    if ts is not None and (now - ts) < 60:
        return dict(cached)
    result: dict[str, str] = {}
    conn = None
    try:
        control = _control_db_path()
        if control.exists():
            conn = sqlite3.connect(str(control), timeout=5.0)
            rows = conn.execute(
                "SELECT tenant_key, metadata_json FROM saas_tenants WHERE lower(status)='active' ORDER BY id ASC"
            ).fetchall()
            for tenant_key, metadata_json in rows:
                try:
                    meta = json.loads(str(metadata_json or "{}"))
                except Exception:
                    continue
                hosts = meta.get("hostnames") if isinstance(meta, dict) else None
                if not isinstance(hosts, (list, tuple)):
                    continue
                for raw_host in hosts:
                    host = _normalize_hostname(raw_host)
                    if not host or "." not in host:
                        continue
                    owner = str(tenant_key)
                    previous = result.get(host)
                    if previous is not None and previous != owner:
                        logger.warning(
                            "Tenant hostname %r is claimed by both %r and %r; keeping %r",
                            host,
                            previous,
                            owner,
                            previous,
                        )
                        continue
                    result[host] = owner
    except Exception:
        result = {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    _alias_cache = (now, dict(result))
    return result


def tenant_alias_map() -> dict[str, str]:
    """Effective hostname → tenant map.

    Precedence: environment aliases (``SPMS_TENANT_HOST_ALIASES``) override
    registry aliases (tenant metadata) and DB aliases for the same host.
    """
    merged: dict[str, str] = {}
    for host, info in _alias_entries().items():
        if isinstance(info, dict):
            tid = str(info.get("tenant_id") or "").strip()
            if tid:
                merged[host] = tid
    # Ensure env aliases present even if _alias_entries cached stale.
    for host, tenant_key in _env_alias_map().items():
        merged[host] = tenant_key
    return merged


def _cached_base_alias_entries() -> dict[str, dict[str, Any]]:
    """Cached registry + DB alias entries (env applied separately)."""
    global _alias_entries_cache
    import time as _time

    now = _time.monotonic()
    ts, cached = _alias_entries_cache
    if ts is not None and (now - ts) < 60:
        return {k: dict(v) for k, v in cached.items()}
    base = tenant_base_domain()
    result: dict[str, dict[str, Any]] = {}
    # Registry aliases (saas_tenants metadata hostnames).
    try:
        for host, tid in _registry_alias_map().items():
            h = _normalize_hostname(host)
            if not h:
                continue
            result[h] = {
                "hostname": h,
                "tenant_id": normalize_tenant_key(tid, default=""),
                "surface": "app" if (base and h.endswith("." + base)) else "public",
                "type": "alias",
                "verified_at": None,
            }
    except Exception:
        pass
    # DB aliases (tenant_aliases table).
    try:
        for host, info in _db_alias_map().items():
            h = _normalize_hostname(host)
            if not h:
                continue
            result[h] = {
                "hostname": h,
                "tenant_id": normalize_tenant_key(info.get("tenant_id"), default=""),
                "surface": str(info.get("surface") or "").strip() or "public",
                "type": str(info.get("type") or "").strip() or "alias",
                "verified_at": info.get("verified_at"),
            }
    except Exception:
        pass
    _alias_entries_cache = (now, {k: dict(v) for k, v in result.items()})
    return {k: dict(v) for k, v in result.items()}


def _alias_entries() -> dict[str, dict[str, Any]]:
    """Effective hostname -> resolution descriptor map (env + DB + registry).

    Registry/DB parts are cached; env overrides are applied on every call so
    environment changes take effect immediately.
    """
    base = tenant_base_domain()
    result = {k: dict(v) for k, v in _cached_base_alias_entries().items()}
    # Env aliases override, with warning on conflict (precedence).
    try:
        for host, tid in _env_alias_map().items():
            h = _normalize_hostname(host)
            if not h:
                continue
            previous = result.get(h)
            tenant_key = normalize_tenant_key(tid, default="")
            if not tenant_key:
                continue
            if previous is not None and previous.get("tenant_id") != tenant_key:
                logger.warning(
                    "Env tenant alias %s=%s overrides registry alias %s=%s",
                    h,
                    tenant_key,
                    h,
                    previous.get("tenant_id"),
                )
            result[h] = {
                "hostname": h,
                "tenant_id": tenant_key,
                "surface": "app" if (base and h.endswith("." + base)) else "public",
                "type": "alias",
                "verified_at": None,
            }
    except Exception:
        pass
    return result


def resolve_tenant_alias(host: Any) -> str | None:
    """Return the aliased tenant for an exact hostname match, or None."""
    h = str(host or "").strip().lower().split(":", 1)[0].rstrip(".")
    if not h:
        return None
    info = _alias_entries().get(h)
    if isinstance(info, dict) and info.get("type") in ("alias", "custom"):
        return str(info.get("tenant_id") or "") or None
    return tenant_alias_map().get(h)


def resolve_verified_custom_domain(tenant_key: Any = None) -> str | None:
    """Return the tenant's verified custom apex domain, or None.

    Verified means **both** the apex alias (``custom-domain.com``) and the
    app alias (``spms.custom-domain.com``) carry a ``verified_at`` stamp in
    ``tenant_aliases`` (env/registry aliases have none and never count).
    Half-verified domains return None so slug hosts keep serving normally
    instead of redirecting into a half-broken canonical state. Results come
    from the cached alias map, invalidated on every alias write.
    """
    try:
        key = normalize_tenant_key(
            tenant_key if tenant_key is not None else get_current_tenant_id(),
            default="",
        )
    except Exception:
        return None
    if not key:
        return None
    try:
        entries = _alias_entries() or {}
    except Exception:
        return None
    apexes = []
    for hostname, info in entries.items():
        if not isinstance(info, dict):
            continue
        if normalize_tenant_key(info.get("tenant_id"), default="") != key:
            continue
        if not info.get("verified_at"):
            continue
        host = _normalize_hostname(hostname)
        if not host or host.startswith("spms."):
            continue
        apexes.append(host)
    for apex in sorted(apexes):
        app_info = entries.get(f"spms.{apex}") or {}
        if (
            isinstance(app_info, dict)
            and normalize_tenant_key(app_info.get("tenant_id"), default="") == key
            and app_info.get("verified_at")
        ):
            return apex
    return None


def resolve_tenant(host: Any) -> Any:
    """Resolve a host to a tenant descriptor (or None for unknown hosts).

    Reads the alias map (env + DB + registry) and returns a descriptor with
    ``hostname``, ``tenant_id``, ``surface``, ``type`` and ``verified_at``.
    Unknown/unresolvable hosts return None (web layer 404s).
    """
    h = _normalize_hostname(host)
    if not h:
        return None
    base = tenant_base_domain()
    result: dict[str, Any] | None = None
    # 1. Alias map (env + DB + registry).
    try:
        info = _alias_entries().get(h)
    except Exception:
        info = None
    if isinstance(info, dict):
        tid = normalize_tenant_key(info.get("tenant_id"), default="")
        if tid:
            result = {
                "hostname": h,
                "tenant_id": tid,
                "surface": str(info.get("surface") or "").strip() or "public",
                "type": str(info.get("type") or "").strip() or "alias",
                "verified_at": info.get("verified_at"),
            }
    # 2. Single-label subdomain of the base domain.
    if result is None and base and h.endswith("." + base):
        slug = h[: -(len(base) + 1)]
        if slug and "." not in slug:
            if slug in RESERVED_TENANT_SLUGS:
                result = {
                    "hostname": h,
                    "tenant_id": DEFAULT_TENANT_ID,
                    "surface": "public",
                    "type": "reserved",
                    "verified_at": None,
                }
            elif _SLUG_RE.fullmatch(slug):
                result = {
                    "hostname": h,
                    "tenant_id": slug,
                    "surface": "app",
                    "type": "slug",
                    "verified_at": None,
                }
    # 3. Base domain itself.
    if result is None and base and h == base:
        result = {
            "hostname": h,
            "tenant_id": DEFAULT_TENANT_ID,
            "surface": "public",
            "type": "base",
            "verified_at": None,
        }
    if result is None:
        return None
    return _TenantResolution(result)


def host_is_operator_or_alias(host: Any) -> bool:
    """True for alias hosts and reserved subdomains of the tenant base domain.

    Such hosts must never serve the full app UI: they are public-facing
    (custom domains, registration host) and are restricted to public paths
    by the web middleware. Operator app hosts (spms.<zone>) and tenant slug
    hosts return False here.
    """
    res = resolve_tenant(host)
    if not isinstance(res, dict):
        return False
    rtype = str(res.get("type") or "")
    # DB-registered custom hostnames carry type "custom" (registry/env aliases
    # use "alias"); both are public-facing alias hosts.
    if rtype in ("alias", "reserved", "custom"):
        return True
    return False


def tenant_strict_enabled() -> bool:
    """Strict tenant mode, honoring both historical env spellings.

    ``SPMS_STRICT_TENANT`` (tenant resolution) and ``SPMS_TENANT_STRICT``
    (DB fallback) both exist in the wild; either one enables strict mode so a
    single deployment setting behaves consistently across all code paths.
    """
    return any(_truthy_env(name) for name in ("SPMS_STRICT_TENANT", "SPMS_TENANT_STRICT"))


def resolve_tenant_from_request(request: Any = None) -> str:
    """Resolve tenant from a request-like object (expects `.headers`).

    Precedence, highest first (when host routing is enabled):

    1. exact hostname alias (env alias overrides registry alias),
    2. ``<tenant>.<base-domain>`` slug from the Host header,
    3. opt-in ``X-SPMS-Tenant`` header (only when 1-2 matched nothing).

    With host routing disabled only the header is consulted. An alias that
    disagrees with the slug the same host would yield is logged as a warning;
    the alias still wins so a host never silently flips between tenants.

    Platform/operator hosts (e.g. the admin console at admin.<base>) are
    served by the control-plane default tenant and never raise in strict mode.

    In strict mode (SPMS_STRICT_TENANT / SPMS_TENANT_STRICT), raises
    TenantResolutionError instead of falling back to the default tenant when
    resolution fails.
    """
    from .db import TenantResolutionError  # lazy to avoid import cycles

    strict = tenant_strict_enabled()
    headers = None
    try:
        headers = getattr(request, "headers", None) if request is not None else None
    except Exception:
        headers = None
    resolved: str | None = None
    if tenant_host_routing_enabled() and headers is not None:
        try:
            host_value = headers.get("host")
        except Exception:
            host_value = None
        alias = resolve_tenant_alias(host_value)
        slug = resolve_tenant_from_host(host_value)
        if alias and slug and alias != slug:
            logger.warning(
                "Tenant host %r matches alias %r and slug %r; alias wins (documented precedence)",
                _normalize_hostname(host_value),
                alias,
                slug,
            )
        resolved = alias or slug
    if resolved is None:
        if tenant_header_enabled():
            hdr = resolve_tenant_from_headers(headers)
            if hdr and hdr != DEFAULT_TENANT_ID:
                resolved = hdr
        else:
            resolved = None
    if strict and resolved is None:
        try:
            host_value = headers.get("host") if headers is not None else None
        except Exception:
            host_value = None
        try:
            if host_value and (
                host_is_operator_or_alias(host_value)
                or _normalize_hostname(host_value) == tenant_base_domain()
            ):
                # Platform/operator hosts (admin console, app host, operator
                # aliases, and the base-domain apex itself) run on the
                # control-plane default tenant: never fail strict resolution
                # for them. The apex hosts public registration
                # (spmsos.com/register), which requires the default context.
                return DEFAULT_TENANT_ID
        except Exception:
            pass
        raise TenantResolutionError(
            "Tenant resolution failed: no alias/slug/header resolved and SPMS_STRICT_TENANT=1"
        )
    return resolved or DEFAULT_TENANT_ID


def tenant_diagnostics() -> dict[str, Any]:
    """Small, safe diagnostics snapshot for tenant context."""
    db_path = ""
    try:
        db_path = str(_db().effective_db_path())
    except Exception:
        db_path = ""
    return {
        "tenant_id": get_current_tenant_id(),
        "default_tenant_id": DEFAULT_TENANT_ID,
        "source": "contextvar",
        "header_resolution_enabled": tenant_header_enabled(),
        "header_name": TENANT_HEADER_NAME,
        "env_tenant_id": str(os.environ.get(TENANT_ID_ENV, "") or ""),
        "host_routing_enabled": tenant_host_routing_enabled(),
        "base_domain": tenant_base_domain(),
        "host_aliases": sorted(tenant_alias_map().keys()),
        "db_path": db_path,
    }


# ── Provisioning helpers (saas_tenants) ──────────────────────────────────


def _db():
    from app_core import db  # lazy import to avoid cycles

    return db


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        d = dict(row)
    except Exception:
        try:
            d = {k: row[k] for k in row.keys()}  # sqlite3.Row
        except Exception:
            return None
    # normalize metadata_json to dict for convenience, keep original too
    raw_meta = d.get("metadata_json")
    meta: dict[str, Any] = {}
    if isinstance(raw_meta, dict):
        meta = raw_meta
    elif isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                meta = parsed
        except Exception:
            meta = {}
    d["metadata"] = meta
    return d


def ensure_default_tenant() -> dict[str, Any]:
    """Ensure the local-default tenant row exists in saas_tenants."""
    existing = get_tenant(DEFAULT_TENANT_ID)
    if existing:
        return existing
    return provision_tenant(
        tenant_key=DEFAULT_TENANT_ID,
        name="Local Default",
        plan_name="local_free",
        status="active",
        metadata={"source": "ensure_default_tenant"},
        allow_update=False,
    )


def get_tenant(tenant_key: str) -> dict[str, Any] | None:
    """Get a tenant by tenant_key from saas_tenants."""
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        return None
    db = _db()
    row = db.query_one(
        "SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
        "FROM saas_tenants WHERE tenant_key=?",
        (key,),
    )
    return _row_to_dict(row)


def list_tenants(*, limit: int = 200, status: str | None = None) -> list[dict[str, Any]]:
    """List tenants from saas_tenants (scaffold diagnostics/provisioning use).

    A missing control DB (or one without the registry table yet) lists as
    empty instead of creating/erroring - safe for read-only CLI use.
    """
    if not _control_db_path().exists():
        return []
    db = _db()
    try:
        lim = max(1, min(int(limit or 200), 1000))
    except Exception:
        lim = 200
    params: list[Any] = []
    where = ""
    if status is not None and str(status).strip():
        where = "WHERE status=?"
        params.append(str(status).strip())
    params.append(lim)
    try:
        rows = db.query_all(
            f"SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
            f"FROM saas_tenants {where} ORDER BY id ASC LIMIT ?",
            tuple(params),
        )
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    out: list[dict[str, Any]] = []
    for r in rows or []:
        d = _row_to_dict(r)
        if d:
            out.append(d)
    return out


def _provision_tenant_inner(
    tenant_key: str,
    *,
    name: str | None = None,
    plan_name: str | None = None,
    status: str | None = None,
    metadata: dict[str, Any] | None = None,
    allow_update: bool = True,
) -> dict[str, Any]:
    """Create or update a tenant row in saas_tenants (scaffold).

    - Normalizes tenant_key.
    - Creates row if missing.
    - If exists and allow_update is True, updates provided non-None fields.
    - Returns the resulting tenant dict.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    if not is_canonical_tenant_key(key):
        # Keys must already be their own filesystem slug: the mapping is then
        # the identity and therefore collision-free. Otherwise ``a:b`` and
        # ``a-b`` would silently share ``tenants/a-b``.
        raise ValueError(
            "tenant_key must be a canonical slug (lowercase letters, digits, '_' or '-'), "
            f"got {tenant_key!r}"
        )
    slug = safe_tenant_slug(key)
    for other_key, _metadata_json in _control_tenant_rows():
        other = normalize_tenant_key(other_key, default="")
        if other and other != key and safe_tenant_slug(other) == slug:
            raise ValueError(
                f"tenant slug {slug!r} already belongs to tenant {other!r}; refusing to provision {key!r}"
            )
    db = _db()
    existing = get_tenant(key)
    meta_obj = metadata if isinstance(metadata, dict) else None
    meta_json = json.dumps(meta_obj, separators=(",", ":"), sort_keys=True) if meta_obj is not None else None

    if existing is None:
        db.execute(
            "INSERT INTO saas_tenants (tenant_key, name, plan_name, status, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))",
            (
                key,
                str(name).strip() if name is not None else key,
                str(plan_name).strip() if plan_name is not None and str(plan_name).strip() else "local_free",
                str(status).strip() if status is not None and str(status).strip() else "active",
                meta_json if meta_json is not None else "{}",
            ),
        )
        created = get_tenant(key)
        if created is None:
            raise RuntimeError("tenant provisioning failed")
        return created

    if not allow_update:
        return existing

    # Update only provided fields
    sets = ["updated_at=datetime('now','localtime')"]
    params: list[Any] = []
    if name is not None:
        sets.append("name=?")
        params.append(str(name).strip())
    if plan_name is not None and str(plan_name).strip():
        sets.append("plan_name=?")
        params.append(str(plan_name).strip())
    if status is not None and str(status).strip():
        sets.append("status=?")
        params.append(str(status).strip())
    if meta_json is not None:
        sets.append("metadata_json=?")
        params.append(meta_json)
    if len(params) > 0:
        params.append(key)
        set_sql = ", ".join(sets)
        db.execute("UPDATE saas_tenants SET " + set_sql + " WHERE tenant_key=?", tuple(params))  # nosec B608 - fixed column names; values bound
    updated = get_tenant(key)
    return updated or existing


def provision_tenant(tenant_key: str, **kwargs: Any) -> dict[str, Any]:
    """provision_tenant wrapper: any registry write invalidates alias cache."""
    try:
        return _provision_tenant_inner(tenant_key, **kwargs)
    finally:
        _invalidate_alias_cache()


def _control_db_path() -> Path:
    """Path of the control-plane (default tenant) database file."""
    return Path(str(_db().DB_PATH))


def _control_tenant_rows() -> list[tuple[str, str]]:
    """(tenant_key, metadata_json) rows from the control DB.

    Reads the control DB file directly so callers are independent of the
    current tenant context. A missing DB or ``saas_tenants`` table means no
    registry exists yet and yields an empty list. Registry errors are raised
    as ValueError (fail closed for ownership checks).
    """
    control = _control_db_path()
    if not control.exists():
        return []
    conn = None
    try:
        conn = sqlite3.connect(str(control), timeout=5.0)
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='saas_tenants' LIMIT 1"
        ).fetchone()
        if not has_table:
            return []
        rows = conn.execute("SELECT tenant_key, metadata_json FROM saas_tenants ORDER BY id ASC").fetchall()
        return [(str(row[0] or ""), str(row[1] or "")) for row in rows]
    except sqlite3.Error as exc:
        raise ValueError(f"Could not read the tenant registry: {exc}") from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def tenant_status(tenant_key: Any) -> str | None:
    """Registration status ('active'/'pending'/'rejected'/...) from the control DB.

    Reads the control DB directly so the answer is independent of the current
    tenant context/routing. Returns None when the tenant is not registered.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        return None
    if key == DEFAULT_TENANT_ID:
        return "active"
    control = _control_db_path()
    if not control.exists():
        return None
    conn = None
    try:
        # Normal (read-write) connection on purpose: a mode=ro connection can
        # silently miss WAL frames written by other connections in this process.
        conn = sqlite3.connect(str(control), timeout=5.0)
        row = conn.execute(
            "SELECT status FROM saas_tenants WHERE lower(tenant_key)=lower(?) LIMIT 1",
            (key,),
        ).fetchone()
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if row is None:
        return None
    return str(row[0] or "").strip().lower() or None


def is_tenant_provisioned(tenant_key: Any) -> bool:
    """True when the tenant is registered (active) in the control database."""
    return tenant_status(tenant_key) == "active"


# ── Tenant lifecycle: suspend / resume / offboard ────────────────────────
#
# Status vocabulary (saas_tenants.status):
#   active                             served normally
#   suspended                          disabled: not served, data kept
#   pending / pending_verification     registration awaiting approval
#   rejected                           registration refused
# Every status other than "active" already means "not served" at the hosted
# edge (tenant_status/is_tenant_provisioned, registry host aliases only map
# active tenants), so suspend/resume is just an explicit, reversible
# transition with metadata for the reason and the previous status.

TENANT_STATUS_ACTIVE = "active"
TENANT_STATUS_SUSPENDED = "suspended"


def _managed_tenant_key(tenant_key: Any, *, action: str) -> str:
    """Normalize/validate a key that lifecycle operations may act on.

    Rejects empty/ambiguous keys and the default tenant: the control plane
    itself is never suspended or offboarded through these helpers.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    if not is_canonical_tenant_key(key):
        raise ValueError(
            "tenant_key must be a canonical slug (lowercase letters, digits, '_' or '-'), "
            f"got {tenant_key!r}"
        )
    if key == DEFAULT_TENANT_ID:
        raise ValueError(f"Refusing to {action} the default tenant {DEFAULT_TENANT_ID!r}")
    return key


def _control_tenant_record(tenant_key: str) -> dict[str, Any] | None:
    """Registry row read directly from the control DB file.

    Independent of the ambient tenant context (and of ``SPMS_TENANT_ID``
    pinning): lifecycle administration always looks at the control registry.
    """
    control = _control_db_path()
    if not control.exists():
        return None
    conn = None
    try:
        conn = sqlite3.connect(str(control), timeout=5.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
            "FROM saas_tenants WHERE tenant_key=? LIMIT 1",
            (tenant_key,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    return _row_to_dict(row)


def _control_db_execute(sql: str, params: tuple[Any, ...] = ()) -> int:
    """Run one write against the control DB file; returns the affected rows."""
    control = _control_db_path()
    conn = sqlite3.connect(str(control), timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        cur = conn.execute(sql, params)
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


def _update_control_tenant(tenant_key: str, *, status: str, metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Persist a status/metadata change for one registry row and return it."""
    meta_json = json.dumps(dict(metadata), separators=(",", ":"), sort_keys=True)
    _control_db_execute(
        "UPDATE saas_tenants SET status=?, metadata_json=?, updated_at=datetime('now','localtime') "
        "WHERE tenant_key=?",
        (status, meta_json, tenant_key),
    )
    _invalidate_alias_cache()
    updated = _control_tenant_record(tenant_key)
    if updated is None:
        raise LookupError(f"Unknown tenant: {tenant_key!r}")
    return updated


def suspend_tenant(tenant_key: Any, *, reason: str | None = None) -> dict[str, Any]:
    """Disable a tenant (status='suspended') without touching its data.

    A suspended tenant is no longer served: ``is_tenant_provisioned`` is
    False, host routing 404s it and registry host aliases stop resolving.
    The previous status is kept in metadata so ``resume_tenant`` restores it.
    Idempotent: suspending an already-suspended tenant returns its row.
    """
    key = _managed_tenant_key(tenant_key, action="suspend")
    row = _control_tenant_record(key)
    if row is None:
        raise LookupError(f"Unknown tenant: {key!r}")
    current = str(row.get("status") or "").strip().lower() or TENANT_STATUS_ACTIVE
    if current == TENANT_STATUS_SUSPENDED:
        return row
    meta = dict(row.get("metadata") or {})
    meta.setdefault("status_before_suspend", current)
    meta["suspended_at"] = datetime.now(timezone.utc).isoformat()
    if reason is not None and str(reason).strip():
        meta["suspend_reason"] = str(reason).strip()
    updated = _update_control_tenant(key, status=TENANT_STATUS_SUSPENDED, metadata=meta)
    logger.info("Tenant %s suspended (was %s)", key, current)
    return updated


def resume_tenant(tenant_key: Any, *, reason: str | None = None) -> dict[str, Any]:
    """Re-enable a suspended tenant (restores the pre-suspension status).

    Idempotent: resuming an active tenant returns its row unchanged. A
    warning is attached when the tenant's data directory is missing (the
    registry is repaired but the tenant still has nothing to serve).
    """
    key = _managed_tenant_key(tenant_key, action="resume")
    row = _control_tenant_record(key)
    if row is None:
        raise LookupError(f"Unknown tenant: {key!r}")
    current = str(row.get("status") or "").strip().lower()
    if current == TENANT_STATUS_ACTIVE:
        return row
    meta = dict(row.get("metadata") or {})
    previous = str(meta.pop("status_before_suspend", "") or "").strip().lower()
    meta.pop("suspended_at", None)
    meta.pop("suspend_reason", None)
    meta["resumed_at"] = datetime.now(timezone.utc).isoformat()
    if reason is not None and str(reason).strip():
        meta["resume_reason"] = str(reason).strip()
    restored = previous if previous in {TENANT_STATUS_ACTIVE, "pending", "pending_verification"} else TENANT_STATUS_ACTIVE
    result = _update_control_tenant(key, status=restored, metadata=meta)
    try:
        from app_core import paths as _paths

        if not Path(_paths.tenant_data_dir(key)).is_dir():
            result["warning"] = "tenant data directory is missing; registry was reactivated without data"
    except Exception:
        pass
    return result


_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _snapshot_sqlite(src: Path, dst: Path) -> None:
    """Consistent copy of a (possibly live) SQLite DB via the online backup API."""
    source = sqlite3.connect(str(src), timeout=30.0)
    try:
        target = sqlite3.connect(str(dst))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def _sqlite_summary(path: Path) -> dict[str, Any]:
    """Small non-secret summary of a SQLite file: size and per-table row counts."""
    summary: dict[str, Any] = {"bytes": 0, "tables": {}}
    try:
        summary["bytes"] = path.stat().st_size
    except OSError:
        return summary
    conn = None
    try:
        conn = sqlite3.connect(str(path))
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (name,) in rows:
            ident = str(name).replace('"', '""')
            try:
                count = conn.execute(f'SELECT COUNT(*) FROM "{ident}"').fetchone()[0]  # nosec B608 - identifier quoted/escaped, read from the DB schema  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query - identifier quoted/escaped from DB schema; values bound
            except sqlite3.Error:
                continue
            summary["tables"][str(name)] = int(count or 0)
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            conn.close()
    return summary


def _export_tenant_archive(
    tenant_key: str, tenant_dir: Path, row: Mapping[str, Any] | None
) -> tuple[Path, dict[str, Any]]:
    """Zip one tenant's data for offboarding and return (archive, summary).

    Contents: a consistent SQLite snapshot (backup API, so a live WAL is
    included), all other files under the tenant dir except deployment secrets
    (``spms.env``) and SQLite sidecars, plus a ``manifest.json`` with
    non-secret registry fields. The archive must be non-empty or the whole
    offboard aborts before anything is deleted.
    """
    import shutil as _shutil
    import tempfile as _tempfile
    import zipfile as _zipfile

    from app_core import paths as _paths

    data_dir = Path(_paths.DATA_DIR)
    out_dir = data_dir / "offboarding" / tenant_key
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = _utc_stamp()
    archive = out_dir / f"{tenant_key}-offboard-{stamp}.zip"
    counter = 2
    while archive.exists():
        archive = out_dir / f"{tenant_key}-offboard-{stamp}-{counter}.zip"
        counter += 1

    staging = Path(_tempfile.mkdtemp(prefix=".staging-", dir=str(out_dir)))
    try:
        db_file = tenant_dir / "property_manager.db"
        db_copied = False
        if db_file.is_file():
            _snapshot_sqlite(db_file, staging / "property_manager.db")
            db_copied = True
        files_copied = 0
        for src in sorted(tenant_dir.rglob("*")):
            if not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(tenant_dir)
            if rel == Path("property_manager.db"):
                continue
            if rel.parent == Path(".") and (
                rel.name == "spms.env" or rel.name in {f"property_manager.db{s}" for s in _SQLITE_SIDECARS}
            ):
                continue
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            _shutil.copy2(src, dest)
            files_copied += 1
        meta = dict(row.get("metadata") or {}) if row else {}
        manifest = {
            "format": 1,
            "tenant_key": tenant_key,
            "name": (row or {}).get("name"),
            "plan_name": (row or {}).get("plan_name"),
            "status": (row or {}).get("status"),
            "created_at": (row or {}).get("created_at"),
            "updated_at": (row or {}).get("updated_at"),
            "hostnames": list(meta.get("hostnames") or []),
            "tenant_db": f"tenants/{tenant_key}/property_manager.db",
            "db_included": db_copied,
            "exported_at": datetime.now(timezone.utc).isoformat(),
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

        with _zipfile.ZipFile(archive, "w", _zipfile.ZIP_DEFLATED) as zf:
            for src in sorted(staging.rglob("*")):
                if src.is_file():
                    zf.write(src, src.relative_to(staging).as_posix())
        if archive.stat().st_size <= 0:
            raise RuntimeError(f"Offboarding archive is empty: {archive}")
        summary = {
            "archive_bytes": archive.stat().st_size,
            "files": files_copied,
            "db_included": db_copied,
            "db": _sqlite_summary(staging / "property_manager.db") if db_copied else {"bytes": 0, "tables": {}},
        }
        return archive, summary
    except Exception:
        try:
            archive.unlink()
        except OSError:
            pass
        raise
    finally:
        _shutil.rmtree(staging, ignore_errors=True)


def deprovision_tenant(
    tenant_key: Any,
    *,
    export_first: bool = True,
    confirm: str | None = None,
) -> dict[str, Any]:
    """Permanently offboard a tenant: export its data, then delete it.

    Steps (in order): validate the key and confirmation token → write a
    verified archive (when ``export_first``) → delete the registry row →
    delete ``<DATA_DIR>/tenants/<slug>``. Archive failure aborts before any
    deletion. The registry row goes first so a partial failure can never leave
    an active registry entry pointing at data that no longer exists.

    Control-plane operation: stop the tenant's app/container (and drain its
    requests) before offboarding, and run it from the control instance - the
    registry is read/written directly on the control DB file, never through
    the ambient tenant context.

    ``confirm`` is the confirmation token: it must repeat the tenant key
    exactly (``deprovision_tenant("sunrise-camp", confirm="sunrise-camp")``).
    The default tenant is always refused.

    Returns ``{"tenant_key", "archive", "exported", "registry_removed",
    "data_dir_removed", "retained_backups", "summary"}``. Backups under
    ``<DATA_DIR>/backups/<slug>`` and usage counters are deliberately retained
    (recovery/billing history) and reported instead of deleted.
    """
    import shutil as _shutil

    from app_core import paths as _paths

    key = _managed_tenant_key(tenant_key, action="offboard")
    if str(confirm or "").strip() != key:
        raise ValueError(
            f"Confirmation token required to offboard {key!r}: pass confirm={key!r}"
        )

    tenant_dir = Path(_paths.tenant_data_dir(key))
    data_dir = Path(_paths.DATA_DIR).resolve()
    resolved = tenant_dir.resolve()
    if resolved == data_dir or data_dir not in resolved.parents:
        raise ValueError(f"Refusing to offboard {key!r}: unexpected tenant directory {resolved}")

    row = _control_tenant_record(key)
    if row is None and not tenant_dir.exists():
        raise LookupError(f"Unknown tenant: {key!r}")

    archive: Path | None = None
    summary: dict[str, Any] = {}
    if export_first:
        archive, summary = _export_tenant_archive(key, tenant_dir, row)

    registry_removed = False
    if row is not None:
        registry_removed = _control_db_execute("DELETE FROM saas_tenants WHERE tenant_key=?", (key,)) > 0
        _invalidate_alias_cache()

    data_dir_removed = False
    if tenant_dir.exists():
        _shutil.rmtree(tenant_dir)
        data_dir_removed = True

    backups_dir = data_dir / "backups" / key
    result = {
        "ok": True,
        "tenant_key": key,
        "archive": str(archive) if archive is not None else None,
        "exported": archive is not None,
        "registry_removed": registry_removed,
        "data_dir_removed": data_dir_removed,
        "retained_backups": [str(backups_dir)] if backups_dir.exists() else [],
        "summary": summary,
    }
    logger.info("Tenant %s offboarded (archive=%s)", key, result["archive"])
    return result



def _claimed_hostnames(*, exclude_tenant_key: str = "") -> dict[str, str]:
    """hostname → tenant_key for custom hosts already registered in the control DB.

    ``exclude_tenant_key`` skips the tenant being provisioned so re-registering
    its own hosts stays idempotent. Only committed registry rows are visible.
    """
    claims: dict[str, str] = {}
    for tenant_key, metadata_json in _control_tenant_rows():
        owner = normalize_tenant_key(tenant_key, default="")
        if not owner or owner == exclude_tenant_key:
            continue
        try:
            meta = json.loads(str(metadata_json or "{}"))
        except Exception:
            continue
        hosts = meta.get("hostnames") if isinstance(meta, dict) else None
        if not isinstance(hosts, (list, tuple)):
            continue
        for raw_host in hosts:
            host = _normalize_hostname(raw_host)
            if host and host not in claims:
                claims[host] = owner
    return claims


def _validate_hostnames(hostnames: Any, *, tenant_key: str | None = None) -> list[str]:
    """Validate/normalize custom hostnames for one tenant.

    Rejects malformed hosts, the platform base domain and every subdomain of
    it (``spmsos.com``, ``<slug>.spmsos.com``, ...; this also covers another
    tenant's implicit slug host), and hosts already claimed by a different
    tenant in registry metadata. Returns sorted, de-duplicated lowercase
    hostnames.
    """
    base = tenant_base_domain()
    owner_key = normalize_tenant_key(tenant_key, default="") if tenant_key else ""
    claimed = _claimed_hostnames(exclude_tenant_key=owner_key)
    out: list[str] = []
    for raw in list(hostnames or []):
        host = _normalize_hostname(raw)
        if not host or "." not in host or len(host) > 253 or ".." in host:
            raise ValueError(f"Invalid tenant hostname: {raw!r}")
        if not all(_HOST_LABEL_RE.fullmatch(label) for label in host.split(".")):
            raise ValueError(f"Invalid tenant hostname: {raw!r}")
        if host == base or host.endswith("." + base):
            raise ValueError(
                f"Hostname {host!r} is part of the platform domain {base!r}; "
                f"tenant hosts are routed as <tenant>.{base}"
            )
        claimed_by = claimed.get(host)
        if claimed_by is not None and claimed_by != owner_key:
            raise ValueError(f"Hostname {host!r} is already claimed by tenant {claimed_by!r}")
        if host not in out:
            out.append(host)
    return sorted(out)


def provision_tenant_data(
    tenant_key: str,
    *,
    name: str | None = None,
    plan_name: str | None = None,
    metadata: dict[str, Any] | None = None,
    hostnames: Any = None,
) -> dict[str, Any]:
    """Provision a tenant's data file and register it in the control DB.

    Steps: initialize control DB (idempotent) → create tenant directories →
    init/migrate/seed the tenant DB under the tenant context → register the
    tenant row in the control DB. `tenant_key` must be a canonical slug
    (see `is_valid_tenant_slug`); the default tenant only registers.
    """
    raw = str(tenant_key or "").strip()
    slug = safe_tenant_slug(raw)
    if not slug or slug != raw or not _SLUG_RE.fullmatch(slug) or slug in RESERVED_TENANT_SLUGS:
        raise ValueError(f"tenant_key must be a canonical slug like 'sunrise-camp', got {tenant_key!r}")

    from app_core import services

    validated_hosts = _validate_hostnames(hostnames, tenant_key=slug) if hostnames is not None else None
    if slug == DEFAULT_TENANT_ID:
        with tenant_context(DEFAULT_TENANT_ID):
            services.init_db()
        default_meta: dict[str, Any] = dict(metadata or {})
        if validated_hosts is not None:
            default_meta["hostnames"] = validated_hosts
        return provision_tenant(slug, name=name, plan_name=plan_name, metadata=default_meta or None)

    # Control plane first (idempotent init of the default DB file).
    with tenant_context(DEFAULT_TENANT_ID):
        services.init_db()

    # Tenant data directories + schema/seed under the tenant context.
    from app_core import paths as _paths

    _paths.tenant_data_dir(slug)
    _paths.ensure_tenant_data_dirs(slug)
    with tenant_context(slug):
        services.init_db()

    meta: dict[str, Any] = {}
    with tenant_context(DEFAULT_TENANT_ID):
        _existing = get_tenant(slug)
        if _existing:
            meta.update(dict(_existing.get("metadata") or {}))
    meta.update(dict(metadata or {}))
    if validated_hosts is not None:
        meta["hostnames"] = validated_hosts
    meta["tenant_db"] = f"tenants/{slug}/property_manager.db"
    with tenant_context(DEFAULT_TENANT_ID):
        return provision_tenant(slug, name=name, plan_name=plan_name, metadata=meta)


def migrate_all_tenants() -> list[dict[str, Any]]:
    """Bring every registered tenant DB to the current schema.

    Tenant DBs are only initialized at provisioning time, so tenants created
    before a schema upgrade stay stale until something migrates them (e.g.
    a pre-v42 tenant never gains ``room_types``). This pass runs the same
    migration chain per tenant DB (with the usual pre-migration snapshot),
    isolating failures per tenant. Returns one result row per tenant.
    """
    from app_core import db as _db
    from app_core import paths as _paths

    results: list[dict[str, Any]] = []
    try:
        rows = list_tenants(limit=1000) or []
    except Exception:
        rows = []
    for row in rows:
        key = normalize_tenant_key(row.get("tenant_key"), default="")
        if not key or key == DEFAULT_TENANT_ID:
            continue
        try:
            tpath = str(_paths.tenant_db_path(key))
        except Exception:
            tpath = ""
        if not tpath or not Path(tpath).is_file():
            results.append({"tenant_key": key, "status": "missing_db"})
            continue
        before = _db.schema_version_of(tpath)
        try:
            with tenant_context(key):
                _db.ensure_current_schema(force=True)
            after = _db.schema_version_of(tpath)
            results.append(
                {
                    "tenant_key": key,
                    "status": "migrated" if before != after else "current",
                    "from_version": before,
                    "to_version": after,
                }
            )
        except Exception as exc:
            results.append(
                {"tenant_key": key, "status": "error", "from_version": before, "error": str(exc)}
            )
    return results


# ── Public registration (cloud signup) ───────────────────────────────────


def tenant_registration_enabled() -> bool:
    """Public tenant registration is opt-in (env-gated, default off)."""
    return _truthy_env(TENANT_REGISTRATION_ENABLED_ENV)


def tenant_registration_auto_approve() -> bool:
    """When true, registrations provision immediately instead of pending review.

    Defaults to ON (set SPMS_TENANT_REGISTRATION_AUTO_APPROVE=0 to require manual approval).
    """
    raw = os.environ.get(TENANT_REGISTRATION_AUTO_APPROVE_ENV)
    if raw is None or not raw.strip():
        return True
    return _truthy_env(TENANT_REGISTRATION_AUTO_APPROVE_ENV)


DEFAULT_REGISTRATION_RATE_LIMIT = 5
MAX_REGISTRATION_RATE_LIMIT = 100
REGISTRATION_RATE_LIMIT_WINDOW_SECONDS = 3600


def registration_rate_limit() -> int:
    """Per-client hourly cap for public registration attempts.

    Read from ``SPMS_TENANT_REGISTER_RATE_LIMIT_PER_HOUR`` (default 5,
    clamped to 1..100). The web layer enforces it per client IP; this module
    owns the setting so every transport sees the same value.
    """
    raw = os.environ.get(TENANT_REGISTRATION_RATE_LIMIT_ENV)
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_REGISTRATION_RATE_LIMIT
    except (TypeError, ValueError):
        value = DEFAULT_REGISTRATION_RATE_LIMIT
    return max(1, min(value, MAX_REGISTRATION_RATE_LIMIT))


def registration_rate_limit_settings() -> dict[str, Any]:
    """Normalized rate-limit settings for the registration endpoint."""
    return {
        "scope": "register",
        "limit": registration_rate_limit(),
        "window_seconds": REGISTRATION_RATE_LIMIT_WINDOW_SECONDS,
        "env": TENANT_REGISTRATION_RATE_LIMIT_ENV,
    }


def _validate_registration_slug(raw: str) -> str:
    slug = safe_tenant_slug(raw)
    if not slug or slug != raw or not _SLUG_RE.fullmatch(slug):
        raise ValueError("Subdomain must be lowercase letters, numbers, and hyphens (e.g. sunrise-camp).")
    if slug in RESERVED_TENANT_SLUGS or slug == DEFAULT_TENANT_ID:
        raise ValueError("That subdomain is reserved. Please choose another.")
    return slug


def request_tenant_registration(slug_raw: Any, *, camp_name: Any, owner_email: Any) -> dict[str, Any]:
    """Register a tenant request in the control DB (pending unless auto-approve).

    Raises ValueError with a user-facing message on validation failures.
    Registry reads/writes always happen under the default (control) context.
    """
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    name = str(camp_name or "").strip()
    if not name:
        raise ValueError("Camp/property name is required.")
    email = str(owner_email or "").strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise ValueError("A valid owner email is required.")

    with tenant_context(DEFAULT_TENANT_ID):
        existing = get_tenant(slug)
        if existing is not None and str(existing.get("status") or "").strip().lower() != "rejected":
            raise ValueError("That subdomain is already registered. Please choose another.")
        from app_core import paths as _paths

        if _paths.tenant_db_path(slug).exists():
            raise ValueError("That subdomain is already registered. Please choose another.")
        metadata: dict[str, Any] = {
            "owner_email": email,
            "camp_name": name,
            "source": "web-register",
            "requested_at": datetime.now(timezone.utc).isoformat(),
        }
        if tenant_require_email_verification():
            # Verify the owner email before provisioning/approval.
            return provision_tenant(
                slug,
                name=name,
                plan_name="local_free",
                status="pending_verification",
                metadata=metadata,
                allow_update=True,
            )
        if tenant_registration_auto_approve():
            row = provision_tenant_data(slug, name=name, plan_name="local_free", metadata=metadata)
            merged = {**metadata, **dict(row.get("metadata") or {})}
            return provision_tenant(slug, status="active", metadata=merged)
        return provision_tenant(
            slug, name=name, plan_name="local_free", status="pending", metadata=metadata, allow_update=True
        )


def tenant_require_email_verification() -> bool:
    """Owner-email verification gate for registration/approval (env, default off)."""
    return _truthy_env(TENANT_REQUIRE_EMAIL_VERIFICATION_ENV)


def _token_hash(token: str) -> str:
    import hashlib

    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


EMAIL_VERIFICATION_TTL_MINUTES = 24 * 60


def _token_expiry(info: Mapping[str, Any] | None, ttl_minutes: int) -> datetime | None:
    """Expiry for an emailed token, falling back to issued_at + ttl for legacy tokens."""
    data = dict(info or {})
    raw_expires = str(data.get("expires_at") or "").strip()
    if raw_expires:
        try:
            expires = datetime.fromisoformat(raw_expires)
        except ValueError:
            return None
        return expires if expires.tzinfo is not None else expires.replace(tzinfo=timezone.utc)
    raw_issued = str(data.get("issued_at") or "").strip()
    if not raw_issued:
        return None
    try:
        issued = datetime.fromisoformat(raw_issued)
    except ValueError:
        return None
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    return issued + timedelta(minutes=max(1, int(ttl_minutes or 1)))


def _token_expired(info: Mapping[str, Any] | None, ttl_minutes: int, *, now: datetime | None = None) -> bool:
    """True unless the token has a parseable, still-valid expiry."""
    expires = _token_expiry(info, ttl_minutes)
    if expires is None:
        return True
    return (now or datetime.now(timezone.utc)) > expires


def issue_email_verification(slug_raw: Any) -> dict[str, Any]:
    """Create a one-time email-verification token for a pending tenant.

    Returns the token and relative URL path; the caller emails the link.
    Only the token hash is persisted in the tenant metadata.
    """
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        row = get_tenant(slug)
        if row is None:
            raise LookupError(f"Unknown tenant registration: {slug}")
        meta = dict(row.get("metadata") or {})
        email = str(meta.get("owner_email") or "")
        token = secrets.token_urlsafe(32)
        issued_at = datetime.now(timezone.utc)
        meta["email_verification"] = {
            "token_hash": _token_hash(token),
            "email": email,
            "issued_at": issued_at.isoformat(),
            "expires_at": (issued_at + timedelta(minutes=EMAIL_VERIFICATION_TTL_MINUTES)).isoformat(),
        }
        provision_tenant(slug, metadata=meta)
    return {
        "tenant_key": slug,
        "email": email,
        "token": token,
        "path": f"/verify-email?tenant={slug}&token={token}",
    }


def verify_tenant_email(slug_raw: Any, token: Any) -> dict[str, Any]:
    """Consume an email-verification token; activates when auto-approve is on."""
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        row = get_tenant(slug)
        if row is None:
            raise LookupError(f"Unknown tenant registration: {slug}")
        meta = dict((row or {}).get("metadata") or {})
        raw_info = meta.get("email_verification")
        info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
        expected = str((info or {}).get("token_hash") or "")
        if not expected or not hmac.compare_digest(expected, _token_hash(str(token or ""))):
            raise ValueError("Invalid or expired verification link.")
        if _token_expired(info, EMAIL_VERIFICATION_TTL_MINUTES):
            raise ValueError("Invalid or expired verification link.")
        meta["email_verified_at"] = datetime.now(timezone.utc).isoformat()
        meta.pop("email_verification", None)
        status = str(row.get("status") or "").strip().lower()
        provision_tenant(slug, metadata=meta)
    activated = False
    if status in ("pending", "pending_verification") and tenant_registration_auto_approve():
        approve_tenant_registration(slug)
        activated = True
    return {"tenant_key": slug, "verified": True, "activated": activated}


def approve_tenant_registration(slug_raw: Any, hostnames: Any = None) -> dict[str, Any]:
    """Approve a pending registration: provision its data file and activate it."""
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        row = get_tenant(slug)
        if row is None:
            raise LookupError(f"Unknown tenant registration: {slug}")
        if str(row.get("status") or "").strip().lower() == "rejected":
            raise ValueError("Registration was rejected; submit a new request.")
        meta = dict(row.get("metadata") or {})
        if tenant_require_email_verification() and not meta.get("email_verified_at"):
            raise ValueError("Email verification is required before approval.")
        name = str(row.get("name") or slug)
        plan = str(row.get("plan_name") or "local_free")
    provision_tenant_data(slug, name=name, plan_name=plan, metadata=meta, hostnames=hostnames)
    if hostnames is not None:
        meta["hostnames"] = _validate_hostnames(hostnames, tenant_key=slug)
    meta.update({"approved_at": datetime.now(timezone.utc).isoformat(), "tenant_db": f"tenants/{slug}/property_manager.db"})
    with tenant_context(DEFAULT_TENANT_ID):
        updated = provision_tenant(slug, status="active", metadata=meta)
    return updated or row


def reject_tenant_registration(slug_raw: Any) -> dict[str, Any]:
    """Reject a registration (status=rejected; slug can be re-requested later)."""
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        if get_tenant(slug) is None:
            raise LookupError(f"Unknown tenant registration: {slug}")
        return provision_tenant(slug, status="rejected")


def tenant_registration_state(slug_raw: Any) -> dict[str, Any]:
    """Normalized registration state for admin/auth surfaces.

    One source of truth for the pending / pending_verification / rejected /
    active vocabulary plus the email-verification gate, so the web layer does
    not have to re-derive whether a registration may be approved.
    """
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        row = get_tenant(slug)
    if row is None:
        raise LookupError(f"Unknown tenant registration: {slug}")
    meta = dict(row.get("metadata") or {})
    status = str(row.get("status") or "").strip().lower() or "pending"
    email_required = tenant_require_email_verification()
    email_verified = bool(str(meta.get("email_verified_at") or "").strip())
    return {
        "tenant_key": slug,
        "name": str(row.get("name") or ""),
        "plan_name": str(row.get("plan_name") or ""),
        "status": status,
        "owner_email": str(meta.get("owner_email") or ""),
        "auto_approve": tenant_registration_auto_approve(),
        "email_verification_required": email_required,
        "email_verified": email_verified,
        "can_approve": status not in ("active", "rejected") and (email_verified or not email_required),
        "can_reject": status != "rejected",
    }


# ── Owner password reset (email token) ───────────────────────────────────

PASSWORD_RESET_TTL_MINUTES = 60
# Serializes the two-DB reset flow in-process: validate (control DB) → write
# password (tenant DB) → consume token (control DB).
_RESET_LOCK = threading.Lock()


def issue_password_reset(slug_raw: Any) -> dict[str, Any]:
    """Create a one-time owner password-reset token (hash stored in metadata)."""
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    with tenant_context(DEFAULT_TENANT_ID):
        row = get_tenant(slug)
        if row is None:
            raise LookupError(f"Unknown tenant registration: {slug}")
        meta = dict(row.get("metadata") or {})
        email = str(meta.get("owner_email") or "")
        token = secrets.token_urlsafe(32)
        meta["password_reset"] = {
            "token_hash": _token_hash(token),
            "email": email,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES)).isoformat(),
            "issued_at": datetime.now(timezone.utc).isoformat(),
        }
        provision_tenant(slug, metadata=meta)
    return {
        "tenant_key": slug,
        "email": email,
        "token": token,
        "path": f"/reset-password?tenant={slug}&token={token}",
    }


def reset_tenant_owner_password(slug_raw: Any, token: Any, new_password: Any) -> dict[str, Any]:
    """Consume a reset token and replace the tenant's super password.

    Invalidates the token, disables MFA (a verified email reset is the
    account-recovery factor), and returns fresh recovery codes once.

    The control DB (token) and tenant DB (password) cannot share a
    transaction, so the password write happens first and the token is only
    consumed after it succeeds: a tenant-DB failure leaves the token intact
    instead of locking the owner out.
    """
    slug = _validate_registration_slug(str(slug_raw or "").strip())
    password = str(new_password or "")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    with _RESET_LOCK:
        with tenant_context(DEFAULT_TENANT_ID):
            row = get_tenant(slug)
            if row is None:
                raise LookupError(f"Unknown tenant registration: {slug}")
            meta = dict((row or {}).get("metadata") or {})
            raw_info = meta.get("password_reset")
            info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
            expected = str((info or {}).get("token_hash") or "")
            if not expected or not hmac.compare_digest(expected, _token_hash(str(token or ""))):
                raise ValueError("Invalid or expired reset link.")
            if _token_expired(info, PASSWORD_RESET_TTL_MINUTES):
                raise ValueError("Invalid or expired reset link.")
        # Tenant DB write first: on failure the reset token is still valid.
        with tenant_context(slug):
            from app_core import services

            recovery_codes = services.reset_super_password(password, reason="owner-email-reset")
        # Consume the token only after the new password is persisted.
        token_consumed = True
        try:
            with tenant_context(DEFAULT_TENANT_ID):
                row = get_tenant(slug)
                meta = dict((row or {}).get("metadata") or {})
                raw_info = meta.get("password_reset")
                info = raw_info if isinstance(raw_info, dict) else {}
                if hmac.compare_digest(str((info or {}).get("token_hash") or ""), expected):
                    meta.pop("password_reset", None)
                    provision_tenant(slug, metadata=meta)
                else:
                    token_consumed = False
        except Exception as exc:
            # Only the tenant slug and exception type are logged - never the token.
            logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                "password reset token cleanup failed for %s (%s)", slug, type(exc).__name__
            )
            token_consumed = False
    result: dict[str, Any] = {"tenant_key": slug, "ok": True, "recovery_codes": recovery_codes}
    if not token_consumed:
        result["warning"] = "Password changed, but the reset token could not be invalidated; it will expire shortly."
    return result


# ── Plans & subscriptions (business plane) ──────────────────────────────
#
# The control-plane registry row is authoritative for a tenant's plan and
# subscription state:
#   saas_tenants.plan_name            plan id from entitlements.PLAN_DEFINITIONS
#   metadata["subscription"]         {"status", "billing_email", "trial_ends_at", ...}
#   metadata["plan_history"]         bounded audit trail of plan changes
#   metadata["subscription_history"] bounded audit trail of subscription changes
# Subscription status vocabulary: trial / active / past_due / canceled.
# Missing status means "active": existing tenants are never locked out by the
# mere absence of subscription metadata. past_due/canceled grant no quota or
# gated feature in hosted modes (entitlements.resolve_plan), while local mode
# stays unrestricted.

_MAX_PLAN_HISTORY = 50


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _plan_definition(plan_name: str) -> dict[str, Any] | None:
    from app_core import entitlements

    plan = entitlements.PLAN_DEFINITIONS.get(str(plan_name or ""))
    if plan is None:
        return None
    return {
        "name": plan["name"],
        "label": plan["label"],
        "limits": dict(plan["limits"]),
        "unlimited": bool(plan["unlimited"]),
    }


def _subscription_state(metadata: Mapping[str, Any] | None) -> dict[str, str]:
    """Normalized subscription view of a registry row's metadata.

    Canonical storage is ``metadata["subscription"]``; legacy top-level
    ``subscription_status``/``billing_email`` keys are still read. A missing
    status reads as ``active`` (entitlements treat it the same way).
    """
    meta = dict(metadata or {})
    sub = meta.get("subscription")
    state = {"status": "", "billing_email": "", "trial_ends_at": "", "updated_at": "", "updated_by": ""}
    if isinstance(sub, Mapping):
        for key in state:
            state[key] = str(sub.get(key) or "")
    if not state["status"]:
        state["status"] = str(meta.get("subscription_status") or "")
    if not state["billing_email"]:
        state["billing_email"] = str(meta.get("billing_email") or "")
    state["status"] = state["status"].strip().lower() or "active"
    state["billing_email"] = state["billing_email"].strip().lower()
    return state


def _tenant_plan_payload(tenant_key: str, row: Mapping[str, Any]) -> dict[str, Any]:
    meta = dict(row.get("metadata") or {})
    plan_name = str(row.get("plan_name") or "").strip() or "local_free"
    plan = _plan_definition(plan_name)
    return {
        "tenant_key": tenant_key,
        "plan_name": plan_name,
        "plan_known": plan is not None,
        "plan": plan or _plan_definition("local_free"),
        "status": str(row.get("status") or ""),
        "subscription": _subscription_state(meta),
        "plan_history": list(meta.get("plan_history") or []),
        "subscription_history": list(meta.get("subscription_history") or []),
        "default_tenant": tenant_key == DEFAULT_TENANT_ID,
    }


def _control_db_update_tenant(
    tenant_key: str,
    *,
    plan_name: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Update plan/metadata (and nothing else) on one control-DB registry row."""
    sets = ["updated_at=datetime('now','localtime')"]
    params: list[Any] = []
    if plan_name is not None:
        sets.append("plan_name=?")
        params.append(str(plan_name))
    if metadata is not None:
        sets.append("metadata_json=?")
        params.append(json.dumps(dict(metadata), separators=(",", ":"), sort_keys=True))
    params.append(tenant_key)
    _control_db_execute("UPDATE saas_tenants SET " + ", ".join(sets) + " WHERE tenant_key=?", tuple(params))  # nosec B608 - fixed column names; values bound
    _invalidate_alias_cache()
    row = _control_tenant_record(tenant_key)
    if row is None:
        raise LookupError(f"Unknown tenant: {tenant_key!r}")
    return row


def _apply_subscription_update(
    metadata: dict[str, Any],
    *,
    status: Any = None,
    billing_email: Any = None,
    trial_ends_at: Any = None,
    actor: str = "",
    reason: str = "",
) -> dict[str, str]:
    """Merge subscription fields into ``metadata`` (in place) with history.

    ``None`` leaves a field unchanged; an empty string clears
    ``billing_email``/``trial_ends_at``. Returns the normalized new state.
    """
    from app_core import entitlements

    current = _subscription_state(metadata)
    changes: dict[str, str] = {}
    if status is not None:
        normalized = str(status).strip().lower()
        if normalized not in entitlements.SUBSCRIPTION_STATUSES:
            raise ValueError(
                f"Unknown subscription status {status!r}; expected one of: "
                f"{', '.join(entitlements.SUBSCRIPTION_STATUSES)}"
            )
        changes["status"] = normalized
    if billing_email is not None:
        email = str(billing_email).strip().lower()
        if email and not _EMAIL_RE.fullmatch(email):
            raise ValueError("A valid billing email is required.")
        changes["billing_email"] = email
    if trial_ends_at is not None:
        raw = str(trial_ends_at).strip()
        if raw:
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("trial_ends_at must be an ISO-8601 date or datetime.") from exc
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            changes["trial_ends_at"] = parsed.isoformat()
        else:
            changes["trial_ends_at"] = ""
    if not changes:
        return current
    now = _iso_now()
    updated = {**current, **changes, "updated_at": now, "updated_by": str(actor or "")}
    if reason:
        updated["reason"] = str(reason)
    metadata["subscription"] = updated
    history = list(metadata.get("subscription_history") or [])
    history.append(
        {
            "at": now,
            "actor": str(actor or ""),
            "reason": str(reason or ""),
            "status_from": current.get("status") or "",
            "status_to": updated.get("status") or "",
            "billing_email": updated.get("billing_email") or "",
            "trial_ends_at": updated.get("trial_ends_at") or "",
        }
    )
    metadata["subscription_history"] = history[-_MAX_PLAN_HISTORY:]
    return updated


def get_tenant_plan(tenant_key: Any) -> dict[str, Any]:
    """Current plan, limits, subscription state and audit trail for a tenant.

    Read-only. The default (control-plane) tenant is readable even before its
    registry row exists (synthesized local_free/active view); unknown tenants
    raise LookupError.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    row = _control_tenant_record(key)
    if row is None:
        if key == DEFAULT_TENANT_ID:
            row = {"tenant_key": key, "plan_name": "local_free", "status": "active", "metadata": {}}
        else:
            raise LookupError(f"Unknown tenant: {key!r}")
    return _tenant_plan_payload(key, row)


def set_tenant_plan(
    tenant_key: Any,
    plan_name: Any,
    *,
    actor: str = "",
    reason: str = "",
    billing_email: str = "",
    trial_ends_at: str = "",
) -> dict[str, Any]:
    """Change a tenant's plan and record an auditable history entry.

    ``plan_name`` must be a key of ``entitlements.PLAN_DEFINITIONS``. The
    optional billing fields are merged into the subscription metadata (empty
    string = leave unchanged; use ``set_tenant_subscription`` to clear).
    Refuses the default tenant. Returns the ``get_tenant_plan`` payload.
    """
    from app_core import entitlements

    key = _managed_tenant_key(tenant_key, action="change the plan of")
    requested = str(plan_name or "").strip().lower()
    if requested not in entitlements.PLAN_DEFINITIONS:
        raise ValueError(
            f"Unknown plan {plan_name!r}; expected one of: {', '.join(sorted(entitlements.PLAN_DEFINITIONS))}"
        )
    row = _control_tenant_record(key)
    if row is None:
        raise LookupError(f"Unknown tenant: {key!r}")
    meta = dict(row.get("metadata") or {})
    previous = str(row.get("plan_name") or "").strip() or "local_free"
    now = _iso_now()
    history = list(meta.get("plan_history") or [])
    history.append(
        {
            "at": now,
            "actor": str(actor or ""),
            "reason": str(reason or ""),
            "from": previous,
            "to": requested,
        }
    )
    meta["plan_history"] = history[-_MAX_PLAN_HISTORY:]
    meta["plan_changed_at"] = now
    meta["plan_changed_by"] = str(actor or "")
    if billing_email or trial_ends_at:
        _apply_subscription_update(
            meta,
            billing_email=billing_email or None,
            trial_ends_at=trial_ends_at or None,
            actor=actor,
            reason=reason,
        )
    updated = _control_db_update_tenant(key, plan_name=requested, metadata=meta)
    logger.info("Tenant %s plan changed %s -> %s", key, previous, requested)
    return _tenant_plan_payload(key, updated)


def set_tenant_subscription(
    tenant_key: Any,
    status: Any = None,
    *,
    billing_email: Any = None,
    trial_ends_at: Any = None,
    actor: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Update subscription state (trial/active/past_due/canceled) for a tenant.

    ``None`` leaves a field unchanged; ``""`` clears billing_email/trial_ends_at.
    past_due/canceled remove quota and gated features in hosted modes (see
    entitlements.resolve_plan); local mode is unaffected. Refuses the default
    tenant. Returns the ``get_tenant_plan`` payload.
    """
    key = _managed_tenant_key(tenant_key, action="change the subscription of")
    row = _control_tenant_record(key)
    if row is None:
        raise LookupError(f"Unknown tenant: {key!r}")
    meta = dict(row.get("metadata") or {})
    if status is None and billing_email is None and trial_ends_at is None:
        return _tenant_plan_payload(key, row)
    _apply_subscription_update(
        meta,
        status=status,
        billing_email=billing_email,
        trial_ends_at=trial_ends_at,
        actor=actor,
        reason=reason,
    )
    updated = _control_db_update_tenant(key, metadata=meta)
    logger.info("Tenant %s subscription updated (%s)", key, _subscription_state(meta).get("status"))
    return _tenant_plan_payload(key, updated)


def set_tenant_owner_email(
    tenant_key: Any,
    new_email: Any,
    *,
    actor: str = "",
    sync_billing_email: bool = True,
) -> dict[str, Any]:
    """Change a tenant's admin/owner email in the control registry.

    Updates ``metadata.owner_email`` (and, by default, the subscription
    billing email so the two do not diverge). This is a high-risk control
    plane change: web callers must re-verify the super password before
    invoking it. Returns the updated registry row.
    """
    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    email = str(new_email or "").strip().lower()
    if not email or not _EMAIL_RE.fullmatch(email):
        raise ValueError("A valid admin email is required.")
    row = _control_tenant_record(key)
    if row is None and key == DEFAULT_TENANT_ID:
        ensure_default_tenant()
        row = _control_tenant_record(key)
    if row is None:
        raise LookupError(f"Unknown tenant: {key!r}")
    meta = dict(row.get("metadata") or {})
    meta["owner_email"] = email
    meta["admin_email_changed_at"] = _iso_now()
    meta["admin_email_changed_by"] = str(actor or "")
    if sync_billing_email:
        _apply_subscription_update(meta, billing_email=email, actor=actor)
    status = str(row.get("status") or TENANT_STATUS_ACTIVE)
    updated = _update_control_tenant(key, status=status, metadata=meta)
    logger.info("Tenant %s admin email changed by %s", key, actor or "")
    return updated


def tenant_usage(tenant_key: Any) -> dict[str, Any]:
    """Entitlement usage snapshot plus the current plan/limits for a tenant.

    Runs the usage snapshot inside the tenant's context (its own DB/storage)
    and pairs it with the registry plan. Missing/unreadable tenant data yields
    empty counts plus a warning instead of failing the admin view.
    """
    from app_core import entitlements

    key = normalize_tenant_key(tenant_key, default="")
    if not key:
        raise ValueError("tenant_key is required")
    info = get_tenant_plan(key)
    counts: dict[str, Any] = {}
    mode_name = ""
    warning = ""
    try:
        with tenant_context(key):
            snapshot = entitlements.usage_snapshot(tenant_id=key)
            counts = dict(snapshot.get("counts") or {})
            mode_name = str(snapshot.get("mode") or "")
    except Exception as exc:  # unprovisioned/tenant-DB errors must not break the admin UI
        warning = f"usage unavailable: {type(exc).__name__}"
    limits = dict((info.get("plan") or {}).get("limits") or {})
    over_limit = []
    for resource, limit in limits.items():
        used = counts.get(resource)
        if limit is not None and isinstance(used, (int, float)) and used > limit:
            over_limit.append(resource)
    return {
        "tenant_key": key,
        "plan_name": info.get("plan_name"),
        "plan": info.get("plan"),
        "subscription": info.get("subscription"),
        "usage": counts,
        "limits": limits,
        "over_limit": sorted(over_limit),
        "mode": mode_name,
        "warning": warning,
        "generated_at": _iso_now(),
    }
