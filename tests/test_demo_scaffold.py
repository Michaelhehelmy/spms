from __future__ import annotations

import sqlite3

import pytest

from app_core import demo, mode, paths


def test_demo_guard_and_diagnostics(monkeypatch, tmp_path):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    assert demo.is_demo_mode() is False
    assert demo.demo_guard("factory_reset") == (True, "allowed")
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    assert demo.is_demo_mode() is True
    assert demo.demo_guard("factory_reset")[0] is False
    assert demo.demo_guard("read") == (True, "allowed")
    d = demo.demo_diagnostics()
    assert d["demo_mode"] is True and "factory_reset" in d["blocked_actions"]
    assert demo._is_within(tmp_path / "a", tmp_path) is True
    assert demo._is_within(tmp_path.parent, tmp_path) is False


def test_reset_demo_db_copies_seed_safely(monkeypatch, tmp_path):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    data = tmp_path / "data"; data.mkdir()
    db = data / "app.db"
    seed = tmp_path / "seed.db"
    conn = sqlite3.connect(seed); conn.execute("CREATE TABLE t(x)"); conn.execute("INSERT INTO t VALUES (1)"); conn.commit(); conn.close()
    monkeypatch.setattr(paths, "DATA_DIR", data)
    monkeypatch.setattr(paths, "DB_PATH", db)
    monkeypatch.setattr(paths, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)

    result = demo.reset_demo_db(seed)
    assert result["ok"] is True
    conn = sqlite3.connect(db); assert conn.execute("SELECT x FROM t").fetchone()[0] == 1; conn.close()

    with pytest.raises(ValueError):
        demo.reset_demo_db(db)  # seed cannot equal target
    with pytest.raises(FileNotFoundError):
        demo.reset_demo_db(tmp_path / "missing.db")


def test_reset_demo_db_requires_demo_mode(monkeypatch, tmp_path):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    with pytest.raises(PermissionError):
        demo.reset_demo_db(tmp_path / "seed.db")
