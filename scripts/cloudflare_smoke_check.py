#!/usr/bin/env python3
"""Smoke check for SPMS behind Cloudflare/edge (single host and multi-tenant).

Checks are opt-in per target:
  --base-url            /health, /healthz, /readyz, /api/saas/status, /public
  --north-star-host     DNS resolves and the operator/platform host answers
  --tenant-host         DNS resolves, the app answers, and /public is reachable
  --base-domain         unknown-tenant probe: <random>.<base-domain> must 404
                        (or --unknown-tenant-host to pin the name)

Exits non-zero on failure. No secrets are printed; only hostnames and status
codes.
"""

from __future__ import annotations

import argparse
import http.client
import json
import socket
import ssl
import sys
import urllib.parse
import uuid


def _validated_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    if not parsed.netloc or parsed.hostname is None:
        raise ValueError("URL must include a host")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed")
    return parsed.geturl()


def _http_get(url: str, timeout: int) -> tuple[int, str]:
    """GET via stdlib http.client (no urllib; no scheme handling; no redirects).

    Caller must pre-validate `url`. `http.client` takes a host, not a URL, so
    file:/ftp:/custom schemes are impossible; no automatic redirect is followed.
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    is_https = parsed.scheme == "https"
    port = parsed.port or (443 if is_https else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = target + "?" + parsed.query
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.connect()
        if is_https:
            tls_context = ssl.create_default_context()
            tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
            conn.sock = tls_context.wrap_socket(conn.sock, server_hostname=host)
        conn.request("GET", target, headers={"Accept": "application/json", "User-Agent": "spms-smoke-check/1.0"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        return int(resp.status), body
    finally:
        conn.close()


def fetch_json(url: str, timeout: int = 10) -> tuple[int, dict | None, str]:
    try:
        safe_url = _validated_http_url(url)
    except ValueError as e:
        return 0, None, str(e)
    try:
        status, body = _http_get(safe_url, timeout)
    except Exception as e:
        return 0, None, str(e)
    if not (200 <= status < 300):
        return int(status), None, body
    try:
        parsed = json.loads(body) if body else None
    except Exception:
        parsed = None
    return int(status), parsed if isinstance(parsed, dict) else None, body


def fetch_status(url: str, timeout: int = 10) -> tuple[int, str]:
    """GET a URL and return (status, error). status 0 means transport failure."""
    try:
        safe_url = _validated_http_url(url)
    except ValueError as e:
        return 0, str(e)
    try:
        status, _body = _http_get(safe_url, timeout)
        return int(status), ""
    except Exception as e:
        return 0, str(e)


def resolve_host(host: str) -> tuple[list[str], str]:
    """Resolve a hostname; returns (addresses, error). Never raises."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    addrs: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in addrs:
            addrs.append(addr)
    return addrs, "" if addrs else "no addresses"


def _host_of(url: str) -> str:
    try:
        return urllib.parse.urlsplit(_validated_http_url(url)).hostname or ""
    except ValueError:
        return ""


def _url(host: str, path: str, scheme: str = "https") -> str:
    return f"{scheme}://{host}{path}"


def _report(name: str, ok: bool, detail: str) -> bool:
    print(f"{name}: {detail} ok={str(ok).lower()}")
    return ok


def _reachable(status: int) -> bool:
    # Any app/edge answer proves DNS + tunnel + origin are wired; 5xx and
    # transport failures do not.
    return status in (200, 301, 302, 303, 307, 308, 401, 403)


