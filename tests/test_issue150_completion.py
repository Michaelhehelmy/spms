"""Issue #150 completion tests: orders/pricing, entitlements, MFA, lockout,
nightly maintenance, Postgres guards, tenant email verification, metrics."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app_core import db, entitlements, jobs, mfa, metrics, services, tenant
from app_core.services import pricing, products, web_orders

ROOT = Path(__file__).resolve().parents[1]


def _insert_product(name="Water", price=10.0, ptype="product", **extra):
    payload = {
        "type": ptype,
        "name": name,
        "base_price": price,
        "is_public": 1,
        "is_active": 1,
        **extra,
    }
    conn = db.connect()
    pid = products._insert_product(conn, payload)
    conn.commit()
    return pid


# ── Pricing rules (Phase 1.4) ────────────────────────────────────────────


def test_pricing_rule_types_and_priority(clean_db):
    pid = _insert_product(price=10.0)
    product = products.get_product(db.connect(), pid)

    # base price fallback with no rules
    assert pricing.resolve_price(product, qty=2)["unit_price"] == 10.0
    assert pricing.resolve_price(product, qty=2)["rule_type"] == "base_price"

    # per-unit tiers
    pricing.add_pricing_rule("tiers", "per_unit", product_id=pid, params={"tiers": [{"min_qty": 1, "price": 10}, {"min_qty": 3, "price": 8}]})
    assert pricing.resolve_price(product, qty=1)["unit_price"] == 10.0
    assert pricing.resolve_price(product, qty=3)["unit_price"] == 8.0
    assert pricing.resolve_price(product, qty=3)["subtotal"] == 24.0

    # higher priority wins
    pricing.add_pricing_rule("fixed", "fixed", product_id=pid, price=7.5, priority=1)
    assert pricing.resolve_price(product, qty=3)["unit_price"] == 7.5
    assert pricing.resolve_price(product, qty=3)["rule_type"] == "fixed"


def test_pricing_time_based_and_dynamic(clean_db):
    pid = _insert_product(price=10.0)
    product = products.get_product(db.connect(), pid)
    pricing.add_pricing_rule("hours", "time_based", product_id=pid, params={"unit": "hourly", "price_per_unit": 4})
    assert pricing.resolve_price(product, qty=1, context={"duration": 3})["unit_price"] == 12.0

    pricing.delete_pricing_rule(pricing.list_pricing_rules(pid)[0]["id"])
    pricing.add_pricing_rule("peak", "dynamic", product_id=pid, params={"multiplier": 1.2, "peak_dates": ["2026-12-25"], "peak_multiplier": 2.0})
    from datetime import datetime

    assert pricing.resolve_price(product, at=datetime(2026, 7, 1))["unit_price"] == 12.0
    assert pricing.resolve_price(product, at=datetime(2026, 12, 25))["unit_price"] == 20.0

    # inactive rules are ignored; unknown types rejected
    rule_id = pricing.list_pricing_rules(pid)[0]["id"]
    pricing.set_pricing_rule_active(rule_id, False)
    assert pricing.resolve_price(product)["rule_type"] == "base_price"
    with pytest.raises(ValueError):
        pricing.add_pricing_rule("bad", "nope", product_id=pid)
    with pytest.raises(ValueError):
        pricing.quote_product_price(999999)


# ── Web orders (Phases 1.2, 4.3, 4.4) ───────────────────────────────────


def test_web_order_lifecycle(clean_db):
    pid = _insert_product(price=10.0, track_stock=1, stock_qty=5)
    order = web_orders.create_web_order(
        {"name": "Alice", "email": "alice@example.com", "phone": "123"},
        [{"product_id": pid, "quantity": 2}],
        fulfillment_type="pickup",
    )
    assert order["order_status"] == "pending"
    assert order["order_number"].startswith("WEB-")
    assert len(order["items"]) == 1
    assert order["subtotal"] == 20.0
    assert order["total"] >= order["subtotal"]

    assert web_orders.get_order_by_number(order["order_number"])["id"] == order["id"]
    assert [o["id"] for o in web_orders.list_web_orders()] == [order["id"]]

    paid = web_orders.set_order_payment(order["id"], "Cash")
    assert paid["order_status"] == "paid"
    assert paid["payment_method"] == "Cash"
    assert web_orders.update_order_status(order["id"], "fulfilled")["order_status"] == "fulfilled"
    assert web_orders.update_order_status(order["id"], "completed")["order_status"] == "completed"
    with pytest.raises(ValueError):
        web_orders.update_order_status(order["id"], "pending")
    with pytest.raises(ValueError):
        web_orders.update_order_status(order["id"], "nonsense")

    stats = web_orders.order_stats()
    assert stats["order_count"] == 1
    assert stats["by_status"]["completed"]["count"] == 1


def test_web_order_validation(clean_db):
    pid = _insert_product()
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": ""}, [{"product_id": pid}])
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": "A"}, [])
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": "A"}, [{"product_id": pid}], fulfillment_type="teleport")
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": "A"}, [{"product_id": pid}], fulfillment_type="delivery")
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": "A"}, [{"product_id": 999999}])
    with pytest.raises(ValueError):
        web_orders.create_web_order({"name": "A"}, [{"product_id": pid, "quantity": 0}])


def test_abandoned_order_scan(clean_db):
    pid = _insert_product()
    order = web_orders.create_web_order(
        {"name": "Bob", "email": "bob@example.com"}, [{"product_id": pid}]
    )
    # Not old enough yet.
    assert web_orders.list_abandoned_orders(24) == []
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET created_at=datetime('now','localtime','-48 hours') WHERE id=?", (order["id"],))
    found = web_orders.list_abandoned_orders(24)
    assert [o["id"] for o in found] == [order["id"]]
    assert web_orders.mark_order_notified(order["id"])
    assert web_orders.list_abandoned_orders(24) == []


# ── Entitlements (Phase 3.5) ────────────────────────────────────────────


def test_entitlement_require_limit_and_features(clean_db):
    assert entitlements.require_limit("rooms")["allowed"] is True
    # Local mode always allows even past demo limits.
    assert entitlements.check_limit("rooms", current=10_000)["allowed"] is True
    assert entitlements.check_limit("rooms", current=10_000, mode="demo")["allowed"] is False
    assert entitlements.check_limit("rooms", current=1, mode="demo")["allowed"] is True
    assert entitlements.check_feature("api")["allowed"] is True  # local unrestricted
    assert entitlements.check_feature("api", mode="demo")["allowed"] is False
    assert entitlements.check_feature("exports", mode="cloud")["allowed"] is True
    assert entitlements.check_feature("exports", mode="demo")["allowed"] is False


def test_reservation_and_guest_limits_enforced(clean_db, monkeypatch):
    monkeypatch.setattr(
        entitlements,
        "check_limit",
        lambda *a, **k: {"allowed": False, "resource": "x", "current": 1, "limit": 1, "plan": "demo"},
    )
    with pytest.raises(ValueError, match="limit reached"):
        services.create_reservation("Guest", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03")
    with pytest.raises(ValueError, match="limit reached"):
        services.find_or_create_guest("Brand New Guest")


def test_plan_from_tenant_plan_name(clean_db, monkeypatch):
    from app_core import mode

    monkeypatch.setattr(mode, "get_mode", lambda: "cloud")
    monkeypatch.setattr(tenant, "get_current_tenant_id", lambda: "local-default")
    # P3-7: the registry row is read from the control DB directly.
    monkeypatch.setattr(entitlements, "_registry_tenant_row", lambda key: {"plan_name": "pro"})
    assert entitlements.get_plan()["name"] == "pro"
    monkeypatch.setattr(entitlements, "_registry_tenant_row", lambda key: {"plan_name": "unknown-plan"})
    assert entitlements.get_plan()["name"] == "starter"


# ── MFA (Phase 4.8) ─────────────────────────────────────────────────────


def test_mfa_totp_helpers():
    secret = mfa.generate_secret()
    code = mfa.totp_at(secret, 1_000_000_000)
    assert len(code) == 6 and code.isdigit()
    assert mfa.verify_totp(secret, code, at=1_000_000_000) == int(1_000_000_000 // 30)
    assert mfa.verify_totp(secret, code, at=1_000_000_000 + 30) is not None  # window
    assert mfa.verify_totp(secret, "000000", at=1_000_000_000) is None or code == "000000"
    assert mfa.verify_totp(secret, "abc", at=1_000_000_000) is None
    assert mfa.provisioning_uri(secret).startswith("otpauth://totp/")


def test_mfa_enrollment_verify_and_disable(clean_db):
    assert mfa.is_enabled() is False
    info = mfa.start_enrollment()
    secret = info["secret"]
    assert mfa.status()["pending"] is True
    with pytest.raises(ValueError):
        mfa.confirm_enrollment("000000")
    code = mfa.totp_at(secret)
    result = mfa.confirm_enrollment(code)
    assert len(result["backup_codes"]) == 8
    assert mfa.is_enabled() is True
    # Replay of the enrollment code is rejected.
    assert mfa.verify_code(code) is False
    # Fresh code works; backup code works once.
    assert mfa.verify_code(mfa.totp_at(secret, __import__("time").time() + 30)) is True
    backup = result["backup_codes"][0]
    assert mfa.verify_code(backup) is True
    assert mfa.verify_code(backup) is False
    with pytest.raises(ValueError):
        mfa.disable("wrong")
    mfa.disable("testpass")
    assert mfa.is_enabled() is False


# ── Progressive lockout (Phase 4.7) ────────────────────────────────────


def test_progressive_lockout_escalates(clean_db):
    from datetime import datetime

    services.set_setting("lockout_attempts", "2")
    services.set_setting("lockout_minutes", "5")
    services.set_setting("lockout_max_minutes", "60")

    def _minutes_left() -> float:
        row = db.connect().execute("SELECT value FROM app_metadata WHERE key='lockout_until'").fetchone()
        return (datetime.fromisoformat(row["value"]) - datetime.now()).total_seconds() / 60

    assert services.verify_password("wrong") is False
    assert services.verify_password("wrong") is False
    assert 4 <= _minutes_left() <= 5.1
    # Simulate the wait expiring; a second lockout escalates to 10 minutes.
    with db.transaction() as conn:
        conn.execute("UPDATE app_metadata SET value='2000-01-01T00:00:00' WHERE key='lockout_until'")
    assert services.verify_password("wrong") is False
    assert services.verify_password("wrong") is False
    assert 9 <= _minutes_left() <= 10.1
    # Success resets the escalation.
    with db.transaction() as conn:
        conn.execute("UPDATE app_metadata SET value='2000-01-01T00:00:00' WHERE key='lockout_until'")
    assert services.verify_password("testpass") is True
    row = db.connect().execute("SELECT value FROM app_metadata WHERE key='lockout_count'").fetchone()
    assert row["value"] == "0"


# ── Nightly maintenance (Phase 3.6) ────────────────────────────────────


def test_nightly_maintenance_enqueue_idempotent_and_runs(clean_db, tmp_path):
    queue = jobs.InMemoryJobQueue()
    first = jobs.enqueue_nightly_maintenance(queue, day="2026-01-01")
    second = jobs.enqueue_nightly_maintenance(queue, day="2026-01-01")
    assert [j.id for j in first] == [j.id for j in second]
    assert queue.size() == 3

    stats = jobs.run_job_worker(
        queue, jobs.default_job_handlers(), max_jobs=3, lease_seconds=60
    )
    assert stats["processed"] == 3
    assert stats["failed"] == 0
    assert stats["succeeded"] == 3


def test_nightly_maintenance_script(clean_db, tmp_path):
    spec = importlib.util.spec_from_file_location("nightly_maintenance", ROOT / "scripts" / "nightly_maintenance.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    result = module.run_nightly(backup_to=str(tmp_path / "nightly.db"), day="2026-02-02")
    assert result["ok"] is True
    assert len(result["enqueued"]) == 3
    assert (tmp_path / "nightly.db").exists()
    # Same-day re-run: idempotent, no duplicate jobs, nothing left to process.
    again = module.run_nightly(backup_to=str(tmp_path / "nightly.db"), day="2026-02-02")
    assert again["ok"] is True
    assert [j["id"] for j in again["enqueued"]] == [j["id"] for j in result["enqueued"]]
    assert again["worker"]["processed"] == 0


# ── Postgres execute guards (Phase 3.7) ────────────────────────────────


def _load_migration_script():
    spec = importlib.util.spec_from_file_location(
        "migrate_sqlite_to_postgres", ROOT / "scripts" / "migrate_sqlite_to_postgres.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_postgres_execute_requires_confirmation(clean_db):
    module = _load_migration_script()
    report = module.collect_report(Path(db.DB_PATH))
    with pytest.raises(ValueError, match="--confirm MIGRATE"):
        module._execute_postgres(report, "postgresql://example/db")
    with pytest.raises(ValueError, match="invalid Postgres schema"):
        module._execute_postgres(report, "postgresql://example/db", schema="bad schema!", confirm="MIGRATE")


def test_postgres_execute_requires_driver(clean_db):
    module = _load_migration_script()
    report = module.collect_report(Path(db.DB_PATH))
    try:
        import psycopg  # noqa: F401
    except ImportError:
        with pytest.raises(RuntimeError, match="psycopg"):
            module._execute_postgres(report, "postgresql://example/db", confirm="MIGRATE")
    else:  # pragma: no cover - only when the optional driver is installed
        pytest.skip("psycopg installed; guard test not applicable")


# ── Tenant registration email verification (Phase 3.8) ────────────────


def test_tenant_email_verification_flow(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_REQUIRE_EMAIL_VERIFICATION", "1")
    row = tenant.request_tenant_registration("verify-camp", camp_name="Verify Camp", owner_email="owner@example.com")
    assert row["status"] == "pending_verification"
    with pytest.raises(ValueError, match="Email verification is required"):
        tenant.approve_tenant_registration("verify-camp")
    info = tenant.issue_email_verification("verify-camp")
    assert info["path"].startswith("/verify-email?tenant=verify-camp&token=")
    with pytest.raises(ValueError):
        tenant.verify_tenant_email("verify-camp", "wrong-token")
    result = tenant.verify_tenant_email("verify-camp", info["token"])
    assert result["verified"] is True
    assert result["activated"] is True  # auto-approve default is on
    assert tenant.get_tenant("verify-camp")["status"] == "active"


def test_tenant_owner_password_reset(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_REGISTRATION_AUTO_APPROVE", "0")
    tenant.request_tenant_registration("reset-camp", camp_name="Reset Camp", owner_email="owner@example.com")
    tenant.approve_tenant_registration("reset-camp")
    with tenant.tenant_context("reset-camp"):
        services.set_super_password("oldpass")
        info = mfa.start_enrollment()
        mfa.confirm_enrollment(mfa.totp_at(info["secret"]))
        assert mfa.is_enabled() is True

    reset = tenant.issue_password_reset("reset-camp")
    with pytest.raises(ValueError):
        tenant.reset_tenant_owner_password("reset-camp", "wrong-token", "newpass1")
    result = tenant.reset_tenant_owner_password("reset-camp", reset["token"], "newpass1")
    assert result["ok"] is True
    assert len(result["recovery_codes"]) == 8
    with tenant.tenant_context("reset-camp"):
        assert services.verify_password("newpass1") is True
        assert services.verify_password("oldpass") is False
        # A verified email reset is the account-recovery factor: MFA is cleared.
        assert mfa.is_enabled() is False
    # Token is single use.
    with pytest.raises(ValueError):
        tenant.reset_tenant_owner_password("reset-camp", reset["token"], "another1")


def test_tenant_reject_flow(clean_db, monkeypatch):
    monkeypatch.setenv("SPMS_TENANT_REGISTRATION_AUTO_APPROVE", "0")
    row = tenant.request_tenant_registration("reject-camp", camp_name="Reject Camp", owner_email="o@example.com")
    assert row["status"] == "pending"
    assert tenant.reject_tenant_registration("reject-camp")["status"] == "rejected"


def test_tenant_strict_fallback_guard(clean_db, monkeypatch):
    from app_core import mode

    monkeypatch.setattr(mode, "get_mode", lambda: "cloud")
    with tenant.tenant_context("ghost-tenant"):
        with pytest.raises(RuntimeError, match="not provisioned"):
            db.effective_db_path()
    monkeypatch.setenv("SPMS_TENANT_STRICT", "0")
    with tenant.tenant_context("ghost-tenant"):
        assert db.effective_db_path() == db.DB_PATH


# ── Metrics (Phase 3.10) ───────────────────────────────────────────────


def test_metrics_render(clean_db):
    metrics.reset_for_tests()
    metrics.observe_request("GET", "/pos", 200, 0.01)
    metrics.observe_request("POST", "/reservations/5", 500, 1.5)
    text = metrics.render_prometheus()
    assert 'spms_http_requests_total{method="GET",route="pos",status="200"} 1' in text
    assert 'spms_http_requests_total{method="POST",route="reservations",status="500"} 1' in text
    assert "spms_http_request_duration_seconds_bucket" in text
    assert "spms_up" in text
    assert "spms_usage" in text
    metrics.reset_for_tests()
    assert "spms_http_requests_total{" not in metrics.render_prometheus()


# ── Storage: tenant keys, lifecycle, per-tenant backup upload/restore ───


def test_storage_tenant_scoped_keys(clean_db, monkeypatch):
    from app_core import storage

    monkeypatch.setenv("SPMS_TENANT_STRICT", "0")
    with tenant.tenant_context("acme"):
        key = storage.storage_key_for_artifact("invoice", "inv-1.txt", tenant_prefix=True)
        assert key == "tenants/acme/invoices/inv-1.txt"
    key = storage.storage_key_for_artifact("invoice", "inv-1.txt", tenant_prefix=False)
    assert key == "invoices/inv-1.txt"


def test_storage_lifecycle_local_is_noop(clean_db):
    from app_core import storage

    backend = storage.get_storage(refresh=True)
    result = backend.apply_lifecycle_policy([{"id": "x", "prefix": "exports/", "expire_days": 30}])
    assert result["applied"] is False
    assert result["backend"] == "local"


def test_tenant_backup_upload_retention_and_restore(clean_db, tmp_path):
    from app_core import storage

    tenant.request_tenant_registration("bk-camp", camp_name="Bk Camp", owner_email="bk@example.com")
    spec = importlib.util.spec_from_file_location("tenant_backup", ROOT / "scripts" / "tenant_backup.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    storage.reset_storage_for_tests()
    out_dir = tmp_path / "backups_out"
    assert module.main(["bk-camp", "--out", str(out_dir), "--upload", "--retain", "2"]) == 0
    remote = sorted((tmp_path / "backups" / "bk-camp").glob("backup-*.db"))
    assert remote, "uploaded snapshot should exist under the storage tenant prefix"
    assert any(p.name.endswith(".sha256") for p in (tmp_path / "backups" / "bk-camp").iterdir())

    key = f"backups/bk-camp/{remote[0].name}"
    assert module.main(["bk-camp", "--list-storage"]) == 0
    # Restore from the stored copy via the sha256-verified download path.
    assert module.main(["bk-camp", "--restore-from-storage", key]) == 0


# ── Trace-context propagation (Phase 3.10) ─────────────────────────────


def test_traceparent_parsing_and_propagation():
    from app_core import tracing

    valid = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    parsed = tracing.parse_traceparent(valid)
    assert parsed is not None
    assert parsed["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert parsed["span_id"] != parsed["parent_id"]

    for bad in ("", "nope", "00-abc-00f067aa0ba902b7-01", "ff-" + "a" * 32 + "-" + "b" * 16 + "-01", "00-" + "0" * 32 + "-" + "b" * 16 + "-01"):
        assert tracing.parse_traceparent(bad) is None

    ctx, token = tracing.start_span(valid)
    assert tracing.trace_id() == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert tracing.current_traceparent().startswith("00-4bf92f3577b34da6a3ce929d0e0e4736-")
    tracing.reset_span(token)
    assert tracing.trace_id() == ""

    ctx2, token2 = tracing.start_span("garbage")
    assert len(ctx2["trace_id"]) == 32
    tracing.reset_span(token2)


# ── Business profile / assistant business-type awareness (Phase 4.1+) ──


def test_business_profile_from_catalog(clean_db):
    profile = services.get_business_profile()
    assert profile["business_type"] in {
        "hotel", "camp", "retail", "fnb", "services", "rental", "experiences", "mixed"
    }
    assert profile["product_types"], "seeded catalog should be summarized"
    assert profile["business_type_source"] == "derived_from_catalog"
    assert profile["currency"]
    assert "contact" in profile and "operations" in profile
    # No secrets ever leak into the profile.
    assert "assistant_llm_api_key" not in json.dumps(profile)

    services.set_setting("business_type", "retail")
    explicit = services.get_business_profile()
    assert explicit["business_type"] == "retail"
    assert explicit["business_type_source"] == "setting"


def test_business_profile_canonical_action_and_assistant_tool(clean_db):
    from app_core.commands import ActionContext, execute_action

    result = execute_action("get_business_profile", {}, ActionContext(source="app")).unwrap()
    assert result["business_type"] == services.get_business_profile()["business_type"]

    from app_core.assistant.tools import TOOLS

    assert "get_business_profile" in TOOLS
    tool_result = TOOLS["get_business_profile"]["fn"]({})
    assert tool_result["business_type"] == result["business_type"]


def test_assistant_grounding_includes_business_profile(clean_db):
    from app_core.assistant import runtime

    grounding = runtime._assistant_grounding_context("what can you do")
    assert "Business profile" in grounding
    assert services.get_business_profile()["business_type"] in grounding


def test_with_media_fields_exposes_configuration(clean_db):
    pid = _insert_product(configuration={"image_path": "media/a.webp", "gallery": ["g1", ""]})
    row = products.get_product(db.connect(), pid)
    view = products.with_media_fields(row)
    assert view["image_path"] == "media/a.webp"
    assert view["gallery"] == ["g1"]
    assert view["configuration_json"] == row["configuration_json"]  # raw config preserved
    assert products.with_media_fields(None) is None
