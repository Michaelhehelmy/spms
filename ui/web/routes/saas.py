from __future__ import annotations

from fastapi import APIRouter, Request

from app_core import demo, entitlements, mode, tenant

router = APIRouter(tags=["saas"])


@router.get("/api/saas/status")
async def saas_status(request: Request):
    # Read-only diagnostics; no secrets.
    return {
        "ok": True,
        "mode": mode.mode_diagnostics(),
        "tenant": tenant.tenant_diagnostics(),
        "demo": demo.demo_diagnostics(),
        "entitlements": entitlements.entitlement_diagnostics(),
    }
