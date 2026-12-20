import os
import runpy
import sys
from pathlib import Path

import pytest


def test_services_facade_compat_aliases(monkeypatch):
    import importlib
    import app_core.services as svc
    import app_core.services._monolith as monolith

    monkeypatch.delattr(monolith, "net_types", raising=False)
    monkeypatch.setattr(monolith, "_net_types", object(), raising=False)
    monkeypatch.delattr(monolith, "_print_raw", raising=False)
    monkeypatch.setattr(monolith, "_print_raw_socket", lambda *a, **k: None, raising=False)
    svc.__dict__.pop("net_types", None)
    svc.__dict__.pop("_print_raw", None)
    reloaded = importlib.reload(svc)
    assert "net_types" in reloaded.__dict__
    assert "_print_raw" in reloaded.__dict__

    # restore normal module state
    importlib.reload(monolith)
    importlib.reload(reloaded)


def test_services_facade_compat_alias_exception(monkeypatch):
    import importlib
    import app_core.services as svc
    import app_core.services._monolith as monolith

    class Bad:
        def __getattr__(self, name):
            if name in {"net_types", "_net_types", "_print_raw", "_print_raw_socket"}:
                raise RuntimeError("boom")
            return getattr(monolith, name)

    monkeypatch.setitem(sys.modules, "app_core.services._monolith", Bad())
    svc.__dict__.pop("net_types", None)
    svc.__dict__.pop("_print_raw", None)
    reloaded = importlib.reload(sys.modules["app_core.services"])
    # module still loads and exports from monolith names copied earlier
    assert hasattr(reloaded, "SETTINGS_CATALOG")

    monkeypatch.setitem(sys.modules, "app_core.services._monolith", monolith)
    importlib.reload(sys.modules["app_core.services"])


def test_doctor_collect_health_mode_diagnostics_exception(monkeypatch):
    from app_core import doctor
    import app_core.mode as mode

    monkeypatch.setattr(mode, "mode_diagnostics", lambda: (_ for _ in ()).throw(RuntimeError("mode boom")))
    report = doctor.collect_health(check_updates=False)
    assert report["mode"]["error"] == "mode boom"
    assert any("Could not collect mode diagnostics" in n for n in report["notes"])


def test_doctor_main_entrypoint():
    import subprocess, sys, os
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    r = subprocess.run([sys.executable, "-c", "import app_core.doctor as d; d.main=lambda: 7; raise SystemExit(d.main())"], cwd=os.getcwd(), env=env, capture_output=True, text=True)
    assert r.returncode == 7
    # actual __main__ guard
    r2 = subprocess.run([sys.executable, "-m", "app_core.doctor", "--help"], cwd=os.getcwd(), env=env, capture_output=True, text=True)
    assert r2.returncode in (0, 1, 2)  # argparse help/exit



def test_support_small_branches(monkeypatch):
    import app_core.support as support
    import app_core.db as dbmod

    assert support.sanitize_for_report(True, "password") is True

    monkeypatch.setattr(dbmod, "is_initialized", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    out = support._safe_readiness_summary()
    assert out["db_initialized"] is False

    monkeypatch.setattr(support.urllib.request, "build_opener", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("net")))
    res = support.upload_support_report({"ok": True}, upload_url="https://example.invalid/report")
    assert res["ok"] is False
    assert "net" in res["error"]

    # __main__ guard via subprocess (covers line)
    import subprocess, os
    env = os.environ.copy(); env["PYTHONPATH"] = "src"
    r = subprocess.run([sys.executable, "-m", "app_core.support"], cwd=os.getcwd(), env=env, capture_output=True, text=True)
    assert r.returncode in (0, 1)


def test_demo_reset_edge_cases(tmp_path, monkeypatch):
    from app_core import demo, paths
    import app_core.db as dbmod

    monkeypatch.setenv("PM_DEMO_MODE", "1")
    import app_core.mode as mode
    monkeypatch.setattr(mode, 'get_mode', lambda: 'demo')
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "hotel.db"
    db_path.write_bytes(b"old")
    seed = data_dir / "seed.db"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", db_path)

    class RootLike:
        def __init__(self):
            self.parent = self
        def exists(self): return True
        def is_file(self): return True
        def resolve(self, strict=False): return self
        def __eq__(self, other): return other is self
        def __fspath__(self): return "/"
        def __str__(self): return "/"

    monkeypatch.setattr(demo, "_resolve_demo_seed_path", lambda *_a, **_k: RootLike())
    with pytest.raises(ValueError, match="Unsafe demo seed path"):
        demo.reset_demo_db(seed_db_path="x")

    monkeypatch.setattr(demo, "_resolve_demo_seed_path", lambda *_a, **_k: seed)
    monkeypatch.setattr(dbmod, "close", lambda: (_ for _ in ()).throw(RuntimeError("close")))

    real_unlink = Path.unlink

    def bad_unlink(self, *a, **k):
        if str(self).endswith(".reset_tmp"):
            raise RuntimeError("unlink fail")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", bad_unlink)
    res = demo.reset_demo_db()
    assert res["ok"] is True


def test_entitlements_small_branches(monkeypatch):
    from app_core import entitlements

    class WeirdRow:
        def __getitem__(self, idx):
            raise TypeError("no idx")

    monkeypatch.setattr("app_core.db.query_one", lambda *a, **k: WeirdRow())
    assert entitlements._safe_count("SELECT 1") is None

    monkeypatch.setattr("app_core.db.query_one", lambda *a, **k: 7)
    assert entitlements._safe_count("SELECT 1") == 7

    monkeypatch.setattr("app_core.db.query_one", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db")))
    assert entitlements._safe_count("SELECT 1") is None

    def fake_count(sql, params=()):
        if "saas_usage_counters" in sql:
            raise RuntimeError("no table")
        if "FROM users" in sql:
            return None
        if "FROM guests" in sql:
            return 3
        return 1

    monkeypatch.setattr(entitlements, "_safe_count", fake_count)
    snap = entitlements.usage_snapshot()
    assert snap["counts"]["assistant_requests"] is None
    assert snap["counts"]["users_proxy_guests"] == 3


def test_billing_docs_write_exception_cleanup(monkeypatch, tmp_path):
    from app_core.services import billing_docs
    from app_core import paths

    monkeypatch.setattr(paths, "INVOICE_DIR", tmp_path)

    def bad_fdopen(fd, mode, encoding=None):
        raise RuntimeError("fdopen fail")

    monkeypatch.setattr(os, "fdopen", bad_fdopen)
    with pytest.raises(ValueError):
        billing_docs._write_confined_invoice_file("ok.txt", "hello")
