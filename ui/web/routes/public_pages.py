"""Public per-tenant pages, media serving/upload, and booking-request inbox.

Public surface is opt-in per tenant (`public_page_enabled` setting) and only
ever exposes listed rooms/menu/activities plus aggregate availability counts.
Manager pages require the normal unlock + permissions.
"""

from __future__ import annotations

import json as _json
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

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


@router.get("/")
def public_root(request: Request):
    # Root is the public storefront entry on tenant hosts; alias for /public.
    return public_site(request)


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


def _today_iso() -> str:
    try:
        from datetime import datetime as _dt

        return _dt.now().date().isoformat()
    except Exception:
        return ""


def _iso_date(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) >= 10:
        text = text[:10]
    # Validate YYYY-MM-DD-ish; fall back to None on garbage.
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text
    return None


def _canonical_host(request: Request) -> str:
    """Resolve the canonical public host for this tenant/request.

    Prefers an explicitly configured host, then a tenant's custom domain
    alias, and finally the (normalized) request host.
    """
    # Explicit configuration wins.
    for env_key in ("SPMS_CANONICAL_HOST", "SPMS_PUBLIC_CANONICAL_HOST", "CANONICAL_HOST"):
        try:
            import os as _os

            raw = _os.environ.get(env_key)
        except Exception:
            raw = None
        if raw:
            host = str(raw).strip().lower()
            host = host.replace("https://", "").replace("http://", "").strip().strip("/")
            host = host.split("/", 1)[0].rstrip(".")
            if host:
                return host

    # Tenant custom-domain alias (non-base-domain) is canonical when present.
    try:
        from app_core import tenant as _tenant

        tenant_key = _tenant.get_current_tenant_id()
        base_domain = str(_tenant.tenant_base_domain() or "").strip().lower().rstrip(".")
        candidates: list[str] = []
        for host, owner in (_tenant.tenant_alias_map() or {}).items():
            h = str(host or "").strip().lower().rstrip(".")
            if not h or owner != tenant_key:
                continue
            if base_domain and (h == base_domain or h.endswith("." + base_domain)):
                continue
            if h.startswith("spms.") or h.startswith("spmsos."):
                continue
            candidates.append(h)
        if candidates:
            return min(candidates, key=lambda h: (h.count("."), len(h)))
    except Exception:
        pass

    # Fall back to the request host (normalized, default ports stripped).
    host = str(request.headers.get("host") or request.url.netloc or "").strip().lower().rstrip(".")
    host = host.split("/", 1)[0]
    if ":" in host:
        name, port = host.rsplit(":", 1)
        if port in ("80", "443"):
            host = name
    return host or "localhost"


def _canonical_base_url(request: Request) -> str:
    host = _canonical_host(request)
    scheme = str(request.url.scheme or "http").strip() or "http"
    return f"{scheme}://{host}".rstrip("/")


def _collect_public_cms_pages() -> list:
    """Best-effort collection of public CMS pages (if any are registered)."""
    out: list = []
    for name in (
        "list_public_cms_pages",
        "list_public_pages",
        "list_cms_pages",
        "public_cms_pages",
        "public_pages",
    ):
        fn = getattr(services, name, None)
        if callable(fn):
            try:
                result = fn()
            except Exception:
                result = None
            if isinstance(result, (list, tuple)):
                out.extend(list(result))
    return out


@router.get("/robots.txt")
def robots_txt(request: Request):
    _require_public()
    base = _canonical_base_url(request)
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /public/\n"
        "Allow: /media/\n"
        "Disallow: /spms\n"
        "Disallow: /admin\n"
        "Disallow: /api\n"
        "Disallow: /files\n"
        "Disallow: /assistant\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return _cache(Response(content=body, media_type="text/plain"), 3600)


