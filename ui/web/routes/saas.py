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

from fastapi import Header, HTTPException

from app_core import billing


@router.post("/api/billing/webhook")
async def billing_webhook(request: Request, stripe_signature: str | None = Header(default=None, alias="Stripe-Signature")):
    # Idempotent webhook processing; signature verified by adapter when configured.
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    adapter = billing.get_billing_adapter()
    try:
        result = adapter.process_webhook(payload, signature=stripe_signature)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "result": result}
