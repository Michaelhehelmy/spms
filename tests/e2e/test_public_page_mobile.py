"""Public page on a mobile viewport: room card + availability widget."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


def _seed_public(data_dir: Path) -> None:
    env = dict(os.environ)
    env["PM_DATA_DIR"] = str(data_dir)
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    env["PM_WEB_SECRET_KEY"] = "e2e-test-secret-" + "x" * 48
    code = "\n".join(
        [
            "from app_core import db, services",
            "services.set_setting('public_page_enabled', 'true')",
            "services.set_setting('property_phone', '+20 100 200 3000')",
            "row = db.connect().execute('SELECT id FROM rooms ORDER BY id LIMIT 1').fetchone()",
            "services.update_room_public_fields(int(row['id']), 'e2e-pass-123', description='Mobile test room', capacity_guests=4, is_public=True)",
            "print('seeded')",
        ]
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env, timeout=120)


def test_public_page_mobile_booking_widget(e2e_server, browser, setup_app, unlock):
    setup_app()
    unlock()
    _seed_public(e2e_server.data_dir)

    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    try:
        page.emulate_media(color_scheme="light")
        page.goto(e2e_server.base_url + "/public", wait_until="domcontentloaded")
        expect(page.locator(".bottom-bar").get_by_role("link", name="Book")).to_be_visible()
        expect(page.locator(".public-card").first).to_be_visible()

        ci = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
        co = (datetime.now() + timedelta(days=9)).strftime("%Y-%m-%d")
        page.fill("#bk-ci", ci)
        page.fill("#bk-co", co)
        page.get_by_label("More guests").click()
        page.click("#bk-check")
        expect(page.locator("#bk-estimate")).to_contain_text("Estimated total", timeout=15000)
    finally:
        ctx.close()
