"""Backup/restore drill as unit tests (issue #150, Phase 6.3).

Canonical restore path (inspected ``src/app_core/doctor.py``): there is NO
``doctor.restore()`` function. Restore is deliberately manual/offline, per
``doctor._backup_restore_guidance()["restore"]["steps"]``:

1. Stop web/app processes (run web with ``--workers 1``).
2. Create a fresh safety backup of current runtime data if available.
3. Run restore precheck: ``python3 scripts/backup_runtime.py``
   ``--restore-precheck <backup.db>`` (``doctor.restore_precheck`` ->
   ``commands.execute_action("verify_backup", ...)``; read-only).
4. Copy the verified backup over the target DB path (keep
   ``exports/`` and ``invoices/`` alongside).
5. Restart app; it runs safe/idempotent migrations if needed.
6. Verify with ``python3 -m app_core.doctor --json``.

Backup creation IS programmatic: ``doctor.create_backup()`` uses the SQLite
online backup API (consistent even in WAL mode) and verifies the result via
``doctor.verify_backup_file()``.

This drill therefore executes the canonical sequence in miniature:
seed -> ``create_backup`` -> ``verify_backup_file``/``restore_precheck``
-> corrupt copy must fail verification/precheck -> mutate live DB ->
manual restore (stop = ``db.close()``, precheck, drop stale ``-wal``/``-shm``
sidecars, ``shutil.copy2`` backup over target, reopen) -> integrity +
row counts/values match the pre-backup snapshot.
"""

import shutil
import sqlite3
from pathlib import Path

import pytest

from app_core import db, doctor, paths, services

_TABLES = ("settings", "rooms", "guests", "reservations")


@pytest.fixture
def drill_db(tmp_path, monkeypatch):
    """Isolated tmp data dir with a fresh, fully migrated DB (app stopped)."""
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    data_dir = tmp_path / "data"
    db_path = data_dir / "property_manager.db"
    monkeypatch.setattr(paths, "DATA_DIR", data_dir, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", db_path, raising=False)
    monkeypatch.setattr(paths, "EXPORT_DIR", data_dir / "exports", raising=False)
    monkeypatch.setattr(paths, "INVOICE_DIR", data_dir / "invoices", raising=False)
    monkeypatch.setattr(db, "DB_PATH", db_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    services.init_db()
    yield db_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _seed() -> None:
    conn = db.connect()
    conn.execute("INSERT INTO settings(key, value) VALUES('drill_key', 'drill_value')")
    conn.execute(
        "INSERT INTO rooms(room_number, room_type, base_price, housekeeping_status)"
        " VALUES('DRILL-1', 'Double', 120.0, 'Clean')"
    )
    room_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO guests(canonical_name, phone, email, notes)"
        " VALUES('Drill Guest', '555-0100', 'guest@example.com', 'drill row')"
    )
    guest_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO reservations(guest_id, guest_name, room_id, agreed_nightly_rate,"
        " check_in_date, check_out_date, status)"
        " VALUES(?, 'Drill Guest', ?, 120.0, '2026-12-10', '2026-12-12', 'Reserved')",
        (guest_id, room_id),
    )
    conn.commit()


def _snapshot(db_file: Path) -> dict:
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _TABLES
        }
        settings = {
            r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings").fetchall()
        }
        rooms = [
            r[0]
            for r in conn.execute(
                "SELECT room_number FROM rooms ORDER BY room_number"
            ).fetchall()
        ]
        guests = [
            r[0]
            for r in conn.execute(
                "SELECT canonical_name FROM guests ORDER BY canonical_name"
            ).fetchall()
        ]
        reservations = [
            r[0]
            for r in conn.execute(
                "SELECT guest_name FROM reservations ORDER BY id"
            ).fetchall()
        ]
        return {
            "counts": counts,
            "settings": settings,
            "rooms": rooms,
            "guests": guests,
            "reservations": reservations,
        }
    finally:
        conn.close()


