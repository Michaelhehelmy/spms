"""Real behavior tests to lift G1 coverage on main. No coverage padding."""
from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest

from app_core import cloudflare, demo, jobs, services, tenant
from app_core import storage
from app_core.assistant import model_pull, training_data_share
from app_core.entitlements import check_limit
from app_core.services import _monolith


# ── storage: local + R2 with a fake S3 client (no network) ───────────────
class _Body:
    def __init__(self, data: bytes): self._data = data
    def read(self): return self._data


class _ClientError(Exception):
    def __init__(self, code: str, msg: str = "err"):
        super().__init__(msg)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self): self.store: dict[str, bytes] = {}
    def put_object(self, *, Bucket, Key, Body): self.store[Key] = bytes(Body); return {}
    def get_object(self, *, Bucket, Key):
        if Key not in self.store: raise _ClientError("NoSuchKey", "NoSuchKey")
        return {"Body": io.BytesIO(self.store[Key])}
    def head_object(self, *, Bucket, Key):
        if Key not in self.store: raise _ClientError("404", "Not Found")
        return {}
    def delete_object(self, *, Bucket, Key): self.store.pop(Key, None); return {}
    def list_objects_v2(self, *, Bucket, Prefix=""):
        return {"Contents": [{"Key": k} for k in sorted(self.store) if k.startswith(Prefix)]}
    def get_paginator(self, name):
        outer = self
        class _Pager:
            def paginate(self, *, Bucket, Prefix=""):
                return [outer.list_objects_v2(Bucket=Bucket, Prefix=Prefix)]
        return _Pager()


def _r2() -> storage.R2StorageBackend:
    b = storage.R2StorageBackend(bucket="bkt", endpoint_url="https://r2.example",
                                 access_key_id="k", secret_access_key="s", region="auto")
    b._client = FakeS3()
    return b


def test_local_storage_roundtrip_and_listing(tmp_path):
    s = storage.LocalFSStorage(base_dir=tmp_path)
    assert s.put_bytes("a/b.txt", b"hello") == str((tmp_path / "a" / "b.txt").resolve())
    assert s.get_bytes("a/b.txt") == b"hello"
    assert s.exists("a/b.txt") and s.exists("a")
    assert s.path("a/b.txt").endswith("a/b.txt")
    assert s.url("a/b.txt").endswith("a/b.txt")
    assert s.list() == ["a/b.txt"]
    assert s.list_prefix("a") == ["a/b.txt"]
    assert s.list("a/b.txt") == ["a/b.txt"]
    assert s.list("missing") == []
    assert s.delete("a/b.txt") is True
    assert s.delete("a/b.txt") is False
    assert s.delete("a") is False
    with pytest.raises(FileNotFoundError):
        s.get_bytes("a/b.txt")
    escaped = s._resolve("../escape")
    assert escaped.name == "escape" and tmp_path.resolve() in escaped.parents
    # NUL is stripped by _normalize_key; target stays confined
    nul_target = s._resolve("a/\x00b")
    assert nul_target.name == "b" and tmp_path.resolve() in nul_target.parents


def test_normalize_key_strips_traversal_and_nul():
    assert storage._normalize_key("") == ""
    assert storage._normalize_key(None) == ""
    assert storage._normalize_key("/a/../b/./c/") == "a/b/c"
    assert storage._normalize_key("a\\b//c") == "a/b/c"
    assert storage._normalize_key("a/\x00b") == "a/b"


def test_r2_storage_roundtrip():
    b = _r2()
    assert b.name == "r2"
    assert b.put_bytes("k/obj.txt", b"data") == "s3://bkt/k/obj.txt"
    assert b.get_bytes("k/obj.txt") == b"data"
    assert b.exists("k/obj.txt") is True
    assert b.exists("k/nope") is False
    assert b.path("k/obj.txt") == "s3://bkt/k/obj.txt"
    assert b.url("k/obj.txt") == "s3://bkt/k/obj.txt"
    assert b.list("k") == ["k/obj.txt"]
    assert b.list_prefix("k") == ["k/obj.txt"]
    assert b.delete("k/obj.txt") is True
    assert b.delete("k/obj.txt") is False
    with pytest.raises(FileNotFoundError):
        b.get_bytes("k/obj.txt")
    with pytest.raises(ValueError):
        b._key("   ")


