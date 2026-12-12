from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app_core import db, services
from app_core import commands as cmd
from app_core.commands import ActionContext, ActionError



def test_commands_float_required_missing():
    # commands.py 211
    with pytest.raises(ActionError) as e:
        cmd._float(None, field_name="rate", required=True)
    assert "rate is required" in str(e.value)


def test_commands_inventory_for_none_and_resolve_barcode_empty():
    # 256
    assert cmd._inventory_for(None) == {}
    # 287: barcode value resolves to no match -> None
    # use a value that doesn't exist; _resolve_barcode will try lookup and return None
    assert cmd._resolve_barcode("NO-SUCH-BARCODE-XYZ") is None


def test_commands_walkin_keys_includes_nested_command_key(monkeypatch):
    # 369
    import app_core.action_registry as ar

    nested = SimpleNamespace(name="qty", command_key="quantity", aliases=["q"])
    spec = SimpleNamespace(nested=(nested,))
    monkeypatch.setattr(ar, "input_spec", lambda action, field: spec if (action, field) == ("complete_walkin_sale", "items") else None)
    keys = cmd._walkin_keys("qty")
    assert "quantity" in keys
    assert "q" in keys


def test_commands_create_reservation_negative_rate_and_deposit(clean_db):
    # 568, 588
    r1 = cmd.execute_action("create_reservation", {
        "guest_name": "G",
        "room_id": 1,
        "check_in": "2026-12-01",
        "check_out": "2026-12-02",
        "rate": -1,
    }, context=ActionContext(unlocked=True, confirmed=True))
    assert r1.ok is False
    assert "rate cannot be negative" in str(r1.error)

    r2 = cmd.execute_action("create_reservation", {
        "guest_name": "G",
        "room_id": 1,
        "check_in": "2026-12-01",
        "check_out": "2026-12-02",
        "rate": 100,
        "deposit": -5,
    }, context=ActionContext(unlocked=True, confirmed=True))
    assert r2.ok is False
    assert "deposit cannot be negative" in str(r2.error)


def test_commands_check_for_updates_limit_timeout_fallback(monkeypatch):
    # 637, 640
    from app_core import updater

    captured = {}

    def fake_check_for_updates(*, branch, limit, timeout):
        captured["branch"] = branch
        captured["limit"] = limit
        captured["timeout"] = timeout
        return {"ok": True}

    monkeypatch.setattr(updater, "check_for_updates", fake_check_for_updates)
    # make _int return None to hit the fallback branches
    import app_core.commands as cmd
    real_int = cmd._int
    def fake_int(value, *, field_name, default=None, required=False):
        if field_name in {"limit", "timeout"}:
            return None
        return real_int(value, field_name=field_name, default=default, required=required)
    monkeypatch.setattr(cmd, "_int", fake_int)
    res = cmd._check_for_updates({}, ActionContext())
    assert res["result"]["ok"] is True
    assert captured["limit"] == 20
    assert captured["timeout"] == 12


def test_commands_read_limit_none_fallback(monkeypatch):
    # 715
    import app_core.commands as cmd
    real_int = cmd._int
    monkeypatch.setattr(cmd, "_int", lambda *a, **k: None)
    assert cmd._read_limit("x", field_name="limit", default=7, minimum=1, maximum=10) == 7
    monkeypatch.setattr(cmd, "_int", real_int)


def test_commands_session_unlocked_false_paths(monkeypatch):
    # 1129
    import app_core.commands as cmd

    class NoProvider:
        pass

    monkeypatch.setattr(cmd, "_service_provider", lambda: NoProvider())
    assert cmd._session_unlocked() is False

    class BadProvider:
        def is_session_unlocked(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(cmd, "_service_provider", lambda: BadProvider())
    assert cmd._session_unlocked() is False


def test_commands_unlock_and_session_or_auth_satisfied(monkeypatch):
    # 1164, 1217
    import app_core.commands as cmd

    # _unlock_satisfied: service password verified path
    monkeypatch.setattr(cmd, "_session_unlocked", lambda: False)
    monkeypatch.setattr(cmd, "_service_password_verified", lambda ctx, proofs: True)
    ctx = ActionContext(unlocked=False, confirmed=False)
    assert cmd._unlock_satisfied(ctx, {}) is True

    # _session_or_auth_satisfied: session_unlocked() fallback returns True
    monkeypatch.setattr(cmd, "_session_unlocked", lambda: True)
    ctx2 = ActionContext(actor="", actor_user_id=None, session_id=None, unlocked=False)
    assert cmd._session_or_auth_satisfied(ctx2, {}) is True


def test_commands_demo_mode_blocks_destructive(monkeypatch):
    # 1261
    import app_core.commands as cmd
    monkeypatch.setattr(cmd, "_demo_mode_active", lambda: True)
    # pick a known non-read action; create_reservation is a write
    res = cmd.execute_action("create_reservation", {"guest_name":"G","room_id":1,"check_in":"2026-12-01","check_out":"2026-12-02","rate":100}, context=ActionContext(demo_mode=True, unlocked=True, confirmed=True))
    assert res.ok is False
    assert res.error is not None
    assert "demo mode" in str(res.error).lower() or res.error.code == "denied"


def test_mcp_server_register_no_match_returns_false():
    # mcp_server.py 375
    from app_core import mcp_server

    class NoTool:
        pass

    assert mcp_server._register_mcp_tool(NoTool(), "x", "desc", lambda: None) is False


def test_mcp_server_http_call_tool_bad_json_and_unknown_tool(monkeypatch):
    # mcp_server.py 454-455, 464
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app_core import mcp_server

    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "tok")
    srv = mcp_server.MCPServer()
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router(server=srv))
    client = TestClient(app)

    # bad json body -> body={} branch (454-455), then unknown tool => 404 (464)
    r = client.post(
        "/mcp/tools/nope/call",
        headers={"Authorization": "Bearer tok", "Content-Type": "application/json"},
        content="{not-json",
    )
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "unknown_tool"


