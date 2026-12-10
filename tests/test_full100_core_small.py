from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from app_core import db, demo, entitlements, services, support
from app_core.services import billing_docs


def test_billing_docs_mirror_exception_is_swallowed(monkeypatch, tmp_path):
    # cover 73-74
    monkeypatch.setattr(billing_docs, "_invoice_dir", lambda: tmp_path)
    import app_core.storage as storage
    monkeypatch.setattr(storage, "mirror_local_file_to_storage", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    # should not raise despite mirror failure
    out = billing_docs._write_confined_invoice_file("inv_1.txt", "hello")
    assert out.endswith("inv_1.txt")
    assert (tmp_path / "inv_1.txt").exists()


def test_support_record_report_mirror_exception_swallowed(monkeypatch, tmp_path):
    # cover 414-415
    monkeypatch.setattr(support, "SUPPORT_REPORTS_DIR", tmp_path / "reports")
    import app_core.storage as storage
    monkeypatch.setattr(storage, "mirror_local_file_to_storage", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    p = support.record_support_report({"id": "r1", "message": "hello"})
    assert p.exists()
    assert p.read_text(encoding="utf-8")


def test_demo_reset_exception_paths(monkeypatch, tmp_path):
    # cover 152-156,167-169 by making close/replace/unlink fail
    seed = tmp_path / "seed.db"
    conn = sqlite3.connect(str(seed))
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    db_path = tmp_path / "app.db"
    # create target db file so copy/replace acts on it
    db_path.write_bytes(b"old")

    import app_core.db as dbmod
    import app_core.paths as paths

    monkeypatch.setattr(paths, "DB_PATH", db_path)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    # ensure _conn exists so setattr(_conn,None) happens; close raises (152-153)
    dbmod._conn = object()

    def bad_close():
        raise RuntimeError("close boom")
    monkeypatch.setattr(dbmod, "close", bad_close)

    # Make os.replace fail to trigger finally/cleanup; but we need copy2 to work
    def bad_replace(src, dst):
        raise RuntimeError("replace boom")
    monkeypatch.setattr(os, "replace", bad_replace)
    # Make Path.unlink raise when called for tmp file
    real_unlink = Path.unlink
    def bad_unlink(self, *a, **k):
        if str(self).endswith(".reset_tmp"):
            raise RuntimeError("unlink boom")
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", bad_unlink)

    with pytest.raises(RuntimeError, match="replace boom"):
        demo.reset_demo_db(seed_db_path=seed)


def test_entitlements_safe_count_none_row(monkeypatch, clean_db):
    # cover 134: query_one returns None
    import app_core.db as dbmod
    monkeypatch.setattr(dbmod, "query_one", lambda sql, params=(): None)
    assert entitlements._safe_count("SELECT 1") == 0


def test_services_init_compat_aliases(monkeypatch):
    # cover services/__init__ lines 60,63-64 by reloading module with a fake printer module
    import importlib
    import sys
    import types

    fake = types.ModuleType("modules._utils.printers")
    fake._print_raw = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "modules._utils.printers", fake)
    # reload services package module
    import app_core.services as svc
    reloaded = importlib.reload(svc)
    assert hasattr(reloaded, "_print_raw")

    # exception path 63-64
    broken = types.ModuleType("modules._utils.printers")
    # no _print_raw attribute -> getattr will raise? actually getattr has no default so AttributeError
    monkeypatch.setitem(sys.modules, "modules._utils.printers", broken)
    reloaded2 = importlib.reload(svc)
    # module should still import fine
    assert hasattr(reloaded2, "init_db")