@router.get("/sitemap.xml")
def sitemap_xml(request: Request):
    _require_public()
    base = _canonical_base_url(request)
    today = _today_iso()
    seen: set[str] = set()
    entries: list[tuple[str, str | None]] = []

    def _add(path: str, lastmod: str | None = None) -> None:
        url = f"{base}{path}"
        if url in seen:
            return
        seen.add(url)
        entries.append((url, lastmod or today))

    # Root + public landing surface.
    _add("/")
    _add("/public")

    # Public catalog index + products.
    _add("/public/catalog")
    try:
        for _p in services.list_public_products()[:200]:
            pid = _p.get("id")
            if pid is None:
                continue
            lm = _iso_date(_p.get("updated_at") or _p.get("created_at"))
            _add(f"/public/catalog/{int(pid)}", lm)
    except Exception:
        pass

    # Room types.
    try:
        for _rt in services.public_room_types():
            _slug = _room_type_slug(str(_rt.get("room_type") or ""))
            if _slug:
                _add(f"/public/rooms/{_slug}")
    except Exception:
        pass

    # Public CMS pages (best-effort; multiple possible service helpers).
    for _page in _collect_public_cms_pages():
        path = None
        lastmod = None
        if isinstance(_page, str):
            path = _page
        elif isinstance(_page, dict):
            path = _page.get("path") or _page.get("url") or _page.get("slug") or _page.get("href")
            lastmod = _iso_date(_page.get("updated_at") or _page.get("lastmod") or _page.get("modified_at"))
        if not path:
            continue
        path = str(path).strip()
        if not path.startswith("/"):
            path = "/pages/" + path.strip("/")
        # Never emit app/internal routes.
        lowered = path.lower()
        if any(lowered.startswith(p) for p in ("/spms", "/admin", "/api", "/files", "/assistant")):
            continue
        _add(path, lastmod)

    # Build XML.
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for url, lastmod in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{url}</loc>")
        if lastmod:
            lines.append(f"    <lastmod>{lastmod}</lastmod>")
        lines.append("  </url>")
    lines.append("</urlset>")
    body = "\n".join(lines) + "\n"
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


def _booking_paymob_redirect(booking: dict) -> str | None:
    """Return a Paymob redirect URL for a confirmed booking, when configured.

    The reservation(s) are already created (room held) before this call; the
    webhook records the payment idempotently when Paymob confirms it. When
    Paymob is not configured the guest stays on the booking status page and
    payment is taken by the property/staff desk.
    """
    try:
        from app_core import paymob, tenant

        config = paymob.load_config()
        integration_id = getattr(config, "moto_integration_id", None) or None
        if not integration_id or not config.is_configured():
            return None
        amount_cents = int(round(float(booking.get("total_amount") or 0) * 100))
        if amount_cents <= 0:
            return None
        currency = str(booking.get("currency") or "EGP").strip() or "EGP"
        reservation_ids = [int(x) for x in (booking.get("reservation_ids") or [])]
        metadata = {
            "tenant_id": tenant.get_current_tenant_id(),
            "booking_reference": str(booking.get("reference") or ""),
            "reservation_ids": _json.dumps(reservation_ids),
        }
        if reservation_ids:
            metadata["reservation_id"] = str(reservation_ids[0])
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
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            for key in ("redirect_url", "iframe_url", "checkout_url", "url"):
                if result.get(key):
                    return str(result[key])
            client_secret = result.get("client_secret") or result.get("clientSecret")
            if client_secret:
                base_url = str(getattr(config, "base_url", "") or paymob.DEFAULT_BASE_URL).rstrip("/")
                public_key = getattr(config, "public_key", "") or ""
                return f"{base_url}/unifiedcheckout/?publicKey={public_key}&clientSecret={client_secret}"
            payment_keys = result.get("payment_keys")
            if isinstance(payment_keys, list) and payment_keys:
                first = payment_keys[0] if isinstance(payment_keys[0], dict) else {}
                url = first.get("iframe_url") or first.get("redirect_url")
                return str(url) if url else None
    except Exception:
        return None
    return None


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
    try:
        booking = services.auto_confirm_booking_request(ref)
    except ValueError as e:
        return _fail(str(e))
    if booking is None:
        return _fail("Could not confirm the booking. Please try again.")
    payment_url = _booking_paymob_redirect(booking)
    if want_json:
        return JSONResponse(
            {"ok": True, "booking": booking, "payment_redirect_url": payment_url},
            status_code=201,
        )
    if payment_url:
        r = RedirectResponse(url=payment_url, status_code=303)
        _deps.save_session(r, _deps.get_session(request))
        return r
    phone = _f("guest_phone")
    from urllib.parse import quote as _quote

    r = _deps.redirect(f"/public/booking/{ref}?phone={_quote(phone, safe='')}")
    _deps.add_flash(request, "Booking confirmed.", "success")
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
    if booking.get("phone_required"):
        from ui.web import deps as _deps

        _deps.add_flash(
            request,
            "Enter the phone number used for this booking (add ?phone=... to the link) to see its details.",
            "info",
        )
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
    try:
        from app_core import entitlements as _entitlements

        for _resource, _requested in (("uploads", 1), ("storage_mb", max(1, round(len(data) / 1048576)))):
            _ent = _entitlements.check_limit(_resource, requested=_requested)
            if not _ent.get("allowed", True):
                raise HTTPException(
                    status_code=403,
                    detail=f"{_resource} limit reached ({_ent.get('current')}/{_ent.get('limit')}).",
                )
    except HTTPException:
        raise
    except Exception:
        pass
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


