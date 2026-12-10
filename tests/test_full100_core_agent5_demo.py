from __future__ import annotations

import sys
import types

from app_core import demo


def test_reset_demo_db_swallows_db_close_and_conn_reset_errors(monkeypatch, tmp_path):
    seed = tmp_path / "seed_demo.db"
    seed.write_bytes(b"SQLite format 3\x00seed")
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "spms.db"
    db_path.write_bytes(b"SQLite format 3\x00old")

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(demo.paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(demo.paths, "DB_PATH", db_path)
    monkeypatch.setattr(demo.paths, "ensure_data_dirs", lambda: None)

    class FakeDbModule(types.ModuleType):
        def __init__(self):
            super().__init__("app_core.db")
            self._conn = object()

        def close(self):
            raise RuntimeError("close failed")

        def __setattr__(self, name, value):
            if name == "_conn" and name in self.__dict__:
                raise RuntimeError("conn reset failed")
            super().__setattr__(name, value)

    fake_db = FakeDbModule()
    # Ensure the attribute exists so the __setattr__ guard triggers on reset.
    super(types.ModuleType, fake_db).__setattr__("_conn", object())
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db)
    # Also patch package attribute for `from . import db as dbmod` resolution.
    import app_core

    monkeypatch.setattr(app_core, "db", fake_db, raising=False)

    result = demo.reset_demo_db(seed_db_path=seed)

    assert result["ok"] is True
    assert result["db_path"] == str(db_path.resolve(strict=False))
    assert result["seed_path"] == str(seed.resolve(strict=False))
    assert db_path.exists()
    # The DB file was replaced with the seed contents despite close/reset errors.
    assert db_path.read_bytes() == b"SQLite format 3\x00seed"
