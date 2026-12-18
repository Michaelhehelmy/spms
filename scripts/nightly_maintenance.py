#!/usr/bin/env python3
"""Nightly maintenance runner for SPMS (usage reconciliation + verified backup).

Enqueues the built-in maintenance jobs (idempotent per day), runs one worker
pass, and prints a JSON summary. Safe to invoke from cron/systemd timers or by
hand; repeated runs on the same day do no duplicate work.

Examples:
  python3 scripts/nightly_maintenance.py
  python3 scripts/nightly_maintenance.py --backup-to /path/to/backup.db
  python3 scripts/nightly_maintenance.py --json

See docs/BACKUP_RESTORE.md for cron/systemd timer examples.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for p in (str(SRC), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app_core import db, jobs, paths  # noqa: E402


def run_nightly(*, backup_to: str | None = None, day: str | None = None) -> dict:
    paths.ensure_data_dirs()
    db.migrate()
    queue = jobs.SQLiteJobQueue()
    enqueued = jobs.enqueue_nightly_maintenance(queue, day=day, backup_to=backup_to)
    stats = jobs.run_job_worker(
        queue,
        jobs.default_job_handlers(),
        max_jobs=len(enqueued),
        stop_when_idle=True,
        lease_seconds=600,
    )
    return {
        "ok": not stats.get("failed"),
        "enqueued": [{"id": j.id, "type": j.type} for j in enqueued],
        "worker": stats,
        "data_dir": str(paths.DATA_DIR),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SPMS nightly maintenance (reconcile + backup)")
    parser.add_argument("--backup-to", default=None, help="explicit backup path (default: app data dir)")
    parser.add_argument("--day", default=None, help="idempotency day key (default: UTC today)")
    parser.add_argument("--json", action="store_true", help="print JSON summary (default)")
    args = parser.parse_args(argv)
    result = run_nightly(backup_to=args.backup_to, day=args.day)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
