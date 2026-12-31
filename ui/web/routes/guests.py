from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from app_core import barcodes, services
from app_core.commands import read_service
from app_core.db import connect
from ui.web import deps
from ui.web.form_utils import form_int
from ui.web.rendering import render
from ui.web.route_utils import flash_redirect

logger = logging.getLogger(__name__)
router = APIRouter()


def _batch_map(batch_ids):
    ids = {int(b) for b in batch_ids if b}
    if not ids:
        return {}
    warn = 7
    try:
        warn = int(read_service("get_setting", "expiry_warn_days", "7") or 7)
    except Exception:
        logger.debug("web.guests: failed to read expiry_warn_days, using default", exc_info=True)
    out = {}
    for batch_id in ids:
        try:
            row = read_service("get_inventory_batch", batch_id)
        except Exception:
            logger.debug("web.guests: failed to load batch %r", batch_id, exc_info=True)
            continue
        if not row:
            continue
        d = dict(row)
        st, days = barcodes.expiry_status(d.get("expiry_date"), warn)
        d["expiry_state"] = st
        d["days_to_expiry"] = days
        out[d["id"]] = d
    return out


def _enrich_pos_items(items, bmap):
    for it in items or []:
        if not isinstance(it, dict):
            continue
        b = bmap.get(it.get("batch_id"))
        if not b:
            continue
        it.setdefault("lot_code", b.get("lot_code"))
        it["batch_lot_code"] = b.get("lot_code")
        it["batch_received_at"] = b.get("received_at")
        it["batch_expiry_date"] = b.get("expiry_date")
        it["batch_expiry_state"] = b.get("expiry_state")
        it["batch_days_to_expiry"] = b.get("days_to_expiry")
        it["batch_supplier"] = b.get("supplier")
    return items


def _enrich_portfolio(portfolio):
    if not portfolio:
        return portfolio
    batch_ids = set()
    for trip in portfolio.get("trips") or []:
        for it in trip.get("pos_items") or []:
            if isinstance(it, dict) and it.get("batch_id"):
                batch_ids.add(it.get("batch_id"))
        for it in trip.get("pos_active") or []:
            if isinstance(it, dict) and it.get("batch_id"):
                batch_ids.add(it.get("batch_id"))
    for it in portfolio.get("all_pos") or []:
        if isinstance(it, dict) and it.get("batch_id"):
            batch_ids.add(it.get("batch_id"))
    bmap = _batch_map(batch_ids)
    for trip in portfolio.get("trips") or []:
        _enrich_pos_items(trip.get("pos_items") or [], bmap)
        _enrich_pos_items(trip.get("pos_active") or [], bmap)
    _enrich_pos_items(portfolio.get("all_pos") or [], bmap)
    return portfolio


@router.get("/guests")
def guests(request: Request, q: str = "", tab: str = "directory"):
    rows = read_service("get_all_guests", q)
    tab = (tab or "directory").strip().lower()
    if tab not in {"directory"}:
        tab = "directory"
    try:
        duplicates = services.get_duplicate_suggestions()
    except Exception:
        duplicates = []
    return render(
        request,
        "guests/list.html",
        {"title": "Guests", "q": q, "rows": rows, "active_tab": tab, "duplicates": duplicates},
    )


@router.post("/guests/merge")
async def guest_merge(request: Request):
    form = await deps.require_unlocked_form(request, permission="guests.manage")
    try:
        winner_id = form_int(form, "winner_id", 0)
        loser_id = form_int(form, "loser_id", 0)
        moved = services.merge_guests(winner_id, loser_id, deps.service_password(request, form))
        return flash_redirect(request, "/guests?tab=directory", f"Guests merged ({moved} reservation(s) moved)", "success")
    except Exception as e:
        return flash_redirect(request, "/guests?tab=directory", str(e), "error")


@router.get("/guests/{gid}")
def guest_detail(gid: int, request: Request):
    portfolio = read_service("get_guest_portfolio", gid)
    if not portfolio:
        deps.add_flash(request, "Guest not found", "error")
        return deps.redirect("/guests?tab=directory")
    portfolio = _enrich_portfolio(portfolio)
    g = portfolio.get("guest") or {}
    if isinstance(g, dict) and "canonical_name" not in g and "name" in g:
        g = {**g, "canonical_name": g["name"]}
    return render(
        request,
        "guests/detail.html",
        {
            "title": f"Guest {g.get('canonical_name') or g.get('name') or gid}",
            "g": g,
            "p": portfolio,
        },
    )


@router.post("/guests/{gid}/update")
async def guest_update(gid: int, request: Request):
    form = await deps.require_unlocked_form(request, permission="guests.manage")
    try:
        services.update_guest(
            gid,
            form.get("name", ""),
            form.get("phone", ""),
            form.get("email", ""),
            form.get("notes", ""),
            deps.service_password(request, form),
        )
        return flash_redirect(request, f"/guests/{gid}", "Guest updated", "success")
    except Exception as e:
        return flash_redirect(request, f"/guests/{gid}", str(e), "error")
