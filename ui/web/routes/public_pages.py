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


def _setting_bool(key: str, default_true: bool = False) -> bool:
    try:
        raw = str(services.get_setting(key, "true" if default_true else "false") or "").strip().lower()
    except Exception:
        return default_true
    return raw in {"1", "true", "yes", "on"}


def _parse_faq(text: str) -> list[dict]:
    """Parse catalog FAQ text: blocks separated by blank lines, Q:/A: lines."""
    items: list[dict] = []
    current_q: str | None = None
    current_a: list[str] = []

    def _flush():
        if current_q:
            items.append({"q": current_q, "a": " ".join(current_a).strip()})

    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("q:"):
            _flush()
            current_q = line[2:].strip()
            current_a = []
        elif line.lower().startswith("a:") and current_q is not None:
            current_a.append(line[2:].strip())
        elif current_q is not None:
            current_a.append(line)
    _flush()
    return [i for i in items if i["q"]]


def _property_ctx() -> dict:
    def _s(key, default=""):
        try:
            return str(services.get_setting(key, default) or default)
        except Exception:
            return default

    faq_text = _s("faq_text")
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
        "google_business_url": _s("google_business_url"),
        "faq_items": _parse_faq(faq_text),
        "policies_lines": [ln.strip() for ln in _s("policies_text").splitlines() if ln.strip()],
        "getting_here": _s("getting_here_text"),
        "ga_id": _s("ga_measurement_id"),
        "hero_image_setting": _s("property_hero_image"),
        "testimonial_text": _s("public_testimonial_text"),
        "testimonial_author": _s("public_testimonial_author"),
        "show_menu": _setting_bool("public_show_menu", default_true=True),
        "show_activities": _setting_bool("public_show_activities", default_true=True),
        "show_offers": _setting_bool("public_show_offers", default_true=True),
    }


def _room_type_slug(room_type: str) -> str:
    import re as _re

    return _re.sub(r"[^a-z0-9]+", "-", str(room_type or "").lower()).strip("-")


def _require_public():
    if not _public_enabled():
        raise HTTPException(status_code=404, detail="Public page is not enabled for this property")


def _cache(response: Response, max_age: int) -> Response:
    response.headers["Cache-Control"] = f"public, max-age={max_age}"
    return response


def _no_store(response: Response) -> Response:
    # HTML pages embed a per-session CSRF token (and flashes); they must
    # never be served from shared/browser caches, or guests submit stale
    # tokens and every booking POST fails CSRF validation.
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    return response


def _gallery_images() -> list[str]:
    out: list[str] = []
    for room in services.list_public_rooms():
        for key in [room.get("image_path") or ""] + list(_room_gallery(room)):
            k = str(key or "").strip()
            if k and k not in out:
                out.append(k)
    return out[:24]


def _amenities_strip(room_types, menu_meals) -> list[str]:
    """What's-included chips derived from live data only (room amenities +
    menu presence). Never invented amenities."""
    out: list[str] = []
    for rt in room_types or []:
        for am in str(rt.get("amenities") or "").split(","):
            a = am.strip()
            if a and a not in out and len(out) < 8:
                out.append(a)
    if menu_meals and "Meals available" not in out:
        out.append("Meals available")
    return out


def _room_gallery(room: dict) -> list[str]:
    import json as _json

    try:
        raw = _json.loads(str(room.get("gallery_json") or "[]"))
    except Exception:
        return []
    return [str(x) for x in raw if str(x).strip()] if isinstance(raw, list) else []


@router.get("/public")
def public_site(request: Request):
    _require_public()
    prop = _property_ctx()
    menu = services.list_public_menu()
    room_types = services.public_room_types()
    for _rt in room_types:
        _rt["slug"] = _room_type_slug(str(_rt.get("room_type") or ""))
    ctx = {
        "title": services.get_app_display_name(),
        "property": prop,
        "room_types": room_types,
        "menu_meals": menu["meals"] if prop["show_menu"] else [],
        "menu_items": menu["items"] if prop["show_menu"] else [],
        "activities": services.list_public_activities() if prop["show_activities"] else [],
        "offers": services.list_public_offers() if prop["show_offers"] else {"services": [], "packages": []},
        "gallery_images": _gallery_images(),
        "canonical_base": _base_url(request),
        "canonical_url": _base_url(request) + "/public",
        "hero_image": prop.get("hero_image_setting")
        or next((t.get("image_path") for t in room_types if t.get("image_path")), ""),
        "amenities_strip": _amenities_strip(room_types, menu["meals"] if prop["show_menu"] else []),
    }
    return _no_store(render(request, "public/site.html", ctx))


@router.get("/public/rooms/{slug}")
def public_room_type_page(request: Request, slug: str):
    _require_public()
    prop = _property_ctx()
    match = next(
        (t for t in services.public_room_types() if _room_type_slug(str(t.get("room_type") or "")) == slug),
        None,
    )
    if match is None:
        raise HTTPException(status_code=404, detail="Room type not found")
    rooms = [r for r in services.list_public_rooms() if _room_type_slug(str(r.get("room_type") or "")) == slug]
    gallery: list[str] = []
    for room in rooms:
        for key in [room.get("image_path") or ""] + _room_gallery(room):
            k = str(key or "").strip()
            if k and k not in gallery:
                gallery.append(k)
    ctx = {
        "title": f"{match['room_type']} — {prop['name']}",
        "property": prop,
        "room_type": match,
        "rooms": rooms,
        "gallery_images": gallery[:12],
        "canonical_base": _base_url(request),
        "canonical_url": _base_url(request) + "/public/rooms/" + slug,
        "hero_image": match.get("image_path") or "",
    }
    return _no_store(render(request, "public/room_type.html", ctx))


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
    try:
        for _rt in services.public_room_types():
            _slug = _room_type_slug(str(_rt.get("room_type") or ""))
            if _slug:
                urls.append(f"{base}/public/rooms/{_slug}")
    except Exception:
        pass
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
    prop = _property_ctx()
    return _cache(
        JSONResponse(
            {
                "ok": True,
                "property": prop,
                "room_types": services.public_room_types(),
                "menu": services.list_public_menu() if prop["show_menu"] else {"meals": [], "items": []},
                "activities": services.list_public_activities() if prop["show_activities"] else [],
                "offers": services.list_public_offers() if prop["show_offers"] else {"services": [], "packages": []},
            }
        ),
        60,
    )


