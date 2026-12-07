"""CLI adapters must stay thin over the canonical action registry.

These tests intentionally replace transport calls; they prove CLI commands do not
fall back to direct service/doctor business operations.  No runtime data is used.
"""

from __future__ import annotations

import json

from app_core import commands, doctor, support


def _result(action: str, data):
    return commands.ActionResult(ok=True, status="executed", action=action, data=data)


def test_doctor_verify_backup_cli_dispatches_canonical_action(monkeypatch, capsys):
    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {}), context))
        return _result(name, {"ok": True, "path": raw.get("path"), "integrity": {}, "schema": {}})

    monkeypatch.setattr(commands, "execute_action", fake_execute)

    rc = doctor.main(["--verify-backup", "backup.db", "--json"])

    assert rc == 0
    assert calls and calls[0][0] == "verify_backup"
    assert calls[0][1] == {"path": "backup.db"}
    assert calls[0][2].source == "cli"
    printed = json.loads(capsys.readouterr().out)
    assert printed["path"] == "backup.db"


def test_doctor_backup_cli_dispatches_canonical_action(monkeypatch, capsys):
    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {}), context))
        return _result(name, {"ok": True, "backup_path": "out.db", "verified": {"ok": True}})

    monkeypatch.setattr(commands, "execute_action", fake_execute)

    rc = doctor.main(["--backup-to", "out.db", "--json"])

    assert rc == 0
    assert calls[0][0] == "create_backup"
    assert calls[0][1] == {"backup_to": "out.db"}
    printed = json.loads(capsys.readouterr().out)
    assert printed["backup_path"] == "out.db"


def test_doctor_health_cli_dispatches_canonical_action(monkeypatch, capsys):
    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {}), context))
        return _result(name, {"ok": True, "checked_at": "now"})

    monkeypatch.setattr(commands, "execute_action", fake_execute)

    rc = doctor.main(["--check-updates", "--json"])

    assert rc == 0
    assert calls[0][0] == "get_health_diagnostics"
    assert calls[0][1] == {"check_updates": True}
    assert calls[0][2].source == "cli"
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True


def test_backup_runtime_restore_precheck_cli_dispatches_canonical_action(monkeypatch, capsys):
    from scripts import backup_runtime

    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {}), context))
        return _result(name, {"ok": True, "backup": {"ok": True}, "target": {}})

    monkeypatch.setattr(backup_runtime, "execute_action", fake_execute)
    monkeypatch.setattr(backup_runtime.paths, "ensure_data_dirs", lambda: None)

    rc = backup_runtime.main(["--restore-precheck", "backup.db", "--json"])

    assert rc == 0
    assert calls[0][0] == "restore_precheck"
    assert calls[0][1] == {"path": "backup.db"}
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True


def test_restore_precheck_reuses_verify_backup_action(monkeypatch, tmp_path):
    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {})))
        return _result(name, {"ok": True})

    monkeypatch.setattr(commands, "execute_action", fake_execute)
    monkeypatch.setattr(
        doctor.paths,
        "check_runtime_permissions",
        lambda: {"data_dir": {"writable": True}, "db_path": {"writable": True}},
    )
    monkeypatch.setattr(doctor, "_backup_restore_guidance", lambda: {})

    out = doctor.restore_precheck(tmp_path / "backup.db")

    assert calls == [("verify_backup", {"path": str(tmp_path / "backup.db")})]
    assert out["backup"]["ok"] is True
    assert out["safe_to_restore"] is True


def test_support_diagnostics_doctor_summary_uses_canonical_health_action(monkeypatch):
    calls = []

    def fake_execute(name, raw, context=None, *, service_provider=None):
        calls.append((name, dict(raw or {})))
        return _result(
            name,
            {
                "ok": True,
                "checked_at": "now",
                "schema": {},
                "integrity": {},
                "config_issues": [],
                "notes": [],
                "update": {},
            },
        )

    monkeypatch.setattr(commands, "execute_action", fake_execute)

    out = support._safe_doctor_summary(check_updates=True)

    assert calls == [("get_health_diagnostics", {"check_updates": True})]
    assert out["ok"] is True