def test_r2_missing_config_raises(monkeypatch):
    for k in (storage.R2_BUCKET_ENV, storage.R2_ENDPOINT_ENV, storage.R2_ACCESS_KEY_ENV, storage.R2_SECRET_KEY_ENV):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError):
        storage.R2StorageBackend()


def test_r2_get_object_reraises_unknown_and_normalizes_missing():
    b = _r2()
    cli = b._client
    cli.get_object = lambda **kw: (_ for _ in ()).throw(_ClientError("AccessDenied"))  # type: ignore
    with pytest.raises(_ClientError):
        b.get_bytes("x")
    cli.get_object = lambda **kw: (_ for _ in ()).throw(_ClientError("NoSuchKey"))  # type: ignore
    with pytest.raises(FileNotFoundError):
        b.get_bytes("x")


def test_r2_list_falls_back_when_paginator_fails():
    b = _r2(); b._client.store["p/x"] = b"1"; b._client.store["p/y"] = b"2"  # type: ignore
    b._client.get_paginator = lambda name: (_ for _ in ()).throw(RuntimeError("no paginator"))  # type: ignore
    assert b.list("p") == ["p/x", "p/y"]


def test_get_storage_local_and_invalid(monkeypatch, tmp_path):
    storage.reset_storage_for_tests()
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "local")
    monkeypatch.setattr(storage.paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(storage.paths, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(storage.paths, "INVOICE_DIR", tmp_path / "invoices")
    st = storage.get_storage(refresh=True)
    assert isinstance(st, storage.LocalFSStorage)
    assert storage.get_storage() is st
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "nope")
    with pytest.raises(ValueError):
        storage.get_storage(refresh=True)
    storage.reset_storage_for_tests()


def test_storage_key_for_local_path_and_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(storage.paths, "DATA_DIR", tmp_path)
    assert storage.storage_key_for_local_path(tmp_path / "exports" / "a.txt") == "exports/a.txt"
    assert storage.storage_key_for_local_path(tmp_path / "exports" / "a.txt", tenant_prefix=True)
    assert storage.storage_key_for_local_path("/etc/passwd") is None
    assert storage.storage_key_for_artifact("export", "../x.txt", tenant_prefix=False) == "exports/x.txt"
    assert storage.storage_key_for_artifact("invoice", "a.txt", tenant_prefix=False) == "invoices/a.txt"
    assert storage.storage_key_for_artifact("kind", "a.txt", tenant_prefix=False) == "kind/a.txt"


def test_mirror_local_file_to_storage(tmp_path, monkeypatch):
    monkeypatch.setenv(storage.STORAGE_BACKEND_ENV, "local")
    p = tmp_path / "f.txt"; p.write_bytes(b"x")
    assert storage.mirror_local_file_to_storage(p) == str(p.resolve())
    assert storage.mirror_local_file_to_storage(tmp_path / "nope") is None
    storage.reset_storage_for_tests()


# ── cloudflare helpers ───────────────────────────────────────────────────
def test_cloudflare_env_bool_int_and_urls(monkeypatch):
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "yes")
    assert cloudflare.trust_proxy_headers() is True
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "off")
    assert cloudflare.trust_proxy_headers() is False
    monkeypatch.setenv(cloudflare.TURNSTILE_TIMEOUT_ENV, "999")
    assert cloudflare.turnstile_timeout_sec() == 30
    monkeypatch.setenv(cloudflare.TURNSTILE_TIMEOUT_ENV, "0")
    assert cloudflare.turnstile_timeout_sec() == 1
    monkeypatch.setenv(cloudflare.TURNSTILE_TIMEOUT_ENV, "x")
    assert cloudflare.turnstile_timeout_sec() == 5

    for bad in ("file:///etc/passwd", "ftp://x/y", "https://u:p@host/x", "https:///nohost", "http://example.com"):
        with pytest.raises(ValueError):
            cloudflare._validated_http_url(bad)
    assert cloudflare._validated_http_url("http://localhost/x", allow_http_localhost=True).startswith("http://localhost")
    assert cloudflare._validated_http_url("https://example.com/x").startswith("https://")