@router.get("/api/public/calendar")
def public_calendar(request: Request, month: str = ""):
    _require_public()
    try:
        deps.enforce_auth_rate_limit(request, scope="public-availability")
    except HTTPException:
        raise
    try:
        result = services.public_availability_calendar(month)
    except Exception:
        deps.record_auth_failure(request, scope="public-availability")
        return _cache(JSONResponse({"ok": False, "detail": "Invalid month (use YYYY-MM)"}, status_code=400), 0)
    return _cache(JSONResponse({"ok": True, **result}), 60)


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
            utm_json=_f("utm_json", "{}") or "{}",
            gclid=_f("gclid"),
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


@router.get("/public/booking/{reference}.ics")
def public_booking_ics(request: Request, reference: str, phone: str = ""):
    _require_public()
    booking = services.get_booking_request(reference, phone=phone or None)
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")

    def _dt(date_str: str) -> str:
        return str(date_str or "").replace("-", "")

    prop = _property_ctx()
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SPMS OS//Public Booking//EN",
        "BEGIN:VEVENT",
        f"UID:{reference}@spmsos",
        f"DTSTART;VALUE=DATE:{_dt(booking['check_in_date'])}",
        f"DTEND;VALUE=DATE:{_dt(booking['check_out_date'])}",
        f"SUMMARY:{prop['name']} — booking {reference}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    resp = Response(content="\r\n".join(lines) + "\r\n", media_type="text/calendar")
    resp.headers["Content-Disposition"] = f'attachment; filename="{reference}.ics"'
    return _cache(resp, 60)


@router.get("/public/booking/{reference}")
def public_booking_status(request: Request, reference: str, phone: str = ""):
    _require_public()
    booking = services.get_booking_request(reference, phone=phone or None)
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    ctx = {"title": f"Booking {reference}", "booking": booking, "property": _property_ctx()}
    return _no_store(render(request, "public/booking.html", ctx))


@router.post("/public/booking/{reference}/cancel")
async def public_booking_cancel(request: Request, reference: str):
    _require_public()
    from ui.web import deps as _deps

    form = await _deps.get_form(request)
    phone = str(form.get("phone") or "").strip()
    try:
        services.cancel_booking_request(reference, phone)
        _deps.add_flash(request, "Booking request cancelled.", "success")
    except Exception as e:
        _deps.add_flash(request, str(e), "error")
    r = _deps.redirect(f"/public/booking/{reference}?phone={phone}")
    _deps.save_session(r, _deps.get_session(request))
    return r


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
    size = str(request.query_params.get("size") or "").strip().lower()
    candidates = [clean_key]
    if size in ("card", "hero") and clean_key.endswith(".webp"):
        candidates.insert(0, clean_key[: -len(".webp")] + f".{size}.webp")
    data = None
    for candidate in candidates:
        try:
            data = storage.get_storage().get_bytes(candidate)
            break
        except Exception:
            continue
    if data is None:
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
    stem = uuid.uuid4().hex
    key = storage.storage_key_for_artifact("media", f"{stem}{ext}", tenant_prefix=True)
    storage.get_storage().put_bytes(key, bytes(data))
    # Best-effort optimization via Pillow when available: EXIF-transposed,
    # EXIF-stripped WebP main (<=1600w) + card (640w) / hero (1200w) thumbs.
    # Any failure keeps the original upload (sniff-validated) untouched.
    thumbs: list[str] = []
    try:
        import io as _io

        from PIL import Image, ImageOps

        with Image.open(_io.BytesIO(bytes(data))) as img:
            transposed = ImageOps.exif_transpose(img)
            if transposed is None:
                raise ValueError("Could not process image")
            img = transposed
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            base_key = key[: -len(ext)] if ext else key
            for suffix, width in (("", 1600), (".card", 640), (".hero", 1200)):
                variant = img.copy()
                if variant.width > width:
                    variant.thumbnail((width, width))
                buf = _io.BytesIO()
                variant.save(buf, format="WEBP", quality=80)
                variant_key = f"{base_key}{suffix}.webp"
                storage.get_storage().put_bytes(variant_key, buf.getvalue())
                if suffix:
                    thumbs.append(variant_key)
            key = f"{base_key}.webp"
    except Exception:
        thumbs = []
    return {"ok": True, "key": key, "url": f"/media/{key}", "thumbs": thumbs}


@router.get("/booking-requests/export.csv")
def booking_requests_export(request: Request):
    if not deps.is_unlocked(request):
        return guarded_unlock_redirect(request, "/unlock?next=/booking-requests/export.csv", "Unlock required to export bookings.")
    resp = Response(content=services.export_confirmed_bookings_csv(), media_type="text/csv")
    resp.headers["Content-Disposition"] = 'attachment; filename="confirmed-bookings.csv"'
    return resp


@router.get("/booking-requests")
def booking_requests_inbox(request: Request):
    if not deps.is_unlocked(request):
        return guarded_unlock_redirect(request, "/unlock?next=/booking-requests", "Unlock required to view booking requests.")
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
