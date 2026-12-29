from app_core import tenant


def test_tenant_context_resets_per_call():
    t1 = tenant.set_current_tenant_id("tenant-a")
    assert tenant.get_current_tenant_id() == "tenant-a"
    tenant.reset_current_tenant_id(t1)
    # After reset, context should not leak tenant-a.
    t2 = tenant.set_current_tenant_id("tenant-b")
    assert tenant.get_current_tenant_id() == "tenant-b"
    tenant.reset_current_tenant_id(t2)