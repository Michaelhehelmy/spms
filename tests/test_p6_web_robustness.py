"""P6 web/UI robustness regression tests (issue #152, P6-1..P6-16).

Covers the implemented fixes: session timeout key alignment, assistant poll not
sliding the unlock, CSRF for unknown content types, login lockout, lock/logout
clearing privileged identity, pre-auth flows exempt from the app gate, reset
tokens surviving a failed tenant write, single-use TOTP/backup codes, verified
SMTP TLS, https-only non-redirecting report uploads, one Prometheus histogram
family, cache-only update notices on render, locked/backed-up updates with
credential redaction, a service worker that never caches authenticated HTML,
and the encrypted session cookie round-trip.
"""

from __future__ import annotations

import sqlite3
import time
import types
from contextlib import contextmanager
from pathlib import Path

import pytest

from app_core import services
from tests.web.conftest import client, set_session, web_app, web_env  # noqa: F401
from ui.web import deps

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_rate_buckets():
    """Keep the in-process auth limiter deterministic across tests."""
    deps._LOGIN_ATTEMPTS.clear()
    deps._SENSITIVE_ATTEMPTS.clear()
    yield
    deps._LOGIN_ATTEMPTS.clear()
    deps._SENSITIVE_ATTEMPTS.clear()


def _session_from_response(r) -> dict:
    """Decode the session cookie a response set (avoids duplicate-cookie conflicts)."""
    for key, value in r.headers.multi_items():
        if key.lower() == "set-cookie" and value.startswith(deps.SESSION_COOKIE + "="):
            return deps._decode_session(value.split(";", 1)[0].split("=", 1)[1])
    raise AssertionError("response did not set a session cookie")


def _response_cookie(r) -> str:
    for key, value in r.headers.multi_items():
        if key.lower() == "set-cookie" and value.startswith(deps.SESSION_COOKIE + "="):
            return value.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError("response did not set a session cookie")


def _fake_request(session_data: dict | None = None, *, ip: str = "203.0.113.7", path: str = "/"):
    cookies = {}
    if session_data is not None:
        cookies[deps.SESSION_COOKIE] = deps._encode_session(session_data)
    return types.SimpleNamespace(
        cookies=cookies,
        state=types.SimpleNamespace(),
        headers={},
        client=types.SimpleNamespace(host=ip),
        url=types.SimpleNamespace(path=path),
        method="POST",
    )


# ── P6-1: session timeout uses the catalog key ────────────────────────────


def test_session_timeout_prefers_catalog_key(clean_db):
    services.set_setting("session_timeout_minutes", "2")
    services.set_setting("session_timeout_min", "99")
    assert deps._session_timeout_minutes() == 2


def test_session_timeout_legacy_key_fallback(monkeypatch):
    monkeypatch.setattr(
        services,
        "get_setting",
        lambda key, default=None: {"session_timeout_minutes": "", "session_timeout_min": "7"}.get(key, default),
    )
    assert deps._session_timeout_minutes() == 7


def test_unlock_expiry_honors_configured_timeout(clean_db):
    now = int(time.time())
    services.set_setting("session_timeout_minutes", "20")
    req = _fake_request({"csrf": "t", "web_unlock_last": now - 120})
    assert deps.is_unlocked(req) is True

    # Lowering the configured timeout to 1 minute expires the same session.
    services.set_setting("session_timeout_minutes", "1")
    req2 = _fake_request({"csrf": "t", "web_unlock_last": now - 120})
    assert deps.is_unlocked(req2) is False


# ── P6-2: the assistant widget poll does not slide unlock ─────────────────


def test_assistant_state_poll_does_not_slide_unlock(client, monkeypatch):
    touched: list[str] = []
    real_touch = deps.touch_web_unlock

    def tracking_touch(request):
        touched.append(request.url.path)
        real_touch(request)

    monkeypatch.setattr(deps, "touch_web_unlock", tracking_touch)

    past = int(time.time()) - 60
    set_session(client, unlocked=True, extra={"web_unlock_last": past})

    r = client.get("/assistant/state")
    assert r.status_code == 200
    assert touched == [], "the widget poll must not count as user activity"
    # No session re-save at all on the poll: the unlock timestamp cannot slide.
    assert not any(k.lower() == "set-cookie" for k, _v in r.headers.multi_items())

    # Capture the session the server saves for a normal page request instead
    # of trusting response-cookie ordering (robust under random test order).
    saved: dict = {}
    real_save = deps.save_session

    def capture_save(resp, sess):
        saved.clear()
        saved.update(dict(sess))
        return real_save(resp, sess)

    monkeypatch.setattr(deps, "save_session", capture_save)
    r2 = client.get("/")
    assert r2.status_code == 200
    assert int(saved["web_unlock_last"]) > past
    assert touched == ["/"]