def _mutate_live(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file), timeout=10.0)
    try:
        conn.execute("DELETE FROM reservations WHERE guest_name = 'Drill Guest'")
        conn.execute("DELETE FROM guests WHERE canonical_name = 'Drill Guest'")
        conn.execute("DELETE FROM settings WHERE key = 'drill_key'")
        conn.execute("UPDATE rooms SET room_number = 'MUTATED-9' WHERE room_number = 'DRILL-1'")
        conn.commit()
    finally:
        conn.close()


def _corrupt_copy(src: Path, dst: Path) -> None:
    shutil.copy2(src, dst)
    data = bytearray(dst.read_bytes())
    assert len(data) > 16
    # Break the "SQLite format 3\0" magic so every read fails as not-a-database.
    data[:16] = b"corrupt-header!!"
    dst.write_bytes(bytes(data))


def _manual_restore(backup: Path, target: Path) -> None:
    """Canonical manual restore (doctor guidance steps 1-5, in-process).

    The caller must already have confirmed ``restore_precheck`` passes and
    closed app connections (app stopped). Stale WAL/SHM sidecars are removed
    so a pre-restore WAL can never be replayed onto the restored file.
    """
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    shutil.copy2(backup, target)


def test_backup_mutate_restore_drill_roundtrip(drill_db, tmp_path):
    _seed()
    before = _snapshot(drill_db)
    assert before["settings"]["drill_key"] == "drill_value"
    assert before["counts"]["guests"] >= 1

    # App stopped, then backup via the canonical online-backup path.
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "backups" / "drill.backup.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created
    assert Path(created["backup_path"]) == backup
    assert _snapshot(backup) == before

    precheck = doctor.restore_precheck(backup)
    assert precheck["ok"] is True, precheck
    assert precheck["safe_to_restore"] is True
    assert precheck["backup"]["ok"] is True

    # A damaged candidate must fail verification and precheck.
    corrupt = tmp_path / "corrupt.db"
    _corrupt_copy(backup, corrupt)
    bad_verify = doctor.verify_backup_file(corrupt)
    assert bad_verify["ok"] is False
    bad_precheck = doctor.restore_precheck(corrupt)
    assert bad_precheck["safe_to_restore"] is False
    assert bad_precheck["ok"] is False

    # Mutate the live DB: seeded rows deleted/renamed.
    _mutate_live(drill_db)
    mutated = _snapshot(drill_db)
    assert mutated != before
    assert "drill_key" not in mutated["settings"]
    assert "DRILL-1" not in mutated["rooms"]
    assert "Drill Guest" not in mutated["guests"]
    assert mutated["counts"]["guests"] == before["counts"]["guests"] - 1

    # Canonical manual restore, then integrity + data must match snapshot.
    _manual_restore(backup, drill_db)
    assert _snapshot(drill_db) == before
    verified = doctor.verify_backup_file(drill_db)
    assert verified["ok"] is True, verified


def test_restore_precheck_rejects_corrupt_backup(drill_db, tmp_path):
    _seed()
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "good.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created

    corrupt = tmp_path / "corrupt.db"
    _corrupt_copy(backup, corrupt)
    assert doctor.verify_backup_file(corrupt)["ok"] is False
    precheck = doctor.restore_precheck(corrupt)
    assert precheck["safe_to_restore"] is False
    assert precheck["ok"] is False


def test_wal_uncheckpointed_write_included_in_backup(drill_db, tmp_path):
    """WAL mode: a committed-but-uncheckpointed row survives online backup."""
    _seed()
    raw = sqlite3.connect(str(drill_db), timeout=10.0)
    raw.row_factory = sqlite3.Row
    wal_file = Path(str(drill_db) + "-wal")
    try:
        mode = raw.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        assert str(mode).lower() == "wal"
        raw.execute(
            "INSERT INTO settings(key, value) VALUES('wal_sentinel', 'wal-value')"
        )
        raw.commit()
        # Connection stays open and no wal_checkpoint is issued: the row
        # lives only in the WAL until the last connection closes.
        assert wal_file.exists()

        backup = tmp_path / "wal.backup.db"
        created = doctor.create_backup(backup)
        assert created["ok"] is True, created
        snap = _snapshot(backup)
        assert snap["settings"]["wal_sentinel"] == "wal-value"
        assert snap["settings"]["drill_key"] == "drill_value"
    finally:
        raw.close()


