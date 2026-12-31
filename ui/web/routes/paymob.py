"""Paymob pay-in integration routes (checkout + webhook)."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app_core import paymob, services, tenant
from ui.web import deps

logger = logging.getLogger(__name__)

router = APIRouter()


def _metadata(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {}
    candidates = [
        payload.get("metadata"),
        (payload.get("data") or {}).get("metadata") if isinstance(payload.get("data"), dict) else None,
        (payload.get("obj") or {}).get("metadata") if isinstance(payload.get("obj"), dict) else None,
    ]
    raw_obj = payload.get("obj")
    obj = raw_obj if isinstance(raw_obj, dict) else {}
    raw_order = obj.get("order") if isinstance(obj, dict) else None
    order = raw_order if isinstance(raw_order, dict) else {}
    candidates.append(order.get("metadata") if isinstance(order, dict) else None)
    for cand in candidates:
        if isinstance(cand, dict):
            return cand
        if isinstance(cand, str):
            try:
                parsed = json.loads(cand)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return {}


def _received_hmac(request: Request, payload: Any) -> Optional[str]:
    for key in ("hmac", "HMAC", "signature"):
        val = request.query_params.get(key)
        if val:
            return str(val)
    for header in ("x-paymob-hmac", "x-paymob-signature", "x-hmac", "x-signature"):
        val = request.headers.get(header)
        if val:
            return str(val)
    if isinstance(payload, dict):
        for key in ("hmac", "signature"):
            val = payload.get(key)
            if val:
                return str(val)
    return None


def _transaction_obj(payload: Any) -> dict:
    if isinstance(payload, dict):
        obj = payload.get("obj")
        if isinstance(obj, dict):
            return obj
    return payload if isinstance(payload, dict) else {}


def _amount_major(obj: dict, currency: str) -> Optional[float]:
    for key in ("amount_cents", "amountCents"):
        val = obj.get(key)
        if val is not None:
            try:
                return float(val) / 100.0
            except (TypeError, ValueError):
                pass
    val = obj.get("amount")
    if val is not None:
        # Paymob amounts are minor units when *_cents is absent in callbacks too;
        # keep major only if explicitly provided as decimal.
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        # Heuristic: large integers are cents.
        if float(val).is_integer() and f >= 1000:
            return f / 100.0
        return f
    return None


@router.post("/paymob/checkout")
async def paymob_checkout(request: Request):
    # Authenticated: requires an unlocked browser session.
    try:
        deps.require_unlock(request)
    except HTTPException:
        raise

    form = {}
    try:
        form = await deps.get_form(request)
    except Exception:
        form = {}

    def _f(name, default=""):
        value = form.get(name) if isinstance(form, dict) else None
        if value is None:
            value = request.query_params.get(name)
        return str(value).strip() if value is not None else default

    order_id = _f("order_id") or _f("order")
    reservation_id = _f("reservation_id") or _f("reservation")
    currency = _f("currency", "EGP") or "EGP"
    amount_raw = _f("amount", "")

    amount_cents = None
    if amount_raw:
        try:
            # Accept either major or minor units; prefer cents if integer-ish large.
            v = float(amount_raw)
            if v.is_integer() and v >= 1000:
                amount_cents = int(v)
            else:
                amount_cents = int(round(v * 100))
        except (TypeError, ValueError):
            amount_cents = None

    if order_id and amount_cents is None:
        try:
            order = services.get_web_order(int(order_id))
            if isinstance(order, dict):
                total = order.get("total_cents") or order.get("total")
            else:
                total = None
            if total is not None:
                amount_cents = int(total)
        except Exception:
            pass

    if amount_cents is None:
        amount_cents = 0

    metadata = {
        "tenant_id": tenant.get_current_tenant_id(),
    }
    if order_id:
        metadata["order_id"] = order_id
    if reservation_id:
        metadata["reservation_id"] = reservation_id

    config = paymob.get_config()
    integration_id = getattr(config, "moto_integration_id", None) or None

    try:
        result = paymob.create_payment_intention(
            amount_cents,
            currency,
            metadata,
            integration_id,
            api_key=getattr(config, "api_key", None),
            secret_key=getattr(config, "secret_key", None),
            base_url=getattr(config, "base_url", None),
            public_key=getattr(config, "public_key", None),
        )
    except Exception as exc:
        logger.warning("paymob_checkout_intention_failed error=%s", exc)
        raise HTTPException(status_code=502, detail="Paymob checkout unavailable")

    redirect_url = None
    client_secret = None
    intention_id = None
    if isinstance(result, str):
        redirect_url = result
    elif isinstance(result, dict):
        for key in ("redirect_url", "iframe_url", "checkout_url", "url"):
            if result.get(key):
                redirect_url = str(result.get(key))
                break
        client_secret = result.get("client_secret") or result.get("clientSecret")
        intention_id = result.get("id") or result.get("intention_id") or result.get("intentionId")
        if not redirect_url and client_secret:
            base_url = str(getattr(config, "base_url", "") or paymob.DEFAULT_BASE_URL).rstrip("/")
            public_key = getattr(config, "public_key", "") or ""
            redirect_url = (
                f"{base_url}/unifiedcheckout/?publicKey={public_key}&clientSecret={client_secret}"
            )
        if not redirect_url and result.get("payment_keys"):
            pk = result.get("payment_keys")
            if isinstance(pk, list) and pk:
                first = pk[0] if isinstance(pk[0], dict) else {}
                redirect_url = first.get("iframe_url") or first.get("redirect_url")

    if redirect_url:
        return RedirectResponse(url=redirect_url, status_code=303)

    # Fallback: return intention details as JSON.
    return JSONResponse(
        {
            "ok": True,
            "intention_id": intention_id,
            "client_secret": client_secret,
        },
        status_code=200,
    )


@router.post("/api/paymob/webhook")
async def paymob_webhook(request: Request):
    body = await request.body()
    payload: Any = {}
    if body:
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            try:
                form = await request.form()
                payload = {k: v for k, v in form.items() if isinstance(k, str)}
            except Exception:
                payload = {}
    if not isinstance(payload, dict):
        payload = {"data": payload}

    received = _received_hmac(request, payload)
    try:
        ok = paymob.verify_webhook_hmac(payload, received)
    except Exception as exc:
        logger.warning("paymob_webhook_hmac_error error=%s", exc)
        ok = False
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid HMAC")

    meta = _metadata(payload)
    tenant_id = meta.get("tenant_id") or meta.get("tenant") or meta.get("tenantId")
    obj = _transaction_obj(payload)

    order_id = (
        meta.get("order_id")
        or meta.get("orderId")
        or meta.get("web_order_id")
        or meta.get("order")
    )
    reservation_id = meta.get("reservation_id") or meta.get("reservationId") or meta.get("reservation")

    # Allow order/reservation to be provided at top level as well.
    if order_id is None:
        order_id = payload.get("order_id") or payload.get("orderId")
    if reservation_id is None:
        reservation_id = payload.get("reservation_id") or payload.get("reservationId")

    booking_reference = (
        meta.get("booking_reference")
        or meta.get("bookingReference")
        or payload.get("booking_reference")
        or payload.get("bookingReference")
    )
    _raw_reservation_ids = meta.get("reservation_ids") or payload.get("reservation_ids")
    reservation_ids: list[int] = []
    if isinstance(_raw_reservation_ids, str) and _raw_reservation_ids.strip():
        try:
            _parsed_ids = json.loads(_raw_reservation_ids)
        except Exception:
            _parsed_ids = [p.strip() for p in _raw_reservation_ids.split(",") if p.strip()]
        if isinstance(_parsed_ids, list):
            _raw_reservation_ids = _parsed_ids
    if isinstance(_raw_reservation_ids, list):
        for _raw_id in _raw_reservation_ids:
            try:
                reservation_ids.append(int(_raw_id))
            except Exception:
                continue

    currency = str(obj.get("currency") or payload.get("currency") or "EGP").strip() or "EGP"
    tx_id = obj.get("id") or payload.get("id")
    success = obj.get("success")
    if isinstance(success, str):
        success = success.strip().lower() in ("true", "1", "yes")

    amount_major = _amount_major(obj, currency)
    if amount_major is None:
        amount_major = _amount_major(payload, currency)

    def _record():
        if order_id not in (None, ""):
            try:
                services.set_order_payment(
                    int(order_id),
                    "Paymob",
                    amount=amount_major,
                    currency=currency,
                    idempotency_key=(f"paymob-{tx_id}" if tx_id not in (None, "") else ""),
                )
            except Exception as exc:
                logger.warning("paymob_webhook_set_order_payment_failed error=%s", exc)
        elif reservation_id not in (None, "") or reservation_ids or booking_reference:
            target_ids: list[int] = list(reservation_ids)
            if booking_reference and not target_ids:
                try:
                    _full_booking = None
                    _full_fn = getattr(services, "_booking_request_full", None)
                    if callable(_full_fn):
                        _full_booking = _full_fn(str(booking_reference))
                    if isinstance(_full_booking, dict) and str(_full_booking.get("status") or "") == "pending":
                        services.auto_confirm_booking_request(str(booking_reference))
                        if callable(_full_fn):
                            _full_booking = _full_fn(str(booking_reference))
                    for _rid in ((_full_booking if isinstance(_full_booking, dict) else {}).get("reservation_ids") or []):
                        try:
                            target_ids.append(int(_rid))
                        except Exception:
                            continue
                except Exception as exc:
                    logger.warning("paymob_webhook_booking_resolve_failed error=%s", exc)
            if not target_ids and reservation_id not in (None, ""):
                try:
                    target_ids = [int(reservation_id)]
                except Exception:
                    target_ids = []
            if len(target_ids) <= 1:
                if not target_ids:
                    return
                try:
                    services.record_payment(
                        int(target_ids[0]),
                        amount_major if amount_major is not None else 0.0,
                        "Paymob",
                        currency=currency,
                        reference=(str(tx_id) if tx_id not in (None, "") else ""),
                        idempotency_key=(f"paymob-{tx_id}" if tx_id not in (None, "") else ""),
                    )
                except Exception as exc:
                    logger.warning("paymob_webhook_record_payment_failed error=%s", exc)
                return
            # Multi-reservation booking: allocate in minor units proportionally
            # to each folio's charges so the total recorded equals the webhook
            # amount and replays stay idempotent per reservation.
            total_for_split = amount_major if amount_major is not None else 0.0
            weights: list[float] = []
            for _rid in target_ids:
                try:
                    _bd = services.get_balance_breakdown(int(_rid)) or {}
                    weights.append(max(0.0, float(_bd.get("total_charges") or 0)))
                except Exception:
                    weights.append(0.0)
            if sum(weights) <= 0:
                weights = [1.0] * len(target_ids)
            from app_core.domain.money import allocate_proportionally

            allocations = allocate_proportionally(total_for_split, weights)
            for _rid, _alloc in zip(target_ids, allocations):
                cents = int(_alloc * 100)
                if cents <= 0:
                    continue
                try:
                    services.record_payment(
                        int(_rid),
                        cents / 100.0,
                        "Paymob",
                        currency=currency,
                        reference=(str(tx_id) if tx_id not in (None, "") else ""),
                        idempotency_key=(
                            f"paymob-{tx_id}-{int(_rid)}" if tx_id not in (None, "") else ""
                        ),
                    )
                except Exception as exc:
                    logger.warning("paymob_webhook_record_payment_failed error=%s", exc)

    # Only record on successful (or unspecified) transaction status.
    if success is False:
        return JSONResponse({"ok": True, "status": "ignored"}, status_code=200)

    if tenant_id:
        try:
            with tenant.tenant_context(tenant_id):
                _record()
        except Exception as exc:
            logger.warning("paymob_webhook_tenant_context_failed error=%s", exc)
            _record()
    else:
        _record()

    return JSONResponse({"ok": True, "status": "ok"}, status_code=200)


@router.post("/api/paymob/webhook/payout")
async def paymob_payout_webhook(request: Request):
    """Payout callback receiver (disbursement status updates)."""
    body = await request.body()
    payload: Any = {}
    if body:
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            payload = {}
    if not isinstance(payload, dict):
        payload = {"data": payload}

    received = _received_hmac(request, payload)
    if received:
        try:
            if not paymob.verify_webhook_hmac(payload, received):
                raise HTTPException(status_code=400, detail="Invalid HMAC")
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("paymob_payout_webhook_hmac_error error=%s", exc)
            raise HTTPException(status_code=400, detail="Invalid HMAC")

    tenant_id = payload.get("tenant_id") or (payload.get("tenant") if isinstance(payload.get("tenant"), str) else None)

    def _handle():
        return services.payouts.handle_payout_callback(payload)

    try:
        if tenant_id:
            with tenant.tenant_context(str(tenant_id)):
                result = _handle()
        else:
            result = _handle()
    except Exception as exc:
        logger.warning("paymob_payout_webhook_failed error=%s", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "result": result}, status_code=200)
