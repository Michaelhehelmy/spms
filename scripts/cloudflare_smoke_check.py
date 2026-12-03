#!/usr/bin/env python3
"""Simple smoke check for SPMS behind Cloudflare/edge.

Checks health/readiness and optional SaaS status endpoint. Exits non-zero on failure.
No secrets are printed.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request


def _validated_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("unsupported URL scheme")
    if not parsed.netloc or parsed.hostname is None:
        raise ValueError("URL must include a host")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed")
    return parsed.geturl()


def fetch_json(url: str, timeout: int = 10) -> tuple[int, dict | None, str]:
    try:
        safe_url = _validated_http_url(url)
    except ValueError as e:
        return 0, None, str(e)
    req = urllib.request.Request(safe_url, headers={"Accept": "application/json", "User-Agent": "spms-smoke-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosemgrep - http(s) scheme/netloc validated above
            body = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
        return int(getattr(e, "code", 0) or 0), None, body
    except Exception as e:
        return 0, None, str(e)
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
        if name == "saas_status" and ok and args.expect_cloudflare:
            ok = isinstance(data, dict) and isinstance(data.get("cloudflare"), dict)
        print(f"{name}: status={status} ok={ok}")
        if not ok:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())