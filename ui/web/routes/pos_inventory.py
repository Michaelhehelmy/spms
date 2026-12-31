from __future__ import annotations

import logging
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app_core import barcodes, services
from app_core.commands import read_service
from app_core.db import connect
from app_core.services.pos_enrich import batch_trace, enrich_pos_rows, expiry_warn_days
from ui.web import deps
from ui.web.form_utils import form_bool, form_float, form_int, form_optional_int, form_optional_str, form_str
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect, safe_local_path

logger = logging.getLogger(__name__)
router = APIRouter()


def _warn_days() -> int:
    return expiry_warn_days()


# Shared implementation lives in app_core.services.pos_enrich (#150 2.3);
# aliases keep the route-local names/signatures existing callers use.
_enrich_pos_rows = enrich_pos_rows
_batch_trace = batch_trace


def _get_cart(request: Request):
    cart = deps.get_session(request).get("walkin_cart")
    if not isinstance(cart, list):
        cart = []
        deps.get_session(request)["walkin_cart"] = cart
    return cart


def _cart_view(cart):
    lines = []
    total = 0.0
    for i, it in enumerate(cart):
        qty = int(it.get("qty") or 0)
        price = float(it.get("price") or 0)
        tax = read_service("calculate_tax", price * qty, 0)
        gross = float(tax.get("gross", 0) or 0)
        total += gross
        line = {
            "idx": i,
            "desc": it.get("desc") or "",
            "qty": qty,
            "price": price,
            "inv_id": it.get("inv_id"),
            "batch_id": it.get("batch_id"),
            "lot_code": (it.get("lot_code") or "").strip(),
            "tax": round(
                float(tax.get("service", 0) or 0) + float(tax.get("vat", 0) or 0) + float(tax.get("city_tax", 0) or 0),
                2,
            ),
            "gross": round(gross, 2),
        }
        # Prefer persisted trace on cart item; enrich from DB if missing (graceful if gone).
        for k in (
            "batch_received_at",
            "batch_expiry_date",
            "batch_expiry_state",
            "batch_days_to_expiry",
            "batch_supplier",
        ):
            if it.get(k):
                line[k] = it.get(k)
        if not line.get("batch_received_at") and (line.get("batch_id") or line.get("lot_code")):
            line.update(
                {
                    k: v
                    for k, v in _batch_trace(line.get("batch_id"), line.get("lot_code")).items()
                    if v not in (None, "")
                }
            )
        lines.append(line)
    return lines, round(total, 2)


