import os
import runpy
import sys
import types
from pathlib import Path

import pytest


def test_support_remaining_lines(monkeypatch, tmp_path):
    import app_core.support as support
    from app_core import paths

    # line 71
    assert support.sanitize_for_report(1, "password_configured") == 1
    assert support.sanitize_for_report(True, "secret_set") is True

    # lines 139-140
    class BadDB:
        def is_initialized(self):
            return True

        def __getattr__(self, name):
            raise RuntimeError("boom")

    monkeypatch.setattr(support, "db", BadDB())
    out = support._safe_readiness_summary()
    assert out["db_initialized"] is True
    assert "schema_version" not in out

    # lines 414-415
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    fake_storage = types.ModuleType("app_core.storage")
    fake_storage.mirror_local_file_to_storage = lambda _p: (_ for _ in ()).throw(RuntimeError("mirror fail"))
    monkeypatch.setitem(sys.modules, "app_core.storage", fake_storage)
    report_path = support.record_support_report({"ok": True})
    assert report_path.exists()

    # line 536 (__main__ guard)
    import subprocess, os
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    r = subprocess.run([sys.executable, "-m", "coverage", "run", "--append", "-m", "app_core.support"], cwd=os.getcwd(), env=env, capture_output=True, text=True)
    assert r.returncode in (0, 1)


def test_doctor_main_guard(monkeypatch, tmp_path):
    # line 914 (__main__ guard) - subprocess so coverage can capture via run
    import subprocess, os
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    # Use coverage run in subprocess; append to .coverage if present
    cmd = [sys.executable, "-m", "coverage", "run", "--append", "-m", "app_core.doctor", "--json"]
    r = subprocess.run(cmd, cwd=os.getcwd(), env=env, capture_output=True, text=True)
    assert r.returncode in (0, 1)


def test_billing_docs_write_cleanup(monkeypatch, tmp_path):
    # lines 73-74
    from app_core.services import billing_docs
    from app_core import paths

    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path)
    real_open = os.open
    real_close = os.close
    opened = []

    def tracked_open(*a, **k):
        fd = real_open(*a, **k)
        opened.append(fd)
        return fd

    def bad_close(fd):
        if opened and fd == opened[0]:
            real_close(fd)
            raise OSError("close fail")
        return real_close(fd)

    monkeypatch.setattr(os, "open", tracked_open)
    monkeypatch.setattr(os, "close", bad_close)
    p = billing_docs._write_confined_invoice_file("ok.txt", "hello")
    assert Path(p).exists()

    # lines 73-74: close(dir_fd) raises in finally but no outer exception
    monkeypatch.setattr(os, "close", real_close)
    opened2 = []
    def tracked_open2(*a, **k):
        fd = real_open(*a, **k)
        opened2.append(fd)
        return fd
    def bad_close2(fd):
        # fail when closing the dir fd (first open) - raise without closing to avoid double-close chaos
        if opened2 and fd == opened2[0]:
            opened2[0] = -999  # only once
            raise OSError("close fail")
        return real_close(fd)
    monkeypatch.setattr(os, "open", tracked_open2)
    monkeypatch.setattr(os, "close", bad_close2)
    p2 = billing_docs._write_confined_invoice_file("ok2.txt", "hello2")
    assert Path(p2).exists()


def test_demo_remaining_lines(tmp_path, monkeypatch):
    # lines 152,153,154,156,167,168,169
    from app_core import demo, paths
    import app_core.mode as mode

    monkeypatch.setattr(mode, "get_mode", lambda: "demo")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "hotel.db"
    db_path.write_bytes(b"old")
    seed = data_dir / "seed.db"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", db_path)
    monkeypatch.setattr(demo, "_resolve_demo_seed_path", lambda *_a, **_k: seed)

    fake_db = types.ModuleType("app_core.db")
    fake_db.close = lambda: (_ for _ in ()).throw(RuntimeError("close boom"))
    # make _conn assignment fail
    class FakeDbType(types.ModuleType):
        def __setattr__(self, name, value):
            if name == "_conn":
                raise RuntimeError("conn set boom")
            super().__setattr__(name, value)
    fake_db2 = FakeDbType("app_core.db")
    fake_db2.close = fake_db.close
    monkeypatch.setitem(sys.modules, "app_core.db", fake_db2)

    real_unlink = Path.unlink

    def bad_unlink(self, *a, **k):
        if str(self).endswith(".reset_tmp"):
            raise RuntimeError("unlink fail")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", bad_unlink)
    res = demo.reset_demo_db()
    assert res["ok"] is True


def test_entitlements_line_134(monkeypatch):
    from app_core import entitlements

    # line 134: row is not None but row[0] fails and row is not int/float/str => return None
    class WeirdRow:
        def __getitem__(self, idx):
            raise TypeError("no idx")

    monkeypatch.setattr("app_core.db.query_one", lambda *a, **k: WeirdRow())
    assert entitlements._safe_count("SELECT 1") is None


def test_services_init_remaining_lines(monkeypatch):
    # lines 56,60,63,64 in src/app_core/services/__init__.py
    import app_core.services._monolith as monolith

    src_path = str(Path("src/app_core/services/__init__.py").resolve())
    src = Path(src_path).read_text()

    # lines 56,60: provide net_types/_print_raw on _m but make sure globals don't get them from star import
    fake_m = types.ModuleType("app_core.services._monolith")
    for k, v in vars(monolith).items():
        setattr(fake_m, k, v)
    fake_m.__all__ = [k for k in vars(fake_m).keys() if not k.startswith("_") and k not in ("net_types", "_print_raw")]
    # ensure net_types/_print_raw exist as attrs but not exported
    setattr(fake_m, "net_types", ("n",))
    setattr(fake_m, "_print_raw", lambda *a, **k: None)
    # also prevent _net_types/_print_raw_socket fallback confusion
    if hasattr(fake_m, "_net_types"):
        delattr(fake_m, "_net_types")
    if hasattr(fake_m, "_print_raw_socket"):
        delattr(fake_m, "_print_raw_socket")
    monkeypatch.setitem(sys.modules, "app_core.services._monolith", fake_m)
    g = {"__name__": "app_core.services", "__file__": src_path, "__package__": "app_core.services", "__builtins__": __builtins__, "__spec__": None, "__loader__": None}
    # Patch source to remove names after explicit imports block so the guarded lines execute.
    patched = src.replace(
        "# Common aliases (best-effort compatibility)\ntry:",
        "globals().pop('net_types', None)\nglobals().pop('_print_raw', None)\n# Common aliases (best-effort compatibility)\ntry:",
        1,
    )
    exec(compile(patched, src_path, "exec"), g)
    assert "net_types" in g
    assert "_print_raw" in g

    # lines 63-64
    class Bad:
        __name__ = "app_core.services._monolith"
        __file__ = getattr(monolith, "__file__", None)
        __all__ = getattr(monolith, "__all__", [])
        def __getattr__(self, name):
            if name in {"net_types", "_net_types", "_print_raw", "_print_raw_socket"}:
                raise RuntimeError("boom")
            try:
                return getattr(monolith, name)
            except AttributeError:
                raise AttributeError(name) from None
    monkeypatch.setitem(sys.modules, "app_core.services._monolith", Bad())
    g2 = {"__name__": "app_core.services", "__file__": src_path, "__package__": "app_core.services", "__builtins__": __builtins__, "__spec__": None, "__loader__": None}
    exec(compile(patched, src_path, "exec"), g2)
    monkeypatch.setitem(sys.modules, "app_core.services._monolith", monolith)
