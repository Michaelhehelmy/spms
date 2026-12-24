"""Tests for Paymob commission + payout background jobs."""

from __future__ import annotations

import os

import pytest

from app_core import jobs, tenant, db, services
from app_core import paymob
from app_core.services import commission, payouts


@pytest.fixture
def paymob_configured(clean_db, monkeypatch):
    monkeypatch.setenv(paymob.PAYMOB_API_KEY_ENV, "test-key")
    return clean_db


def test_paymob_jobs_noop_when_api_key_unset(clean_db, monkeypatch):
    monkeypatch.delenv(paymob.PAYMOB_API_KEY_ENV, raising=False)

    calls = {"paymob": 0}

    def fake_create_payout(payload):
        calls["paymob"] += 1
        return {"id": "pm-x"}

    monkeypatch.setattr(paymob, "create_payout", fake_create_payout)

    gen_calls = {"n": 0}

    def fake_gen(tid, period):
        gen_calls["n"] += 1
        return 1

    monkeypatch.setattr(commission, "generate_commission_invoice", fake_gen)

    handlers = jobs.default_job_handlers()
    cj = handlers["commission.monthly_billing"]
    pj = handlers["payouts.process_pending"]

    assert cj(jobs.Job("j1", "commission.monthly_billing", {})) == []
    assert pj(jobs.Job("j2", "payouts.process_pending", {})) == []
    assert calls["paymob"] == 0
    assert gen_calls["n"] == 0


def test_commission_job_generates_for_tenants(paymob_configured, monkeypatch):
    tenant.provision_tenant_data("alpha-camp", name="Alpha Camp")

    gen_calls = []

    def fake_gen(tid, period):
        gen_calls.append((str(tid), period))
        return 1

    monkeypatch.setattr(commission, "generate_commission_invoice", fake_gen)

    handlers = jobs.default_job_handlers()
    cj = handlers["commission.monthly_billing"]
    res = cj(jobs.Job("j1", "commission.monthly_billing", {}))

    # At least the provisioned (local_free) tenant should be billed.
    assert len(gen_calls) >= 1
    assert all(isinstance(g[1], str) and len(g[1]) == 7 for g in gen_calls)


def test_commission_job_skips_higher_tier_tenants(paymob_configured, monkeypatch):
    tenant.provision_tenant_data("pro-camp", name="Pro Camp", plan_name="pro")

    gen_calls = []

    def fake_gen(tid, period):
        gen_calls.append(str(tid))
        return 1

    monkeypatch.setattr(commission, "generate_commission_invoice", fake_gen)

    # Force list_tenants to report a pro tenant only.
    monkeypatch.setattr(
        tenant,
        "list_tenants",
        lambda status=None: [{"tenant_key": "pro-camp", "plan_name": "pro", "status": "active"}],
    )

    handlers = jobs.default_job_handlers()
    cj = handlers["commission.monthly_billing"]
    cj(jobs.Job("j1", "commission.monthly_billing", {}))

    assert gen_calls == []


def test_payouts_job_calls_process_pending(paymob_configured, monkeypatch):
    payouts.create_payout_ledger_entry("local-default", 1000, "commission")
    monkeypatch.setattr(paymob, "create_payout", lambda payload: {"payout_id": "pm-999"})

    handlers = jobs.default_job_handlers()
    pj = handlers["payouts.process_pending"]
    res = pj(jobs.Job("j2", "payouts.process_pending", {}))

    assert isinstance(res, list)
    assert len(res) == 1
    assert res[0]["status"] == "processing"


def test_paymob_job_names_registered():
    handlers = jobs.default_job_handlers()
    assert "commission.monthly_billing" in handlers
    assert "payouts.process_pending" in handlers


def test_enqueue_paymob_maintenance_idempotent():
    queue = jobs.InMemoryJobQueue()
    first = jobs.enqueue_paymob_maintenance(queue, day="2026-01-01")
    second = jobs.enqueue_paymob_maintenance(queue, day="2026-01-01")
    assert [j.id for j in first] == [j.id for j in second]
    assert queue.size() == 2
