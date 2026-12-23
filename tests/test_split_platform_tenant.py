"""split_platform_tenant.py: subprocess CLI tests over a tmp DATA_DIR (no servers touched)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPT = ROOT / "scripts" / "split_platform_tenant.py"
TENANT_KEY = "acacia-camp"
BUSINESS_TABLES = ("rooms", "guests", "reservations", "payments")

BOOTSTRAP = """
from app_core import db, services, tenant

services.init_db()
conn = db.connect()
conn.execute("INSERT INTO rooms (room_number, room_type, base_price) VALUES ('TEST-101', 'Tent', 50)")
room_id = conn.execute("SELECT id FROM rooms WHERE room_number='TEST-101'").fetchone()[0]
conn.execute("INSERT INTO guests (canonical_name, phone) VALUES ('Ada Guest', '123')")
guest_id = conn.execute("SELECT id FROM guests WHERE canonical_name='Ada Guest'").fetchone()[0]
conn.execute(
    "INSERT INTO reservations (guest_id, guest_name, room_id, agreed_nightly_rate, check_in_date, check_out_date) "
    "VALUES (?, 'Ada Guest', ?, 50, '2026-01-01', '2026-01-03')",
    (guest_id, room_id),
)
res_id = conn.execute("SELECT id FROM reservations WHERE guest_id=?", (guest_id,)).fetchone()[0]
conn.execute("INSERT INTO payments (reservation_id, amount, method) VALUES (?, 50, 'Cash')", (res_id,))
conn.execute(
    "INSERT INTO saas_usage_counters (tenant_key, resource, count_value) "
    "VALUES ('local-default', 'assistant_requests', 3)"
)
conn.commit()
tenant.ensure_default_tenant()
print('bootstrapped')
"""


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    src = str(SRC)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    env["PM_WEB_SECRET_KEY"] = "test-secret"
    env.pop("SPMS_TENANT_ID", None)
    return env


def _bootstrap(data_dir: Path) -> None:
    """Create the root DB with schema, business rows and a registry row."""
    code = f"SRC = {str(SRC)!r}\n" + BOOTSTRAP
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=_env(data_dir),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _run(data_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(ROOT),
        env=_env(data_dir),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _payload(result: subprocess.CompletedProcess) -> dict:
    lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
    assert lines, f"no stdout JSON (stderr={result.stderr!r})"
    return json.loads(lines[-1])


def _counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        ]
        return {t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in tables}
    finally:
        conn.close()


def _verify_password(data_dir: Path, password: str) -> subprocess.CompletedProcess:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from app_core import services\n"
        f"raise SystemExit(0 if services.verify_password({password!r}) else 1)\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=_env(data_dir),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_dry_run_plans_without_changes(tmp_path):
    data_dir = tmp_path / "data"
    _bootstrap(data_dir)
    root_db = data_dir / "property_manager.db"
    before = _counts(root_db)

    result = _run(data_dir, "--tenant-key", TENANT_KEY, "--name", "Acacia Camp")

    assert result.returncode == 0, result.stderr
    payload = _payload(result)
    assert payload["ok"] is True
    assert payload["mode"] == "dry-run"
    assert payload["tenant_key"] == TENANT_KEY
    assert payload["planned_actions"]
    assert any("backup" in action for action in payload["planned_actions"])
    assert payload["planned"]["platform_tables"] == ["saas_tenants", "saas_usage_counters"]
    # No tenant DB, no backup/archive, root DB unchanged.
    assert not (data_dir / "tenants" / TENANT_KEY / "property_manager.db").exists()
    assert _counts(root_db) == before
    assert not list(data_dir.glob("property_manager.pre-split-*.db"))


def test_refuses_when_tenant_db_already_has_data(tmp_path):
    data_dir = tmp_path / "data"
    _bootstrap(data_dir)
    tenant_dir = data_dir / "tenants" / TENANT_KEY
    tenant_dir.mkdir(parents=True)
    conn = sqlite3.connect(str(tenant_dir / "property_manager.db"))
    try:
        conn.execute("CREATE TABLE guests (id INTEGER PRIMARY KEY, canonical_name TEXT)")
        conn.execute("INSERT INTO guests (canonical_name) VALUES ('Existing Guest')")
        conn.commit()
    finally:
        conn.close()

    result = _run(data_dir, "--tenant-key", TENANT_KEY)

    assert result.returncode == 2
    payload = _payload(result)
    assert payload["ok"] is False
    assert payload["refused"] is True
    assert "already exists" in payload["error"]


def test_refuses_when_root_db_is_locked(tmp_path):
    data_dir = tmp_path / "data"
    _bootstrap(data_dir)
    conn = sqlite3.connect(str(data_dir / "property_manager.db"), timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        result = _run(data_dir, "--tenant-key", TENANT_KEY)
    finally:
        conn.rollback()
        conn.close()

    assert result.returncode == 2
    payload = _payload(result)
    assert payload["ok"] is False
    assert payload["refused"] is True
    assert "spms-web" in payload["error"]


def test_confirm_splits_platform_and_tenant(tmp_path):
    data_dir = tmp_path / "data"
    _bootstrap(data_dir)
    root_db = data_dir / "property_manager.db"
    exports = data_dir / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (exports / "invoice-note.txt").write_text("exported artifact", encoding="utf-8")
    invoices = data_dir / "invoices"
    invoices.mkdir(parents=True, exist_ok=True)
    (invoices / "INV-1.txt").write_text("invoice", encoding="utf-8")
    source = _counts(root_db)
    password = "PlatformPass123!"

    result = _run(
        data_dir,
        "--tenant-key",
        TENANT_KEY,
        "--name",
        "Acacia Camp",
        "--plan",
        "starter",
        "--hostnames",
        "booking.example.com",
        "--platform-password",
        password,
        "--confirm",
    )

    assert result.returncode == 0, result.stderr
    payload = _payload(result)
    assert payload["ok"] is True
    assert payload["mode"] == "confirm"
    assert payload["tenant_row_counts_match"] is True
    assert payload["platform_password_verified"] is True
    assert "platform_password_generated" not in payload  # provided password is never echoed

    # The tenant DB holds the business rows and the copied artifacts.
    tenant_dir = data_dir / "tenants" / TENANT_KEY
    tenant_db = tenant_dir / "property_manager.db"
    assert tenant_db.is_file()
    tenant_counts = _counts(tenant_db)
    for table in BUSINESS_TABLES:
        assert tenant_counts[table] == source[table], table
    assert (tenant_dir / "exports" / "invoice-note.txt").is_file()
    assert (tenant_dir / "invoices" / "INV-1.txt").is_file()

    # The platform DB is clean: registry/usage copied, no business rows.
    platform = _counts(root_db)
    for table in ("guests", "reservations", "payments"):
        assert platform[table] == 0, table
    assert platform["saas_tenants"] >= 1
    assert platform["saas_usage_counters"] >= 1

    # Pre-split archive + verified backup exist and were not deleted.
    archives = [p for p in data_dir.glob("property_manager.pre-split-*.db") if "pre-split-backup-" not in p.name]
    backups = list(data_dir.glob("property_manager.pre-split-backup-*.db"))
    assert len(archives) == 1
    assert len(backups) == 1

    # Registry: platform row kept, tenant row registered with its hostnames.
    conn = sqlite3.connect(str(root_db))
    try:
        keys = {r[0] for r in conn.execute("SELECT tenant_key FROM saas_tenants")}
        meta = conn.execute("SELECT metadata_json FROM saas_tenants WHERE tenant_key=?", (TENANT_KEY,)).fetchone()
    finally:
        conn.close()
    assert TENANT_KEY in keys
    assert "local-default" in keys
    assert json.loads(meta[0])["hostnames"] == ["booking.example.com"]

    # The platform super password verifies against the new platform DB.
    verify = _verify_password(data_dir, password)
    assert verify.returncode == 0, verify.stderr