def test_cloudflare_http_request_with_fake_urlopen(monkeypatch):
    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok":true}'
    captured = {}
    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url; captured["method"] = req.method; captured["timeout"] = timeout
        return Resp()
    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", fake_urlopen)
    status, body = cloudflare._http_request("https://example.com/api", method="POST", body=b"x",
                                             headers={"A": "b"}, timeout=7)
    assert status == 200 and json.loads(body)["ok"] is True
    assert captured["method"] == "POST" and captured["timeout"] == 7
    with pytest.raises(ValueError):
        cloudflare._http_request("file:///etc/passwd")


def test_trusted_proxy_and_client_ip(monkeypatch):
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "1")
    monkeypatch.setenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV, "10.0.0.0/8, 192.168.1.1, bad, ;")
    assert cloudflare.is_trusted_proxy("10.1.2.3") is True
    assert cloudflare.is_trusted_proxy("192.168.1.1") is True
    assert cloudflare.is_trusted_proxy("8.8.8.8") is False
    assert cloudflare.is_trusted_proxy(None) is False

    class H(dict):
        def get(self, k, d=None): return super().get(k, d)
    h = H({"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "198.51.100.2, 10.0.0.1",
           "X-Real-IP": "198.51.100.3"})
    assert cloudflare.resolve_client_ip("10.0.0.1", h) == "203.0.113.9"
    h2 = H({"X-Forwarded-For": '"198.51.100.2", 10.0.0.1'})
    assert cloudflare.resolve_client_ip("10.0.0.1", h2) == "198.51.100.2"
    h3 = H({"X-Forwarded-For": "junk", "X-Real-IP": "198.51.100.3"})
    assert cloudflare.resolve_client_ip("10.0.0.1", h3) == "198.51.100.3"
    assert cloudflare.resolve_client_ip("8.8.8.8", h) == "8.8.8.8"
    monkeypatch.delenv(cloudflare.TRUSTED_PROXY_CIDRS_ENV)
    assert cloudflare.is_trusted_proxy("127.0.0.1") is True
    assert cloudflare.is_trusted_proxy("::1") is True
    monkeypatch.setenv(cloudflare.TRUST_PROXY_HEADERS_ENV, "0")
    assert cloudflare.resolve_client_ip("10.0.0.1", h) == "10.0.0.1"


def test_first_forwarded_ip_edge_cases():
    assert cloudflare._first_forwarded_ip(None) is None
    assert cloudflare._first_forwarded_ip("") is None
    assert cloudflare._first_forwarded_ip("junk, 198.51.100.2") == "198.51.100.2"
    assert cloudflare._first_forwarded_ip("[2001:db8::1]:443") == "2001:db8::1"
    assert cloudflare._first_forwarded_ip("1.2.3.4:8080") == "1.2.3.4"
    assert cloudflare._first_forwarded_ip("999.1.1.1") is None


def test_turnstile_disabled_missing_and_fake_success(monkeypatch):
    monkeypatch.delenv(cloudflare.TURNSTILE_SITE_KEY_ENV, raising=False)
    monkeypatch.delenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, raising=False)
    assert cloudflare.verify_turnstile_token("x") == (True, "disabled", {"disabled": True})
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")
    assert cloudflare.turnstile_enabled() is True
    assert cloudflare.verify_turnstile_token("")[1] == "missing_token"

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"success":true}'
    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", lambda req, timeout=0: Resp())
    ok, reason, raw = cloudflare.verify_turnstile_token("tok", remote_ip="203.0.113.1")
    assert ok is True and reason == "ok" and raw["success"] is True

    class BadResp(Resp):
        def read(self): return b'not-json'
    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", lambda req, timeout=0: BadResp())
    assert cloudflare.verify_turnstile_token("tok")[1] == "invalid_verify_response"

    class FailResp(Resp):
        def read(self): return b'{"success":false,"error-codes":["invalid-input"]}'
    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", lambda req, timeout=0: FailResp())
    assert cloudflare.verify_turnstile_token("tok")[1] == "invalid-input"

    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", lambda req, timeout=0: (_ for _ in ()).throw(RuntimeError("x")))
    assert cloudflare.verify_turnstile_token("tok")[1] == "verify_request_failed"

    monkeypatch.setenv(cloudflare.TURNSTILE_VERIFY_URL_ENV, "file:///x")
    assert cloudflare.verify_turnstile_token("tok")[1] == "invalid_verify_url"


