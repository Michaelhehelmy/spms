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


def main(argv: list[str] | None = None) -> int:
    args = _apply_data_dir(list(sys.argv[1:] if argv is None else argv))
    parser = argparse.ArgumentParser(description="Approve/reject pending tenant registrations")
    parser.add_argument("slug", nargs="?", help="Tenant slug to approve/reject")
    parser.add_argument("--list", action="store_true", help="List registrations (default: pending)")
    parser.add_argument("--status", default="pending", help="Status filter for --list (default: pending)")
    parser.add_argument("--approve", action="store_true", help="Approve + provision (default action)")
    parser.add_argument("--reject", action="store_true", help="Reject the registration")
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
        print(
            json.dumps(
                {
                    "ok": True,
                    "action": "approved",
                    "tenant": row,
                    "hostname": f"{row['tenant_key']}.{tenant.tenant_base_domain()}",
                }
            )
        )
        return 0
    except LookupError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