@router.get("/pos")
def pos(request: Request, q: str = "", scan: str = "", batch_item: str = "", tab: str = "sell", category: str = ""):
    cart = _get_cart(request)
    reservations = read_service(
        "search_reservations",
        exclude_statuses=["Cancelled", "No-Show", "Deleted"],
        order="check_in_desc",
        limit=200,
    )["reservations"]
    try:
        from app_core.commands import ActionContext, execute_action

        inv = execute_action("search_inventory", {"query": q}, ActionContext(source="web")).unwrap()
    except Exception:
        # Preserve the app's read-page resilience while sharing the canonical query.
        inv = read_service("get_inventory_items", q)
    if category:
        try:
            inv = [i for i in (inv or []) if str((i.get("category") if isinstance(i, dict) else getattr(i, "category", "")) or "") == category]
        except Exception:
            pass
    try:
        inventory_categories = services.get_inventory_categories()
    except Exception:
        inventory_categories = []
    try:
        recent_inventory_logs = [dict(r) for r in (services.get_recent_inventory_logs(20) or [])]
    except Exception:
        logger.exception("web.pos_inventory: failed to load recent inventory logs")
        recent_inventory_logs = []
    try:
        activities = read_service("list_activities", active_only=False)
        activity_stats = read_service("get_activity_stats")
    except Exception:
        logger.exception("web.pos_inventory: failed to load activities")
        activities, activity_stats = [], []
    try:
        from app_core.commands import ActionContext, execute_action

        meals = execute_action("list_meals", {"active_only": False}, ActionContext(source="web")).unwrap() or []
    except Exception:
        logger.exception("web.pos_inventory: failed to load meals")
        meals = []
    # Enrich meals with ingredient lines (list_meals omits them).
    for _meal in meals or []:
        try:
            if isinstance(_meal, dict) and not _meal.get("ingredients") and _meal.get("id"):
                _full = services.get_meal(int(_meal["id"]))
                if _full:
                    _meal["ingredients"] = _full.get("ingredients") or []
        except Exception:
            continue
    walkin_pos = _enrich_pos_rows(read_service("list_walkin_pos", 20))
    walkin_payments = read_service("list_walkin_payments", 20)
    scan_result = None
    if scan:
        try:
            from app_core.commands import ActionContext, execute_action

            scan_result = execute_action(
                "trace_barcode", {"code": scan, "include_movements": False}, ActionContext(source="web")
            ).unwrap()
        except Exception as e:
            scan_result = {"type": "error", "code": scan, "error": str(e)}
    try:
        expiring = read_service("get_expiring_batches", None, include_expired=True)
    except Exception:
        logger.exception("web.pos_inventory: failed to load expiring batches")
        expiring = []
    batches = []
    try:
        bi = int(batch_item) if batch_item else None
    except Exception:
        bi = None
    try:
        batches = read_service("list_inventory_batches", item_id=bi, include_depleted=False)
    except Exception:
        logger.exception("web.pos_inventory: failed to load inventory batches")
        batches = []
    cart_lines, cart_total = _cart_view(cart)
    allowed_tabs = {"sell", "inventory", "batches", "meals", "activities", "history"}
    tab = (tab or "sell").strip().lower()
    if tab not in allowed_tabs:
        tab = "sell"
    # keep user in relevant context
    if scan or scan_result:
        tab = "sell"
    if batch_item and tab == "sell":
        tab = "batches"
    return render(
        request,
        "pos/index.html",
        {
            "title": "POS / Inventory",
            "active_tab": tab,
            "cart": cart_lines,
            "cart_lines": cart_lines,
            "cart_total": cart_total,
            "reservations": reservations,
            "inv": inv,
            "activities": activities,
            "activity_stats": activity_stats,
            "q": q,
            "meals": meals,
            "walkin_pos": walkin_pos,
            "walkin_payments": walkin_payments,
            "scan": scan,
            "scan_result": scan_result,
            "expiring_batches": expiring,
            "batches": batches,
            "batch_item": batch_item,
            "inventory_categories": inventory_categories,
            "category_filter": category,
            "recent_inventory_logs": recent_inventory_logs,
            "expiry_warn_days": _warn_days(),
        },
    )