def test_restore_preserves_exports_and_invoices(drill_db, tmp_path):
    """Restore replaces only the DB file; exports/invoices stay intact."""
    _seed()
    before = _snapshot(drill_db)
    export_file = drill_db.parent / "exports" / "drill-export.txt"
    invoice_file = drill_db.parent / "invoices" / "drill-invoice.txt"
    export_file.parent.mkdir(parents=True, exist_ok=True)
    invoice_file.parent.mkdir(parents=True, exist_ok=True)
    export_file.write_text("keep-export", encoding="utf-8")
    invoice_file.write_text("keep-invoice", encoding="utf-8")

    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    backup = tmp_path / "sidecars.backup.db"
    created = doctor.create_backup(backup)
    assert created["ok"] is True, created
    assert doctor.restore_precheck(backup)["safe_to_restore"] is True

    _mutate_live(drill_db)
    _manual_restore(backup, drill_db)

    assert _snapshot(drill_db) == before
    assert export_file.read_text(encoding="utf-8") == "keep-export"
    assert invoice_file.read_text(encoding="utf-8") == "keep-invoice"


# ─────────────────────────────────────────────────────────────────────────
# Hosted backup tooling: tenant_backup --all-tenants, restore_drill, doctor
# registry-wide check, and tenant-scoped storage keys.
# ─────────────────────────────────────────────────────────────────────────

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_drill_test", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_sqlite(path: Path, rows: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE rooms (id INTEGER PRIMARY KEY, name TEXT)")
        for i in range(rows):
            conn.execute("INSERT INTO rooms (name) VALUES (?)", (f"room-{i}",))
        conn.commit()
    finally:
        conn.close()
    return path


