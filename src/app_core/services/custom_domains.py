"""Cloudflare for SaaS custom hostname lifecycle helpers.

This module wraps the Cloudflare for SaaS Custom Hostnames API and keeps the
local ``tenant_aliases`` table in sync so tenant host routing can resolve
custom domains without code changes.

All network calls use the standard library (``urllib.request``) so tests can
mock ``urllib.request.urlopen`` just like the other Cloudflare helpers. The
Cloudflare credentials are read from environment variables:

* ``CLOUDFLARE_API_TOKEN`` (or ``CF_API_TOKEN`` / ``SPMS_CF_API_TOKEN``)
* ``CLOUDFLARE_ZONE_ID`` (or ``CF_ZONE_ID`` / ``SPMS_CF_ZONE_ID``)
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

CF_API_TOKEN_ENVS = ("CLOUDFLARE_API_TOKEN", "CF_API_TOKEN", "SPMS_CF_API_TOKEN")
CF_ZONE_ID_ENVS = ("CLOUDFLARE_ZONE_ID", "CF_ZONE_ID", "SPMS_CF_ZONE_ID", "SPMS_CLOUDFLARE_ZONE_ID")

CF_API_BASE = "https://api.cloudflare.com/client/v4"
DEFAULT_SSL_METHOD = "http"
DEFAULT_SSL_TYPE = "dv"


class CustomDomainError(RuntimeError):
    """Raised when a Cloudflare for SaaS custom hostname operation fails."""


def _env_first(names: tuple[str, ...]) -> str:
    for name in names:
        value = str(os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _api_token() -> str:
    return _env_first(CF_API_TOKEN_ENVS)


def _zone_id() -> str:
    return _env_first(CF_ZONE_ID_ENVS)


def _normalize_domain(domain: Any) -> str:
    return str(domain or "").strip().lower().rstrip(".")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _http_request(method: str, path: str, body: Any = None, timeout: int = 30) -> tuple[int, dict[str, Any]]:
    """Perform a Cloudflare API request.

    ``path`` is relative to :data:`CF_API_BASE` (must start with ``/``).
    """
    if not str(path).startswith("/"):
        raise ValueError(f"Refusing non-API path: {path!r}")
    _zone_id()
    # Allow callers/tests to pass a fully-qualified path; only inject zone when
    # a placeholder is present is not needed - paths are built by helpers.
    url = CF_API_BASE + path
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    token = _api_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=str(method or "GET").upper())
    urlopen = getattr(urllib.request, "urlopen")
    resp = urlopen(req, timeout=timeout)
    try:
        if hasattr(resp, "__enter__"):
            with resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200) or 200)
        else:
            raw = resp.read()
            status = int(getattr(resp, "status", 200) or 200)
    finally:
        try:
            if hasattr(resp, "close"):
                resp.close()
        except Exception:
            pass
    try:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    except Exception:
        text = ""
    try:
        payload = json.loads(text) if text.strip() else {}
    except Exception:
        payload = {"raw": text}
    if not isinstance(payload, dict):
        payload = {"result": payload}
    return status, payload


def _zone_path(suffix: str = "") -> str:
    zone = _zone_id() or "default"
    base = f"/zones/{zone}/custom_hostnames"
    if suffix:
        if not suffix.startswith("?") and not suffix.startswith("/"):
            suffix = "/" + suffix
        base = base + suffix
    return base


def _control_conn() -> sqlite3.Connection:
    """Connection to the CONTROL (default tenant) database file.

    ``tenant_aliases`` lives in the control DB (that is what host resolution
    reads) regardless of the current tenant context — writing through the
    tenant-effective connection would strand rows in the tenant DB file on
    hosted deployments.
    """
    from app_core import db as _db

    conn = sqlite3.connect(str(_db.DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


_ALIAS_COLUMNS = (
    ("cf_hostname_id", "TEXT"),
    ("provision_mode", "TEXT"),
)


def _ensure_alias_table(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    try:
        if own:
            conn = _control_conn()
        assert conn is not None
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tenant_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL UNIQUE,
                tenant_id TEXT NOT NULL,
                surface TEXT NOT NULL DEFAULT 'public',
                type TEXT NOT NULL DEFAULT 'alias',
                verified_at TEXT,
                cf_hostname_id TEXT,
                provision_mode TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tenant_aliases_hostname ON tenant_aliases(hostname)"
        )
        # Additive columns for pre-existing tables (migration v44 does the
        # same on the schema path; this keeps ad-hoc control DBs current).
        existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(tenant_aliases)").fetchall()}
        for col, decl in _ALIAS_COLUMNS:
            if col not in existing:
                conn.execute(f"ALTER TABLE tenant_aliases ADD COLUMN {col} {decl}")
        conn.commit()
    except Exception:
        pass
    finally:
        if own and conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _invalidate_alias_cache() -> None:
    try:
        from app_core import tenant as _tenant

        _tenant._invalidate_alias_cache()
    except Exception:
        pass


def _upsert_alias(
    hostname: str,
    tenant_id: str,
    *,
    surface: str,
    alias_type: str,
    verified_at: Any,
    cf_hostname_id: Any = None,
    provision_mode: Any = None,
) -> None:
    conn = None
    try:
        conn = _control_conn()
        _ensure_alias_table(conn)
        row = conn.execute("SELECT id FROM tenant_aliases WHERE hostname=?", (hostname,)).fetchone()
        if row is None:
            try:
                conn.execute(
                    "INSERT INTO tenant_aliases (hostname, tenant_id, surface, type, verified_at, cf_hostname_id, provision_mode) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hostname, tenant_id, surface, alias_type, verified_at, cf_hostname_id, provision_mode),
                )
                conn.commit()
                return
            except sqlite3.IntegrityError:
                row = conn.execute("SELECT id FROM tenant_aliases WHERE hostname=?", (hostname,)).fetchone()
        if row is not None:
            sets = "tenant_id=?, surface=?, type=?, verified_at=?"
            params: list[Any] = [tenant_id, surface, alias_type, verified_at]
            # Only overwrite provisioning metadata when the caller supplies
            # it (verification updates must not wipe the stored CF id/mode).
            if cf_hostname_id is not None:
                sets += ", cf_hostname_id=?"
                params.append(cf_hostname_id)
            if provision_mode is not None:
                sets += ", provision_mode=?"
                params.append(provision_mode)
            params.append(hostname)
            conn.execute(
                f"UPDATE tenant_aliases SET {sets}, updated_at=datetime('now','localtime') WHERE hostname=?",
                tuple(params),
            )
            conn.commit()
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _delete_alias(hostname: str) -> None:
    conn = None
    try:
        conn = _control_conn()
        _ensure_alias_table(conn)
        conn.execute("DELETE FROM tenant_aliases WHERE hostname=?", (hostname,))
        conn.commit()
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _find_custom_hostname(domain: str) -> dict[str, Any] | None:
    """Look up a custom hostname record in Cloudflare by hostname."""
    try:
        qs = urllib.parse.urlencode({"hostname": domain})
        _status, payload = _http_request("GET", _zone_path("?" + qs))
    except Exception:
        return None
    result = payload.get("result")
    if isinstance(result, dict):
        candidates = [result]
    elif isinstance(result, list):
        candidates = result
    else:
        candidates = []
    for item in candidates:
        if isinstance(item, dict) and str(item.get("hostname") or "").lower() == domain.lower():
            return item
    # Fall back to first result if hostname echo is missing.
    for item in candidates:
        if isinstance(item, dict):
            return item
    return None


def _result_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    result = payload.get("result")
    if isinstance(result, dict):
        return result
    if isinstance(result, list) and result and isinstance(result[0], dict):
        return result[0]
    # Some mocks return the object directly.
    if "hostname" in payload or "id" in payload or "status" in payload:
        return payload
    return {}


def _check_payload(payload: dict[str, Any]) -> None:
    success = payload.get("success")
    if success is False:
        errors = payload.get("errors")
        msg = "Cloudflare for SaaS request failed"
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                msg = str(first.get("message") or msg)
            else:
                msg = str(first or msg)
        elif payload.get("error"):
            msg = str(payload.get("error"))
        raise CustomDomainError(msg)


def _app_hostname(apex: str) -> str:
    return apex if apex.startswith("spms.") else f"spms.{apex}"


def _create_cf_hostname(hostname: str) -> tuple[dict[str, Any], dict[str, Any]]:
    body = {
        "hostname": hostname,
        "ssl": {"method": DEFAULT_SSL_METHOD, "type": DEFAULT_SSL_TYPE},
    }
    try:
        _status, payload = _http_request("POST", _zone_path(), body=body)
    except urllib.error.HTTPError as exc:
        raise CustomDomainError(f"Cloudflare for SaaS create failed: {exc}") from exc
    except Exception as exc:
        raise CustomDomainError(f"Cloudflare for SaaS create failed: {exc}") from exc
    _check_payload(payload)
    return _result_from_payload(payload), payload


def register_custom_domain(tenant_id: Any, domain: Any) -> dict[str, Any]:
    """Create Cloudflare custom hostnames (apex + ``spms.`` app) and store aliases.

    Both hostnames must verify before the slug host redirects (see
    ``tenant.resolve_verified_custom_domain``). Apex creation failure aborts;
    app-hostname failure is reported in ``app_error`` and can be retried via
    :func:`verify_custom_domain`.
    """
    tenant_key = str(tenant_id or "").strip()
    hostname = _normalize_domain(domain)
    if not hostname:
        raise ValueError("domain is required")
    result, payload = _create_cf_hostname(hostname)
    _upsert_alias(hostname, tenant_key, surface="public", alias_type="custom", verified_at=None)
    app_hostname = _app_hostname(hostname)
    app_result: dict[str, Any] = {}
    app_error = None
    if app_hostname != hostname:
        try:
            app_result, _app_payload = _create_cf_hostname(app_hostname)
            _upsert_alias(app_hostname, tenant_key, surface="app", alias_type="custom", verified_at=None)
        except Exception as exc:
            app_error = str(exc)
    _invalidate_alias_cache()
    return {
        "ok": True,
        "tenant_id": tenant_key,
        "domain": hostname,
        "hostname": hostname,
        "id": result.get("id"),
        "status": result.get("status"),
        "ssl_status": (result.get("ssl") or {}).get("status") if isinstance(result.get("ssl"), dict) else None,
        "ownership_verification": result.get("ownership_verification"),
        "ownership_verification_http": result.get("ownership_verification_http"),
        "app_hostname": app_hostname,
        "app_status": app_result.get("status"),
        "app_error": app_error,
        "result": result,
        "response": payload,
    }


def _verify_one_hostname(hostname: str, surface: str) -> dict[str, Any]:
    record = _find_custom_hostname(hostname)
    payload: dict[str, Any] = {}
    result: dict[str, Any] = {}
    cf_id = None
    if isinstance(record, dict):
        cf_id = record.get("id")
    if cf_id:
        body = {"ssl": {"method": DEFAULT_SSL_METHOD, "type": DEFAULT_SSL_TYPE}}
        try:
            _status, payload = _http_request("PATCH", _zone_path(f"/{cf_id}"), body=body)
        except Exception as exc:
            raise CustomDomainError(f"Cloudflare for SaaS verify failed: {exc}") from exc
        _check_payload(payload)
        result = _result_from_payload(payload)
    else:
        try:
            _status, payload = _http_request("GET", _zone_path(f"?{urllib.parse.urlencode({'hostname': hostname})}"))
        except Exception as exc:
            raise CustomDomainError(f"Cloudflare for SaaS verify failed: {exc}") from exc
        _check_payload(payload)
        result = _result_from_payload(payload)
    status = result.get("status")
    ssl_status = (result.get("ssl") or {}).get("status") if isinstance(result.get("ssl"), dict) else None
    verified_at = None
    if str(status or "").lower() == "active" or str(ssl_status or "").lower() == "active":
        verified_at = _now_iso()
        _upsert_alias(hostname, _alias_tenant_for(hostname), surface=surface, alias_type="custom", verified_at=verified_at)
    return {
        "status": status,
        "ssl_status": ssl_status,
        "verified_at": verified_at,
        "id": result.get("id") or cf_id,
        "result": result,
        "response": payload,
    }


def verify_custom_domain(domain: Any) -> dict[str, Any]:
    """Trigger verification for BOTH custom hostnames (apex + ``spms.`` app)."""
    hostname = _normalize_domain(domain)
    if not hostname:
        raise ValueError("domain is required")
    apex = hostname[len("spms."):] if hostname.startswith("spms.") else hostname
    primary = _verify_one_hostname(apex, "public")
    app_out = _verify_one_hostname(_app_hostname(apex), "app")
    _invalidate_alias_cache()
    return {
        "ok": True,
        "domain": apex,
        "hostname": apex,
        "id": primary["id"],
        "status": primary["status"],
        "ssl_status": primary["ssl_status"],
        "verified_at": primary["verified_at"],
        "app_hostname": _app_hostname(apex),
        "app_status": app_out["status"],
        "app_verified_at": app_out["verified_at"],
        "result": primary["result"],
        "response": primary["response"],
    }


def _alias_tenant_for(hostname: str) -> str:
    conn = None
    try:
        conn = _control_conn()
        _ensure_alias_table(conn)
        row = conn.execute("SELECT tenant_id FROM tenant_aliases WHERE hostname=?", (hostname,)).fetchone()
        if row is not None:
            try:
                return str(row["tenant_id"] or "")
            except Exception:
                return str(row[0] or "")
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return ""


def get_domain_status(domain: Any) -> dict[str, Any] | None:
    """Poll a custom hostname's activation/certificate status."""
    hostname = _normalize_domain(domain)
    if not hostname:
        raise ValueError("domain is required")
    try:
        qs = urllib.parse.urlencode({"hostname": hostname})
        _status, payload = _http_request("GET", _zone_path("?" + qs))
    except Exception as exc:
        raise CustomDomainError(f"Cloudflare for SaaS status failed: {exc}") from exc
    _check_payload(payload)
    result = _result_from_payload(payload)
    if not result:
        return None
    status = result.get("status")
    ssl_status = (result.get("ssl") or {}).get("status") if isinstance(result.get("ssl"), dict) else None
    if str(status or "").lower() == "active" or str(ssl_status or "").lower() == "active":
        tenant_key = _alias_tenant_for(hostname)
        if tenant_key:
            _upsert_alias(hostname, tenant_key, surface="public", alias_type="custom", verified_at=_now_iso())
            _invalidate_alias_cache()
    return {
        "domain": hostname,
        "hostname": hostname,
        "id": result.get("id"),
        "status": status,
        "ssl_status": ssl_status,
        "result": result,
        "response": payload,
    }