# ── P6-3: CSRF covers unknown content types ───────────────────────────────


def test_csrf_rejects_unknown_content_type_without_token(client):
    r = client.post("/lock", content=b"{}", headers={"content-type": "text/plain"})
    assert r.status_code == 400
    assert "csrf" in r.text.lower()

    r_json = client.post("/lock", json={})
    assert r_json.status_code == 400


def test_csrf_accepts_unknown_content_type_with_header_token(client):
    token = set_session(client, unlocked=False)
    r = client.post(
        "/lock", content=b"{}", headers={"content-type": "text/plain", "x-csrf-token": token}
    )
    assert r.status_code == 303


# ── P6-4: login rate limit / lockout ──────────────────────────────────────


def test_login_rate_limit_blocks_after_repeated_failures(monkeypatch):
    monkeypatch.setenv("PM_WEB_LOGIN_RATE_LIMIT", "2")
    monkeypatch.setenv("PM_WEB_LOGIN_RATE_WINDOW_SEC", "300")
    req = _fake_request()
    deps.enforce_auth_rate_limit(req, "login")  # first attempt allowed
    deps.record_auth_failure(req, "login")
    deps.record_auth_failure(req, "login")
    with pytest.raises(deps.HTTPException) as exc:
        deps.enforce_auth_rate_limit(req, "login")
    assert exc.value.status_code == 429


def test_login_failures_do_not_lock_the_unlock_path(monkeypatch):
    monkeypatch.setenv("PM_WEB_LOGIN_RATE_LIMIT", "1")
    req = _fake_request()
    deps.record_auth_failure(req, "login")
    with pytest.raises(deps.HTTPException):
        deps.enforce_auth_rate_limit(req, "login")
    # Dedicated bucket: the super-password path is still available.
    deps.enforce_auth_rate_limit(req, "unlock")


def test_login_route_reports_lockout(client, monkeypatch):
    from fastapi import HTTPException

    token = set_session(client, unlocked=False)
    flashes: list[str] = []
    real_add_flash = deps.add_flash

    def capture_flash(request, message, kind="info"):
        flashes.append(str(message))
        return real_add_flash(request, message, kind)

    monkeypatch.setattr(deps, "add_flash", capture_flash)

    def blocked(request, scope):
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")

    monkeypatch.setattr(deps, "enforce_auth_rate_limit", blocked)

    r = client.post(
        "/settings/users/login",
        data={"csrf": token, "username": "nobody", "user_password": "wrong"},
    )
    assert r.status_code == 303
    assert any("Too many attempts" in m for m in flashes), flashes


# ── P6-5: /lock locks privileged users; logout clears unlock ─────────────


def test_lock_clears_privileged_identity(client):
    token = set_session(
        client,
        unlocked=True,
        extra={
            deps._WEB_USER_KEY: {"id": 1, "username": "admin", "role": "admin"},
            "web_unlock_last": int(time.time()),
        },
    )
    r = client.post("/lock", data={"csrf": token})
    assert r.status_code == 303
    session = _session_from_response(r)
    assert "web_unlock_last" not in session
    assert deps._WEB_USER_KEY not in session


def test_user_logout_clears_unlock_state(client):
    token = set_session(
        client,
        unlocked=True,
        extra={
            deps._WEB_USER_KEY: {"id": 1, "username": "admin", "role": "admin"},
            "web_unlock_last": int(time.time()),
        },
    )
    r = client.post("/settings/users/logout", data={"csrf": token})
    assert r.status_code == 303
    session = _session_from_response(r)
    assert "web_unlock_last" not in session
    assert deps._WEB_USER_KEY not in session


# ── P6-6: pre-auth password flows stay reachable under the app gate ──────


