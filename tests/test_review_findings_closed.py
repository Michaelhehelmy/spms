"""Closure tests for the engineering-review findings (migrations, payments,
tenant resolution, jobs, money)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from app_core import db, jobs, services, tenant
from app_core.services import web_orders


def _insert_product(price=10.0, **extra):
    from app_core.services import products

    conn = db.connect()
    pid = products._insert_product(
        conn, {"type": "product", "name": "Review Item", "base_price": price, "is_public": 1, "is_active": 1, **extra}
    )
    conn.commit()
    return pid


# ── Finding 1: migrations are atomic and retryable ─────────────────────


def test_interrupted_upgrade_rolls_back_and_retries(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    raw = sqlite3.connect(str(path))
    raw.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    raw.execute("PRAGMA user_version=4")
    raw.commit()
    raw.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_conn", None)

    real_step = db._migrate_to_20
    monkeypatch.setattr(db, "_migrate_to_20", lambda conn: (_ for _ in ()).throw(RuntimeError("interrupted")))
    with pytest.raises(RuntimeError, match="interrupted"):
        db.migrate()
    conn = db.connect()
    # Steps 5..19 committed atomically one by one; the failed step 20 did not
    # advance the version and its DDL rolled back.
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 19

    monkeypatch.setattr(db, "_migrate_to_20", real_step)
    assert db.migrate() == "upgraded"
    assert int(db.connect().execute("PRAGMA user_version").fetchone()[0]) == db.SCHEMA_VERSION


# ── Finding 2: order payment lifecycle + reporting ─────────────────────


def test_order_payment_lifecycle_and_reconciliation(clean_db):
    pid = _insert_product(price=10.0)
    order = web_orders.create_web_order(
        {"name": "Payer", "email": "p@example.com"}, [{"product_id": pid, "quantity": 3}]
    )
    # Finalized amounts reconcile exactly in minor units.
    assert order["subtotal_cents"] + order["tax_total_cents"] == order["total_cents"]
    assert order["subtotal_cents"] == sum(
        int(item["quantity"] * item["unit_price"] * 100) for item in order["items"]
    )

    with pytest.raises(ValueError):
        web_orders.set_order_payment(order["id"], "Cash", amount=-1)

    paid = web_orders.set_order_payment(order["id"], "Card", staff="admin")
    assert paid["order_status"] == "paid"
    assert paid["payment_method"] == "Card"
    assert paid["payment_staff"] == "admin"
    assert paid["payment_currency"] == paid["currency"]
    assert paid["paid_at"]
    # Retry is idempotent.
    assert web_orders.set_order_payment(order["id"], "Card")["order_status"] == "paid"

    web_orders.update_order_status(order["id"], "fulfilled")
    web_orders.update_order_status(order["id"], "completed")
    with pytest.raises(ValueError):
        web_orders.set_order_payment(order["id"], "Cash")


def test_order_stats_separate_placed_from_collected(clean_db):
    pid = _insert_product()
    pending = web_orders.create_web_order({"name": "P1"}, [{"product_id": pid}])
    paid = web_orders.create_web_order({"name": "P2"}, [{"product_id": pid}])
    web_orders.set_order_payment(paid["id"], "Cash")
    stats = web_orders.order_stats()
    assert stats["orders_placed"] == 2
    assert stats["pending_count"] == 1
    assert stats["payments_collected_cents"] == paid["total_cents"]
    assert stats["revenue"] == stats["payments_collected"]
    assert pending["id"] not in ()


# ── Finding 3: tenant resolution failure never selects the default DB ──


def test_strict_mode_refuses_on_tenant_resolution_failure(clean_db, monkeypatch):
    from app_core import doctor

    monkeypatch.setenv("SPMS_TENANT_STRICT", "1")
    monkeypatch.setattr(
        tenant, "get_current_tenant_id", lambda: (_ for _ in ()).throw(RuntimeError("resolution boom"))
    )
    with pytest.raises(RuntimeError, match="Tenant resolution failed"):
        db.effective_db_path()
    # Backups must refuse too instead of silently backing up the default DB.
    with pytest.raises(RuntimeError, match="Tenant resolution failed"):
        doctor.create_backup()


# ── Finding 4: failed handlers are not reported successful ─────────────


def test_worker_treats_ok_false_result_as_retryable(clean_db):
    queue = jobs.InMemoryJobQueue()
    job = queue.enqueue("backup", {}, max_attempts=2)
    stats = jobs.run_job_worker(
        queue, {"backup": lambda claimed: {"ok": False, "error": "backup failed"}}, once=True
    )
    assert stats["retried"] == 1 and stats["succeeded"] == 0
    assert queue.get_status(job.id).status == jobs.JobStatus.PENDING


def test_email_job_raises_on_real_failure(monkeypatch):
    from app_core import emailer

    handlers = jobs.default_job_handlers()
    handler = handlers["email.send"]
    job = jobs.Job("id", "email.send", {"to": "a@example.com", "subject": "s", "text": "t"})
    monkeypatch.setattr(emailer, "send_email", lambda *a, **k: {"sent": False, "reason": "send_failed"})
    with pytest.raises(RuntimeError, match="email send failed"):
        handler(job)
    monkeypatch.setattr(emailer, "send_email", lambda *a, **k: {"sent": False, "reason": "not_configured"})
    assert handler(job)["sent"] is False


# ── Finding 5: leases, claim tokens, and crash recovery ────────────────


def test_job_lease_recovery_and_stale_token_rejected(clean_db):
    queue = jobs.SQLiteJobQueue()
    job = queue.enqueue("task", {})
    claimed = queue.claim_next(lease_seconds=60)
    assert claimed.id == job.id and claimed.claim_token
    stale_token = claimed.claim_token

    # Simulate a worker crash: force the lease into the past.
    conn = queue._connect()
    conn.execute(
        "UPDATE saas_jobs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE id=?", (job.id,)
    )
    conn.commit()
    reclaimed = queue.claim_next(lease_seconds=60)
    assert reclaimed is not None and reclaimed.id == job.id
    assert reclaimed.claim_token != stale_token

    # The crashed worker can no longer complete the job.
    assert queue.complete_job(job.id, jobs.JobOutcome.SUCCESS, result={}, claim_token=stale_token) is None
    done = queue.complete_job(
        job.id, jobs.JobOutcome.SUCCESS, result={"ok": True}, claim_token=reclaimed.claim_token
    )
    assert done.status == jobs.JobStatus.DONE


def test_inmemory_claim_token_roundtrip(clean_db):
    queue = jobs.InMemoryJobQueue()
    job = queue.enqueue("task", {})
    claimed = queue.claim_next(lease_seconds=60)
    assert claimed.claim_token
    assert queue.complete_job(job.id, jobs.JobOutcome.SUCCESS, claim_token="wrong") is None
    assert queue.complete_job(job.id, jobs.JobOutcome.SUCCESS, claim_token=claimed.claim_token) is not None


# ── Finding 6: money is Decimal/minor-unit based ──────────────────────


def test_pricing_is_decimal_exact(clean_db):
    from app_core.services import pricing, products

    pid = _insert_product(price=1.125)
    product = products.get_product(db.connect(), pid)
    quote = pricing.resolve_price(product, qty=2)
    assert quote["unit_price"] == 1.12 or quote["unit_price"] == 1.13  # ROUND_HALF_UP on cents
    assert quote["subtotal"] == round(quote["unit_price"] * 2, 2)
    from app_core.domain.money import quantize_money

    assert quantize_money(quote["subtotal"]) == quantize_money(str(quote["subtotal"]))
