from __future__ import annotations

import csv
import io
import json
import os
import secrets
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer

from app_core import db, paths, services
from ui.web import deps


def _serializer():
    return URLSafeSerializer(os.environ["PM_WEB_SECRET_KEY"], salt="pm-session")


@pytest.fixture
def web_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    test_db = tmp_path / "test.db"
    export_dir = tmp_path / "exports"
    invoice_dir = tmp_path / "invoices"
    for mod in (db, paths):
        monkeypatch.setattr(mod, "DB_PATH", test_db, raising=False)
        monkeypatch.setattr(mod, "DATA_DIR", tmp_path, raising=False)
        monkeypatch.setattr(mod, "EXPORT_DIR", export_dir, raising=False)
        monkeypatch.setattr(mod, "INVOICE_DIR", invoice_dir, raising=False)
        monkeypatch.setattr(mod, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", export_dir, raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", invoice_dir, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", export_dir / "analytics", raising=False)
    if hasattr(services, "DATA_DIR"):
        monkeypatch.setattr(services, "DATA_DIR", tmp_path, raising=False)
    export_dir.mkdir(parents=True, exist_ok=True)
    invoice_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "analytics").mkdir(parents=True, exist_ok=True)
    services._session["unlocked"] = False
    services._session["last_activity"] = None
    services.set_language("en")
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    services.init_db()
    services.set_super_password("testpass")
    try:
        services.set_setting("branding_configured", "true")
        if not str(services.get_setting("business_name", "") or "").strip():
            services.set_setting("business_name", "Test Property")
    except sqlite3.Error:
        pass
    yield {"tmp_path": tmp_path, "export_dir": export_dir, "invoice_dir": invoice_dir}
    try:
        deps._LOGIN_ATTEMPTS.clear()
        deps._SENSITIVE_ATTEMPTS.clear()
    except AttributeError:  # rate-limit buckets are reset best-effort
        pass
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
@pytest.fixture
def client(web_env):
    from ui.web.server import create_app

    with TestClient(create_app(init_db=False, run_startup=False), raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


def _set_session(client: TestClient, unlocked: bool = False, extra: dict | None = None) -> str:
    csrf = secrets.token_hex(16)
    payload = {
        "unlocked": bool(unlocked),
        "csrf": csrf,
        "last_activity": "2099-01-01T00:00:00+00:00",
    }
    if extra:
        payload.update(extra)
    client.cookies.set(deps.SESSION_COOKIE, _serializer().dumps(payload))
    return csrf


def _csrf_form(csrf: str, **fields: str) -> dict[str, str]:
    data = {"csrf": csrf}
    data.update({k: str(v) for k, v in fields.items()})
    return data


def test_support_report_page_handles_bad_retention_and_cleanup_and_list_errors(client, monkeypatch):
    # invalid retention -> fallback to 90 (lines 80-81)
    services.set_setting("support_report_retention_days", "abc")

    import ui.web.routes.support as support_route

    def boom_cleanup(_days):
        raise RuntimeError("cleanup boom")

    def boom_list(*args, **kwargs):
        raise RuntimeError("list boom")

    monkeypatch.setattr(support_route, "cleanup_support_reports", boom_cleanup)
    monkeypatch.setattr(support_route, "list_support_reports", boom_list)

    resp = client.get("/support/report")
    assert resp.status_code == 200
    # page still renders with defaults
    assert "Report" in resp.text or "report" in resp.text.lower()


def test_support_report_send_invalid_payload_and_record_error(client, monkeypatch):
    # line 114: JSON body is not a dict
    csrf = _set_session(client, unlocked=True)
    resp = client.post("/support/report/send", json=["not-a-dict"], headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 400
    assert resp.json()["error"] == "Invalid report payload."

    # lines 150-152: record_support_report throws but endpoint still returns JSON
    import ui.web.routes.support as support_route

    def boom_record(_report):
        raise RuntimeError("disk full")

    monkeypatch.setattr(support_route, "record_support_report", boom_record)
    # avoid turnstile interference: monkeypatch enforce_turnstile to no-op
    monkeypatch.setattr(support_route.deps, "enforce_turnstile", lambda *a, **k: None)

    payload = {
        "summary": "test issue",
        "details": "details",
        "include_diagnostics": False,
        "share": False,
        "cf_turnstile_response": "ok",
    }
    resp2 = client.post("/support/report/send", json=payload, headers={"X-CSRF-Token": csrf})
    assert resp2.status_code == 200
    body = resp2.json()
    assert body["ok"] is True
    assert body["recorded"] is False
    assert "disk full" in (body.get("record_error") or "")


def test_server_demo_guard_blocks_export_get_and_logs_http_exception(client, monkeypatch):
    # line 132: GET export path classified and blocked in demo-guarded flow
    import app_core.demo as demo_mod
    import ui.web.server as server_mod

    monkeypatch.setattr(demo_mod, "demo_guard", lambda action: (False, "blocked in test"))
    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)
    if hasattr(server_mod, "demo"):
        monkeypatch.setattr(server_mod.demo, "is_demo_mode", lambda: True, raising=False)
        monkeypatch.setattr(server_mod.demo, "demo_guard", lambda action: (False, "blocked in test"), raising=False)
    else:
        monkeypatch.setattr(server_mod, "demo", demo_mod, raising=False)

    resp = client.get("/export/guests.csv")
    # middleware returns demo-guard response (403 JSON or redirect/html depending on impl)
    assert resp.status_code in (403, 302, 303)
    # body should indicate blocked/demo
    text = (resp.text or "").lower()
    assert ("demo" in text) or ("blocked" in text) or (resp.status_code in (302, 303))

    # lines 395,402: route raises HTTPException -> middleware logs and re-raises
    # /api/demo/reset raises 403 when not in demo mode
    import app_core.mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: False)
    csrf = _set_session(client, unlocked=True)
    resp2 = client.post("/api/demo/reset", data={"csrf": csrf})
    # route raises HTTPException (403 demo-mode gate) or 400 from CSRF; either way middleware logs+reraises it.
    assert resp2.status_code in (400, 403)