def test_preauth_password_flows_exempt_from_app_gate(client, monkeypatch):
    monkeypatch.setenv("SPMS_REQUIRE_UNLOCK_FOR_APP", "1")
    for path in ("/forgot-password", "/reset-password", "/verify-email"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
    blocked = client.get("/settings")
    assert blocked.status_code == 303
    assert "/unlock" in blocked.headers.get("location", "")


# ── P6-7: token expiry; reset token survives a failed tenant write ───────


def test_email_verification_token_expires(two_tenants):
    from app_core import tenant

    slug = two_tenants[0]
    info = tenant.issue_email_verification(slug)
    with pytest.raises(ValueError, match="Invalid or expired"):
        tenant.verify_tenant_email(slug, "wrong-token")

    row = tenant.get_tenant(slug)
    meta = dict(row.get("metadata") or {})
    meta["email_verification"]["expires_at"] = "2000-01-01T00:00:00+00:00"
    tenant.provision_tenant(slug, metadata=meta)

    with pytest.raises(ValueError, match="Invalid or expired"):
        tenant.verify_tenant_email(slug, info["token"])
    # The expired attempt must not consume the token.
    still = (tenant.get_tenant(slug).get("metadata") or {}).get("email_verification")
    assert still and still.get("token_hash")


def test_password_reset_keeps_token_when_tenant_write_fails(two_tenants, monkeypatch):
    from app_core import tenant

    slug = two_tenants[0]
    token = tenant.issue_password_reset(slug)["token"]
    real_reset = services.reset_super_password
    calls = {"n": 0}

    def flaky_reset(password, reason="email-reset"):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("tenant db write failed")
        return real_reset(password, reason=reason)

    monkeypatch.setattr(services, "reset_super_password", flaky_reset)

    with pytest.raises(RuntimeError, match="tenant db write failed"):
        tenant.reset_tenant_owner_password(slug, token, "newpass123")

    # The token is still valid after the failed tenant write (owner not locked out).
    assert (tenant.get_tenant(slug).get("metadata") or {}).get("password_reset")

    out = tenant.reset_tenant_owner_password(slug, token, "newpass123")
    assert out["ok"] is True
    assert not (tenant.get_tenant(slug).get("metadata") or {}).get("password_reset")
    with tenant.tenant_context(slug):
        assert services.verify_password("newpass123")


# ── P6-8: TOTP replay and backup-code single consumption ─────────────────


def _enable_mfa():
    from app_core import mfa

    info = mfa.start_enrollment()
    code = mfa.totp_at(info["secret"])
    result = mfa.confirm_enrollment(code)
    return info["secret"], result["backup_codes"], code


def test_totp_is_single_use(clean_db, monkeypatch):
    from app_core import db, mfa

    secret, _codes, code = _enable_mfa()
    # The enrollment code is already consumed by confirm_enrollment.
    assert mfa.verify_code(code) is False
    # Rewind the stored replay counter by one step: the same code is accepted
    # exactly once and then permanently rejected.
    counter = mfa.verify_totp(secret, code)
    assert counter is not None
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_last_counter', ?)",
            (str(counter - 1),),
        )
    assert mfa.verify_code(code) is True
    assert mfa.verify_code(code) is False


def test_backup_code_is_single_use(clean_db, monkeypatch):
    from app_core import mfa

    _secret, codes, _code = _enable_mfa()
    before = mfa.status()["backup_codes_remaining"]
    assert mfa.verify_code(codes[0]) is True
    assert mfa.verify_code(codes[0]) is False
    assert mfa.status()["backup_codes_remaining"] == before - 1


def test_verify_code_reads_and_consumes_inside_one_write_transaction(clean_db, monkeypatch):
    """The replay/backup-code state read must happen inside BEGIN IMMEDIATE (P6-8)."""
    from app_core import db, mfa

    _secret, codes, _code = _enable_mfa()
    state = {"in_tx": False}
    real_tx = db.transaction

    @contextmanager
    def tracking_tx():
        state["in_tx"] = True
        try:
            with real_tx() as conn:
                yield conn
        finally:
            state["in_tx"] = False

    monkeypatch.setattr(db, "transaction", tracking_tx)
    real_read = mfa._read_meta
    reads: list[bool] = []

    def tracking_read(conn=None):
        reads.append(state["in_tx"])
        return real_read(conn)

    monkeypatch.setattr(mfa, "_read_meta", tracking_read)
    assert mfa.verify_code(codes[0]) is True
    assert reads and all(reads), f"state read outside the write transaction: {reads}"


# ── P6-10: SMTP uses a verified TLS context ───────────────────────────────


class _FakeSMTP:
    instances: list["_FakeSMTP"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.context = context
        self.starttls_context = "unset"
        self.logged_in = None
        self.sent = []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        return None

    def starttls(self, context=None):
        self.starttls_context = context

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, msg):
        self.sent.append(msg)