def _make_registry(data_dir: Path, rows: list[tuple[str, str]]) -> Path:
    control = _make_sqlite(data_dir / "property_manager.db", rows=0)
    conn = sqlite3.connect(str(control))
    try:
        conn.execute("CREATE TABLE saas_tenants (id INTEGER PRIMARY KEY, tenant_key TEXT, status TEXT)")
        conn.executemany("INSERT INTO saas_tenants (tenant_key, status) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return control


def _last_json(buf: StringIO) -> dict:
    lines = [line for line in buf.getvalue().strip().splitlines() if line.strip()]
    assert lines, "no JSON output"
    return json.loads(lines[-1])


def test_tenant_backup_all_tenants_uploads_manifest_and_skips_inactive(tmp_path, monkeypatch):
    from app_core import storage

    data_dir = tmp_path / "data"
    _make_registry(
        data_dir,
        [("local-default", "active"), ("alpha", "active"), ("beta", "active"), ("gamma", "suspended")],
    )
    _make_sqlite(data_dir / "tenants" / "alpha" / "property_manager.db", rows=3)
    _make_sqlite(data_dir / "tenants" / "beta" / "property_manager.db", rows=2)
    _make_sqlite(data_dir / "tenants" / "gamma" / "property_manager.db", rows=1)

    object_store = tmp_path / "object-store"
    monkeypatch.setattr(storage, "get_storage", lambda **kw: storage.LocalFSStorage(base_dir=object_store))

    module = _load_script("tenant_backup")
    buf = StringIO()
    with redirect_stdout(buf):
        rc = module.main(["--all-tenants", "--data-dir", str(data_dir), "--upload", "--retain", "2"])
    payload = _last_json(buf)
    assert rc == 0, payload
    assert payload["ok"] is True
    assert [t["slug"] for t in payload["tenants"]] == ["local-default", "alpha", "beta"]
    assert payload["skipped_inactive"] == [{"slug": "gamma", "status": "suspended"}]
    alpha = next(t for t in payload["tenants"] if t["slug"] == "alpha")
    assert alpha["tables"] == {"rooms": 3}
    assert alpha["remote"]["key"].startswith("backups/alpha/")
    assert (object_store / "backups" / "alpha").is_dir()
    assert list((object_store / "backups" / "alpha").glob("backup-*.db.sha256"))
    manifest_path = data_dir / "backups" / "manifest-latest.json"
    assert json.loads(manifest_path.read_text())["mode"] == "all-tenants"
    assert (object_store / "backups" / "manifest-latest.json").is_file()

    # The written manifest drives a restore drill for one tenant.
    drill = _load_script("restore_drill")
    report = drill.run_drill(
        alpha["snapshot"],
        scratch_dir=tmp_path / "drill-scratch",
        manifest=manifest_path,
        tenant_slug="alpha",
    )
    assert report["ok"] is True, report
    assert report["manifest"]["tenant"] == "alpha"

    # Retention keeps exactly one newest snapshot per tenant, locally and remotely.
    with redirect_stdout(StringIO()):
        rc2 = module.main(["--all-tenants", "--data-dir", str(data_dir), "--upload", "--retain", "1"])
    assert rc2 == 0
    for slug in ("local-default", "alpha", "beta"):
        assert len(list((data_dir / "backups" / slug).glob("backup-*.db"))) == 1
        assert len(list((object_store / "backups" / slug).glob("backup-*.db"))) == 1


def test_tenant_backup_all_tenants_exits_nonzero_on_failure(tmp_path):
    data_dir = tmp_path / "data"
    _make_registry(data_dir, [("alpha", "active"), ("beta", "active"), ("../escape", "active")])
    _make_sqlite(data_dir / "tenants" / "alpha" / "property_manager.db")

    module = _load_script("tenant_backup")
    buf = StringIO()
    with redirect_stdout(buf):
        rc = module.main(["--all-tenants", "--data-dir", str(data_dir)])
    payload = _last_json(buf)
    assert rc == 1
    assert payload["ok"] is False
    assert "beta" in payload["failed"]  # registry row active but DB missing
    assert "../escape" in payload["failed"]  # invalid registry slug is refused
    assert not (tmp_path / "escape").exists()


def test_restore_drill_roundtrip_with_manifest(tmp_path):
    src = _make_sqlite(tmp_path / "backup.db", rows=4)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"tables": {"rooms": 4}}), encoding="utf-8")

    module = _load_script("restore_drill")
    report = module.run_drill(str(src), scratch_dir=tmp_path / "scratch", manifest=manifest)
    assert report["ok"] is True, report
    assert report["integrity"]["ok"] is True
    assert report["integrity"]["integrity_check"] == ["ok"]
    assert report["manifest"]["ok"] is True and report["manifest"]["checked"] is True
    assert report["rto_seconds"] >= 0
    for key in ("resolve_s", "restore_s", "integrity_s", "manifest_s", "total_s"):
        assert key in report["timings"], key
    restored = Path(report["restored_path"])
    assert restored.is_file() and restored != src


def test_restore_drill_reports_row_count_mismatch(tmp_path):
    src = _make_sqlite(tmp_path / "backup.db", rows=2)
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"row_counts": {"rooms": 5, "ghost": 1}}), encoding="utf-8")

    module = _load_script("restore_drill")
    report = module.run_drill(str(src), scratch_dir=tmp_path / "scratch", manifest=manifest)
    assert report["ok"] is False
    section = report["manifest"]
    assert section["ok"] is False
    assert section["tables_missing"] == ["ghost"]
    assert section["row_count_mismatches"] == [{"table": "rooms", "expected": 5, "actual": 2}]


def test_restore_drill_refuses_scratch_inside_live_data_dir(tmp_path, monkeypatch):
    from app_core import paths

    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(paths, "DATA_DIR", live, raising=False)
    src = _make_sqlite(tmp_path / "backup.db")

    module = _load_script("restore_drill")
    report = module.run_drill(str(src), scratch_dir=live / "scratch")
    assert report["refused"] is True
    assert report["ok"] is False
    assert "refusing" in report["error"]
    assert not (live / "scratch").exists()


