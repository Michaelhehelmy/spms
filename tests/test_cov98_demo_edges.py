from __future__ import annotations

from pathlib import Path
import pytest

from app_core import demo


def test_demo_path_fallbacks_and_guards(monkeypatch, tmp_path):
    def bad_resolve(self, *a, **k): raise RuntimeError("resolve")
    monkeypatch.setattr(Path, "resolve", bad_resolve)
    assert demo._resolve_demo_seed_path("x").is_absolute()  # type: ignore
    assert demo._resolve_demo_seed_path(None).is_absolute()  # type: ignore
    assert demo._is_within(tmp_path / "x", tmp_path) is False
    monkeypatch.undo()

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    data = tmp_path / "data"; data.mkdir()
    monkeypatch.setattr(demo.paths, "DATA_DIR", data)
    monkeypatch.setattr(demo.paths, "DB_PATH", data / "db")
    monkeypatch.setattr(demo.paths, "ensure_data_dirs", lambda: None)
    with pytest.raises(PermissionError): 
        monkeypatch.setattr(demo.paths, "DB_PATH", tmp_path / "outside"); demo.reset_demo_db()
    monkeypatch.setattr(demo.paths, "DB_PATH", data)
    with pytest.raises(PermissionError): demo.reset_demo_db()
    monkeypatch.setattr(demo.paths, "DB_PATH", data / "db")
    with pytest.raises(FileNotFoundError): demo.reset_demo_db("")
    dbp = data / "db"; dbp.write_bytes(b"x")
    with pytest.raises(ValueError): demo.reset_demo_db(dbp)
    # seed at filesystem root would be rejected only after existence; don't touch root