def test_smtp_ssl_uses_verified_context(monkeypatch):
    from app_core import emailer

    _FakeSMTP.instances.clear()
    monkeypatch.setenv("PM_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("PM_SMTP_SSL", "1")
    monkeypatch.delenv("PM_SMTP_PORT", raising=False)
    sentinel = object()
    monkeypatch.setattr(emailer.ssl, "create_default_context", lambda: sentinel)
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)

    out = emailer.send_email("guest@example.com", "Hi", "Body")
    assert out["sent"] is True
    inst = _FakeSMTP.instances[-1]
    assert inst.port == 465
    assert inst.context is sentinel


def test_smtp_starttls_uses_verified_context(monkeypatch):
    from app_core import emailer

    _FakeSMTP.instances.clear()
    monkeypatch.setenv("PM_SMTP_HOST", "smtp.example.com")
    monkeypatch.delenv("PM_SMTP_SSL", raising=False)
    monkeypatch.setenv("PM_SMTP_TLS", "1")
    sentinel = object()
    monkeypatch.setattr(emailer.ssl, "create_default_context", lambda: sentinel)
    monkeypatch.setattr(emailer.smtplib, "SMTP", _FakeSMTP)

    out = emailer.send_email("guest@example.com", "Hi", "Body")
    assert out["sent"] is True
    inst = _FakeSMTP.instances[-1]
    assert inst.starttls_context is sentinel


def test_default_ssl_context_validates_certificates():
    import ssl

    ctx = ssl.create_default_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


# ── P6-11: report upload is https-only and never follows redirects ──────


def test_report_upload_rejects_http(monkeypatch):
    from app_core import support

    def boom(*a, **k):
        raise AssertionError("opener must not be used for a plain-http upload")

    monkeypatch.setattr(support.urllib.request, "build_opener", boom)
    out = support.upload_support_report({"note": "x"}, upload_url="http://example.com/report")
    assert out == {"ok": False, "error": "invalid_upload_url"}


def test_report_upload_uses_no_redirect_opener(monkeypatch):
    from app_core import support

    captured: dict = {}

    class _Resp:
        status = 200

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            captured["req"] = req
            captured["timeout"] = timeout
            return _Resp()

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return _Opener()

    monkeypatch.setattr(support.urllib.request, "build_opener", fake_build_opener)
    out = support.upload_support_report({"note": "x"}, upload_url="https://example.com/report")
    assert out["ok"] is True
    assert out["status"] == 200
    assert captured["handlers"] == (support._NoRedirectHandler,)
    assert captured["req"].full_url == "https://example.com/report"
    # The handler refuses to turn a 3xx into a new request.
    assert support._NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "https://evil.example") is None


# ── P6-12: Prometheus exposition + authenticated /metrics ────────────────


@pytest.fixture
def fresh_metrics():
    from app_core import metrics

    metrics.reset_for_tests()
    yield metrics
    metrics.reset_for_tests()


def test_metrics_histogram_is_a_single_family(fresh_metrics, monkeypatch):
    metrics = fresh_metrics
    monkeypatch.setattr(metrics, "_business_gauges", lambda: [])
    metrics.observe_request("GET", "/reservations/12", 200, 0.05)
    metrics.observe_request("GET", "/reservations/13", 200, 0.2)
    metrics.observe_request("POST", "/pos/cart/add", 500, 3.0)
    text = metrics.render_prometheus()

    assert text.count("# TYPE spms_http_request_duration_seconds histogram") == 1
    assert "_duration_seconds_sum counter" not in text
    assert "_duration_seconds_count counter" not in text

    lines = text.splitlines()
    for group, count, total in (("reservations", 2, 0.25), ("pos", 1, 3.0)):
        buckets = [
            ln for ln in lines if ln.startswith(f'spms_http_request_duration_seconds_bucket{{route="{group}"')
        ]
        sums = [ln for ln in lines if ln.startswith(f'spms_http_request_duration_seconds_sum{{route="{group}"}}')]
        counts = [ln for ln in lines if ln.startswith(f'spms_http_request_duration_seconds_count{{route="{group}"}}')]
        assert len(buckets) == len(metrics.LATENCY_BUCKETS)
        assert len(sums) == 1 and len(counts) == 1
        assert float(counts[0].rsplit(" ", 1)[1]) == count
        assert float(sums[0].rsplit(" ", 1)[1]) == pytest.approx(total)
        values = [float(ln.rsplit(" ", 1)[1]) for ln in buckets]
        assert values == sorted(values)  # cumulative buckets
        assert values[-1] == count  # +Inf bucket equals the observation count


