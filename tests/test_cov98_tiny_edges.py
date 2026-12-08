"""Real branch coverage for tiny missed edges."""
from __future__ import annotations

import pytest

from app_core import mode, rate_limit, tenant
from ui.web import form_utils as f


def test_mode_source():
    assert mode._mode_source(None) == "default"
    assert mode._mode_source("   ") == "default"
    assert mode._mode_source("cloud") == "env"
    assert mode._mode_source("CLOUD") == "env"
    assert mode._mode_source("nope") == "invalid_env"


def test_rate_limit_expired_entries(monkeypatch):
    rate_limit.reset_rate_limits(); rate_limit._buckets["k"].append(0.0); monkeypatch.setattr(rate_limit.time, "time", lambda: 100.0)
    assert rate_limit.check_rate("k", 1, window_seconds=1)["allowed"] is True


def test_tenant_header_and_request_exceptions(monkeypatch):
    monkeypatch.setenv(tenant.TENANT_HEADER_ENABLED_ENV, "1")
    class BadHeaders:
        def get(self, *a, **k): raise RuntimeError("x")
    assert tenant.resolve_tenant_from_headers(BadHeaders()) == tenant.DEFAULT_TENANT_ID
    class BadRequest:
        @property
        def headers(self): raise RuntimeError("x")
    assert tenant.resolve_tenant_from_request(BadRequest()) == tenant.DEFAULT_TENANT_ID
    assert tenant.resolve_tenant_from_headers(None) == tenant.DEFAULT_TENANT_ID


def test_tenant_provisioning_readback(clean_db, monkeypatch):
    monkeypatch.setattr(tenant, "get_tenant", lambda key: None)
    with pytest.raises(RuntimeError): tenant.provision_tenant("x")


def test_form_optional_and_float_edges():
    with pytest.raises(ValueError): f.form_optional_str({"x": object()}, "x")
    with pytest.raises(ValueError): f.form_optional_int({"x": "bad"}, "x")
    with pytest.raises(ValueError): f.form_optional_int({"x": "1x"}, "x")
    assert f.form_optional_int({"x": ""}, "x", 4) == 4
    with pytest.raises(ValueError): f.form_optional_float({"x": "bad"}, "x")
    with pytest.raises(ValueError): f.form_optional_float({"x": "nan"}, "x")
    with pytest.raises(ValueError): f.form_optional_float({"x": "inf"}, "x")
    with pytest.raises(ValueError): f.form_optional_float({"x": "-inf"}, "x")
    assert f.form_optional_float({"x": ""}, "x", 1.0) == 1.0
    assert f.form_optional_float({"x": "1.5"}, "x") == 1.5
    with pytest.raises(ValueError): f.form_bool({"x": object()}, "x")
    assert f.form_bool({"x": False}, "x", True) is False
    for value in ("0", "false", "no", "off"):
        assert f.form_bool({"x": value}, "x", True) is False