def test_mcp_server_main_list_tools(monkeypatch, capsys):
    # covers main() list-tools path (541 is __main__ guard; see subprocess test not needed)
    from app_core import mcp_server

    rc = mcp_server.main(["--list-tools"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert isinstance(data, list)
    assert any(t.get("name") == "mcp_status" for t in data)


def test_jobs_idempotency_race_returns_existing(clean_db):
    # jobs.py 373
    from app_core.jobs import SQLiteJobQueue
    from app_core import db

    q = SQLiteJobQueue(conn_provider=db.connect)
    existing = q.enqueue("sms.send", {"to": "1"}, tenant_id="t1", idempotency_key="k1")
    # force the insert path to raise, but _get_by_idempotency to return existing
    real_get = q._get_by_idempotency

    class FakeConn:
        def execute(self, *a, **k):
            raise RuntimeError("constraint")

    real_get = q._get_by_idempotency
    # Make execute raise on INSERT to simulate race, but real get_by_idempotency finds existing.
    class WrapConn:
        def __init__(self, inner):
            self._inner = inner
            self.in_transaction = False
        def execute(self, sql, params=()):
            if str(sql).strip().upper().startswith("INSERT INTO SAAS_JOBS"):
                raise RuntimeError("unique conflict")
            return self._inner.execute(sql, params)
        def commit(self):
            return self._inner.commit()
        def close(self):
            return self._inner.close()

    q._connect = lambda: WrapConn(db.connect())
    q._get_by_idempotency = real_get
    got = q.enqueue("sms.send", {"to": "1"}, tenant_id="t1", idempotency_key="k1")
    assert got.id == existing.id


def test_jobs_dequeue_no_tenant(clean_db):
    # jobs.py 382
    from app_core.jobs import SQLiteJobQueue
    from app_core import db

    q = SQLiteJobQueue(conn_provider=db.connect)
    q.enqueue("job.a", {"x": 1}, tenant_id="t1")
    got = q.dequeue()  # tenant_id None -> covers line 382 branch
    assert got is not None
    assert got.type == "job.a"


def test_demo_reset_exception_swallow_paths(monkeypatch, tmp_path):
    # demo.py 152-153,154-156
    from app_core import demo, paths

    seed = tmp_path / "seed.db"
    seed.write_bytes(b"SQLite format 3\x00" + b"x" * 100)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "spms.db"
    db_path.write_bytes(b"old")

    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(paths, "DB_PATH", db_path)

    import types, sys, builtins

    class WeirdModule(types.ModuleType):
        def __setattr__(self, name, value):
            if name == "_conn":
                raise RuntimeError("nope")
            super().__setattr__(name, value)

    fake_dbmod2 = WeirdModule("app_core.db")
    fake_dbmod2.close = lambda: (_ for _ in ()).throw(RuntimeError("close fail"))
    monkeypatch.setitem(sys.modules, "app_core.db", fake_dbmod2)
    res = demo.reset_demo_db(seed_db_path=seed)
    from pathlib import Path
    actual_db = Path(res["db_path"])
    assert actual_db.exists()
    assert actual_db.read_bytes() != b"old"

    # outer except 154-156: import of app_core.db fails
    actual_db.write_bytes(b"old2")
    monkeypatch.delitem(sys.modules, "app_core.db", raising=False)
    real_import = builtins.__import__

    def bad_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app_core.db" or (level == 1 and name == "db" and fromlist and "close" not in str(fromlist)):
            # only block the demo import; be narrow
            raise ImportError("blocked")
        return real_import(name, globals, locals, fromlist, level)

    # simpler: make the module object raise during `from . import db as dbmod`
    # by putting a broken loader-like object is hard; instead monkeypatch __import__
    # but be very narrow
    def bad_import2(name, globals=None, locals=None, fromlist=(), level=0):
        # demo does: from . import db as dbmod (name='db', level=1, fromlist=('db',...) varies)
        if level == 1 and name == "db" and globals and globals.get("__name__") == "app_core.demo":
            raise ImportError("blocked")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", bad_import2)
    res2 = demo.reset_demo_db(seed_db_path=seed)
    assert actual_db.read_bytes() != b"old2"
    assert isinstance(res2, dict)
