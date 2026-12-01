"""Tests for cloud SaaS foundations (mode, entitlements, storage, demo)."""

from __future__ import annotations


# --- Mode ---
def test_mode_default_local(monkeypatch):
    from app_core import mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    assert mode.is_local() is True
    assert mode.is_demo() is False
    assert mode.is_cloud() is False


def test_mode_env_override(monkeypatch):
    from app_core import mode

    monkeypatch.setenv("SPMS_MODE", "demo")
    assert mode.get_mode() == "demo"
    assert mode.is_demo() is True
    monkeypatch.setenv("SPMS_MODE", "cloud")
    assert mode.get_mode() == "cloud"
    assert mode.is_cloud() is True
    monkeypatch.setenv("SPMS_MODE", "invalid")
    assert mode.get_mode() == "local"


def test_mode_diagnostics(monkeypatch):
    from app_core import mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    d = mode.mode_diagnostics()
    assert d["mode"] == "local"
    assert d["source"] in ("default", "env", "invalid_env")
    assert "supported_modes" in d


# --- Entitlements ---
def test_local_mode_is_default_entitlements(monkeypatch):
    from app_core import entitlements, mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    plan = entitlements.get_plan()
    assert plan["name"] == "local_free"
    assert plan["unlimited"] is True


def test_check_limit_allows_in_local_mode(monkeypatch):
    from app_core import entitlements, mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    result = entitlements.check_limit("rooms", requested=999999, current=999999)
    assert result["allowed"] is True
    assert result["reason"] == "local_mode_allow"
    assert result["plan"] == "local_free"


def test_check_limit_result_shape():
    from app_core import entitlements

    result = entitlements.check_limit("pos_items", requested=1, current=0, mode="local")
    for key in ("allowed", "resource", "current", "limit", "remaining", "plan", "mode", "reason"):
        assert key in result


def test_usage_snapshot_best_effort(clean_db):
    from app_core import entitlements

    snap = entitlements.usage_snapshot()
    assert isinstance(snap, dict)
    counts = snap.get("counts", snap)
    for k in ("rooms", "guests", "reservations", "pos_items"):
        assert k in counts
        assert isinstance(counts[k], int)


def test_entitlement_diagnostics_local_default(monkeypatch, clean_db):
    from app_core import entitlements, mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"
    diag = entitlements.entitlement_diagnostics()
    assert diag["mode"] == "local"
    assert diag["plan"]["name"] == "local_free"
    assert diag["enforcement"] == "disabled_in_local"
    assert "usage" in diag


def test_demo_plan_has_limits():
    from app_core import entitlements

    plan = entitlements.get_plan("demo")
    assert plan["name"] == "demo"
    assert plan["unlimited"] is False
    assert plan["limits"]["rooms"] == 10


def test_check_limit_demo_enforces_scaffold():
    from app_core import entitlements

    result = entitlements.check_limit("rooms", requested=1, current=10, mode="demo")
    assert result["mode"] == "demo"
    assert result["allowed"] is False
    assert result["reason"] == "limit_exceeded"


def test_saas_scaffold_tables_exist(clean_db):
    from app_core import db

    for table in ("saas_plans", "saas_tenants", "saas_usage_counters"):
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        )
        assert row is not None, f"missing table: {table}"


# --- Storage ---
def test_storage_localfs_roundtrip(tmp_path):
    from app_core.storage import LocalFSStorage

    backend = LocalFSStorage(tmp_path)
    key = "exports/test.txt"
    ref = backend.put_bytes(key, b"hello")
    assert ref.endswith("exports/test.txt") or ref.endswith("test.txt")
    assert backend.exists(key) is True
    assert backend.get_bytes(key) == b"hello"
    p = backend.path(key)
    assert p.endswith("test.txt")
    listed = backend.list("exports")
    assert any("test.txt" in x for x in listed)
    assert backend.delete(key) is True
    assert backend.exists(key) is False


def test_storage_confinement(tmp_path):
    from app_core.storage import LocalFSStorage

    s = LocalFSStorage(tmp_path)
    # ".." is sanitized; key stays inside base dir, so missing file raises FileNotFoundError
    try:
        s.get_bytes("../outside.txt")
        assert False, "expected error"
    except (ValueError, FileNotFoundError):
        pass


# --- Demo ---
def test_demo_is_demo_mode(monkeypatch):
    from app_core import demo, mode

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert demo.is_demo_mode() is False
    monkeypatch.setenv("SPMS_MODE", "demo")
    assert mode.get_mode() == "demo"
    assert demo.is_demo_mode() is True


def test_demo_guard_blocks_dangerous_actions(monkeypatch):
    from app_core import demo

    monkeypatch.setenv("SPMS_MODE", "demo")
    allowed, reason = demo.demo_guard("update_apply")
    assert allowed is False
    assert "blocked" in reason.lower() or "demo" in reason.lower()
    allowed2, _ = demo.demo_guard("read_dashboard")
    assert allowed2 is True
    monkeypatch.setenv("SPMS_MODE", "local")
    allowed3, _ = demo.demo_guard("update_apply")
    assert allowed3 is True


def test_demo_reset_db_refuses_when_not_demo(monkeypatch, tmp_path):
    from app_core import demo

    monkeypatch.delenv("SPMS_MODE", raising=False)
    seed = tmp_path / "seed.db"
    seed.write_bytes(b"SQLite format 3\x00")
    try:
        demo.reset_demo_db(seed_db_path=str(seed))
        assert False, "expected error"
    except (RuntimeError, PermissionError):
        pass