def test_restore_drill_from_storage_key_verifies_sha256(tmp_path, monkeypatch):
    from app_core import storage

    src = _make_sqlite(tmp_path / "backup.db", rows=2)
    store = storage.LocalFSStorage(base_dir=tmp_path / "store")
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    store.put_bytes("backups/alpha/backup-x.db", src.read_bytes())
    store.put_bytes("backups/alpha/backup-x.db.sha256", f"{digest}  backup-x.db\n".encode())
    monkeypatch.setattr(storage, "get_storage", lambda **kw: store)

    module = _load_script("restore_drill")
    report = module.run_drill("backups/alpha/backup-x.db", from_storage=True, scratch_dir=tmp_path / "scratch")
    assert report["ok"] is True, report
    assert report["source"]["kind"] == "storage"
    assert report["source"]["sha256"] == digest


def test_restore_drill_cli_writes_report(tmp_path):
    src = _make_sqlite(tmp_path / "backup.db")
    report_path = tmp_path / "report.json"
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(tmp_path / "live")
    env["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "restore_drill.py"),
            "--backup",
            str(src),
            "--scratch-dir",
            str(tmp_path / "scratch"),
            "--report",
            str(report_path),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ok"] is True
    assert json.loads(report_path.read_text())["ok"] is True


def test_doctor_all_tenants_status_and_cli(tmp_path, monkeypatch, capsys):
    from app_core import doctor

    data_dir = tmp_path / "data"
    _make_registry(data_dir, [("local-default", "active"), ("alpha", "active"), ("gone", "active")])
    _make_sqlite(data_dir / "tenants" / "alpha" / "property_manager.db")
    for slug in ("alpha", "local-default"):
        backup_dir = data_dir / "backups" / slug
        backup_dir.mkdir(parents=True)
        (backup_dir / "backup-1.db").write_bytes(b"x")

    status = doctor.all_tenants_status(data_dir=data_dir)
    assert status["tenant_count"] == 3
    assert status["failed"] == ["gone"]
    assert status["pre_migration_dir"]["exists"] is False
    text = doctor.format_all_tenants_status(status)
    assert "gone" in text and "Pre-migration dir" in text

    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    rc = doctor.main(["--all-tenants", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["data_dir"] == str(data_dir.resolve())
    assert rc == 1


def test_detect_backup_files_includes_hosted_layout(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    backup_dir = data_dir / "backups" / "alpha"
    backup_dir.mkdir(parents=True)
    (backup_dir / "backup-1.db").write_bytes(b"x")
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    detected = doctor._detect_backup_files()
    assert detected["found"] >= 1
    assert any("backups" in item["path"] for item in detected["recent_backups"])


def test_create_backup_targets_effective_tenant_db(two_tenants, tmp_path):
    from app_core import tenant

    alpha, _beta = two_tenants
    with tenant.tenant_context(alpha):
        result = doctor.create_backup(tmp_path / "alpha-backup.db")
    assert result["ok"] is True, result
    assert result["source"] == str(paths.tenant_db_path(alpha))


def test_storage_keys_do_not_double_prefix_scoped_roots(tmp_path, monkeypatch):
    from app_core import storage, tenant

    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.delenv(tenant.TENANT_ID_ENV, raising=False)
    tenant_key = tmp_path / "tenants" / "acme" / "exports" / "a.txt"
    assert storage.storage_key_for_local_path(tenant_key, tenant_prefix=True) == "tenants/acme/exports/a.txt"
    backup_key = tmp_path / "backups" / "acme" / "backup-1.db"
    assert storage.storage_key_for_local_path(backup_key, tenant_prefix=True) == "backups/acme/backup-1.db"
    plain = tmp_path / "exports" / "a.txt"
    assert storage.storage_key_for_local_path(plain, tenant_prefix=True).startswith("tenants/")