def _protected(status: int) -> bool:
    return status in (302, 303, 307, 401, 403)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="", help="Base URL, e.g. https://app.spmsos.com")
    ap.add_argument("--north-star-host", default="", help="Canonical platform host, e.g. app.spmsos.com")
    ap.add_argument("--tenant-host", default="", help="Known tenant host, e.g. acacia.spmsos.com")
    ap.add_argument("--unknown-tenant-host", default="", help="Host expected to 404 (default: random under --base-domain)")
    ap.add_argument("--base-domain", default="", help="Tenant base domain for the unknown-tenant probe, e.g. spmsos.com")
    ap.add_argument("--timeout", type=int, default=10)
    ap.add_argument("--expect-cloudflare", action="store_true", help="Require /api/saas/status to include cloudflare diagnostics")
    ap.add_argument("--allow-access-challenge", action="store_true", help="Treat 302/403 (Cloudflare Access login) as reachable for tenant/public checks")
    args = ap.parse_args()

    failed = False
    base = args.base_url.rstrip("/")

    if base:
        checks = [
            ("health", f"{base}/health"),
            ("healthz", f"{base}/healthz"),
            ("readyz", f"{base}/readyz"),
            ("saas_status", f"{base}/api/saas/status"),
        ]
        for name, url in checks:
            status, data, _body = fetch_json(url, timeout=args.timeout)
            ok = 200 <= status < 300
            if name == "saas_status":
                if status in (401, 403):
                    # Diagnostics endpoint is behind Access/app unlock in
                    # hardened deployments; without a service token the smoke
                    # check can only prove it is reachable and protected.
                    ok = True
                elif ok and args.expect_cloudflare:
                    ok = isinstance(data, dict) and isinstance(data.get("cloudflare"), dict)
            failed |= not _report(name, ok, f"status={status}")
        status, err = fetch_status(f"{base}/public", timeout=args.timeout)
        ok = status == 200 or (args.allow_access_challenge and _protected(status))
        failed |= not _report("public", ok, f"url={base}/public status={status}{' error=' + err if err else ''}")

    if args.north_star_host:
        addrs, err = resolve_host(args.north_star_host)
        resolved = bool(addrs)
        failed |= not _report(
            "north_star_dns",
            resolved,
            f"host={args.north_star_host} addresses={','.join(addrs[:3]) if addrs else '-'}{' error=' + err if err else ''}",
        )
        if resolved:
            status, err = fetch_status(_url(args.north_star_host, "/healthz"), timeout=args.timeout)
            ok = _reachable(status) or (args.allow_access_challenge and _protected(status))
            failed |= not _report(
                "north_star_http",
                ok,
                f"host={args.north_star_host} status={status}{' error=' + err if err else ''}",
            )

    if args.tenant_host:
        addrs, err = resolve_host(args.tenant_host)
        resolved = bool(addrs)
        failed |= not _report(
            "tenant_dns",
            resolved,
            f"host={args.tenant_host} addresses={','.join(addrs[:3]) if addrs else '-'}{' error=' + err if err else ''}",
        )
        if resolved:
            status, err = fetch_status(_url(args.tenant_host, "/health"), timeout=args.timeout)
            ok = status == 200 or (args.allow_access_challenge and _protected(status))
            if not ok and _protected(status):
                print(f"  note: {args.tenant_host} is edge-protected (Access); pass --allow-access-challenge to accept")
            failed |= not _report(
                "tenant_http",
                ok,
                f"host={args.tenant_host} status={status}{' error=' + err if err else ''}",
            )
            status, err = fetch_status(_url(args.tenant_host, "/public"), timeout=args.timeout)
            ok = status == 200 or (args.allow_access_challenge and _protected(status))
            failed |= not _report(
                "tenant_public",
                ok,
                f"url={_url(args.tenant_host, '/public')} status={status}{' error=' + err if err else ''}",
            )

    unknown_host = args.unknown_tenant_host
    if not unknown_host and args.base_domain:
        unknown_host = f"spms-smoke-{uuid.uuid4().hex[:8]}.{args.base_domain}"
    if unknown_host:
        addrs, err = resolve_host(unknown_host)
        resolved = bool(addrs)
        failed |= not _report(
            "unknown_tenant_dns",
            resolved,
            f"host={unknown_host} addresses={','.join(addrs[:3]) if addrs else '-'}{' error=' + err if err else ''}",
        )
        if resolved:
            status, err = fetch_status(_url(unknown_host, "/health"), timeout=args.timeout)
            # 404 = the app rejects unknown tenants. A 302/403 means Access
            # intercepted first (still not served, but the app-level 404 is not
            # proven); only accepted with --allow-access-challenge.
            ok = status == 404 or (args.allow_access_challenge and _protected(status))
            failed |= not _report(
                "unknown_tenant_404",
                ok,
                f"host={unknown_host} status={status}{' error=' + err if err else ''}",
            )

    if not any([base, args.north_star_host, args.tenant_host, unknown_host]):
        print("nothing to check: pass --base-url, --north-star-host, --tenant-host or --base-domain", file=sys.stderr)
        return 2

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
