#!/usr/bin/env python3
"""Approve or reject pending cloud tenant registrations (operator CLI).

Usage:
  python scripts/approve_tenant.py --list [--status pending]
  python scripts/approve_tenant.py <slug> --approve
  python scripts/approve_tenant.py <slug> --reject

Approval provisions the tenant data file (see tenant.provision_tenant_data)
and activates the registry row. Prints exactly one JSON line (no secrets).
Set PM_DATA_DIR (or --data-dir) to the control instance's data dir.
"""

from __future__ import annotations

import argparse
import json
import os
import sys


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


def _sync_access(env_file: str) -> dict:
    """Best-effort Cloudflare Access sync after approval (never fails the approval)."""
    token = str(os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CF_API_TOKEN") or "").strip()
    account_id = str(os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    zone_id = str(os.environ.get("CLOUDFLARE_ZONE_ID") or "").strip()
    if not token or not account_id or not zone_id:
        return {"skipped": "CLOUDFLARE_API_TOKEN/CLOUDFLARE_ACCOUNT_ID/CLOUDFLARE_ZONE_ID not set"}
    try:
        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "cloudflare_access_sync", Path(__file__).with_name("cloudflare_access_sync.py")
        )
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        api = mod._urllib_api(token)
        plan = mod.sync_access(
            api, account_id=account_id, zone_id=zone_id, tenants=mod.active_tenants(), apply=True
        )
        restart = False
        if plan.get("aud"):
            st, org = api("GET", f"/accounts/{account_id}/access/organizations")
            updates = {
                "SPMS_CF_ACCESS_ENABLED": "1",
                "SPMS_CF_ACCESS_JWT_VERIFY": "1",
                "SPMS_CF_ACCESS_AUD": str(plan["aud"]),
            }
            if st == 200 and isinstance(org.get("result"), dict) and org["result"].get("auth_domain"):
                updates["SPMS_CF_ACCESS_TEAM_DOMAIN"] = str(org["result"]["auth_domain"])
            restart = mod.update_env_file(Path(env_file), updates)
        return {**plan, "restart_required": restart}
    except Exception as e:  # best-effort: approval already succeeded
        return {"error": f"{type(e).__name__}: {e}"}


def main(argv: list[str] | None = None) -> int:
    args = _apply_data_dir(list(sys.argv[1:] if argv is None else argv))
    parser = argparse.ArgumentParser(description="Approve/reject pending tenant registrations")
    parser.add_argument("slug", nargs="?", help="Tenant slug to approve/reject")
    parser.add_argument("--list", action="store_true", help="List registrations (default: pending)")
    parser.add_argument("--status", default="pending", help="Status filter for --list (default: pending)")
    parser.add_argument("--approve", action="store_true", help="Approve + provision (default action)")
    parser.add_argument("--reject", action="store_true", help="Reject the registration")
    parser.add_argument(
        "--sync-access",
        action="store_true",
        help="After approval, sync Cloudflare Access groups/wildcard app + instance env (needs CLOUDFLARE_* env)",
    )
    parser.add_argument("--env-file", default="/etc/spms/spms.env", help="Instance env file for access sync")
    ns = parser.parse_args(args)

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
    from app_core import tenant

    try:
        if ns.list:
            rows = tenant.list_tenants(status=ns.status)
            print(json.dumps({"ok": True, "tenants": rows, "count": len(rows)}))
            return 0
        if not ns.slug:
            print(json.dumps({"ok": False, "error": "slug is required (or use --list)"}))
            return 2
        if ns.reject:
            row = tenant.reject_tenant_registration(ns.slug)
            print(json.dumps({"ok": True, "action": "rejected", "tenant": row}))
            return 0
        row = tenant.approve_tenant_registration(ns.slug)
        payload: dict = {
            "ok": True,
            "action": "approved",
            "tenant": row,
            "hostname": f"{row['tenant_key']}.{tenant.tenant_base_domain()}",
        }
        if ns.sync_access:
            payload["access_sync"] = _sync_access(ns.env_file)
        print(json.dumps(payload))
        return 0
    except LookupError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
