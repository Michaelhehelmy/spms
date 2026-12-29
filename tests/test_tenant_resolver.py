from app_core import tenant


def test_host_normalization_trailing_dot():
    assert tenant.resolve_tenant_from_host("Acme.spmsos.com.") == tenant.resolve_tenant_from_host("acme.spmsos.com")


def test_host_normalization_uppercase():
    assert tenant.resolve_tenant_from_host("ACME.spmsos.com") == "acme"


def test_host_normalization_port():
    assert tenant.resolve_tenant_from_host("acme.spmsos.com:8080") == "acme"


def test_host_normalization_reserved_slug():
    assert tenant.resolve_tenant_from_host("admin.spmsos.com") is None
    assert tenant.resolve_tenant_from_host("static.spmsos.com") is None