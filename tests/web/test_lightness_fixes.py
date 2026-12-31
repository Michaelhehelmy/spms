"""Lightness-fix regression tests (issue #174): fonts, preloads, CSS, JS, SW."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "ui" / "web" / "static"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="ignore")


# LT-1: font payload budget + reproducable subsetting script.
def test_font_payload_within_budget():
    inter = (STATIC / "fonts" / "inter.woff2").stat().st_size
    fraunces = (STATIC / "fonts" / "fraunces.woff2").stat().st_size
    assert inter + fraunces <= 100 * 1024, (inter, fraunces)


def test_subset_fonts_script_exists():
    assert (ROOT / "scripts" / "subset_fonts.py").is_file()


def test_font_face_unicode_range_and_swap():
    css = _read("ui/web/static/app.css")
    assert css.count("unicode-range:U+0000-00FF") == 2
    assert css.count("font-display:swap") >= 2


# MOB-1/MOB-2: coarse-pointer input size + touch targets.
def test_coarse_pointer_input_and_button_sizes():
    css = _read("ui/web/static/app.css")
    assert "@media (pointer: coarse)" in css
    coarse = css.split("@media (pointer: coarse)", 1)[1]
    assert "font-size:16px" in coarse
    assert ".btn-sm" in coarse and "min-height:44px" in coarse


# MOB-3: public nav / flash-dismiss targets on coarse pointers.
def test_public_coarse_targets():
    style = _read("ui/web/templates/public/_style.html")
    assert "@media (pointer: coarse)" in style
    coarse = style.split("@media (pointer: coarse)", 1)[1]
    assert ".public-nav a" in coarse and "min-height:44px" in coarse
    assert ".flash-dismiss" in coarse and "min-width:44px" in coarse


# UX-2: plain-form submit feedback (disable + loading), pageshow restore.
def test_submit_feedback_handler_and_css():
    js = _read("ui/web/static/app.js")
    assert "is-submitting" in js
    assert "pageshow" in js
    assert "markLoading(true)" in js
    css = _read("ui/web/static/app.css")
    assert "form.is-submitting" in css


def test_public_booking_and_checkout_load_app_js():
    for rel in ("ui/web/templates/public/site.html", "ui/web/templates/public/checkout.html"):
        assert 'src="/static/app.js"' in _read(rel), rel


# LT-2: origin gzip compression for text assets.
def test_static_assets_are_gzipped(client):
    r = client.get("/static/app.css", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"


# LT-4: SW serves precached core assets (stale-while-revalidate, version bumped).
def test_sw_core_assets_cache_eligible_and_versioned():
    sw = _read("ui/web/static/sw.js")
    assert "CORE_ASSETS.includes(url.pathname)" in sw
    assert "spms-static-v5" in sw
    # no-store paths remain network-only (private responses never stored).
    assert "responseIsPrivate" in sw


# MOB-6: every template <img> carries width/height (CLS guard).
def test_all_template_images_have_dimensions():
    import re

    missing = []
    for tpl in (ROOT / "ui" / "web" / "templates").rglob("*.html"):
        for i, line in enumerate(tpl.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if "<img" in line and "width=" not in line:
                missing.append(f"{tpl.relative_to(ROOT)}:{i}")
    assert not missing, missing


# LT-6 (option C): widget lazy-loaded via launcher on app pages; eager on /assistant.
def test_widget_lazy_on_app_pages_eager_on_assistant(client):
    page = client.get("/reservations")
    assert page.status_code == 200
    assert "pm-aw-launcher" in page.text
    assert 'src="/static/assistant_widget.js"' not in page.text

    assistant = client.get("/assistant")
    assert assistant.status_code == 200
    assert 'src="/static/assistant_widget.js"' in assistant.text


# LT-3: font preloads (max 2, crossorigin, same-origin paths).
def test_font_preloads_present():
    for rel in ("ui/web/templates/base.html", "ui/web/templates/public/_head.html"):
        html = _read(rel)
        assert html.count('rel="preload" as="font"') == 2, rel
        assert 'href="/static/fonts/inter.woff2" crossorigin' in html
        assert 'href="/static/fonts/fraunces.woff2" crossorigin' in html
