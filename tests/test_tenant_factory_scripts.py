"""Factory/backup scripts: subprocess CLI tests over a tmp DATA_DIR (no servers touched)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROVISION = ROOT / "scripts" / "provision_tenant.py"
BACKUP = ROOT / "scripts" / "tenant_backup.py"


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    src = str(ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    env["PM_WEB_SECRET_KEY"] = "test-secret"
    env.pop("SPMS_TENANT_ID", None)
    return env


def _run(script: Path, data_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(ROOT),
        env=_env(data_dir),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _json_payload(result: subprocess.CompletedProcess) -> dict:
    lines = [line for line in (result.stdout or "").strip().splitlines() if line.strip()]
    assert lines, f"no stdout JSON (stderr={result.stderr!r})"
    return json.loads(lines[-1])


def _set_setting(db_path: Path, value: str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("business_name", value))
        conn.commit()
    finally:
        conn.close()


def _get_setting(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", ("business_name",)).fetchone()
        return str(row[0]) if row else ""
    finally:
        conn.close()


def test_provision_creates_env_compose_and_db_and_is_idempotent(tmp_path):
    data_dir = tmp_path / "data"
    result = _run(PROVISION, data_dir, "sunrise-camp", "--name", "Sunrise")
    assert result.returncode == 0, result.stderr
    payload = _json_payload(result)
    assert payload["ok"] is True
    assert payload["slug"] == "sunrise-camp"
    assert payload["existing"] is False
    assert payload["hostname"] == "sunrise-camp.spmsos.com"

    tenant_dir = data_dir / "tenants" / "sunrise-camp"
    env_file = tenant_dir / "spms.env"
    compose_file = tenant_dir / "docker-compose.yml"
    db_path = tenant_dir / "property_manager.db"
    assert payload["tenant_dir"] == str(tenant_dir)
    assert payload["db_path"] == str(db_path)
    assert payload["env_file"] == str(env_file)
    assert payload["compose_file"] == str(compose_file)
    assert db_path.is_file()
    assert env_file.is_file() and compose_file.is_file()

    env_text = env_file.read_text(encoding="utf-8")
    secret_lines = [line for line in env_text.splitlines() if line.startswith("PM_WEB_SECRET_KEY=")]
    assert len(secret_lines) == 1
    secret = secret_lines[0].split("=", 1)[1]
    assert len(secret) == 64 and all(c in "0123456789abcdef" for c in secret)  # token_hex(32)
    assert secret not in result.stdout  # secret values are never printed
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    for expected in (
        "PM_DATA_DIR=/data",
        "PM_WEB_COOKIE_SECURE=1",
        "SPMS_TENANT_ID=sunrise-camp",
        "SPMS_MODE=local",
        "SPMS_STORAGE_BACKEND=local",
        "SPMS_MCP_ALLOW_WRITES=false",
        "SPMS_CF_ACCESS_ENABLED=1",
        "HOST=0.0.0.0",
        "PORT=8000",
    ):
        assert f"\n{expected}\n" in f"\n{env_text}"

    port = int(payload["port"])
    compose_text = compose_file.read_text(encoding="utf-8")
    assert f"127.0.0.1:{port}:8000" in compose_text
    assert "0.0.0.0" not in compose_text  # loopback-only publish
    assert "./:/data" in compose_text
    assert "ghcr.io/michaelhehelmy/spms:cloud-latest" in compose_text

    # Idempotent rerun: env/compose/port kept, existing reported.
    again = _run(PROVISION, data_dir, "sunrise-camp", "--name", "Sunrise")
    assert again.returncode == 0, again.stderr
    payload2 = _json_payload(again)
    assert payload2["ok"] is True
    assert payload2["existing"] is True
    assert payload2["port"] == port
    assert env_file.read_text(encoding="utf-8") == env_text
    assert compose_file.read_text(encoding="utf-8") == compose_text


def test_provision_allocates_next_free_and_explicit_ports(tmp_path):
    data_dir = tmp_path / "data"
    first = _run(PROVISION, data_dir, "camp-one")
    assert first.returncode == 0, first.stderr
    second = _run(PROVISION, data_dir, "camp-two", "--port", "19001")
    assert second.returncode == 0, second.stderr
    third = _run(PROVISION, data_dir, "camp-three")
    assert third.returncode == 0, third.stderr
    ports = [_json_payload(r)["port"] for r in (first, second, third)]
    assert ports[0] == 18001
    assert ports[1] == 19001
    assert ports[2] == 18002  # scan skips ports already published by other tenants


def test_provision_invalid_slug_rejected(tmp_path):
    result = _run(PROVISION, tmp_path / "data", "www")
    assert result.returncode == 2
    payload = _json_payload(result)
    assert payload["ok"] is False
    assert payload["slug"] == "www"


def test_backup_roundtrip_restores_setting(tmp_path):
    data_dir = tmp_path / "data"
    provision = _run(PROVISION, data_dir, "sunrise-camp", "--name", "Sunrise")
    assert provision.returncode == 0, provision.stderr
    db_path = data_dir / "tenants" / "sunrise-camp" / "property_manager.db"
    _set_setting(db_path, "Original Camp")

    out_dir = tmp_path / "snapshots"
    backup = _run(BACKUP, data_dir, "sunrise-camp", "--out", str(out_dir))
    assert backup.returncode == 0, backup.stderr
    payload = _json_payload(backup)
    assert payload["ok"] is True
    assert payload["integrity_ok"] is True
    snapshot = Path(payload["snapshot"])
    assert snapshot.is_file() and snapshot.parent == out_dir
    assert payload["bytes"] == snapshot.stat().st_size > 0

    _set_setting(db_path, "Changed Camp")
    assert _get_setting(db_path) == "Changed Camp"

    restore = _run(BACKUP, data_dir, "sunrise-camp", "--restore", str(snapshot))
    assert restore.returncode == 0, restore.stderr
    assert _json_payload(restore)["ok"] is True
    assert _get_setting(db_path) == "Original Camp"


def test_backup_missing_tenant_refused(tmp_path):
    result = _run(BACKUP, tmp_path / "data", "ghost-camp")
    assert result.returncode == 2
    assert _json_payload(result)["ok"] is False


def test_restore_corrupt_or_missing_refused_and_db_untouched(tmp_path):
    data_dir = tmp_path / "data"
    provision = _run(PROVISION, data_dir, "sunrise-camp")
    assert provision.returncode == 0, provision.stderr
    db_path = data_dir / "tenants" / "sunrise-camp" / "property_manager.db"
    _set_setting(db_path, "Keep Me")

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is definitely not a sqlite database")
    refused = _run(BACKUP, data_dir, "sunrise-camp", "--restore", str(corrupt))
    assert refused.returncode == 2
    assert _json_payload(refused)["ok"] is False
    assert _get_setting(db_path) == "Keep Me"

    missing = _run(BACKUP, data_dir, "sunrise-camp", "--restore", str(tmp_path / "nope.db"))
    assert missing.returncode == 2
    assert _json_payload(missing)["ok"] is False
    assert _get_setting(db_path) == "Keep Me"


def test_provision_with_custom_hostname(tmp_path):
    result = _run(PROVISION, tmp_path, "sunrise-camp", "--hostname", "booking.example.com")
    payload = _json_payload(result)
    assert result.returncode == 0, result.stderr
    assert payload["hostnames"] == ["booking.example.com"]
    control = sqlite3.connect(str(tmp_path / "property_manager.db"))
    row = control.execute(
        "SELECT metadata_json FROM saas_tenants WHERE tenant_key='sunrise-camp'"
    ).fetchone()
    control.close()
    assert row is not None
    assert json.loads(row[0])["hostnames"].count("booking.example.com") >= 1


def test_tunnel_ingress_script_adds_registry_hostnames(tmp_path):
    _run(PROVISION, tmp_path, "sunrise-camp", "--hostname", "booking.example.com")
    config = tmp_path / "config.yml"
    config.write_text(
        "tunnel: test-tunnel-id\n"
        "credentials-file: /etc/cloudflared/test.json\n"
        "ingress:\n"
        '  - hostname: "spms.acaciacamp.com"\n'
        "    service: http://127.0.0.1:8000\n"
        "  - service: http_status:404\n",
        encoding="utf-8",
    )
    ingress = ROOT / "scripts" / "cloudflare_tunnel_ingress.py"
    dry = _run(ingress, tmp_path, "--config", str(config))
    assert dry.returncode == 0, dry.stderr
    dry_payload = _json_payload(dry)
    assert dry_payload["dry_run"] is True
    assert dry_payload["added"] == ["booking.example.com"]
    assert "booking.example.com" not in config.read_text(encoding="utf-8")

    applied = _run(ingress, tmp_path, "--config", str(config), "--apply")
    assert applied.returncode == 0, applied.stderr
    text = config.read_text(encoding="utf-8")
    assert text.count('"booking.example.com"') >= 1
    assert text.index("booking.example.com") < text.index("http_status:404")
    assert list(tmp_path.glob("config.yml.bak-*"))

    # Idempotent rerun.
    again = _run(ingress, tmp_path, "--config", str(config), "--apply")
    assert _json_payload(again)["added"] == []