def test_metrics_endpoint_requires_configured_token(client, monkeypatch):
    monkeypatch.setenv("SPMS_METRICS_TOKEN", "metrics-secret")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer metrics-secret"})
    assert ok.status_code == 200
    assert "spms_http_request_duration_seconds" in ok.text


# ── P6-13: renders only read the cached update notice ─────────────────────


def test_render_update_notice_is_cache_only(monkeypatch):
    import app_core.updater as updater
    from ui.web import rendering

    cached = {"message": "Update available", "update_available": True}
    monkeypatch.setattr(updater, "_UPDATE_CACHE", {"checked_at_ts": 0.0, "result": cached})

    def boom(*a, **k):
        raise AssertionError("render must not run update/git/network checks")

    for name in ("get_cached_update_notice", "check_for_updates", "get_latest_release", "get_local_state"):
        monkeypatch.setattr(updater, name, boom)

    assert rendering._cached_update_notice() == cached
    monkeypatch.setattr(updater, "_UPDATE_CACHE", {"checked_at_ts": 0.0, "result": None})
    assert rendering._cached_update_notice() is None


def test_update_notice_non_force_never_checks_network(clean_db, monkeypatch):
    import app_core.updater as updater

    sentinel = {"ok": True, "message": "cached"}
    monkeypatch.setattr(updater, "_UPDATE_CACHE", {"checked_at_ts": 1.0, "result": sentinel})

    def boom(*a, **k):
        raise AssertionError("non-force update notice must not run git/network checks")

    for name in ("get_local_state", "check_for_updates", "get_latest_release"):
        monkeypatch.setattr(updater, name, boom)
    assert updater.get_cached_update_notice(force=False) is sentinel

    # Cold cache: still no network (a local placeholder is returned).
    monkeypatch.setattr(updater, "_UPDATE_CACHE", {"checked_at_ts": 0.0, "result": None})
    monkeypatch.setattr(updater, "get_local_state", lambda *a, **k: {"is_git_repo": False})
    for name in ("check_for_updates", "get_latest_release"):
        monkeypatch.setattr(updater, name, boom)
    notice = updater.get_cached_update_notice(force=False)
    assert notice["pending"] is True
    assert notice["update_available"] is False


# ── P6-14: locked, backed-up, redacted updates ───────────────────────────


def _fake_local_state():
    return {"is_git_repo": True, "dirty": False, "branch": "main", "commit_short": "abc1234"}


def test_apply_update_takes_lock_and_verified_backup(clean_db, monkeypatch, tmp_path):
    import app_core.updater as updater

    events: list = []

    @contextmanager
    def fake_lock():
        events.append("lock")
        path = tmp_path / "update.lock"
        path.write_text("locked", encoding="utf-8")
        yield path

    monkeypatch.setattr(updater, "_maintenance_lock", fake_lock)
    monkeypatch.setattr(updater, "get_local_state", lambda *a, **k: _fake_local_state())
    monkeypatch.setattr(updater, "_project_root", lambda: tmp_path)

    def fake_backup():
        events.append("backup")
        return {"ok": True, "backup_path": str(tmp_path / "b.db"), "sha256": "abc", "verified": True, "error": ""}

    monkeypatch.setattr(updater, "_pre_update_backup", fake_backup)
    monkeypatch.setattr(
        updater, "_run_git", lambda args, **k: events.append(("git", args)) or (0, "ok", "")
    )

    out = updater.apply_update()
    assert out["ok"] is True
    assert out["restart_required"] is True
    assert out["backup"]["verified"] is True
    assert events[0] == "lock"
    assert events[1] == "backup"
    assert [e[1][0] for e in events if isinstance(e, tuple)] == ["fetch", "pull"]


