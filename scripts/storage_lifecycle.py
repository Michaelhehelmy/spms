#!/usr/bin/env python3
"""Apply retention/lifecycle rules to the configured storage backend (R2/S3).

Object-lifecycle retention for SPMS artifacts. Defaults come from the
environment (all overridable with --expire prefix=days):

  exports/          PM_EXPORT_RETENTION_DAYS   (default 365)
  invoices/         PM_INVOICE_RETENTION_DAYS  (default 2555 = 7 years)
  support_reports/  PM_SUPPORT_RETENTION_DAYS  (default 180)
  backups/          PM_BACKUP_RETENTION_DAYS   (default 30)
  media/            PM_MEDIA_RETENTION_DAYS    (default 0 = keep forever)

The local filesystem backend does not manage lifecycle (operator's job);
the command reports that and exits 0. R2/S3 applies bucket lifecycle rules.

Examples:
  python scripts/storage_lifecycle.py --dry-run
  python scripts/storage_lifecycle.py
  python scripts/storage_lifecycle.py --expire exports/=90 --expire backups/=14
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for p in (str(SRC), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app_core import storage  # noqa: E402

_DEFAULT_PREFIX_DAYS = (
    ("exports/", "PM_EXPORT_RETENTION_DAYS", 365),
    ("invoices/", "PM_INVOICE_RETENTION_DAYS", 2555),
    ("support_reports/", "PM_SUPPORT_RETENTION_DAYS", 180),
    ("backups/", "PM_BACKUP_RETENTION_DAYS", 30),
    ("media/", "PM_MEDIA_RETENTION_DAYS", 0),
)


def _env_days(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)) or default)
    except Exception:
        return default


def default_rules() -> list[dict]:
    rules = []
    for prefix, env_name, default in _DEFAULT_PREFIX_DAYS:
        days = _env_days(env_name, default)
        if days > 0:
            rules.append(
                {
                    "id": f"spms-{prefix.strip('/') or 'root'}-expire-{days}d",
                    "prefix": prefix,
                    "expire_days": days,
                    "abort_incomplete_multipart_days": 7,
                }
            )
    return rules


def _parse_expire(value: str) -> dict:
    if "=" not in value:
        raise ValueError(f"--expire expects PREFIX=DAYS, got {value!r}")
    prefix, days = value.rsplit("=", 1)
    return {
        "id": f"spms-{prefix.strip('/') or 'root'}-expire-{int(days)}d",
        "prefix": prefix,
        "expire_days": int(days),
        "abort_incomplete_multipart_days": 7,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Apply storage lifecycle/retention rules for SPMS artifacts.")
    ap.add_argument("--expire", action="append", default=[], metavar="PREFIX=DAYS", help="override/add a rule")
    ap.add_argument("--dry-run", action="store_true", help="print the rules without applying them")
    args = ap.parse_args(argv)

    rules = default_rules()
    for raw in args.expire:
        rules.append(_parse_expire(raw))
    # De-dupe by prefix, last wins.
    by_prefix = {r["prefix"]: r for r in rules}
    rules = sorted(by_prefix.values(), key=lambda r: r["prefix"])

    backend = storage.get_storage()
    if args.dry_run:
        result = {"applied": False, "dry_run": True, "backend": type(backend).__name__, "rules": rules}
    else:
        apply = getattr(backend, "apply_lifecycle_policy", None)
        if not callable(apply):
            result = {"applied": False, "backend": type(backend).__name__, "reason": "unsupported_backend"}
        else:
            result = apply(rules)
            result["rules"] = rules
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
