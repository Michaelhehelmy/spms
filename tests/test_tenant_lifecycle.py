"""Tenant lifecycle: provision → list/status → suspend → resume → offboard.

Offboarding is destructive, so the tests assert both directions: the happy
path (archive written with the tenant's data, then registry row + data dir
removed) and every refusal that must leave the tenant intact (wrong
confirmation token, default tenant, failed export, unknown tenant).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from app_core import db, paths, services, tenant

ROOT = Path(__file__).resolve().parents[1]
PROVISION = ROOT / "scripts" / "provision_tenant.py"


@pytest.fixture(autouse=True)
def _isolated_tenant_env(monkeypatch):
    """No ambient deployment env, no stale hostname→tenant cache between tests."""
    for name in (
        "SPMS_TENANT_ID",
        "SPMS_MODE",
        "SPMS_STRICT_TENANT",
        "SPMS_TENANT_STRICT",
        "SPMS_TENANT_HOST_ROUTING",
        "SPMS_TENANT_HEADER_ENABLED",
        "SPMS_TENANT_HOST_ALIASES",
    ):
        monkeypatch.delenv(name, raising=False)
    tenant._invalidate_alias_cache()
    yield
    tenant._invalidate_alias_cache()


def _tenant_dir(slug: str) -> Path:
    return Path(paths.DATA_DIR) / "tenants" / slug


def _tenant_db(slug: str) -> Path:
    return _tenant_dir(slug) / "property_manager.db"


# ── Provision / list / status ─────────────────────────────────────────────


def test_provision_then_list_and_status(clean_db):
    tenant.provision_tenant_data("alpha-camp", name="Alpha Camp", hostnames=["booking.example.com"])

    row = tenant.get_tenant("alpha-camp")
    assert row is not None and row["name"] == "Alpha Camp"
    assert tenant.tenant_status("alpha-camp") == "active"
    assert tenant.is_tenant_provisioned("alpha-camp") is True
    listed = {r["tenant_key"]: r for r in tenant.list_tenants()}
    assert "alpha-camp" in listed
    assert listed["alpha-camp"]["metadata"]["hostnames"] == ["booking.example.com"]
    assert tenant.list_tenants(status="suspended") == []
    assert tenant.get_tenant("ghost-camp") is None


def test_list_tenants_without_control_db_is_empty_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "missing" / "control.db", raising=False)

    assert tenant.list_tenants() == []
    # A read-only listing never creates the control database.
    assert not (tmp_path / "missing" / "control.db").exists()


# ── Suspend / resume ─────────────────────────────────────────────────────


def test_suspend_and_resume_roundtrip(clean_db):
    tenant.provision_tenant_data("alpha-camp", hostnames=["booking.example.com"])
    with tenant.tenant_context("alpha-camp"):
        services.set_setting("property_name", "Alpha Data")

    suspended = tenant.suspend_tenant("alpha-camp", reason="non-payment")
    assert suspended["status"] == "suspended"
    assert suspended["metadata"]["status_before_suspend"] == "active"
    assert suspended["metadata"]["suspend_reason"] == "non-payment"
    assert tenant.tenant_status("alpha-camp") == "suspended"
    assert tenant.is_tenant_provisioned("alpha-camp") is False
    # Registry host aliases only map active tenants.
    assert tenant.resolve_tenant_alias("booking.example.com") is None
    assert [r["tenant_key"] for r in tenant.list_tenants(status="suspended")] == ["alpha-camp"]
    # Data is untouched while suspended.
    assert _tenant_db("alpha-camp").is_file()
    with tenant.tenant_context("alpha-camp"):
        assert services.get_setting("property_name", "") == "Alpha Data"
    # Idempotent.
    assert tenant.suspend_tenant("alpha-camp")["status"] == "suspended"

    resumed = tenant.resume_tenant("alpha-camp")
    assert resumed["status"] == "active"
    assert "suspended_at" not in (resumed.get("metadata") or {})
    assert tenant.is_tenant_provisioned("alpha-camp") is True
    assert tenant.resolve_tenant_alias("booking.example.com") == "alpha-camp"
    # Idempotent.
    assert tenant.resume_tenant("alpha-camp")["status"] == "active"


def test_suspend_refuses_default_tenant_and_unknown(clean_db):
    with pytest.raises(ValueError, match="default tenant"):
        tenant.suspend_tenant(tenant.DEFAULT_TENANT_ID)
    with pytest.raises(ValueError, match="default tenant"):
        tenant.resume_tenant(tenant.DEFAULT_TENANT_ID)
    with pytest.raises(LookupError):
        tenant.suspend_tenant("ghost-camp")
    with pytest.raises(LookupError):
        tenant.resume_tenant("ghost-camp")
    with pytest.raises(ValueError, match="canonical"):
        tenant.suspend_tenant("A:B")


def test_lifecycle_acts_on_control_db_from_any_tenant_context(clean_db):
    tenant.provision_tenant_data("alpha-camp")
    tenant.provision_tenant_data("beta-camp")

    # Inside beta's request context, suspending alpha must still update the
    # control registry - never beta's own database.
    with tenant.tenant_context("beta-camp"):
        tenant.suspend_tenant("alpha-camp")

    assert tenant.tenant_status("alpha-camp") == "suspended"
    assert tenant.tenant_status("beta-camp") == "active"
    conn = sqlite3.connect(str(_tenant_db("beta-camp")))
    try:
        rows = conn.execute("SELECT tenant_key FROM saas_tenants").fetchall()
    finally:
        conn.close()
    assert all(row[0] != "alpha-camp" for row in rows)


def test_lifecycle_stays_on_control_plane_when_process_is_pinned(clean_db, monkeypatch):
    """SPMS_TENANT_ID pins the app context, but never the admin registry target."""
    tenant.provision_tenant_data("alpha-camp")
    tenant.provision_tenant_data("beta-camp")
    monkeypatch.setenv("SPMS_TENANT_ID", "beta-camp")
    assert tenant.get_current_tenant_id() == "beta-camp"

    tenant.suspend_tenant("alpha-camp")

    assert tenant.tenant_status("alpha-camp") == "suspended"
    conn = sqlite3.connect(str(_tenant_db("beta-camp")))
    try:
        rows = conn.execute("SELECT tenant_key FROM saas_tenants").fetchall()
    finally:
        conn.close()
    assert all(row[0] != "alpha-camp" for row in rows)


# ── Offboard (deprovision) ──────────────────────────────────────────────


def test_offboard_exports_then_deletes(clean_db, tmp_path):
    tenant.provision_tenant_data("alpha-camp", name="Alpha Camp", hostnames=["booking.example.com"])
    with tenant.tenant_context("alpha-camp"):
        services.set_setting("property_name", "Alpha Secret Name")
    tenant_dir = _tenant_dir("alpha-camp")
    (tenant_dir / "exports").mkdir(parents=True, exist_ok=True)
    (tenant_dir / "exports" / "report.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (tenant_dir / "spms.env").write_text("PM_WEB_SECRET_KEY=super-secret\n", encoding="utf-8")

    result = tenant.deprovision_tenant("alpha-camp", confirm="alpha-camp")

    assert result["ok"] is True
    assert result["exported"] is True
    assert result["registry_removed"] is True
    assert result["data_dir_removed"] is True
    assert tenant.get_tenant("alpha-camp") is None
    assert not tenant_dir.exists()

    archive = Path(result["archive"])
    assert archive.is_file()
    assert archive.parent == Path(paths.DATA_DIR) / "offboarding" / "alpha-camp"
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "property_manager.db", "exports/report.csv"} <= names
        # Deployment secrets and SQLite sidecars are never archived.
        assert "spms.env" not in names
        assert not any(name.startswith("property_manager.db-") for name in names)
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["tenant_key"] == "alpha-camp"
        assert manifest["hostnames"] == ["booking.example.com"]
        zf.extract("property_manager.db", path=tmp_path / "restored")

    conn = sqlite3.connect(str(tmp_path / "restored" / "property_manager.db"))
    try:
        value = conn.execute("SELECT value FROM settings WHERE key='property_name'").fetchone()[0]
    finally:
        conn.close()
    assert value == "Alpha Secret Name"
    assert result["summary"]["db"]["tables"]["settings"] >= 1


def test_offboard_leaves_other_tenants_and_backups(clean_db):
    tenant.provision_tenant_data("alpha-camp")
    tenant.provision_tenant_data("beta-camp")
    with tenant.tenant_context("beta-camp"):
        services.set_setting("property_name", "Beta Stays")
    backups = Path(paths.DATA_DIR) / "backups" / "alpha-camp"
    backups.mkdir(parents=True)
    (backups / "backup-test.db").write_bytes(b"snapshot")

    result = tenant.deprovision_tenant("alpha-camp", confirm="alpha-camp")

    assert result["retained_backups"] == [str(backups)]
    assert (backups / "backup-test.db").is_file()
    assert _tenant_db("beta-camp").is_file()
    assert tenant.get_tenant("beta-camp")["status"] == "active"
    with tenant.tenant_context("beta-camp"):
        assert services.get_setting("property_name", "") == "Beta Stays"


def test_offboard_without_export_is_explicit(clean_db):
    tenant.provision_tenant_data("alpha-camp")

    result = tenant.deprovision_tenant("alpha-camp", export_first=False, confirm="alpha-camp")

    assert result["archive"] is None
    assert result["exported"] is False
    assert result["data_dir_removed"] is True
    assert not _tenant_dir("alpha-camp").exists()
    assert tenant.get_tenant("alpha-camp") is None


def test_offboard_requires_confirmation_and_refuses_default(clean_db):
    tenant.provision_tenant_data("alpha-camp")

    for bad in (None, "", "alpha", "ALPHA-CAMP", "offboard"):
        with pytest.raises(ValueError, match="Confirmation token"):
            tenant.deprovision_tenant("alpha-camp", confirm=bad)
    # Every refusal left the tenant intact.
    assert _tenant_dir("alpha-camp").is_dir()
    assert tenant.get_tenant("alpha-camp") is not None

    with pytest.raises(ValueError, match="default tenant"):
        tenant.deprovision_tenant(tenant.DEFAULT_TENANT_ID, confirm=tenant.DEFAULT_TENANT_ID)
    assert Path(paths.DATA_DIR).is_dir()


def test_offboard_aborts_when_export_fails(clean_db, monkeypatch):
    tenant.provision_tenant_data("alpha-camp")

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(tenant, "_export_tenant_archive", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        tenant.deprovision_tenant("alpha-camp", confirm="alpha-camp")

    # Nothing was deleted: the archive is written before any destructive step.
    assert _tenant_dir("alpha-camp").is_dir()
    assert tenant.get_tenant("alpha-camp") is not None


def test_offboard_cleans_orphan_tenant_dir(clean_db):
    tenant.provision_tenant_data("alpha-camp")
    db.execute("DELETE FROM saas_tenants WHERE tenant_key=?", ("alpha-camp",))
    assert tenant.get_tenant("alpha-camp") is None

    result = tenant.deprovision_tenant("alpha-camp", confirm="alpha-camp")

    assert result["registry_removed"] is False
    assert result["data_dir_removed"] is True
    assert not _tenant_dir("alpha-camp").exists()


def test_offboard_unknown_tenant_raises(clean_db):
    with pytest.raises(LookupError):
        tenant.deprovision_tenant("ghost-camp", confirm="ghost-camp")


# ── CLI subcommands (subprocess, tmp DATA_DIR) ───────────────────────────


def _cli_env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PM_WEB_SECRET_KEY"] = "test-secret"
    env.pop("SPMS_TENANT_ID", None)
    return env


def _run_cli(data_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(PROVISION), *args, "--data-dir", str(data_dir)],
        cwd=str(ROOT),
        env=_cli_env(data_dir),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _cli_payload(result: subprocess.CompletedProcess) -> dict:
    lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
    assert lines, f"no stdout JSON (stderr={result.stderr!r})"
    return json.loads(lines[-1])


def test_provision_cli_lifecycle_subcommands(tmp_path):
    data_dir = tmp_path / "data"
    provisioned = _run_cli(data_dir, "sunrise-camp", "--name", "Sunrise")
    assert provisioned.returncode == 0, provisioned.stderr

    listed = _run_cli(data_dir, "list")
    assert listed.returncode == 0, listed.stderr
    payload = _cli_payload(listed)
    assert payload["ok"] is True and payload["count"] == 1
    assert payload["tenants"][0]["tenant_key"] == "sunrise-camp"
    assert payload["tenants"][0]["db_exists"] is True

    suspended = _run_cli(data_dir, "suspend", "sunrise-camp", "--reason", "test")
    assert suspended.returncode == 0, suspended.stderr
    assert _cli_payload(suspended)["tenant"]["status"] == "suspended"
    assert _cli_payload(_run_cli(data_dir, "list", "--status", "suspended"))["count"] == 1

    refused = _run_cli(data_dir, "offboard", "sunrise-camp", "--confirm", "wrong")
    assert refused.returncode == 2
    assert _cli_payload(refused)["ok"] is False

    offboarded = _run_cli(data_dir, "offboard", "sunrise-camp", "--confirm", "sunrise-camp")
    assert offboarded.returncode == 0, offboarded.stderr
    payload = _cli_payload(offboarded)
    assert payload["ok"] is True and payload["exported"] is True
    assert Path(payload["archive"]).is_file()

    empty = _cli_payload(_run_cli(data_dir, "list"))
    assert empty["count"] == 0
    assert not (data_dir / "tenants" / "sunrise-camp").exists()