def test_cloudflare_access(monkeypatch):
    assert cloudflare.cloudflare_access_enabled() is False
    assert cloudflare.verify_cloudflare_access_request({}) == (True, "disabled", {"disabled": True})
    monkeypatch.setenv(cloudflare.CF_ACCESS_ENABLED_ENV, "1")
    assert cloudflare.verify_cloudflare_access_request({})[1] == "missing_access_identity"
    h = {cloudflare.CF_ACCESS_AUTHENTICATED_USER_EMAIL_HEADER: "a@b.c"}
    assert cloudflare.verify_cloudflare_access_request(h)[1] == "header_present"
    assert cloudflare.cloudflare_access_authenticated_email(h) == "a@b.c"
    monkeypatch.setenv(cloudflare.CF_ACCESS_TEAM_DOMAIN_ENV, "team.cloudflareaccess.com")
    assert cloudflare._cloudflare_access_jwks_url() == "https://team.cloudflareaccess.com/cdn-cgi/access/certs"
    monkeypatch.setenv(cloudflare.CF_ACCESS_JWKS_URL_ENV, "https://x/certs")
    assert cloudflare._cloudflare_access_jwks_url() == "https://x/certs"


def test_cloudflare_diagnostics_no_secrets(monkeypatch):
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "super-secret-value")
    d = cloudflare.cloudflare_diagnostics()
    assert d["turnstile_secret_configured"] is True
    assert "super-secret-value" not in json.dumps(d)


# ── jobs ─────────────────────────────────────────────────────────────────
def test_job_from_dict_non_dict_payload_and_result():
    j = jobs.Job.from_dict({"id": "1", "type": "t", "payload": "x", "result": "y",
                            "idempotency_key": "", "started_at": "", "finished_at": ""})
    assert j.payload == {"value": "x"} and j.result == {"value": "y"}
    assert j.idempotency_key is None and j.started_at is None and j.finished_at is None


def test_json_loads_and_dumps():
    assert jobs._json_loads(None, {}) == {}
    assert jobs._json_loads({"a": 1}, {}) == {"a": 1}
    assert jobs._json_loads([1], {}) == [1]
    assert jobs._json_loads("not-json", {"d": 1}) == {"d": 1}
    assert jobs._json_loads(None, []) == []
    assert json.loads(jobs._json_dumps({"b": 1, "a": 2})) == {"a": 2, "b": 1}


def test_in_memory_job_queue_idempotency_retry_and_filters():
    q = jobs.InMemoryJobQueue()
    a = q.enqueue("t", {"x": 1}, tenant_id="t1", idempotency_key="k", job_id="a")
    assert q.enqueue("t", {"x": 9}, tenant_id="t1", idempotency_key="k").id == "a"
    b = q.enqueue("t", {}, tenant_id="t2", job_id="b")
    assert q.size() == 2
    first = q.dequeue(tenant_id="t1")
    assert first.id == "a" and first.attempts == 1
    assert q.dequeue(tenant_id="t1") is None
    q.mark_failed("a", "boom", retry=True)
    assert q.get_status("a").status == jobs.JobStatus.PENDING  # type: ignore
    q.dequeue(tenant_id="t1"); q.mark_failed("a", "boom", retry=True)
    q.dequeue(tenant_id="t1"); q.mark_failed("a", "boom", retry=True)
    assert q.get_status("a").status == jobs.JobStatus.DEAD  # type: ignore
    assert q.mark_failed("nope") is None and q.mark_done("nope") is None and q.get_status("nope") is None
    d = q.mark_done("b", {"ok": True}); assert d.status == jobs.JobStatus.DONE and d.result == {"ok": True}  # type: ignore
    q.clear(); assert q.size() == 0