# ═══════════════════════════════════════════════════════════════════════════
# Storefront: dynamic product catalog, cart, checkout, order status
# (issue #150 phases 4.1-4.5; orders persist in services.web_orders)
# ═══════════════════════════════════════════════════════════════════════════


def _product_params(product: dict) -> dict:
    import json as _json

    try:
        value = _json.loads(str(product.get("parameters_json") or "{}"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _public_products(type: str = "", category: str = "", query: str = "") -> list[dict]:
    try:
        return services.list_public_products(
            type=type or None, category=category or None, query=query
        )
    except Exception:
        return []


@router.get("/public/catalog")
def public_catalog_page(request: Request, type: str = "", category: str = "", q: str = ""):
    _require_public()
    prop = _property_ctx()
    products = _public_products(type, category, q)
    ctx = {
        "title": f"Catalog — {prop['name']}",
        "property": prop,
        "products": products,
        "types": services.product_types(),
        "categories": services.list_product_categories(),
        "filter_type": type,
        "filter_category": category,
        "query": q,
        "canonical_base": _base_url(request),
        "canonical_url": _base_url(request) + "/public/catalog",
        "hero_image": prop.get("hero_image_setting") or "",
        "cart_count": sum(int(e.get("qty") or 0) for e in _cart_state(request)),
    }
    return _no_store(render(request, "public/catalog.html", ctx))


@router.get("/public/catalog/{product_id}")
def public_product_page(request: Request, product_id: int):
    _require_public()
    prop = _property_ctx()
    try:
        product = services.get_public_product(product_id)
    except Exception:
        product = None
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    params = _product_params(product)
    try:
        quote = services.resolve_price(product, qty=1)
    except Exception:
        quote = {"unit_price": float(product.get("base_price") or 0), "rule_type": "base_price"}
    related = [p for p in _public_products(str(product.get("type") or "")) if p.get("id") != product.get("id")][:4]
    ctx = {
        "title": f"{product.get('name')} — {prop['name']}",
        "property": prop,
        "product": product,
        "params": params,
        "quote": quote,
        "related": related,
        "canonical_base": _base_url(request),
        "canonical_url": f"{_base_url(request)}/public/catalog/{int(product_id)}",
        "hero_image": str(product.get("image_path") or prop.get("hero_image_setting") or ""),
        "cart_count": sum(int(e.get("qty") or 0) for e in _cart_state(request)),
    }
    return _no_store(render(request, "public/product.html", ctx))


@router.get("/api/public/products")
def public_products_api(request: Request, type: str = "", category: str = "", q: str = ""):
    _require_public()
    products = _public_products(type, category, q)
    return _cache(
        JSONResponse(
            {
                "ok": True,
                "products": products,
                "types": services.product_types(),
                "categories": services.list_product_categories(),
                "count": len(products),
            }
        ),
        60,
    )


def _cart_state(request: Request) -> list[dict]:
    raw = deps.get_session(request).get("public_cart")
    cart: list[dict] = []
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            try:
                raw_pid = entry.get("product_id")
                if raw_pid is None:
                    continue
                product_id = int(raw_pid)
                qty = max(1, min(int(entry.get("qty") or 1), 99))
            except (TypeError, ValueError):
                continue
            cart.append({"product_id": product_id, "qty": qty})
    return cart


def _save_cart(request: Request, cart: list[dict]) -> None:
    deps.get_session(request)["public_cart"] = cart[:40]


def _cart_lines(cart: list[dict]) -> tuple[list[dict], dict]:
    lines: list[dict] = []
    subtotal = tax_total = total = 0.0
    for entry in cart:
        try:
            product = services.get_public_product(entry["product_id"])
        except Exception:
            product = None
        if not product:
            continue
        qty = int(entry["qty"])
        try:
            quote = services.resolve_price(product, qty=qty)
        except Exception:
            quote = {"unit_price": float(product.get("base_price") or 0), "subtotal": float(product.get("base_price") or 0) * qty}
        try:
            tax = services.calculate_tax(quote["subtotal"], 0)
        except Exception:
            tax = {"service": 0, "vat": 0, "city_tax": 0, "gross": quote["subtotal"]}
        line_tax = round(float(tax.get("service", 0)) + float(tax.get("vat", 0)) + float(tax.get("city_tax", 0)), 2)
        lines.append(
            {
                "product": product,
                "product_id": int(product["id"]),
                "name": str(product.get("name") or ""),
                "type": str(product.get("type") or ""),
                "qty": qty,
                "unit_price": float(quote.get("unit_price") or 0),
                "line_subtotal": round(float(quote.get("subtotal") or 0), 2),
                "tax": line_tax,
                "gross": round(float(tax.get("gross") or 0), 2),
                "rule_type": quote.get("rule_type"),
            }
        )
        subtotal += float(quote.get("subtotal") or 0)
        tax_total += line_tax
        total += float(tax.get("gross") or 0)
    totals = {
        "subtotal": round(subtotal, 2),
        "tax_total": round(tax_total, 2),
        "total": round(total, 2),
        "item_count": sum(line["qty"] for line in lines),
    }
    return lines, totals


@router.get("/public/cart")
def public_cart_page(request: Request):
    _require_public()
    prop = _property_ctx()
    lines, totals = _cart_lines(_cart_state(request))
    ctx = {
        "title": f"Cart — {prop['name']}",
        "property": prop,
        "lines": lines,
        "totals": totals,
        "canonical_base": _base_url(request),
        "hero_image": prop.get("hero_image_setting") or "",
    }
    return _no_store(render(request, "public/cart.html", ctx))


@router.post("/public/cart/add")
async def public_cart_add(request: Request):
    _require_public()
    form = await deps.get_form(request)
    try:
        product_id = int(str(form.get("product_id") or 0))
        qty = max(1, min(int(str(form.get("qty") or 1)), 99))
        if not services.get_public_product(product_id):
            raise ValueError("Product is not available.")
        cart = _cart_state(request)
        existing = next((e for e in cart if e["product_id"] == product_id), None)
        if existing:
            existing["qty"] = min(existing["qty"] + qty, 99)
        else:
            cart.append({"product_id": product_id, "qty": qty})
        _save_cart(request, cart)
        deps.add_flash(request, "Added to cart.", "success")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/public/cart")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/public/cart/update")
async def public_cart_update(request: Request):
    _require_public()
    form = await deps.get_form(request)
    try:
        product_id = int(str(form.get("product_id") or 0))
        qty = int(str(form.get("qty") or 0))
        cart = _cart_state(request)
        if qty <= 0:
            cart = [e for e in cart if e["product_id"] != product_id]
        else:
            for entry in cart:
                if entry["product_id"] == product_id:
                    entry["qty"] = max(1, min(qty, 99))
        _save_cart(request, cart)
        deps.add_flash(request, "Cart updated.", "info")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/public/cart")
    deps.save_session(r, deps.get_session(request))
    return r


@router.post("/public/cart/remove")
async def public_cart_remove(request: Request):
    _require_public()
    form = await deps.get_form(request)
    try:
        product_id = int(str(form.get("product_id") or 0))
        _save_cart(request, [e for e in _cart_state(request) if e["product_id"] != product_id])
        deps.add_flash(request, "Removed from cart.", "info")
    except Exception as e:
        deps.add_flash(request, str(e), "error")
    r = deps.redirect("/public/cart")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/public/checkout")
def public_checkout_page(request: Request):
    _require_public()
    prop = _property_ctx()
    lines, totals = _cart_lines(_cart_state(request))
    if not lines:
        return deps.redirect("/public/cart")
    ctx = {
        "title": f"Checkout — {prop['name']}",
        "property": prop,
        "lines": lines,
        "totals": totals,
        "fulfillment_types": services.FULFILLMENT_TYPES,
        "canonical_base": _base_url(request),
        "hero_image": prop.get("hero_image_setting") or "",
    }
    return _no_store(render(request, "public/checkout.html", ctx))


@router.post("/public/checkout")
async def public_checkout_submit(request: Request):
    _require_public()
    form = await deps.get_form(request)

    def _f(name, default=""):
        value = form.get(name)
        return str(value).strip() if isinstance(value, str) else default

    def _fail(message: str, status_code: int = 400):
        deps.add_flash(request, message, "error")
        r = deps.redirect("/public/checkout")
        deps.save_session(r, deps.get_session(request))
        return r

    try:
        deps.enforce_auth_rate_limit(request, scope="public-checkout", limit=5, window_sec=600)
    except HTTPException as e:
        return _fail(str(getattr(e, "detail", "") or "Too many attempts."), status_code=429)
    if _f("website"):
        return _fail("Invalid submission.")
    try:
        deps.enforce_turnstile(request, form, action="checkout")
    except HTTPException as e:
        return _fail(str(getattr(e, "detail", "") or "Bot verification failed. Please try again."))
    cart = _cart_state(request)
    if not cart:
        return _fail("Your cart is empty.")
    try:
        order = services.create_web_order(
            {"name": _f("customer_name"), "email": _f("customer_email"), "phone": _f("customer_phone")},
            [{"product_id": e["product_id"], "quantity": e["qty"]} for e in cart],
            fulfillment_type=_f("fulfillment_type", "pickup") or "pickup",
            shipping_address=_f("shipping_address"),
            billing_address=_f("billing_address"),
            notes=_f("notes"),
        )
    except ValueError as e:
        return _fail(str(e))
    _save_cart(request, [])
    try:
        from app_core import emailer

        emailer.notify_order(order, event="confirmation")
    except Exception:
        pass
    from urllib.parse import quote as _quote

    r = deps.redirect(
        f"/public/order/{order['order_number']}?contact={_quote(_f('customer_email') or _f('customer_phone'), safe='')}"
    )
    deps.add_flash(request, f"Order {order['order_number']} received.", "success")
    deps.save_session(r, deps.get_session(request))
    return r


@router.get("/public/order/{order_number}")
def public_order_status(request: Request, order_number: str, contact: str = ""):
    _require_public()
    prop = _property_ctx()
    try:
        order = services.get_order_by_number(order_number)
    except Exception:
        order = None
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    expected = str(order.get("customer_email") or order.get("customer_phone") or "").strip().lower()
    if expected and str(contact or "").strip().lower() != expected:
        raise HTTPException(status_code=404, detail="Order not found")
    ctx = {
        "title": f"Order {order['order_number']}",
        "property": prop,
        "order": order,
        "canonical_base": _base_url(request),
        "hero_image": prop.get("hero_image_setting") or "",
    }
    return _no_store(render(request, "public/order.html", ctx))