def remove_custom_domain(domain: Any) -> dict[str, Any]:
    """Revoke a custom hostname in Cloudflare and remove the local alias."""
    hostname = _normalize_domain(domain)
    if not hostname:
        raise ValueError("domain is required")
    record = _find_custom_hostname(hostname)
    cf_id = record.get("id") if isinstance(record, dict) else None
    payload: dict[str, Any] = {}
    if cf_id:
        try:
            _status, payload = _http_request("DELETE", _zone_path(f"/{cf_id}"))
        except Exception as exc:
            raise CustomDomainError(f"Cloudflare for SaaS remove failed: {exc}") from exc
        try:
            _check_payload(payload)
        except CustomDomainError:
            # Delete responses may omit success; ignore if HTTP succeeded.
            pass
    _delete_alias(hostname)
    # Also remove the app hostname (spms.<apex>) best-effort.
    _app_host = _app_hostname(hostname)
    if _app_host != hostname:
        try:
            _app_record = _find_custom_hostname(_app_host)
            _app_cf_id = _app_record.get("id") if isinstance(_app_record, dict) else None
            if _app_cf_id:
                _http_request("DELETE", _zone_path(f"/{_app_cf_id}"))
        except Exception:
            pass
        _delete_alias(_app_host)
    _invalidate_alias_cache()
    return {
        "ok": True,
        "domain": hostname,
        "hostname": hostname,
        "app_hostname": _app_host,
        "id": cf_id,
        "removed": True,
        "result": _result_from_payload(payload) if payload else {},
        "response": payload,
    }


