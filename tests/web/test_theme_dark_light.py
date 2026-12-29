"""Dark/light theme with system default (base.html + app.css + app.js)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_base_includes_theme_toggle_and_system_default_script(client):
    r = client.get("/unlock")
    assert r.status_code == 200
    html = r.text
    assert 'id="theme-toggle"' in html
    assert 'id="theme-toggle-label"' in html
    assert "spms-theme" in html
    assert "prefers-color-scheme: dark" in html
    assert "data-theme" in html
    assert 'name="color-scheme" content="light dark"' in html


def test_base_htmx_is_self_hosted():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[2] / "ui" / "web" / "templates" / "base.html").read_text(encoding="utf-8")
    assert 'src="/static/htmx.min.js"' in html
    assert "unpkg.com/htmx" not in html


def test_css_defines_light_and_dark_tokens():
    css = (ROOT / "ui" / "web" / "static" / "app.css").read_text(encoding="utf-8")
    compact = css.replace(" ", "").replace("\n", "")
    assert ':root[data-theme="light"]' in compact
    assert "color-scheme:light" in compact
    assert "color-scheme:dark" in compact
    assert "--bg-deep" in css
    # Dark remains the no-JS fallback on :root.
    assert "--bg:#0b1020" in compact.replace(" ", "")


def test_app_js_theme_toggle_logic():
    js = (ROOT / "ui" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "spms-theme" in js
    assert "theme-toggle" in js
    assert "prefers-color-scheme: dark" in js
    assert "Auto (system)" in js