def test_sqlite_job_queue_with_real_sqlite(tmp_path):
    dbp = tmp_path / "jobs.db"
    conn = sqlite3.connect(dbp)
    conn.row_factory = sqlite3.Row
    conn.executescript("""CREATE TABLE saas_jobs(
        id TEXT PRIMARY KEY, job_type TEXT, payload_json TEXT, tenant_id TEXT, idempotency_key TEXT,
        status TEXT, attempts INT, max_attempts INT, last_error TEXT, result_json TEXT,
        created_at TEXT, updated_at TEXT, started_at TEXT, finished_at TEXT);
        CREATE UNIQUE INDEX uq ON saas_jobs(tenant_id, idempotency_key) WHERE idempotency_key <> '';""")
    conn.commit(); conn.close()
    conn = sqlite3.connect(dbp); conn.row_factory = sqlite3.Row
    q = jobs.SQLiteJobQueue(conn_provider=lambda: conn)
    j = q.enqueue("t", {"a": 1}, tenant_id="x", idempotency_key="k", job_id="j1")
    assert j.id == "j1"
    assert q.enqueue("t", {}, tenant_id="x", idempotency_key="k").id == "j1"
    dq = q.dequeue(tenant_id="x"); assert dq.id == "j1" and dq.attempts == 1  # type: ignore
    assert q.dequeue(tenant_id="nope") is None
    done = q.mark_done("j1", {"ok": True}); assert done.status == jobs.JobStatus.DONE  # type: ignore
    assert q.mark_done("nope") is None
    q2 = q.enqueue("t", {}, tenant_id="x", job_id="j2", max_attempts=1)
    dq2 = q.dequeue(tenant_id="x"); assert dq2.id == "j2"  # type: ignore
    failed = q.mark_failed("j2", "err", retry=True); assert failed.status == jobs.JobStatus.DEAD  # type: ignore
    assert q.mark_failed("nope") is None
    assert q.get_status("j1").status == jobs.JobStatus.DONE  # type: ignore
    conn.close()


def test_job_row_to_job_tuple_fallback_and_cloudflare_stubs():
    q = jobs.SQLiteJobQueue(conn_provider=lambda: None)
    assert q._row_to_job(("a",)).id == ""
    job = jobs.Job(id="j", type="t")
    cq = jobs.CloudflareQueueAdapter()
    assert cq.is_configured() is False
    assert jobs.CloudflareQueueAdapter(queue_name="q", account_id="a", api_token="t").is_configured() is True
    with pytest.raises(NotImplementedError): cq.enqueue(job)
    with pytest.raises(NotImplementedError): cq.ack("j")
    with pytest.raises(NotImplementedError): cq.nack("j", "e")
    cw = jobs.CloudflareWorkflowsAdapter()
    assert cw.is_configured() is False
    with pytest.raises(NotImplementedError): cw.start(job)
    with pytest.raises(NotImplementedError): cw.get_status("x")
    with pytest.raises(NotImplementedError): cw.cancel("x")


def test_default_job_queue_reset():
    jobs.reset_default_job_queue_for_tests()
    q1 = jobs.get_default_job_queue(); assert q1 is jobs.get_default_job_queue()
    assert jobs.get_default_job_queue(refresh=True) is not q1
    jobs.set_default_job_queue(None)