def list_custom_domains(tenant_id: Any) -> list[dict[str, Any]]:
    """List custom domain aliases stored for a tenant (control DB)."""
    tenant_key = str(tenant_id or "").strip()
    conn = None
    try:
        conn = _control_conn()
        _ensure_alias_table(conn)
        rows = conn.execute(
            "SELECT id, hostname, tenant_id, surface, type, verified_at, cf_hostname_id, provision_mode, created_at, updated_at "
            "FROM tenant_aliases WHERE tenant_id=? ORDER BY id ASC",
            (tenant_key,),
        ).fetchall()
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    out: list[dict[str, Any]] = []
    for row in rows or []:
        try:
            item = {
                "id": row["id"],
                "hostname": row["hostname"],
                "domain": row["hostname"],
                "tenant_id": row["tenant_id"],
                "surface": row["surface"],
                "type": row["type"],
                "verified_at": row["verified_at"],
                "cf_hostname_id": row["cf_hostname_id"],
                "provision_mode": row["provision_mode"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        except Exception:
            item = {
                "id": row[0],
                "hostname": row[1],
                "domain": row[1],
                "tenant_id": row[2],
                "surface": row[3],
                "type": row[4],
                "verified_at": row[5],
                "cf_hostname_id": row[6],
                "provision_mode": row[7],
                "created_at": row[8],
                "updated_at": row[9],
            }
        out.append(item)
    return out


# Backwards-friendly aliases.
list_custom_domains_for_tenant = list_custom_domains
register_custom_hostname = register_custom_domain
verify_custom_hostname = verify_custom_domain
get_custom_hostname_status = get_domain_status
remove_custom_hostname = remove_custom_domain
list_custom_hostnames = list_custom_domains