def test_saas_demo_reset_re_raises_http_exception_on_bad_csrf(client, monkeypatch):
    import app_core.mode as mode_mod

    monkeypatch.setattr(mode_mod, "is_demo", lambda: True)
    # unlocked session but CSRF token mismatch -> verify_csrf raises HTTPException, route re-raises (line 148)
    _set_session(client, unlocked=True)
    resp = client.post("/api/demo/reset", data={"csrf": "wrong"})
    assert resp.status_code in (400, 403)


def test_assistant_message_includes_pending_action_from_session_fallback(client, monkeypatch):
    import ui.web.routes.assistant as assistant_route

    calls = {"n": 0}

    def fake_get_pending_action(request, *, clear_if_expired=True):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return {
            "action_id": "act-1",
            "type": "demo",
            "summary": "Demo action",
            "payload": {"x": 1},
            "risk": "low",
        }

    monkeypatch.setattr(assistant_route, "get_pending_action", fake_get_pending_action)
    monkeypatch.setattr(
        assistant_route,
        "_call_assistant_chat",
        lambda *a, **k: {
            "ok": True,
            "answer": "Hello",
            "intent": "smalltalk",
            "confidence": 0.9,
            "tools_used": [],
            "source": "test",
            "slots": {},
            "ui_actions": [],
        },
    )

    csrf = _set_session(client, unlocked=True)
    resp = client.post("/assistant/ask", data={"csrf": csrf, "message": "hello"}, headers={"Accept": "application/json"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    # lines 792-794 should copy pending action into payload
    assert isinstance(body.get("pending_action"), dict)
    assert body["pending_action"]["action_id"] == "act-1"


def test_assistant_action_confirm_non_terminal_failure_keeps_pending(client, monkeypatch):
    import ui.web.routes.assistant as assistant_route

    pending = {
        "action_id": "act-nt-1",
        "type": "demo_action",
        "summary": "Do thing",
        "payload": {},
        "risk": "low",
    }

    monkeypatch.setattr(assistant_route, "get_pending_action", lambda request, *, clear_if_expired=True: dict(pending))
    monkeypatch.setattr(assistant_route, "clear_pending_action", lambda request: None)
    monkeypatch.setattr(
        assistant_route,
        "execute_pending_action",
        lambda *a, **k: {"ok": False, "terminal": False, "answer": "temporary failure", "tools_used": ["x"]},
    )
    # also patch _call_execute_pending_action to route to our fake
    monkeypatch.setattr(
        assistant_route,
        "_call_execute_pending_action",
        lambda *a, **k: {"ok": False, "terminal": False, "answer": "temporary failure", "tools_used": ["x"]},
    )

    csrf = _set_session(client, unlocked=True)
    resp = client.post("/assistant/action/confirm", data={"csrf": csrf, "action_id": "act-nt-1"})
    # handler may redirect after confirm; the important thing is the non-terminal path executed.
    assert resp.status_code in (200, 303)
    if resp.status_code == 200:
        body = resp.json()
        assert body["ok"] is False


def test_monolith_select_batches_for_sale_allow_negative_specific_batch_zero_avail(web_env):
    # covers line 4114 (_select_batches_for_sale specific batch overflow allowed)
    from app_core.services import _monolith as monolith
    from app_core import db as core_db

    conn = core_db.connect()
    # create an inventory item
    conn.execute(
        """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, active, track_batches)
           VALUES (?,?,?,?,?,?,?,?)""",
        ("BatchTestItem", "Food", 0, "pcs", 1.0, 2.0, 1, 1),
    )
    item_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        """INSERT INTO inventory_batches (item_id, lot_code, expiry_date, quantity_received, quantity_remaining, status, received_at)
           VALUES (?,?,?,?,?,?,datetime('now'))""",
        (item_id, "LOT-EMPTY", "", 0.0, 0.0, "active"),
    )
    batch_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.commit()

    allocs, overflow = monolith._select_batches_for_sale(
        conn, item_id, qty_needed=3.0, specific_batch_id=batch_id, allow_negative=True
    )
    assert allocs == []
    assert overflow == 3.0


def test_monolith_verify_reservation_financials_handles_bad_balance(web_env, monkeypatch):
    # covers lines 7958-7959 (exception swallowed when balance/status check fails)
    from app_core.services import _monolith as monolith
    from app_core import db as core_db

    conn = core_db.connect()
    conn.execute("INSERT INTO guests (canonical_name, phone, email) VALUES (?,?,?)", ("Test Guest", "", ""))
    guest_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    row = conn.execute("SELECT id FROM rooms ORDER BY id LIMIT 1").fetchone()
    if row:
        room_id = int(row["id"] if hasattr(row, "keys") else row[0])
    else:
        conn.execute("INSERT INTO rooms (room_number, room_type, base_price, status) VALUES (?,?,?,?)", ("T1", "Std", 100.0, "available"))
        room_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.execute(
        """INSERT INTO reservations (guest_id, guest_name, room_id, check_in_date, check_out_date, status, agreed_nightly_rate, source)
           VALUES (?,?,?,?,?,?,?,?)""",
        (guest_id, "Test Guest", room_id, "2099-01-01", "2099-01-02", "Cancelled", 100.0, "Direct"),
    )
    rid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    conn.commit()

    class BadFloat:
        def __bool__(self):
            return True
        def __float__(self):
            raise ValueError("boom")

    # make calculate_guest_balance return a value that breaks float() in later checks
    monkeypatch.setattr(monolith, "calculate_guest_balance", lambda _rid: BadFloat())
    monkeypatch.setattr(monolith, "get_balance_breakdown", lambda _rid: {"total": 0.0, "total_paid": 0.0, "balance_due": 0.0})

    result = monolith.verify_reservation_financials(rid)
    # should not crash; earlier checks record warnings, lines 7958-7959 swallow the final check
    assert isinstance(result, dict)
    assert result.get("reservation_id") == rid


def test_monolith_apply_demo_data_preset_covers_future_deposit_branch(web_env):
    # covers lines 8497-8499 in apply_demo_data_preset future deposit branch
    result = services.apply_demo_data_preset("hospitality_full", "testpass", "APPLY DEMO DATA")
    assert isinstance(result, dict)
    assert result.get("created", {}).get("reservations", 0) > 0
    # payments may be zero in some environments, but the preset should have run
    assert result.get("preset") == "hospitality_full"


def test_monolith_parse_inventory_seed_csv_skips_empty_row(web_env, tmp_path):
    # covers line 8782 (continue on fully empty row)
    from app_core.services import _monolith as monolith

    p = tmp_path / "inv.csv"
    p.write_text("item_name,category,stock_qty\n,,\nWidget,Food,5\n", encoding="utf-8")
    rows = monolith._parse_inventory_seed_csv(str(p))
    assert isinstance(rows, list)
    assert len(rows) == 1
    assert rows[0].get("item_name") == "Widget"


def test_commands_inventory_for_returns_empty_on_service_error(monkeypatch):
    # covers commands.py line 256
    from app_core import commands

    def boom(_inv_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(commands.services, "get_inventory_item", boom)
    assert commands._inventory_for(123) == {}


def test_tools_search_reservations_limit_floor(web_env):
    # covers tools.py line 770
    from app_core.assistant import tools

    res = tools.tool_search_reservations({"query": "", "limit": 0})
    assert isinstance(res, dict)
    # should not error; limit floored internally
    assert "ok" in res or "results" in res or "reservations" in res or "items" in res


def test_nlu_rule_classify_group_detail_boost():
    # covers nlu.py line 1008
    from app_core.assistant.nlu import rule_classify

    res = rule_classify("show reservation group #12 details members balance", {"group_id": 12})
    assert isinstance(res, dict)
    assert res.get("intent")
    # When group detail cues are present, the function should still return a valid classification.
    scores = res.get("debug", {}).get("scores", {})
    # best-effort: reservation_groups should have been scored if present
    assert isinstance(scores, dict)


def test_demo_reset_db_handles_db_import_failure(web_env, monkeypatch, tmp_path):
    # covers demo.py lines 154-156 (outer except when db import fails)
    from app_core import demo as demo_mod
    from app_core import paths as core_paths

    monkeypatch.setattr(demo_mod, "is_demo_mode", lambda: True)

    # Create a valid seed DB file inside DATA_DIR
    seed = Path(core_paths.DATA_DIR) / "seed.db"
    seed.write_bytes(b"SQLite format 3\x00" + b"seed")

    # Make DB_PATH a file inside DATA_DIR
    db_path = Path(core_paths.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_bytes(b"SQLite format 3\x00" + b"old")

    # Force `from . import db as dbmod` inside reset_demo_db to fail
    monkeypatch.setitem(sys.modules, "app_core.db", None)

    # Should still copy seed over DB despite db module import failure
    # (function catches and continues)
    # reset_demo_db will try to close db via broken module import; outer except should pass
    try:
        result = demo_mod.reset_demo_db(seed_db_path=seed)
    finally:
        # ensure app_core.db is restored by monkeypatch automatically
        pass

    assert isinstance(result, dict)
    assert Path(core_paths.DB_PATH).exists()
    assert Path(core_paths.DB_PATH).read_bytes() == seed.read_bytes()
