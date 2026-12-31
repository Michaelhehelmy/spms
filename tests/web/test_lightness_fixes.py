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


# LT-3: font preloads (max 2, crossorigin, same-origin paths).
def test_font_preloads_present():
    for rel in ("ui/web/templates/base.html", "ui/web/templates/public/_head.html"):
        html = _read(rel)
        assert html.count('rel="preload" as="font"') == 2, rel
        assert 'href="/static/fonts/inter.woff2" crossorigin' in html
        assert 'href="/static/fonts/fraunces.woff2" crossorigin' in html
