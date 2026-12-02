import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def _make_temp_sqlite_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE rooms (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                tenant_id TEXT DEFAULT 'local-default'
            );
            CREATE TABLE guests (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY,
                action TEXT NOT NULL,
                tenant_id TEXT
            );
            """
        )
        conn.execute("INSERT INTO rooms(id, name, tenant_id) VALUES (1, 'Room A', 'local-default')")
        conn.execute("INSERT INTO rooms(id, name, tenant_id) VALUES (2, 'Room B', 'tenant-2')")
        conn.execute("INSERT INTO guests(id, name) VALUES (1, 'Alice')")
        conn.execute("INSERT INTO audit_log(id, action, tenant_id) VALUES (1, 'create', 'local-default')")
        conn.execute("INSERT INTO audit_log(id, action, tenant_id) VALUES (2, 'update', NULL)")
        conn.commit()
    finally:
        conn.close()


def test_migrate_sqlite_to_postgres_dry_run_report_structure(tmp_path):
    db_path = tmp_path / "test_property_manager.db"
    _make_temp_sqlite_db(db_path)

    repo_root = Path(__file__).resolve().parents[1]
    script = repo_root / "scripts" / "migrate_sqlite_to_postgres.py"
    env = os.environ.copy()
    src_path = str(repo_root / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_path + (os.pathsep + existing_pp if existing_pp else "")

    proc = subprocess.run(
        [sys.executable, str(script), "--sqlite", str(db_path), "--json"],
        cwd=str(repo_root),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0, f"script failed: rc={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    report = json.loads(proc.stdout)

    # Top-level structure
    assert report["ok"] is True
    assert report["mode"] == "dry-run"
    assert isinstance(report.get("source"), dict)
    assert isinstance(report.get("summary"), dict)
    assert isinstance(report.get("tenant_readiness"), dict)
    assert isinstance(report.get("tables"), list)
    assert isinstance(report.get("warnings"), list)
    assert isinstance(report.get("target"), dict)

    # Source validation/readiness
    source = report["source"]
    assert source["type"] == "sqlite"
    assert source["path"] == str(db_path.resolve())
    assert source["exists"] is True
    assert source["readable"] is True
    assert source["is_file"] is True

    # Summary/counts/checksums
    summary = report["summary"]
    assert summary["table_count"] == 3
    assert summary["total_rows"] == 5
    assert summary["checksums_included"] is True

    tables_by_name = {t["name"]: t for t in report["tables"]}
    assert set(tables_by_name.keys()) == {"rooms", "guests", "audit_log"}
    for name, t in tables_by_name.items():
        assert t["name"] == name
        assert isinstance(t["row_count"], int)
        assert isinstance(t.get("columns"), list)
        assert "sql" in t
        checksum = t.get("checksum")
        assert isinstance(checksum, dict)
        assert checksum.get("algorithm") == "sha256"
        assert isinstance(checksum.get("value"), str)
        assert len(checksum["value"]) == 64
        assert checksum.get("rows_hashed") == t["row_count"]

    assert tables_by_name["rooms"]["row_count"] == 2
    assert tables_by_name["guests"]["row_count"] == 1
    assert tables_by_name["audit_log"]["row_count"] == 2

    # Tenant/schema readiness report
    tr = report["tenant_readiness"]
    assert tr["tables_checked"] == 3
    assert tr["tables_with_tenant_id"] == 2
    assert tr["tables_missing_tenant_id"] == 1
    assert tr["tables_with_null_tenant_id"] == 1
    assert tr["ready"] is False

    tr_by_table = {t["table"]: t for t in tr.get("tables", [])}
    assert tr_by_table["rooms"]["has_tenant_id"] is True
    assert tr_by_table["rooms"]["null_tenant_id_rows"] == 0
    assert tr_by_table["guests"]["has_tenant_id"] is False
    assert tr_by_table["guests"]["status"] == "missing_tenant_id"
    assert tr_by_table["audit_log"]["has_tenant_id"] is True
    assert tr_by_table["audit_log"]["null_tenant_id_rows"] == 1
    assert tr_by_table["audit_log"]["status"] == "has_null_tenant_id"

    # Safety/target
    target = report["target"]
    assert target["type"] == "postgres"
    assert target["execute_requested"] is False
    assert target["write_performed"] is False
    assert any("Dry-run only" in w for w in report["warnings"])
