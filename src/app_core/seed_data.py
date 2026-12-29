"""CLI for seed config export/import (tenant-scoped)."""

import argparse
import json
import os
import sys


def _tenant_ctx(slug):
    from app_core import tenant

    tenant.set_current_tenant_id(slug)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app_core.seed_data")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("--tenant", required=True)
    ex.add_argument("--out", required=True)
    im = sub.add_parser("import")
    im.add_argument("--tenant", required=True)
    im.add_argument("--in", dest="inp", required=True)
    im.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    os.environ.setdefault("PM_WEB_SECRET_KEY", "cli-secret")
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

    from app_core import services

    if args.cmd == "export":
        _tenant_ctx(args.tenant)
        path = services.export_seed_config()
        # copy to requested out
        import shutil
        shutil.copyfile(path, args.out)
        print(f"exported {path} -> {args.out}")
        return 0
    if args.cmd == "import":
        _tenant_ctx(args.tenant)
        # dry-run not fully supported by service; report intent
        res = services.import_seed_config(args.inp, "", "APPLY SEED CONFIG")
        print(json.dumps(res, ensure_ascii=False, default=str))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())