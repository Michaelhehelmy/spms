"""Public per-tenant pages, media serving/upload, and booking-request inbox.

Public surface is opt-in per tenant (`public_page_enabled` setting) and only
ever exposes listed rooms/menu/activities plus aggregate availability counts.
Manager pages require the normal unlock + permissions.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app_core import services, storage
from ui.web import deps
from ui.web.rendering import render
from ui.web.route_utils import guarded_unlock_redirect

router = APIRouter(tags=["public"])

_MEDIA_MAX_BYTES = 2_000_000
_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def _public_enabled() -> bool:
    try:
        return str(services.get_setting("public_page_enabled", "false")).strip().lower() == "true"
    except Exception:
        return False


def _property_ctx() -> dict:
    def _s(key, default=""):
        try:
            return str(services.get_setting(key, default) or default)
        except Exception:
            return default

    return {
        "name": services.get_app_display_name(),
        "tagline": services.get_app_tagline(),
        "address": _s("property_address"),
        "phone": _s("property_phone"),
        "email": _s("property_email"),
        "whatsapp": _s("whatsapp_number"),
        "checkin_time": _s("checkin_time", "14:00"),
        "checkout_time": _s("checkout_time", "12:00"),
        "footer": _s("invoice_footer_text", "Thank you for staying with us!"),
        "currency": _s("currency", "") or "EGP",
    }


def _require_public():
    if not _public_enabled():
        raise HTTPException(status_code=404, detail="Public page is not enabled for this property")


def _cache(response: Response, max_age: int) -> Response:
    response.headers["Cache-Control"] = f"public, max-age={max_age}"
    return response


@router.get("/public")
def public_site(request: Request):
    _require_public()
    ctx = {
        "title": services.get_app_display_name(),
        "property": _property_ctx(),
        "room_types": services.public_room_types(),
        "menu_meals": services.list_public_menu()["meals"],
        "menu_items": services.list_public_menu()["items"],
        "activities": services.list_public_activities(),
    }
    return _cache(render(request, "public/site.html", ctx), 60)


def _base_url(request: Request) -> str:
    host = str(request.headers.get("host") or request.url.netloc or "").strip()
    return f"{request.url.scheme}://{host}".rstrip("/")


@router.get("/robots.txt")
def robots_txt(request: Request):
    _require_public()
    base = _base_url(request)
    body = (
        "User-agent: *\n"
        "Allow: /public/\n"
        "Allow: /media/\n"
        "Disallow: /\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return _cache(Response(content=body, media_type="text/plain"), 3600)


@router.get("/sitemap.xml")
def sitemap_xml(request: Request):
    _require_public()
    base = _base_url(request)
    urls = [f"{base}/public"]
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls)
        + "</urlset>\n"
    )
    return _cache(Response(content=body, media_type="application/xml"), 3600)


@router.get("/api/public/catalog")
def public_catalog(request: Request):
    _require_public()
    return _cache(
        JSONResponse(
            {
                "ok": True,
                "property": _property_ctx(),
                "room_types": services.public_room_types(),
                "menu_meals": services.list_public_menu()["meals"],
        "menu_items": services.list_public_menu()["items"],
                "activities": services.list_public_activities(),
            }
        ),
        60,
    )


@router.get("/api/public/availability")
def public_availability(
    request: Request, check_in: str = "", check_out: str = "", guests: int = 1, rooms: int = 1
):
    _require_public()
    try:
        deps.enforce_auth_rate_limit(request, scope="public-availability")
    except HTTPException:
        raise
    try:
        result = services.public_availability(check_in, check_out, guests, rooms)
    except ValueError as e:
        deps.record_auth_failure(request, scope="public-availability")
        return _cache(JSONResponse({"ok": False, "detail": str(e)}, status_code=400), 0)
    return _cache(JSONResponse({"ok": True, **result}), 30)


@router.post("/public/book")
async def public_book(request: Request):
    _require_public()
    from ui.web import deps as _deps

    want_json = (request.headers.get("accept", "").find("application/json") >= 0)
    form = await _deps.get_form(request)

    def _fail(message: str, status_code: int = 400):
        _deps.record_auth_failure(request, scope="public-booking", window_sec=3600)
        if want_json:
            return JSONResponse({"ok": False, "detail": message}, status_code=status_code)
        _deps.add_flash(request, message, "error")
        r = _deps.redirect("/public")
        _deps.save_session(r, _deps.get_session(request))
        return r

    try:
        _deps.enforce_auth_rate_limit(request, scope="public-booking", limit=10, window_sec=3600)
    except HTTPException as e:
        return _fail(str(getattr(e, "detail", "") or "Too many attempts."), status_code=429)
    if str(form.get("website") or "").strip():
        return _fail("Invalid submission.")
    try:
        _deps.enforce_turnstile(request, form, action="booking")
    except HTTPException as e:
        return _fail(str(getattr(e, "detail", "") or "Bot verification failed. Please try again."))

    def _f(name, default=""):
        v = form.get(name)
        return str(v).strip() if isinstance(v, str) else default

    try:
        guests_i = int(_f("guests", "1") or "1")
        rooms_i = int(_f("rooms", "1") or "1")
    except Exception:
        return _fail("Guests and rooms must be numbers.")
    try:
        booking = services.create_booking_request(
            _f("guest_name"),
            _f("guest_phone"),
            _f("guest_email"),
            _f("check_in"),
            _f("check_out"),
            guests_i,
            rooms_i,
            room_type=_f("room_type"),
            notes=_f("notes"),
        )
    except ValueError as e:
        return _fail(str(e))
    if booking is None:
        return _fail("Could not create the booking request. Please try again.")
    ref = str(booking["reference"])
    if want_json:
        return JSONResponse({"ok": True, "booking": booking}, status_code=201)
    phone = _f("guest_phone")
    from urllib.parse import quote as _quote

    r = _deps.redirect(f"/public/booking/{ref}?phone={_quote(phone, safe='')}")
    _deps.save_session(r, _deps.get_session(request))
    return r


@router.get("/public/booking/{reference}")
def public_booking_status(request: Request, reference: str, phone: str = ""):
    _require_public()
    booking = services.get_booking_request(reference, phone=phone or None)
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    ctx = {"title": f"Booking {reference}", "booking": booking, "property": _property_ctx()}
    return _cache(render(request, "public/booking.html", ctx), 30)


@router.get("/media/{key:path}")
def media_serve(request: Request, key: str):
    _require_public()
    parts = [p for p in str(key).replace("\\", "/").split("/") if p not in ("", ".", "..")]
    if not parts:
        raise HTTPException(status_code=404, detail="Media not found")
    clean_key = "/".join(parts)
    ext = Path(clean_key).suffix.lower()
    media_type = _MEDIA_TYPES.get(ext)
    if not media_type:
        raise HTTPException(status_code=404, detail="Media not found")
    try:
        expected_prefix = storage.storage_key_for_artifact("media", "x", tenant_prefix=True).rsplit("/", 1)[0] + "/"
    except Exception:
        expected_prefix = ""
    if expected_prefix and not clean_key.startswith(expected_prefix):
        raise HTTPException(status_code=404, detail="Media not found")
    try:
        data = storage.get_storage().get_bytes(clean_key)
    except Exception:
        raise HTTPException(status_code=404, detail="Media not found")
    resp = Response(content=data, media_type=media_type)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def _sniff_image_ext(data: bytes) -> tuple[str, str] | None:
    if data[:3] == b"\xff\xd8\xff":
        return (".jpg", "image/jpeg")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return (".png", "image/png")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return (".webp", "image/webp")
    return None


@router.post("/settings/public-media/upload")
async def public_media_upload(request: Request):
    form = await deps.require_unlocked_form(request, permission="settings.manage")
    upload = form.get("file")
    if upload is None or isinstance(upload, str) or not getattr(upload, "filename", ""):
        raise HTTPException(status_code=400, detail="Select an image file to upload.")
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(data) > _MEDIA_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Image must be 2 MB or smaller.")
    sniffed = _sniff_image_ext(bytes(data))
    if sniffed is None:
        raise HTTPException(status_code=400, detail="Only JPEG, PNG, or WebP images are supported.")
    ext, _mime = sniffed
    key = storage.storage_key_for_artifact("media", f"{uuid.uuid4().hex}{ext}", tenant_prefix=True)
    storage.get_storage().put_bytes(key, bytes(data))
    return {"ok": True, "key": key, "url": f"/media/{key}"}


@router.get("/booking-requests")
def booking_requests_inbox(request: Request):
    if not deps.is_unlocked(request):
        return guarded_unlock_redirect(request, "/booking-requests", "Unlock required to view booking requests.")
    ctx = {
        "title": "Booking requests",
        "bookings": services.list_booking_requests(limit=200),
    }
    return render(request, "public/booking_requests.html", ctx)


@router.post("/booking-requests/{reference}/confirm")
async def booking_request_confirm(request: Request, reference: str):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.decide_booking_request(reference, True, deps.service_password(request, form, allow_session_sentinel=True))
        deps.add_flash(request, f"Booking {reference} confirmed.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/booking-requests")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/booking-requests/{reference}/reject")
async def booking_request_reject(request: Request, reference: str):
    form = await deps.require_unlocked_form(request, permission="reservations.manage")
    try:
        services.decide_booking_request(reference, False, deps.service_password(request, form, allow_session_sentinel=True))
        deps.add_flash(request, f"Booking {reference} rejected.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/booking-requests")
    deps.save_session(r, deps.get_session(request))
    return r
