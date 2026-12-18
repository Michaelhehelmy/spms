#!/usr/bin/env python3
"""Simple smoke check for SPMS behind Cloudflare/edge.

Checks health/readiness and optional SaaS status endpoint. Exits non-zero on failure.
No secrets are printed.
"""

from __future__ import annotations

import argparse
import http.client
import json
import ssl
import sys
import urllib.parse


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True, help="Base URL, e.g. https://spms.example.com")
    ap.add_argument("--timeout", type=int, default=10)
    ap.add_argument("--expect-cloudflare", action="store_true", help="Require /api/saas/status to include cloudflare diagnostics")
    args = ap.parse_args()

    base = args.base_url.rstrip("/")
    checks = [
        ("health", f"{base}/health"),
        ("healthz", f"{base}/healthz"),
        ("readyz", f"{base}/readyz"),
        ("saas_status", f"{base}/api/saas/status"),
    ]
    failed = False
    for name, url in checks:
        status, data, _body = fetch_json(url, timeout=args.timeout)
        ok = 200 <= status < 300
        # readyz may return 503 when not ready - treat as failure for smoke
        if name == "saas_status":
            if status in (401, 403):
                # Diagnostics endpoint is behind Access/app unlock in hardened
                # deployments; without a service token the smoke check can only
                # prove it is reachable and protected.
                ok = True
            elif ok and args.expect_cloudflare:
                ok = isinstance(data, dict) and isinstance(data.get("cloudflare"), dict)
        print(f"{name}: status={status} ok={ok}")
        if not ok:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())