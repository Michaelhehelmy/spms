"""Dark/light theme: system default follows the OS color scheme; the header
toggle overrides it and the choice persists across reloads."""

from __future__ import annotations

import re


def _bg_brightness(page) -> int:
    # body paints a gradient (transparent computed backgroundColor); measure a
    # solid themed surface (var(--surface)) instead.
    bg = page.evaluate(
        "(() => { const el = document.querySelector('.panel') || document.querySelector('.sidebar');"
        " return el ? getComputedStyle(el).backgroundColor : getComputedStyle(document.body).backgroundColor; })()"
    )
    nums = [int(x) for x in re.findall(r"\d+", bg)[:3]]
    return sum(nums)


def test_theme_follows_system_by_default_and_toggle_persists(e2e_server, page):
    base = e2e_server.base_url

    # System dark -> dark theme by default (no stored preference).
    page.emulate_media(color_scheme="dark")
    page.goto(base + "/unlock", wait_until="domcontentloaded")
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert page.evaluate("document.documentElement.dataset.themePref") == "system"
    assert _bg_brightness(page) < 250

    # System light -> light theme by default.
    page.emulate_media(color_scheme="light")
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate("document.documentElement.dataset.theme") == "light"
    assert page.evaluate("document.documentElement.dataset.themePref") == "system"
    assert _bg_brightness(page) > 500

    # Toggle cycles system -> light -> dark; dark wins over a light system and persists.
    page.click("#theme-toggle")
    page.click("#theme-toggle")
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert page.evaluate("localStorage.getItem('spms-theme')") == "dark"
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert _bg_brightness(page) < 250