# ── tenant ───────────────────────────────────────────────────────────────
def test_tenant_normalize_header_and_context(monkeypatch):
    assert tenant.normalize_tenant_key(None) == tenant.DEFAULT_TENANT_ID
    assert tenant.normalize_tenant_key("a b/c!!") == "a-b-c"
    assert tenant.normalize_tenant_key("---", default="d") == "d"
    assert tenant.normalize_tenant_key("a--b", default="d") == "a-b"
    tok = tenant.set_current_tenant_id("custom"); assert tenant.get_current_tenant_id() == "custom"
    tenant.reset_current_tenant_id(tok); assert tenant.get_current_tenant_id() == tenant.DEFAULT_TENANT_ID
    tenant.reset_current_tenant_id(object())  # type: ignore
    monkeypatch.setenv(tenant.TENANT_HEADER_ENABLED_ENV, "1")
    assert tenant.tenant_header_enabled() is True
    assert tenant.resolve_tenant_from_headers({tenant.TENANT_HEADER_NAME.lower(): "Acme"}) == "Acme"
    assert tenant.resolve_tenant_from_headers({}) == tenant.DEFAULT_TENANT_ID
    class Req: headers = {tenant.TENANT_HEADER_NAME: "Acme"}
    assert tenant.resolve_tenant_from_request(Req()) == "Acme"
    assert tenant.resolve_tenant_from_request(None) == tenant.DEFAULT_TENANT_ID
    d = tenant.tenant_diagnostics(); assert d["tenant_id"] == tenant.DEFAULT_TENANT_ID


def test_tenant_row_to_dict_and_listing(clean_db):
    assert tenant._row_to_dict(None) is None
    assert tenant._row_to_dict(object()) is None
    assert tenant._row_to_dict({"metadata_json": "not-json", "x": 1})["metadata"] == {}
    assert tenant._row_to_dict({"metadata_json": {"a": 1}})["metadata"] == {"a": 1}
    assert tenant._row_to_dict({"metadata_json": '{"a":1}'})["metadata"] == {"a": 1}
    assert tenant.get_tenant("") is None
    assert tenant.get_tenant("missing") is None
    tenant.provision_tenant("acme", name="Acme", plan_name="pro", status="active", metadata={"k": "v"})
    assert tenant.get_tenant("acme")["name"] == "Acme"  # type: ignore
    assert tenant.get_tenant("acme")["metadata"] == {"k": "v"}  # type: ignore
    again = tenant.provision_tenant("acme", name="Acme2", plan_name="pro2", status="suspended",
                                    metadata={"x": 2}, allow_update=True)
    assert again["name"] == "Acme2" and again["status"] == "suspended"  # type: ignore
    kept = tenant.provision_tenant("acme", name="Nope", allow_update=False); assert kept["name"] == "Acme2"  # type: ignore
    assert any(t["tenant_key"] == "acme" for t in tenant.list_tenants())
    assert all(t["status"] == "suspended" for t in tenant.list_tenants(status="suspended") if t["tenant_key"] == "acme")
    assert tenant.list_tenants(limit=1)
    assert tenant.list_tenants(limit="bad", status=" ")  # type: ignore
    with pytest.raises(ValueError):
        tenant.provision_tenant("", name="x")
    default = tenant.ensure_default_tenant(); assert default["tenant_key"] == tenant.DEFAULT_TENANT_ID  # type: ignore


# ── assistant: model_pull ────────────────────────────────────────────────
def test_model_pull_validate_rel_and_targets():
    assert model_pull._validate_rel("a/b.txt") == "a/b.txt"
    assert model_pull._validate_rel("/a/b") == "a/b"
    for bad in ("", "..", "a/../b"):
        with pytest.raises(ValueError):
            model_pull._validate_rel(bad)
    manifest = {"models": {"gguf": {"path": "x.gguf"},
                           "intent_router": {"setfit_dir": "assistant_intent_setfit",
                                             "sklearn_joblib": "assistant_intent_sklearn/model.joblib"}}}
    t = model_pull._model_targets(manifest)
    assert t["gguf"] == "x.gguf" and t["setfit_router"] == "assistant_intent_setfit"  # type: ignore
    assert t["sklearn_router"] == "assistant_intent_sklearn/model.joblib"  # type: ignore
    legacy = model_pull._model_targets({"gguf": "m.gguf", "setfit_router": "s", "sklearn_router": "k",
                                        "files": [{"path": "a.assistant_intent_setfit.x"}]})
    assert legacy["gguf"] == "m.gguf"  # type: ignore
    assert model_pull._model_targets({"files": [{"path": "m.gguf"}, {"path": ""}]}) == {"gguf": "m.gguf"}


