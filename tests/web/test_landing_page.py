"""Landing page (website/index.html) + landing deploy workflow."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _landing_html() -> str:
    return (ROOT / "website" / "index.html").read_text(encoding="utf-8")


def test_landing_supports_system_light_theme():
    html = _landing_html()
    assert 'name="color-scheme"' in html
    assert 'name="color-scheme" content="light dark"' in html
    assert "prefers-color-scheme: light" in html


def test_landing_presents_spms_os_cloud_subscription():
    html = _landing_html()
    assert "SPMS OS Cloud" in html
    assert "SinaiCamps" not in html
    assert "subscription" in html
    assert "sunrise-camp.spmsos.com" in html
    assert "spmsos.com" in html
    assert "https://app.spmsos.com/register" in html


def test_landing_keeps_self_install_download_content():
    html = _landing_html()
    assert 'id="download"' in html
    assert "Download for your device." in html
    assert "Install your way." in html
    assert "Download latest" in html


def test_landing_has_no_cdn_asset_references():
    html = _landing_html()
    assert "unpkg.com" not in html
    assert "cdn." not in html


def test_landing_deploy_workflow_exists_with_secrets_guard():
    workflow = ROOT / ".github" / "workflows" / "landing-deploy.yml"
    assert workflow.is_file()
    text = workflow.read_text(encoding="utf-8")
    # Secrets-guard skip pattern: missing secrets -> warning + exit 0.
    assert "CLOUDFLARE_API_TOKEN" in text
    assert "CLOUDFLARE_ACCOUNT_ID" in text
    assert "${{ secrets.CLOUDFLARE_API_TOKEN }}" in text
    assert "${{ secrets.CLOUDFLARE_ACCOUNT_ID }}" in text
    assert "::warning::" in text
    assert "exit 0" in text
    # Pinned Wrangler version.
    assert re.search(r"wrangler@\d+\.\d+\.\d+", text)
    assert "npx wrangler deploy" in text
