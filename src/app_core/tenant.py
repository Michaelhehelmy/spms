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


_alias_cache: tuple[float, dict[str, str]] = (0.0, {})


def _invalidate_alias_cache() -> None:
    global _alias_cache
    _alias_cache = (0.0, {})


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
    if (now - ts) < 60:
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
    registry aliases (tenant metadata) for the same host. A conflicting
    override is logged, never silently applied.
    """
    merged = _registry_alias_map()
    for host, tenant_key in _env_alias_map().items():
        previous = merged.get(host)
        if previous is not None and previous != tenant_key:
            logger.warning(
                "Env tenant alias %s=%s overrides registry alias %s=%s",
                host,
                tenant_key,
                host,
                previous,
            )
        merged[host] = tenant_key
    return merged


def resolve_tenant_alias(host: Any) -> str | None:
    """Return the aliased tenant for an exact hostname match, or None."""
    h = str(host or "").strip().lower().split(":", 1)[0].rstrip(".")
    if not h:
        return None
    return tenant_alias_map().get(h)


def host_is_operator_or_alias(host: Any) -> bool:
    """True for alias hosts and reserved subdomains of the tenant base domain.

    Such hosts must never serve the full app UI: they are public-facing
    (custom domains, registration host) and are restricted to public paths
    by the web middleware. Operator app hosts (spms.<zone>) and tenant slug
    hosts return False here.
    """
    h = _normalize_hostname(host)
    if not h:
        return False
    if resolve_tenant_alias(h):
        return True
    base = tenant_base_domain()
    if h.endswith("." + base):
        slug = h[: -(len(base) + 1)]
        if slug and "." not in slug and slug in RESERVED_TENANT_SLUGS:
            return True
    return False


def resolve_tenant_from_request(request: Any = None) -> str:
    """Resolve tenant from a request-like object (expects `.headers`).

    Precedence, highest first (when host routing is enabled):

    1. exact hostname alias (env alias overrides registry alias),
    2. ``<tenant>.<base-domain>`` slug from the Host header,
    3. opt-in ``X-SPMS-Tenant`` header (only when 1-2 matched nothing).

    With host routing disabled only the header is consulted. An alias that
    disagrees with the slug the same host would yield is logged as a warning;
    the alias still wins so a host never silently flips between tenants.

    In strict mode (SPMS_STRICT_TENANT=1), raises TenantResolutionError
    instead of falling back to the default tenant when resolution fails.
    """
    from .db import TenantResolutionError  # lazy to avoid import cycles

    strict = _truthy_env("SPMS_STRICT_TENANT")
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
    """List tenants from saas_tenants (scaffold diagnostics/provisioning use)."""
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
    rows = db.query_all(
        f"SELECT id, tenant_key, name, plan_name, status, metadata_json, created_at, updated_at "
        f"FROM saas_tenants {where} ORDER BY id ASC LIMIT ?",
        tuple(params),
    )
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
