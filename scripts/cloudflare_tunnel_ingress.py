#!/usr/bin/env python3
"""Ensure tunnel ingress rules exist for tenant custom hostnames (host-side).

Reads active tenant hostnames from the control registry (metadata
"hostnames") plus SPMS_TENANT_HOST_ALIASES env aliases and any --hostname
values, then inserts missing ingress rules into the local cloudflared
config (before the catch-all 404 rule). Idempotent; backs up the config
(timestamped .bak- file next to it) before writing when --apply is given.
Without --apply it is a dry run (prints what would change, writes nothing).

DNS itself is NOT created here: for zones in the same Cloudflare account use
`cloudflared tunnel route dns <tunnel> <hostname>`; for tenant-owned zones in
other accounts use Cloudflare for SaaS custom hostnames (see
docs/SPMSOS_CLOUD_OPS.md). After applying, restart cloudflared:
  sudo systemctl restart cloudflared.service

Prints exactly one JSON object; never prints secrets.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_HOSTNAME_LINE_RE = re.compile(r'(?m)^\s*-\s*hostname:\s*"?([^"\s]+)"?\s*$')
_CATCHALL = "  - service: http_status:404"


def ensure_ingress(text: str, hostnames: list[str], service_url: str) -> tuple[str, list[str]]:
    """Insert missing ingress rules before the catch-all. Returns (text, added)."""
    existing = {m.group(1).strip().lower() for m in _HOSTNAME_LINE_RE.finditer(text)}
    added: list[str] = []
    rules = ""
    for host in hostnames:
        h = str(host or "").strip().lower()
        if not h or h in existing:
            continue
        rules += f'  - hostname: "{h}"\n    service: {service_url}\n'
        added.append(h)
        existing.add(h)
    if not rules:
        return text, []
    if _CATCHALL in text:
        return text.replace(_CATCHALL, rules + _CATCHALL, 1), added
    return text.rstrip("\n") + "\n" + rules, added


def _apply_data_dir(argv: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--data-dir" and i + 1 < len(argv):
            os.environ["PM_DATA_DIR"] = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--data-dir="):
            os.environ["PM_DATA_DIR"] = arg.split("=", 1)[1]
            i += 1
            continue
        out.append(arg)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    args_in = _apply_data_dir(list(sys.argv[1:] if argv is None else argv))
    ap = argparse.ArgumentParser(description="Sync cloudflared ingress rules for tenant custom hostnames")
    ap.add_argument("--config", default="/etc/cloudflared/config.yml", help="cloudflared config path")
    ap.add_argument("--service-url", default="http://127.0.0.1:8000", help="Local origin URL for new rules")
    ap.add_argument("--hostname", dest="hostnames", action="append", default=None, help="Extra hostname (repeatable)")
    ap.add_argument("--data-dir", default=None, help="DATA_DIR root (default: PM_DATA_DIR / app default)")
    ap.add_argument("--apply", action="store_true", help="Write changes (default: dry run)")
    ns = ap.parse_args(args_in)

    from app_core import tenant

    config_path = Path(ns.config)
    if not config_path.is_file():
        print(json.dumps({"ok": False, "error": f"config not found: {config_path}"}))
        return 2
    text = config_path.read_text(encoding="utf-8")
    hosts = sorted(set(tenant.tenant_alias_map().keys()) | set(ns.hostnames or []))
    new_text, added = ensure_ingress(text, hosts, str(ns.service_url))
    if ns.apply and added:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = config_path.with_name(config_path.name + f".bak-{stamp}")
        backup.write_text(text, encoding="utf-8")
        config_path.write_text(new_text, encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": True,
                "config": str(config_path),
                "hosts": hosts,
                "added": added,
                "dry_run": not ns.apply,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