def test_model_pull_apply_paths_and_fetch_validation(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(model_pull.services, "set_setting", lambda k, v: calls.__setitem__(k, v))
    model_pull._apply_model_paths({"env": {"gguf": "MY_GGUF"}}, {"gguf": "m.gguf", "setfit_router": "s"}, tmp_path)
    assert calls["assistant_local_model_path"].endswith("m.gguf")  # type: ignore
    with pytest.raises(ValueError):
        model_pull._fetch("file:///etc/passwd")
    with pytest.raises(ValueError):
        model_pull._fetch("https://")
    # sha256 on a real file
    f = tmp_path / "x"; f.write_bytes(b"abc")
    import hashlib
    assert model_pull._sha256(f) == hashlib.sha256(b"abc").hexdigest()


# ── assistant: training_data_share (sanitized, opt-in) ───────────────────
def test_training_share_redaction_and_sanitizers():
    text = "email a@b.com call +1 555 123 4567 guest #12345 pay 4111 1111 1111 1111"
    out = training_data_share._redact_text(text)
    assert "a@b.com" not in out and "4111" not in out
    rows = [{"message": text, "rating": "2", "expected_answer": "x", "user_note": "n"},
            {"message": "ok", "rating": None}]
    san = training_data_share._sanitize_feedback(rows)
    assert san[0]["rating"] == 2 and san[0]["sanitized"] is True
    assert san[0]["message"].find("a@b.com") == -1
    text_rows = training_data_share._sanitize_text_rows([{"text": text, "messages": [{"content": text}, "x"], "n": 1},
                                                         "notdict"])
    assert len(text_rows) == 1 and "a@b.com" not in text_rows[0]["text"]  # type: ignore
    policy = training_data_share._sanitize_policy_audit([{"action": "a", "reason": text, "x": 1}, "notdict"])
    assert policy[0]["action"] == "a" and policy[0]["sanitized"] is True  # type: ignore
    assert training_data_share._cap_rows([1, 2, 3], limit=2) == [2, 3]
    assert training_data_share._cap_rows([1, 2], limit=5) == [1, 2]


def test_training_share_load_jsonl_and_state(tmp_path, monkeypatch):
    p = tmp_path / "x.jsonl"
    p.write_text('{"a":1}\n\nbad\n{"b":2}\n', encoding="utf-8")
    assert training_data_share._load_jsonl(p) == [{"a": 1}, {"b": 2}]
    assert training_data_share._load_jsonl(tmp_path / "nope") == []
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(training_data_share, "SHARE_STATE_PATH", state_path)
    assert training_data_share._load_state() == {}
    training_data_share._save_state({"enabled": True}); assert training_data_share._load_state()["enabled"] is True
    state_path.write_text("not-json", encoding="utf-8"); assert training_data_share._load_state() == {}
    assert training_data_share._min_bytes() >= 1


def test_training_share_last_upload_and_maybe(monkeypatch, tmp_path):
    monkeypatch.setattr(training_data_share, "SHARE_STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(training_data_share, "_enabled", lambda: False)
    assert training_data_share.should_upload_now() == (False, "disabled")
    assert training_data_share.maybe_upload_monthly() == {"ok": False, "skipped": "disabled"}
    assert training_data_share.upload_training_package() == {"ok": False, "error": "disabled"}


def test_training_share_set_consent_requires_opt_in(monkeypatch, tmp_path, clean_db):
    monkeypatch.setattr(training_data_share, "SHARE_STATE_PATH", tmp_path / "s.json")
    with pytest.raises(ValueError):
        training_data_share.set_share_consent(True, actor="u", consent_text="  ")
    res = training_data_share.set_share_consent(True, actor="u", consent_text="yes")
    assert res["enabled"] is True  # type: ignore
    assert training_data_share.set_share_consent(False)["enabled"] is False  # type: ignore


# ── entitlements + demo ──────────────────────────────────────────────────
def test_entitlements_check_limit(clean_db):
    tenant.ensure_default_tenant()
    res = check_limit("rooms", requested=1, current=0, mode="local", tenant_id=tenant.DEFAULT_TENANT_ID)
    assert res["allowed"] is True
    starter = check_limit("rooms", requested=100, current=0, mode="cloud")
    assert starter["allowed"] is False and starter["reason"] == "limit_exceeded"
    assert check_limit("rooms", requested=1, current="bad", mode="cloud")["current"] == 0  # type: ignore


def test_demo_helpers(monkeypatch):
    monkeypatch.setattr(demo, "is_demo_mode", lambda: True)
    allowed, _ = demo.demo_guard("destructive_action")
    assert allowed is False
    monkeypatch.setattr(demo, "is_demo_mode", lambda: False)
    assert demo.demo_guard("destructive_action")[0] is True


# ── services/_monolith pure helpers ──────────────────────────────────────
def test_monolith_helpers(tmp_path, monkeypatch):
    assert _monolith._round_money("1.234") == 1.23
    assert _monolith._round_money("bad") == 0.0
    assert _monolith._round_money(None) == 0.0
    assert _monolith._round_qty("1.23456") == 1.2346
    assert _monolith._round_qty("bad") == 0.0
    assert _monolith._qty_eq(1.0, 1.0000000001) is True
    assert _monolith._traceability_text(lot_code="L", batch_id=3, expiry_date="2026-01-01", received_at="2026-01-01 10:00:00 extra")
    assert _monolith._traceability_text() == ""
    assert _monolith._sanitize_command_arg("ok") == "ok"
    for bad in ("a\nb", "a\rb", "a\x00b"):
        with pytest.raises(ValueError): _monolith._sanitize_command_arg(bad)
    assert _monolith.t("k") == "k"
    _monolith.set_language("ar"); _monolith.set_language("xx"); assert _monolith.get_language() == "en"
    assert _monolith._norm_text("  A   B ") == "a b"  # type: ignore
    assert _monolith._norm_phone("+1 (555) 123-4567")  # type: ignore
    assert _monolith._name_score("Acme Corp", "acme corp") == 1.0  # type: ignore


def test_monolith_safe_export_and_confined_paths(tmp_path, monkeypatch):
    assert _monolith._safe_export_filename("../a b.txt", suffix=".csv") == "a_b.txt.csv"  # type: ignore
    root = tmp_path / "root"; root.mkdir()
    inside = root / "a.txt"; inside.write_text("x")
    assert _monolith._confined_export_path(inside, root=root) == inside  # type: ignore
    with pytest.raises(ValueError):
        _monolith._confined_export_path(tmp_path / "outside", root=root)
    monkeypatch.setattr(_monolith, "ANALYTICS_EXPORT_DIR", root, raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", root, raising=False)
    out = root / "j.json"; _monolith._write_json(out, {"a": 1}, root=root)
    assert json.loads(out.read_text()) == {"a": 1}
    csv_out = root / "x.csv"; _monolith._write_csv(csv_out, [{"a": 1, "b": 2}], root=root)
    assert csv_out.read_text()


def test_monolith_validate_setting(clean_db):
    # use real catalog keys of various types
    norm, err = _monolith._validate_setting("nonexistent-key", "x")
    assert err and norm is None
    # unknown type safe fallback not needed; known keys from catalog
    assert _monolith._validate_setting("property_name", "  Acme  ")[0] == "Acme"  # type: ignore


def test_monolith_actor_context(clean_db):
    tok = _monolith.set_current_actor("manager", actor_user_id="u", actor_role="manager")
    assert _monolith.get_current_actor()["actor"] == "manager"
    _monolith.reset_current_actor(tok)
    assert _monolith.get_current_actor() == {}
    _monolith.reset_current_actor(object())  # type: ignore


def test_monolith_nights_and_range_where():
    assert _monolith._nights("2026-01-01", "2026-01-03") == 2  # type: ignore
    assert _monolith._range_where("2026-01-01", "2026-01-02", col="at")[0]  # type: ignore


def test_monolith_calc_service_line_tax_and_payment_allocation(clean_db):
    taxed = _monolith._calc_service_line_tax(100, True)
    assert taxed["net"] == 100 and taxed["gross"] == 114  # type: ignore
    assert _monolith._calc_service_line_tax(100, False)["gross"] == 100  # type: ignore
    alloc = _monolith._normalize_payment_allocation(None, 100, allow_empty=True)
    assert alloc is not None  # type: ignore
