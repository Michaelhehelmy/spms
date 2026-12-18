"""Web order management dashboard (issue #150 phase 4.4).

Staff view of storefront/web orders persisted by ``services.web_orders``:
status lifecycle (pending -> paid -> fulfilled -> shipped/delivered ->
completed, or cancelled), fulfillment type, manual payment recording, and
customer notification on status changes (best effort via app_core.emailer).
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app_core import emailer, services
from ui.web import deps
from ui.web.form_utils import form_str
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect, guarded_unlock_redirect

router = APIRouter()


@router.get("/orders")
def orders_page(request: Request, status: str = "", fulfillment: str = ""):
    if not deps.is_unlocked(request):
        return guarded_unlock_redirect(request, "/unlock?next=/orders", "Unlock required to view orders.")
    try:
        stats = services.order_stats()
        orders = services.list_web_orders(
            status or None, limit=200, fulfillment_type=fulfillment or None
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        stats, orders = {}, []
    return render(
        request,
        "orders/index.html",
        {
            "title": "Orders",
            "orders": orders,
            "stats": stats,
            "statuses": services.ORDER_STATUSES,
            "fulfillment_types": services.FULFILLMENT_TYPES,
            "filter_status": status,
            "filter_fulfillment": fulfillment,
        },
    )


@router.get("/orders/{order_id}")
def order_detail(request: Request, order_id: int):
    if not deps.is_unlocked(request):
        return guarded_unlock_redirect(request, f"/unlock?next=/orders/{order_id}", "Unlock required to view orders.")
    try:
        order = services.get_web_order(order_id)
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        order = None
    if not order:
        deps.add_flash(request, "Order not found.", "error")
        return deps.redirect("/orders")
    return render(
        request,
        "orders/detail.html",
        {
            "title": f"Order {order.get('order_number')}",
            "order": order,
            "statuses": services.ORDER_STATUSES,
        },
    )


@router.post("/orders/{order_id}/status")
async def order_status(request: Request, order_id: int):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    new_status = form_str(form, "status")
    note = form_str(form, "note")
    try:
        order = services.update_order_status(order_id, new_status, note)
        try:
            emailer.notify_order(order, event="status_change")
        except Exception:
            pass
        deps.add_flash(request, f"Order status set to {new_status}.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/orders/{order_id}")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/orders/{order_id}/pay")
async def order_pay(request: Request, order_id: int):
    form = await deps.require_unlocked_form(request, permission="payments.manage")
    try:
        services.set_order_payment(order_id, form_str(form, "method", "Cash") or "Cash")
        deps.add_flash(request, "Payment recorded; order marked paid.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(f"/orders/{order_id}")
    deps.save_session(r, deps.get_session(request))
    return r