@router.post("/pos/add")
async def pos_add(request: Request):
    """Add a single POS item directly to an existing reservation (real backend)."""
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    next_url = safe_local_path(form_optional_str(form, "next"), "/pos?tab=sell")
    try:
        rid = form_optional_int(form, "reservation_id")
        inv_id = form_optional_int(form, "inv_id")
        raw_batch_id = form_str(form, "batch_id", "", strip=True)
        batch_id = int(raw_batch_id) if raw_batch_id not in ("", "None") else None
        lot_code = form_str(form, "lot_code", "", strip=True) or None
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "add_pos_item",
            {
                "reservation_id": rid,
                "inv_id": inv_id,
                "desc": form.get("desc", ""),
                "qty": form.get("qty") or 1,
                "price": form.get("price"),
                "batch_id": batch_id,
                "lot_code": lot_code,
            },
            ActionContext(
                source="web",
                unlocked=deps.is_unlocked(request),
                confirmed=True,
                actor_role="manager",
            ),
        )
        outcome.unwrap()
        deps.add_flash(request, "POS item added to reservation", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect(next_url)
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/pos/cart/add")
async def cart_add(request: Request):
    form = await deps.get_form(request)
    try:
        desc = form_str(form, "desc", "", strip=True) or "Item"
        qty = form_int(form, "qty", 1)
        price = form_float(form, "price", 0.0)
        raw_inv_id = form_str(form, "inv_id", "", strip=True)
        inv_id = int(raw_inv_id) if raw_inv_id not in ("", "None") else None
        raw_batch_id = form_str(form, "batch_id", "", strip=True)
        batch_id = int(raw_batch_id) if raw_batch_id not in ("", "None") else None
        lot_code = form_str(form, "lot_code", "", strip=True) or None
        if qty <= 0:
            raise ValueError("Quantity must be positive.")
        if price < 0:
            raise ValueError("Price cannot be negative.")
        if inv_id is not None:
            # P6-9: the catalog is authoritative for a catalog item - never
            # trust a client-supplied walk-in price for it.
            item = services.get_inventory_item(inv_id)
            if not item:
                raise ValueError("Unknown inventory item.")
            if not int(item["active"] or 0):
                raise ValueError("Inventory item is inactive.")
            price = float(item["selling_price"] or 0)
        cart = _get_cart(request)
        item = {"desc": desc, "qty": qty, "price": price, "inv_id": inv_id, "batch_id": batch_id, "lot_code": lot_code}
        # Persist trace metadata for UI/receipt context (graceful if missing).
        item.update({k: v for k, v in _batch_trace(batch_id, lot_code).items() if v not in (None, "")})
        cart.append(item)
        deps.get_session(request)["walkin_cart"] = cart
        deps.add_flash(request, f"Added to walk-in cart: {desc} x{qty}", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=sell")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/pos/scan-add")
async def scan_add(request: Request):
    """Scanner auto-add: resolve a scanned code and add it to cart/folio.

    JSON body: {code, qty?, reservation_id?}. Walks the same resolution as
    the manual scan lookup (services.resolve_barcode) and either appends or
    merges into the session walk-in cart (walk-in mode) or posts directly to
    a reservation folio (reservation mode). CSRF via x-csrf-token header is
    enforced by middleware, same as other JSON posts.
    """
    # P6-9: scanning writes to a reservation folio - require unlock whenever
    # the deployment enforces auth (see deps.require_unlock_if_auth_enforced).
    try:
        deps.require_unlock_if_auth_enforced(request)
    except HTTPException:
        return JSONResponse(
            {
                "ok": False,
                "error": "unlock_required",
                "ui_actions": [{"type": "navigate", "url": "/unlock?next=/pos"}],
            },
            status_code=401,
        )
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    code = barcodes.normalize_code(payload.get("code") or "")
    if not code:
        return JSONResponse({"ok": False, "error": "code_required"}, status_code=400)
    _qty_raw = payload.get("qty")
    try:
        qty = int(_qty_raw) if _qty_raw not in (None, "") else 1
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_qty"}, status_code=400)
    if qty <= 0:
        return JSONResponse({"ok": False, "error": "invalid_qty"}, status_code=400)
    try:
        resolved = services.resolve_barcode(code)
    except Exception as e:
        return JSONResponse({"ok": False, "error": "resolve_failed", "detail": str(e)}, status_code=400)
    item = resolved.get("item") if isinstance(resolved, dict) else None
    if not item:
        return JSONResponse({"ok": False, "error": "unknown_code", "code": code}, status_code=400)
    batch = resolved.get("batch") if isinstance(resolved, dict) else None
    inv_id = int(item["id"]) if item.get("id") is not None else None
    batch_id = int(batch["id"]) if batch and batch.get("id") is not None else None
    lot_code = str(batch.get("lot_code") or "") if batch else ""
    desc = str(item.get("item_name") or "Item")
    if lot_code:
        desc = f"{desc} [{lot_code}]"
    price = float(item.get("selling_price") or 0)

    reservation_raw = payload.get("reservation_id")
    if reservation_raw not in (None, ""):
        try:
            reservation_id = int(reservation_raw)
        except Exception:
            return JSONResponse({"ok": False, "error": "invalid_reservation_id"}, status_code=400)
        try:
            services.add_pos_item(
                reservation_id, desc, qty, price, inv_id=inv_id, batch_id=batch_id, lot_code=lot_code or None
            )
        except Exception as e:
            return JSONResponse({"ok": False, "error": "add_failed", "detail": str(e)}, status_code=400)
        return JSONResponse(
            {
                "ok": True,
                "mode": "reservation",
                "reservation_id": reservation_id,
                "added": {"desc": desc, "qty": qty, "price": price, "inv_id": inv_id, "batch_id": batch_id, "lot_code": lot_code},
            }
        )

    cart = _get_cart(request)
    existing = next(
        (line for line in cart if line.get("inv_id") == inv_id and line.get("batch_id") == batch_id),
        None,
    )
    if existing is not None:
        existing["qty"] = int(existing.get("qty") or 0) + qty
    else:
        cart_line = {
            "desc": desc,
            "qty": qty,
            "price": price,
            "inv_id": inv_id,
            "batch_id": batch_id,
            "lot_code": lot_code or None,
        }
        cart_line.update({k: v for k, v in _batch_trace(batch_id, lot_code).items() if v not in (None, "")})
        cart.append(cart_line)
    deps.get_session(request)["walkin_cart"] = cart
    lines, cart_total = _cart_view(cart)
    resp = JSONResponse(
        {
            "ok": True,
            "mode": "cart",
            "added": {"desc": desc, "qty": qty, "price": price, "inv_id": inv_id, "batch_id": batch_id, "lot_code": lot_code},
            "cart": lines,
            "cart_total": cart_total,
        }
    )
    deps.save_session(resp, deps.get_session(request))
    return resp


@router.post("/pos/cart/remove")
async def cart_remove(request: Request):
    form = await deps.get_form(request)
    try:
        idx = form_int(form, "idx", required=True)
        cart = _get_cart(request)
        if 0 <= idx < len(cart):
            removed = cart.pop(idx)
            deps.get_session(request)["walkin_cart"] = cart
            deps.add_flash(request, f"Removed: {removed.get('desc', 'item')}", "info")
        else:
            deps.add_flash(request, "Cart item not found.", "error")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=sell")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/pos/cart/clear")
