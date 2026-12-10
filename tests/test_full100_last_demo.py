from __future__ import annotations

import sys
from pathlib import Path

from app_core import db, paths
from app_core import demo as demo_mod


def test_reset_demo_db_outer_except_when_db_import_fails(tmp_path, monkeypatch):
    # Covers src/app_core/demo.py lines 154-156
    # Setup isolated data dir / db path. ensure_data_dirs() will recompute DB_PATH as DATA_DIR/property_manager.db
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "property_manager.db"
    seed = data_dir / "seed.db"
    seed.write_bytes(b"SQLite format 3\x00" + b"seed")
    db_path.write_bytes(b"SQLite format 3\x00" + b"old")

    monkeypatch.setattr(paths, "DATA_DIR", data_dir, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", db_path, raising=False)
    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)

    # Make `from . import db as dbmod` fail inside reset_demo_db
    monkeypatch.setitem(sys.modules, "app_core.db", None)

    # Should still copy seed over db_path despite db import failure
    res = demo_mod.reset_demo_db(seed_db_path=seed)
    assert isinstance(res, dict)
    assert db_path.exists()
    assert db_path.read_bytes() == seed.read_bytes()
