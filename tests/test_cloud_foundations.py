"""C1 cloud prep scaffold tests (additive, no behavior change).

Covers:
- no external payment/billing webhook scaffolding
- R2 storage backend stub + config selection
- SQLite->Postgres migration CLI dry-run safety/reporting
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app_core import db, storage
from app_core.storage import LocalFSStorage, R2StorageBackend, get_storage, reset_storage_for_tests


# ── Storage ──────────────────────────────────────────────────────────────


def test_get_storage_default_is_local(clean_db, monkeypatch):
    reset_storage_for_tests()
    monkeypatch.delenv(storage.STORAGE_BACKEND_ENV, raising=False)
    st = get_storage(refresh=True)
    assert isinstance(st, LocalFSStorage)
    # basic local behavior unchanged
    ref = st.put_bytes("cloud-foundations/test.txt", b"hello")
    assert Path(ref).exists()
    assert st.get_bytes("cloud-foundations/test.txt") == b"hello"
    reset_storage_for_tests()


def test_get_storage_selects_r2_stub_and_requires_config(monkeypatch):
    reset_storage_for_tests()
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "r2")
    for k in (storage.R2_BUCKET_ENV, storage.R2_ENDPOINT_ENV, storage.R2_ACCESS_KEY_ENV, storage.R2_SECRET_KEY_ENV):
        monkeypatch.delenv(k, raising=False)

    with pytest.raises(RuntimeError) as ei:
        get_storage(refresh=True)
    msg = str(ei.value)
    assert "R2 storage backend selected but not configured" in msg
    for k in (storage.R2_BUCKET_ENV, storage.R2_ENDPOINT_ENV, storage.R2_ACCESS_KEY_ENV, storage.R2_SECRET_KEY_ENV):
        assert k in msg

    # With config present, backend instantiates; operations require optional boto3.
    monkeypatch.setenv(storage.R2_BUCKET_ENV, "bucket")
    monkeypatch.setenv(storage.R2_ENDPOINT_ENV, "https://example.r2.cloudflarestorage.com")
    monkeypatch.setenv(storage.R2_ACCESS_KEY_ENV, "ak")
    monkeypatch.setenv(storage.R2_SECRET_KEY_ENV, "sk")
    reset_storage_for_tests()
    st = get_storage(refresh=True)
    assert isinstance(st, R2StorageBackend)
    with pytest.raises(RuntimeError) as ei2:
        st.put_bytes("x.txt", b"x")
    msg2 = str(ei2.value)
    assert ("boto3" in msg2.lower()) or ("optional dependency" in msg2.lower()) or ("scaffold" in msg2.lower())
    reset_storage_for_tests()
    monkeypatch.delenv(storage.STORAGE_BACKEND_ENV, raising=False)


def test_r2_backend_not_active_unless_configured(monkeypatch):
    reset_storage_for_tests()
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "local")
    st = get_storage(refresh=True)
    assert isinstance(st, LocalFSStorage)
    assert not isinstance(st, R2StorageBackend)
    reset_storage_for_tests()


# ── SQLite -> Postgres migration CLI (dry-run) ───────────────────────────


def test_migrate_sqlite_to_postgres_dry_run_report(clean_db, tmp_path):
    # clean_db provides an initialized SQLite DB at db.DB_PATH
    script = Path(__file__).resolve().parents[1] / "scripts" / "migrate_sqlite_to_postgres.py"
    assert script.exists()
    out = tmp_path / "report.json"
    cmd = [sys.executable, str(script), "--sqlite", str(db.DB_PATH), "--json", "--out", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["mode"] == "dry-run"
    assert report["target"]["write_performed"] is False
    assert report["target"]["execute_requested"] is False
    assert report["summary"]["table_count"] > 0
    assert report["summary"]["total_rows"] >= 0
    assert report["summary"]["checksums_included"] is True
    # schema/count/checksum basics
    tables = {t["name"]: t for t in report["tables"]}
    assert "rooms" in tables
    assert "saas_billing_events" not in tables
    rooms = tables["rooms"]
    assert isinstance(rooms["row_count"], int)
    assert rooms["checksum"]["algorithm"] == "sha256"
    assert len(rooms["checksum"]["value"]) == 64
    # output file written
    assert out.exists()
    disk = json.loads(out.read_text(encoding="utf-8"))
    assert disk["source"]["path"] == str(db.DB_PATH)


def test_migrate_sqlite_to_postgres_execute_requires_explicit_config(clean_db, tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "migrate_sqlite_to_postgres.py"
    # --execute without postgres URL should fail safely, no writes.
    cmd = [sys.executable, str(script), "--sqlite", str(db.DB_PATH), "--execute", "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode != 0
    report = json.loads(proc.stdout)
    assert report["ok"] is False
    assert report["target"]["write_performed"] is False
    assert "Refusing to execute" in report.get("error", "")

    # With URL but execute requested, C1 scaffold blocks actual writes.
    cmd2 = [
        sys.executable, str(script), "--sqlite", str(db.DB_PATH),
        "--postgres-url", "postgresql://user:pass@localhost:5432/spms", "--execute", "--json",
    ]
    proc2 = subprocess.run(cmd2, capture_output=True, text=True, check=False)
    assert proc2.returncode != 0
    report2 = json.loads(proc2.stdout)
    assert report2["ok"] is False
    assert report2["target"]["write_performed"] is False
    assert report2["mode"] in ("execute-blocked", "execute")
    err = (report2.get("error") or "").lower()
    assert any(s in err for s in ("not implemented", "dry-run", "no postgres driver", "blocked", "execute"))

# --- Mode (restored) ---
def test_mode_default_local(monkeypatch):
    from app_core import mode
    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    assert mode.is_local() is True


def test_mode_env_override(monkeypatch):
    from app_core import mode
    monkeypatch.setenv("SPMS_MODE", "demo")
    assert mode.get_mode() == "demo"
    monkeypatch.setenv("SPMS_MODE", "cloud")
    assert mode.get_mode() == "cloud"
    monkeypatch.setenv("SPMS_MODE", "invalid")
    assert mode.get_mode() == "local"


# --- Entitlements (restored) ---
def test_check_limit_allows_in_local_mode(monkeypatch):
    from app_core import entitlements, mode
    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    result = entitlements.check_limit("rooms", requested=999999, current=999999)
    assert result["allowed"] is True


def test_demo_plan_has_limits():
    from app_core import entitlements
    plan = entitlements.get_plan("demo")
    assert plan["name"] == "demo"
    assert plan["unlimited"] is False


# --- Demo (restored) ---
def test_demo_guard_blocks_dangerous_actions(monkeypatch):
    from app_core import demo
    monkeypatch.setenv("SPMS_MODE", "demo")
    allowed, reason = demo.demo_guard("update_apply")
    assert allowed is False
    monkeypatch.setenv("SPMS_MODE", "local")
    allowed3, _ = demo.demo_guard("update_apply")
    assert allowed3 is True