async def cart_clear(request: Request):
    form = await deps.get_form(request)
    deps.get_session(request)["walkin_cart"] = []
    return flash_redirect(request, "/pos?tab=sell", "Walk-in cart cleared.", "info")


@router.post("/pos/walkin")
async def walkin(request: Request):
    """Atomic walk-in checkout. Uses multi-item session cart when present; supports legacy single-item form."""
    form = await deps.get_form(request)
    try:
        method = form.get("method", "Cash")
        notes = form.get("notes", "")
        cart = list(_get_cart(request))
        # Legacy single-item fallback only when cart is empty and form has explicit price
        if not cart and form.get("price") not in (None, "") and form.get("legacy_single"):
            raw_inv_id = form_str(form, "inv_id", "", strip=True)
            inv_id = int(raw_inv_id) if raw_inv_id not in ("", "None") else None
            cart = [
                {
                    "desc": form.get("desc", "Walk-in"),
                    "qty": form_int(form, "qty", 1),
                    "price": form_float(form, "price", 0.0),
                    "inv_id": inv_id,
                }
            ]
        if not cart:
            raise ValueError("Walk-in cart is empty. Add items to cart before checkout.")
        from app_core.commands import ActionContext, execute_action

        outcome = execute_action(
            "complete_walkin_sale",
            {"items": cart, "method": method, "notes": notes, "payment_type": "Payment"},
            ActionContext(source="web", unlocked=deps.is_unlocked(request), confirmed=True, actor_role="manager"),
        )
        res = outcome.unwrap()
        deps.get_session(request)["walkin_cart"] = []
        name = res.get("receipt_name") or ""
        if name:
            deps.add_flash(
                request,
                f"Walk-in sale completed ({len(res.get('pos_ids', []))} items, {services.fmt(res['total_gross'])}). Receipt: {name}",
                "success",
            )
            r = deps.redirect(f"/files/invoice/{name}")
        else:
            deps.add_flash(request, f"Walk-in sale completed: {services.fmt(res['total_gross'])}", "success")
            r = deps.redirect("/pos?tab=sell")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
        r = deps.redirect("/pos?tab=sell")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/pos/void/{pos_id}")
