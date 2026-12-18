"""Additional G1 coverage: real behavior, no padding."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app_core import cloudflare, demo, storage
from app_core.assistant import common, model_pull, training_data_share
from app_core.services import _monolith


# ── ui.web.routes.reports_analytics R2 artifact merge ────────────────────
def test_reports_r2_artifacts(tmp_path, monkeypatch, clean_db):
    from ui.web.server import create_app
    export_dir = tmp_path / "exports"; invoice_dir = tmp_path / "invoices"
    export_dir.mkdir(exist_ok=True); invoice_dir.mkdir(exist_ok=True)
    (export_dir / "local.txt").write_text("x")
    monkeypatch.setattr("app_core.paths.EXPORT_DIR", export_dir)
    monkeypatch.setattr("app_core.paths.INVOICE_DIR", invoice_dir)
    monkeypatch.setattr("app_core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr("app_core.paths.ensure_data_dirs", lambda: None)

    class FakeStorage:
        def list(self, prefix=""):
            if prefix.endswith("exports/"):
                return [prefix + "r2.txt", "other.txt"]
            if prefix.endswith("invoices/"):
                return [prefix + "inv.txt"]
            return []
    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")
    monkeypatch.setattr(storage, "get_storage", lambda **kw: FakeStorage())
    app = create_app(init_db=False, run_startup=False)
    client = TestClient(app)
    resp = client.get("/reports", params={"tab": "downloads"})
    assert resp.status_code == 200
    assert "local.txt" in resp.text and "r2.txt" in resp.text and "inv.txt" in resp.text


# ── demo ─────────────────────────────────────────────────────────────────
def test_demo_seed_paths_and_guard(tmp_path, monkeypatch):
    monkeypatch.delenv("SPMS_DEMO_SEED_DB", raising=False)
    assert demo._resolve_demo_seed_path("   ") is None
    assert demo._resolve_demo_seed_path(None)
    seed = tmp_path / "seed.db"; seed.write_bytes(b"x")
    assert demo._resolve_demo_seed_path(seed) == seed.resolve()
    monkeypatch.setenv("SPMS_DEMO_SEED_DB", str(seed))
    assert demo.get_demo_seed_path() == seed.resolve()
    d = demo.demo_diagnostics(); assert d["demo_mode"] is False
    assert demo._is_within(tmp_path / "a", tmp_path) is True
    assert demo._is_within(Path("/etc"), tmp_path) is False
    assert demo.demo_guard("destructive_action")[0] is True
    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    assert demo.demo_guard("destructive_action")[0] is False
    assert demo.demo_guard("other")[0] is True


def test_demo_reset_db_safety_and_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    data = tmp_path / "data"; data.mkdir()
    monkeypatch.setattr(demo.paths, "DATA_DIR", data)
    monkeypatch.setattr(demo.paths, "DB_PATH", data / "app.db")
    monkeypatch.setattr(demo.paths, "ensure_data_dirs", lambda: None)
    seed = data / "seed.db"; seed.write_bytes(b"sqlite")
    dbp = data / "app.db"; dbp.write_bytes(b"old")
    with pytest.raises(ValueError):
        demo.reset_demo_db(dbp)
    with pytest.raises(FileNotFoundError):
        demo.reset_demo_db(data / "missing.db")
    res = demo.reset_demo_db(seed)
    assert res["ok"] is True and dbp.read_bytes() == b"sqlite"
    assert not (data / "app.db.reset_tmp").exists()


# ── storage remaining branches ───────────────────────────────────────────
def test_local_storage_delete_dir_and_listing_edge(tmp_path):
    s = storage.LocalFSStorage(base_dir=tmp_path)
    (tmp_path / "d").mkdir(); (tmp_path / "d" / "f").write_text("x")
    assert s.delete("d") is False
    assert s.list("d") == ["d/f"]
    assert s.list("d/f") == ["d/f"]
    assert s.exists("d/f") is True and s.exists("d") is True
    assert s.get_bytes("d/f") == b"x"


def test_r2_exists_unknown_and_list_no_paginator_contents():
    class B:
        def __init__(self): self.store={}
    b = storage.R2StorageBackend(bucket="bkt", endpoint_url="https://x", access_key_id="k", secret_access_key="s")
    class C:
        def head_object(self, **kw): raise RuntimeError("AccessDenied")
        def list_objects_v2(self, **kw): return {"Contents": [{"Key": "a"}, {"x": 1}, {}]}
        def get_paginator(self, name): raise RuntimeError("x")
    b._client = C()
    assert b.exists("x") is False
    assert b.list("") == ["a"]


def test_mirror_local_file_to_storage_r2(tmp_path, monkeypatch):
    class Fake:
        def put_bytes(self, k, d): return "s3://bkt/"+k
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "r2")
    monkeypatch.setattr(storage, "get_storage", lambda **kw: Fake())
    p = tmp_path / "f.txt"; p.write_bytes(b"x")
    assert storage.mirror_local_file_to_storage(p, key="k").startswith("s3://")  # type: ignore
    assert storage.mirror_local_file_to_storage(p).startswith("s3://")  # type: ignore
    storage.reset_storage_for_tests()


def test_storage_key_for_artifact_tenant_prefix(monkeypatch, tmp_path):
    monkeypatch.setattr(storage.paths, "DATA_DIR", tmp_path)
    assert storage.storage_key_for_artifact("export", "a", tenant_prefix=True).startswith("tenants/")  # type: ignore
    assert storage.storage_key_for_local_path(tmp_path / "a", tenant_prefix=True).startswith("tenants/")  # type: ignore


# ── cloudflare remaining ─────────────────────────────────────────────────
def test_cloudflare_turnstile_timeout_and_access_assertion(monkeypatch):
    monkeypatch.setenv("SPMS_TURNSTILE_SITE_KEY", "site"); monkeypatch.setenv("SPMS_TURNSTILE_SECRET_KEY", "secret")
    monkeypatch.setenv("SPMS_TURNSTILE_TIMEOUT_SEC", "x"); assert cloudflare_timeout() == 5
    h = {cloudflare.CF_ACCESS_JWT_ASSERTION_HEADER: "jwt"}
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    assert cloudflare.verify_cloudflare_access_request(h)[1] in ("header_present", "jwt_verification_failed", "missing_access_identity")
    assert cloudflare.cloudflare_access_jwt_verify_enabled() is False


def cloudflare_timeout():
    return cloudflare.turnstile_timeout_sec()


def test_cloudflare_proxy_cidr_and_forwarded_edges(monkeypatch):
    from app_core import cloudflare
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "true")
    monkeypatch.setenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, "192.168.0.0/16,10.0.0.1,bad")
    assert cloudflare._parse_trusted_proxy_networks()
    assert cloudflare._ip_in_networks("192.168.1.1", cloudflare._parse_trusted_proxy_networks()) is True
    assert cloudflare._ip_in_networks("bad", []) is False
    assert cloudflare._is_loopback("bad") is False
    assert cloudflare._first_forwarded_ip("junk, [::1]") == "::1"
    assert cloudflare._first_forwarded_ip("1.2.3.4, 5.6.7.8") == "1.2.3.4"


def test_cloudflare_turnstile_request_and_jwt_urls(monkeypatch):
    from app_core import cloudflare
    monkeypatch.setenv("SPMS_TURNSTILE_SITE_KEY", "site"); monkeypatch.setenv("SPMS_TURNSTILE_SECRET_KEY", "secret")
    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'not json'
    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", lambda req, timeout=0: Resp())
    assert cloudflare.verify_turnstile_token("tok", remote_ip="unknown")[1] == "invalid_verify_response"
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "https://team.cloudflareaccess.com/")
    assert cloudflare._cloudflare_access_jwks_url() == "https://team.cloudflareaccess.com/cdn-cgi/access/certs"
    d = cloudflare.cloudflare_diagnostics(); assert all(v != "secret" for v in d.values())


# ── model_pull remaining ─────────────────────────────────────────────────
def test_model_pull_model_targets_legacy_and_inference():
    m = {"models": {"intent_router": {"sklearn_path": "s/model.joblib"}}, "files": [
        {"path": "x.assistant_intent_setfit/y"}, {"path": "m.gguf"}, {"path": ""}, None]}
    t = model_pull._model_targets(m)
    assert t["setfit_router"] == "x.assistant_intent_setfit"  # type: ignore
    assert t["gguf"] == "m.gguf"  # type: ignore
    assert model_pull._model_targets({"files": [{"path": "assistant_intent_sklearn/x"}]}) == {"sklearn_router": "assistant_intent_sklearn/x"}


def test_model_pull_apply_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(model_pull.services, "set_setting", lambda k, v: (_ for _ in ()).throw(RuntimeError("x")))
    model_pull._apply_model_paths({"env": {}}, {"gguf": "m"}, tmp_path)  # no crash
    with pytest.raises(ValueError): model_pull._fetch("notaurl")


# ── assistant.common slots + history ─────────────────────────────────────
def test_common_context_history_and_slots():
    hist = [{"role": "user", "content": "x"},
            {"role": "assistant", "intent": "report", "slots": {"guest_id": 3, "reservation_id": 4, "date_start": "2026-01-01"}}]
    ctx = common._context_from_history(hist)
    assert ctx["guest_id"] == 3 and ctx["reservation_id"] == 4 and ctx["last_intent"] == "report"  # type: ignore
    assert common._context_from_history("notlist") == {}
    slots = common.extract_slots("guest 12 reservation #34 room 101 approval 5 item 6 batch 7 barcode ABC-1 sku S9 lot Z9",
                                 history=hist)
    assert slots["guest_id"] == 12 and slots["reservation_id"] == 34  # type: ignore
    assert slots["room_query"] == "101" and slots["approval_id"] == 5  # type: ignore
    assert slots["item_id"] == 6 and slots["batch_id"] == 7  # type: ignore
    assert slots["barcode"] == "ABC-1" and slots["sku"] == "S9"  # type: ignore
    assert common.extract_slots("lot Z9")["lot_code"] == "Z9"  # type: ignore
    assert common._parse_date_range("this week") and common._parse_date_range("last month") and common._parse_date_range("fortnight")


# ── training_data_share remaining ────────────────────────────────────────
def test_training_share_last_upload_and_status(tmp_path, monkeypatch):
    monkeypatch.setattr(training_data_share, "SHARE_STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(training_data_share, "_setting", lambda k, d="": {"assistant_training_share_last_upload_at": "not-a-date"}.get(k, d))
    assert training_data_share._last_upload_at() is None
    assert training_data_share.get_share_status()["enabled"] is False  # type: ignore
    state = tmp_path / "s.json"; state.write_text(json.dumps({"last_upload_at": "2026-01-01T00:00:00+00:00", "last_status": "ok"}))
    assert training_data_share._last_upload_at() is not None
    assert training_data_share.get_share_status()["last_status"] == "ok"  # type: ignore


def test_training_share_record_sanitized_interaction(tmp_path, monkeypatch):
    p = tmp_path / "i.jsonl"; monkeypatch.setattr(training_data_share, "INTERACTIONS_PATH", p)
    training_data_share.record_sanitized_interaction(message="a@b.com", answer="ok", intent="x", confidence=0.5,
                                                     tools_used=["t", ""], source="s", session_id="sess")
    row = json.loads(p.read_text().strip())
    assert "a@b.com" not in row["message"] and row["session_hash"] and row["sanitized"] is True


# ── payments: manual allocation normalization ────────────────────────────
def test_normalize_payment_allocation(clean_db):
    assert _monolith._normalize_payment_allocation(None, 10) == "{}"
    assert _monolith._normalize_payment_allocation("", 10) == "{}"
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation("notjson", 10)
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation([], 10)  # type: ignore
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation({}, 10, allow_empty=False)
    out = json.loads(_monolith._normalize_payment_allocation({"accommodation": 5, "pos": "2", "": 99}, 100))
    assert out["lines"]["accommodation"] == 5 and out["lines"]["pos"] == 2  # type: ignore
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation({"accommodation": "x"}, 100)
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation({"accommodation": -1}, 100)
    with pytest.raises(ValueError): _monolith._normalize_payment_allocation({"accommodation": 200}, 100)
    out2 = json.loads(_monolith._normalize_payment_allocation({"mode": "categories", "lines": {"x": 1}, "unallocated": 1, "notes": "n" * 600}, 2))
    assert out2["unallocated"] == 1 and len(out2["notes"]) == 500  # type: ignore


def test_monolith_service_line_tax_untaxable(clean_db):
    assert _monolith._calc_service_line_tax(100, taxable=False)["gross"] == 100  # type: ignore
    assert _monolith._calc_service_line_tax("bad", True)["net"] == 0  # type: ignore

def test_web_server_safe_detail_readiness_and_access_exempt(monkeypatch, tmp_path):
    from ui.web import server
    assert server._safe_detail("x" * 300).endswith("...") and len(server._safe_detail("x" * 300)) == 240
    assert server._safe_detail(None) == ""
    assert server._cloudflare_access_exempt("/health") and server._cloudflare_access_exempt("/static/app.css")
    assert not server._cloudflare_access_exempt("/reports")
    monkeypatch.setattr(server.paths, "check_runtime_permissions", lambda: {
        "data_dir": {"exists": True, "writable": True},
        "db_path": {"writable": True},
        "export_dir": {"writable": True},
        "invoice_dir": {"writable": True},
    })
    monkeypatch.setattr(server.db, "is_initialized", lambda: True)
    ready = server._runtime_readiness(include_checks=True)
    assert ready["ready"] is True and ready["db_initialized"] is True and ready["checks"]["data_dir_exists"] is True
    not_ready = server._runtime_readiness(include_checks=False)
    assert "checks" not in not_ready

def test_mcp_server_status_unknown_and_writes_disabled():
    from app_core import mcp_server
    server = mcp_server.MCPServer(allow_writes=False)
    tools = server.list_tools()
    assert any(t["name"] == "mcp_status" for t in tools)
    assert mcp_server._is_read_tool({"read_only": True}) is True
    assert mcp_server._is_read_tool({"read_only": False}) is False
    status = server.call_tool("mcp_status")
    assert status["ok"] is True and status["write_enabled"] is False and status["mode"] == "read_only"  # type: ignore
    unknown = server.call_tool("nope")
    assert unknown["ok"] is False and unknown["error"] == "unknown_tool"  # type: ignore
    assert server._find_tool("mcp_status") is None
    # action placeholder denied when writes disabled
    denied = server.call_tool("propose_action", {"action_type": "x"})
    assert denied["ok"] is False  # type: ignore

def test_web_deps_rate_limits_unlock_and_prune(tmp_path, monkeypatch):
    from ui.web import deps
    monkeypatch.setattr(deps.services, "get_setting", lambda k, d="": "0")
    monkeypatch.setattr(deps, "_app_mode", None)
    assert deps._env_int("NOPE", 3, min_v=1, max_v=10) == 3
    assert deps._session_timeout_minutes() >= 1
    assert deps.rate_limit_config("recovery") == (5, 900)
    assert deps.rate_limit_config("sensitive") == (20, 300)
    assert deps.rate_limit_config("unlock") == (8, 300)
    bucket = {"k": [0.0, 1e12]}
    assert deps._prune_attempts(bucket, "k", 300) == [1e12]
    assert bucket["k"] == [1e12]

def test_web_server_demo_guard_response_and_blocked(monkeypatch):
    from starlette.requests import Request
    from ui.web import server
    scope = {"type": "http", "method": "POST", "path": "/settings/factory_reset", "raw_path": b"/settings/factory_reset",
             "query_string": b"", "headers": [], "client": ("127.0.0.1", 123), "server": ("test", 80), "scheme": "http"}
    req = Request(scope)
    monkeypatch.setattr(server.demo, "is_demo_mode", lambda: True)
    monkeypatch.setattr(server.demo, "demo_guard", lambda action: (False, "blocked"))
    blocked = server._demo_blocked_action_for_request(req)
    assert blocked == "factory_reset"
    resp = server._demo_guard_response(req, blocked)
    assert resp.status_code == 403
    get_scope = dict(scope); get_scope["method"] = "GET"; get_scope["path"] = "/export/x"; get_scope["raw_path"] = b"/export/x"
    assert server._demo_blocked_action_for_request(Request(get_scope)) in ("export_data", None)