def test_apply_update_aborts_when_backup_fails(clean_db, monkeypatch, tmp_path):
    import app_core.updater as updater

    monkeypatch.setattr(updater, "_maintenance_lock", lambda: _null_lock())
    monkeypatch.setattr(updater, "get_local_state", lambda *a, **k: _fake_local_state())
    monkeypatch.setattr(updater, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(updater, "_pre_update_backup", lambda: {"ok": False, "error": "disk full"})

    def no_git(*a, **k):
        raise AssertionError("git must not run when the pre-update backup failed")

    monkeypatch.setattr(updater, "_run_git", no_git)
    out = updater.apply_update()
    assert out["ok"] is False
    assert "backup failed" in out["error"].lower()
    assert out["steps"] == []


def test_apply_update_reports_busy_maintenance_lock(clean_db, monkeypatch):
    import app_core.updater as updater

    monkeypatch.setattr(updater, "get_local_state", lambda *a, **k: _fake_local_state())
    monkeypatch.setattr(updater, "_pre_update_backup", lambda: (_ for _ in ()).throw(AssertionError("backup")))
    with updater._maintenance_lock():
        out = updater.apply_update()
    assert out["ok"] is False
    assert "already running" in out["error"].lower()


@contextmanager
def _null_lock():
    yield Path("/nonexistent/update.lock")


def test_pre_update_backup_reports_verified_backup(clean_db, monkeypatch):
    import app_core.updater as updater
    from app_core import doctor

    monkeypatch.setattr(
        doctor,
        "create_backup",
        lambda *a, **k: {"ok": True, "backup_path": "/tmp/x.db", "sha256": "deadbeef", "verified": {"ok": True}},
    )
    out = updater._pre_update_backup()
    assert out["ok"] is True
    assert out["verified"] is True
    assert out["sha256"] == "deadbeef"

    monkeypatch.setattr(doctor, "create_backup", lambda *a, **k: {"ok": False, "error": "no space"})
    assert updater._pre_update_backup()["ok"] is False


def test_pre_update_backup_skips_missing_or_empty_db(clean_db, monkeypatch, tmp_path):
    import app_core.updater as updater
    from app_core import db

    monkeypatch.setattr(db, "effective_db_path", lambda: str(tmp_path / "missing.db"))
    out = updater._pre_update_backup()
    assert out["ok"] is True and out["skipped"] is True

    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    monkeypatch.setattr(db, "effective_db_path", lambda: str(empty))
    out2 = updater._pre_update_backup()
    assert out2["ok"] is True and out2["skipped"] is True


def test_git_output_redacts_remote_credentials(monkeypatch):
    import app_core.updater as updater

    class _Proc:
        returncode = 1
        stdout = "origin https://user:supersecret@github.com/o/r.git (fetch)"
        stderr = "fatal: unable to access 'https://user:supersecret@github.com/o/r.git'"

    monkeypatch.setattr(updater.subprocess, "run", lambda *a, **k: _Proc())
    rc, out, err = updater._run_git(["remote", "-v"])
    assert rc == 1
    for text in (out, err):
        assert "supersecret" not in text
        assert "<redacted>@" in text


# ── P6-15: service worker never caches authenticated HTML ────────────────


def test_service_worker_does_not_cache_root():
    source = (ROOT / "ui" / "web" / "static" / "sw.js").read_text(encoding="utf-8")
    core = source.split("CORE_ASSETS", 1)[1].split("];", 1)[0]
    assert "'/'" not in core
    assert '"/"' not in core
    assert "caches.match('/')" not in source
    assert "clear-cache" in source


def test_service_worker_is_served_with_root_scope_and_no_cache(client):
    r = client.get("/static/sw.js")
    assert r.status_code == 200
    assert r.headers.get("service-worker-allowed") == "/"
    assert "no-cache" in r.headers.get("cache-control", "").lower()


# ── P6-16: encrypted session cookie round-trip ───────────────────────────


def test_session_cookie_roundtrip_and_honest_encryption():
    data = {"csrf": "tok", "web_unlock_last": 123, "nested": {"a": [1, 2]}}
    encoded = deps._encode_session(data)
    assert deps._decode_session(encoded) == data
    # Tampered payloads never raise; they decode to an empty session.
    assert deps._decode_session(encoded + "x") == {}
    if not deps.session_cookie_encrypted():
        # Documented fallback: signed only, and said so honestly.
        assert deps._decode_session(deps._serializer.dumps(data)) == data


@pytest.mark.skipif(not deps.session_cookie_encrypted(), reason="cryptography is not installed")
def test_session_cookie_payload_is_encrypted():
    encoded = deps._encode_session({"secret": "value", "web_unlock_last": 42})
    assert encoded.startswith("v2.")
    assert "secret" not in encoded
    assert "web_unlock_last" not in encoded
    assert deps._decode_session(encoded) == {"secret": "value", "web_unlock_last": 42}
