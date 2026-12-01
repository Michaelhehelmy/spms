#!/usr/bin/env python3
"""Demo seed/reset helper. Safe by default: requires SPMS_MODE=demo."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from app_core import demo  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description="Reset demo DB from seed (demo mode only)")
    p.add_argument("--seed", help="Path to seed sqlite DB")
    p.add_argument("--force", action="store_true", help="Confirm reset")
    args = p.parse_args()
    if os.getenv("SPMS_MODE", "local").lower() != "demo":
        print("Refusing: SPMS_MODE must be 'demo'", file=sys.stderr)
        return 2
    if not args.force:
        print("Refusing: pass --force to confirm demo reset", file=sys.stderr)
        return 2
    res = demo.reset_demo_db(seed_db_path=args.seed)
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
