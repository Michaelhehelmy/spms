"""Public tenant registration: pending → approve/reject, auto-approve mode."""

from __future__ import annotations

import pytest
import sqlite3

from app_core import db, paths, services, tenant


@pytest.fixture
def tenant_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports", raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", tmp_path / "invoices", raising=False)
    monkeypatch.delenv("SPMS_TENANT_ID", raising=False)
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def test_request_creates_pending_without_data_file_when_manual_approval(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, "0")
    services.init_db()
    row = tenant.request_tenant_registration(
        "sunrise-camp", camp_name="Sunrise Camp", owner_email="Owner@Example.com"
    )
    assert row["status"] == "pending"
    assert row["metadata"]["owner_email"] == "owner@example.com"
    assert row["metadata"]["camp_name"] == "Sunrise Camp"
    assert not (tenant_env / "tenants" / "sunrise-camp" / "property_manager.db").exists()
    assert tenant.is_tenant_provisioned("sunrise-camp") is False


def test_request_rejects_duplicates_and_invalid(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, "0")
    services.init_db()
    tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise", owner_email="a@b.example")
    with pytest.raises(ValueError, match="already registered"):
        tenant.request_tenant_registration("sunrise-camp", camp_name="Again", owner_email="a@b.example")
    with pytest.raises(ValueError):
        tenant.request_tenant_registration("www", camp_name="X", owner_email="a@b.example")
    with pytest.raises(ValueError):
        tenant.request_tenant_registration("../evil", camp_name="X", owner_email="a@b.example")
    with pytest.raises(ValueError):
        tenant.request_tenant_registration("ok-camp", camp_name="X", owner_email="not-an-email")
    with pytest.raises(ValueError):
        tenant.request_tenant_registration("ok-camp", camp_name="", owner_email="a@b.example")


def test_approve_provisions_and_activates(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, "0")
    services.init_db()
    tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise Camp", owner_email="o@b.example")
    row = tenant.approve_tenant_registration("sunrise-camp")
    assert row["status"] == "active"
    assert row["metadata"]["owner_email"] == "o@b.example"
    assert (tenant_env / "tenants" / "sunrise-camp" / "property_manager.db").exists()
    assert tenant.is_tenant_provisioned("sunrise-camp") is True
    # Idempotent second approve.
    again = tenant.approve_tenant_registration("sunrise-camp")
    assert again["status"] == "active"


def test_reject_then_rerequest(tenant_env, monkeypatch):
    monkeypatch.setenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, "0")
    services.init_db()
    tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise", owner_email="o@b.example")
    rejected = tenant.reject_tenant_registration("sunrise-camp")
    assert rejected["status"] == "rejected"
    with pytest.raises(ValueError, match="rejected"):
        tenant.approve_tenant_registration("sunrise-camp")
    again = tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise", owner_email="o@b.example")
    assert again["status"] == "pending"


def test_approve_unknown_registration_raises(tenant_env):
    services.init_db()
    with pytest.raises(LookupError):
        tenant.approve_tenant_registration("ghost-camp")
    with pytest.raises(LookupError):
        tenant.reject_tenant_registration("ghost-camp")


def test_auto_approve_provisions_immediately(tenant_env, monkeypatch):
    # Default is auto-approve (no env var needed).
    monkeypatch.delenv(tenant.TENANT_REGISTRATION_AUTO_APPROVE_ENV, raising=False)
    services.init_db()
    row = tenant.request_tenant_registration("sunrise-camp", camp_name="Sunrise", owner_email="o@b.example")
    assert row["status"] == "active"
    assert (tenant_env / "tenants" / "sunrise-camp" / "property_manager.db").exists()
