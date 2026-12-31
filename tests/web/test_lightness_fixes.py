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


# LT-3: font preloads (max 2, crossorigin, same-origin paths).
def test_font_preloads_present():
    for rel in ("ui/web/templates/base.html", "ui/web/templates/public/_head.html"):
        html = _read(rel)
        assert html.count('rel="preload" as="font"') == 2, rel
        assert 'href="/static/fonts/inter.woff2" crossorigin' in html
        assert 'href="/static/fonts/fraunces.woff2" crossorigin' in html