async def pos_void(pos_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    ref = safe_local_path(form_optional_str(form, "next"), "/pos?tab=history")
    try:
        services.void_pos_item(pos_id, deps.service_password(request, form))
        return flash_redirect(request, ref, "POS voided", "success")
    except Exception as e:
        return flash_redirect(request, ref, str(e), "error")


@router.post("/inventory/restock")
async def restock(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        services.restock_inventory(
            form_int(form, "item_id", required=True),
            form_float(form, "qty", 0.0),
            form_float(form, "unit_cost", 0.0),
            deps.service_password(request, form, allow_session_sentinel=True),
        )
        deps.add_flash(request, "Inventory restocked (batch recorded with received time)", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=inventory")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/inventory/add")
async def inv_add(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        pw = deps.service_password(request, form)
        if str(form.get("barcode") or "").strip():
            barcodes.validate_barcode_value(str(form.get("barcode") or ""))
        services.add_inventory_item(
            form.get("name", ""),
            form.get("category", ""),
            form.get("unit", ""),
            form_float(form, "stock", 0.0),
            form_float(form, "unit_cost", 0.0),
            form_float(form, "selling_price", 0.0),
            form_float(form, "low", 0.0),
            form_float(form, "over", 0.0),
            pw,
            sku=form_str(form, "sku", ""),
            barcode=form_str(form, "barcode", ""),
            barcode_type=form_str(form, "barcode_type", "code128"),
            track_batches=form_int(form, "track_batches", 0),
            shelf_life_days=form.get("shelf_life_days") or None,
            default_supplier=form_str(form, "default_supplier", ""),
        )
        if any(str(form.get(k) or "").strip() for k in ("description", "image_path")) or form_bool(form, "is_public", False):
            _found = services.search_inventory(str(form.get("name", "")).strip()) or []
            _match = next(
                (i for i in _found if str(i.get("item_name") or "") == str(form.get("name", "")).strip()),
                None,
            )
            if _match:
                services.update_inventory_public_fields(
                    int(_match["id"]),
                    pw,
                    description=form_str(form, "description", ""),
                    image_path=form_str(form, "image_path", ""),
                    is_public=form_bool(form, "is_public", False),
                )
        deps.add_flash(request, "Inventory item added", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=inventory")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/inventory/{item_id}/edit")
async def inventory_edit(item_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        if str(form.get("barcode") or "").strip():
            barcodes.validate_barcode_value(str(form.get("barcode") or ""))
        services.update_inventory_item(
            item_id,
            form_str(form, "name", ""),
            form_str(form, "category", ""),
            form_str(form, "unit", ""),
            form_float(form, "selling_price", 0.0),
            form_float(form, "low", 0.0),
            form_float(form, "over", 0.0),
            deps.service_password(request, form),
            sku=form.get("sku"),
            barcode=form.get("barcode"),
            barcode_type=form.get("barcode_type"),
            track_batches=form.get("track_batches"),
            shelf_life_days=form.get("shelf_life_days"),
            default_supplier=form.get("default_supplier"),
        )
        deps.add_flash(request, "Inventory item updated", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=inventory")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/inventory/{item_id}/delete")
async def inventory_delete(item_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        had_recipe = False
        try:
            had_recipe = bool(services.inventory_has_recipe(item_id))
        except Exception:
            had_recipe = False
        services.delete_inventory_item(item_id, deps.service_password(request, form))
        msg = "Inventory item deleted" + (" (recipe links removed)" if had_recipe else "")
        deps.add_flash(request, msg, "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=inventory")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/activities/{aid}/edit")
async def activity_edit(aid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        password = deps.require_high_risk_password(request, form)
        services.update_activity(
            aid,
            form_str(form, "name", ""),
            description=form_str(form, "description", ""),
            category=form_str(form, "category", "Trip"),
            unit_price=form_float(form, "unit_price", 0.0),
            active=1 if form.get("active") else 0,
            password=password,
        )
        deps.add_flash(request, "Activity updated", "success")
    except Exception as e:
        deps.add_flash(request, str(getattr(e, "detail", e)), "error")
    r = deps.redirect("/pos?tab=activities")
    deps.save_session(r, deps.get_session(request))
    return r


def _parse_recipe_components(text: str):
    comps = []
    for line in (text or "").replace(";", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.replace(":", ",")
        parts = [p.strip() for p in line.split(",") if p.strip()]
        if len(parts) >= 2:
            comps.append({"ingredient_item_id": parts[0], "qty_per_sale": parts[1]})
    return comps


@router.post("/recipes/set")
async def recipe_set(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        menu_item_id = form_str(form, "menu_item_id", "")
        if not menu_item_id:
            menu_item_id = form_str(form, "item_id", "")
        menu_id = int(menu_item_id or 0)
        comps = _parse_recipe_components(form_str(form, "components", ""))
        services.set_recipe_components(menu_id, comps, deps.service_password(request, form))
        deps.add_flash(
            request, f"Recipe saved ({len(comps)} ingredients). Selling this meal auto-deducts ingredients.", "success"
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=meals")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/recipes/clear")
async def recipe_clear(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        menu_item_id = form_str(form, "menu_item_id", "")
        if not menu_item_id:
            menu_item_id = form_str(form, "item_id", "")
        menu_id = int(menu_item_id or 0)
        services.clear_recipe_components(menu_id, deps.service_password(request, form))
        deps.add_flash(request, "Recipe cleared. Item uses normal stock deduction when sold.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=meals")
    deps.save_session(r, deps.get_session(request))
    return r


def _parse_meal_ingredients(text: str):
    comps = []
    for line in (text or "").replace(";", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.replace(":", ",")
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            comps.append(
                {
                    "inventory_item_id": parts[0],
                    "qty_per_sale": parts[1],
                    "note": ",".join(parts[2:]).strip() if len(parts) > 2 else "",
                }
            )
    return comps


@router.post("/meals/save")
async def meal_save(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        meal_id = form_str(form, "meal_id", "", strip=True)
        name = form.get("name", "")
        desc = form.get("description", "")
        prep = form.get("preparation", "")
        price = form.get("selling_price") or 0
        category = form_str(form, "category", "Meals") or "Meals"
        pw = deps.service_password(request, form)
        ings = _parse_meal_ingredients(form_str(form, "ingredients", ""))
        if meal_id:
            services.update_meal(int(meal_id), name, desc, prep, price, ings, pw, category=category, active=1)
            target_meal_id = int(meal_id)
            deps.add_flash(request, "Meal updated. Registered ingredients will auto-deduct when ordered.", "success")
        else:
            res = services.create_meal(name, desc, prep, price, ings, pw, category=category)
            target_meal_id = next(
                (int(m["id"]) for m in (services.list_meals() or []) if str(m.get("name")) == str(name).strip()),
                None,
            )
            deps.add_flash(
                request,
                f"Meal registered (POS inventory #{res.get('linked_inventory_id')}). Ingredients auto-deduct on order.",
                "success",
            )
        if target_meal_id:
            services.update_meal_public_fields(
                target_meal_id,
                pw,
                image_path=form_str(form, "image_path", ""),
                is_public=form_bool(form, "is_public", False),
            )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=meals")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/meals/delete")
async def meal_delete(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        services.delete_meal(form_int(form, "meal_id", 0), deps.service_password(request, form))
        deps.add_flash(request, "Meal deleted.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=meals")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/activities/create")
async def activity_create(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        pw = deps.service_password(request, form)
        aid = services.create_activity(
            form_str(form, "name", ""),
            form_str(form, "description", ""),
            form_str(form, "category", "Trip"),
            form_float(form, "unit_price", 0.0),
            1,
        )
        if aid is not None:
            services.update_activity_public_fields(
                int(aid),
                pw,
                image_path=form_str(form, "image_path", ""),
                is_public=form_bool(form, "is_public", False),
            )
        deps.add_flash(request, "Activity/trip registered", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=activities")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/activities/{aid}/toggle")
async def activity_toggle(aid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        act = read_service("get_activity", aid)
        if not act:
            raise ValueError("Activity not found")
        services.set_activity_active(aid, 0 if act.get("active") else 1)
        deps.add_flash(request, "Activity updated", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=activities")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/inventory/batch/receive")
async def batch_receive(request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    try:
        batch = services.receive_inventory_batch(
            form_int(form, "item_id", required=True),
            form_float(form, "qty", 0.0),
            form_float(form, "unit_cost", 0.0),
            received_at=form_str(form, "received_at", "", strip=True) or None,
            expiry_date=form_str(form, "expiry_date", "", strip=True) or None,
            supplier=form_str(form, "supplier", ""),
            reference=form_str(form, "reference", ""),
            notes=form_str(form, "notes", ""),
            password=deps.service_password(request, form, allow_session_sentinel=True),
            print_label_after=bool(form.get("print_label")),
        )
        deps.add_flash(
            request,
            f"Batch received: lot {batch.get('lot_code')} (received {batch.get('received_at')}, expiry {batch.get('expiry_date') or 'n/a'})",
            "success",
        )
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/pos?tab=batches")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/inventory/label/item/{item_id}")
async def label_item(item_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    nxt = safe_local_path(form_optional_str(form, "next"), "/pos?tab=batches")
    try:
        _ = deps.service_password(request, form)
        ok, msg, p = services.print_item_label(item_id)
        return flash_redirect(request, nxt, f"Item label: {msg} ({p})", "success" if ok else "warning")
    except Exception as e:
        return flash_redirect(request, nxt, str(e), "error")


@router.post("/inventory/label/batch/{batch_id}")
async def label_batch(batch_id: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="pos_inventory.manage")
    nxt = safe_local_path(form_optional_str(form, "next"), "/pos?tab=batches")
    try:
        _ = deps.service_password(request, form)
        ok, msg, p = services.print_batch_label(batch_id)
        return flash_redirect(request, nxt, f"Batch label: {msg} ({p})", "success" if ok else "warning")
    except Exception as e:
        return flash_redirect(request, nxt, str(e), "error")


@router.get("/inventory/scan")
def inventory_scan(request: Request, code: str = ""):
    # redirect to pos with scan param so UI shows resolved result
    from urllib.parse import quote

    r = deps.redirect(f"/pos?scan={quote(code or '')}")
    deps.save_session(r, deps.get_session(request))
    return r
