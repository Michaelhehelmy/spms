"""Path-traversal matrix for protected file downloads (/files/{kind}/{name}).

Runs against an isolated DB/data dir (web_env) with an unlocked browser
session, and asserts that no crafted ``name`` can escape the approved
export/invoice directories. ``deps.safe_download_path`` is the enforcement
point; expected outcomes are 400 (invalid name) or 404 (no such confined file),
never a 200 serving content from outside the allowed directories.
"""

from __future__ import annotations

import pytest

# The web fixtures live in tests/web/conftest.py; import them so pytest
# registers them for this module too (this file intentionally sits in tests/).
from tests.web.conftest import client, set_session, web_app, web_env  # noqa: F401

TRAVERSAL_PAYLOADS = [
    "..%2f..%2fetc%2fpasswd",
    "..%5c..%5cwindows%5cwin.ini",
    "%2e%2e/%2e%2e/etc/passwd",
    "..%252f..%252fetc%252fpasswd",
    "etc/passwd%00.txt",
    "%2Fetc%2Fpasswd",
    "%2e",
    "%2e%2e",
    "....//....//etc/passwd",
    "C:%5cwindows%5cwin.ini",
    "%c0%ae%c0%ae/%c0%ae%c0%ae/etc/passwd",
    "",
    "analytics/..%2f..%2fsecret.txt",
    "%00",
]

_LEAK_MARKERS = ("root:x:", "root:", "[extensions]", "for 16-bit app support")


@pytest.mark.parametrize("kind", ["export", "invoice"])
@pytest.mark.parametrize("payload", TRAVERSAL_PAYLOADS)
def test_traversal_payload_never_escapes(client, web_env, kind, payload):  # noqa: ARG001
    set_session(client, unlocked=True)
    response = client.get(f"/files/{kind}/{payload}")
    assert response.status_code in (400, 404), (
        f"{kind}/{payload!r} -> {response.status_code}; expected 400/404, body={response.text[:200]!r}"
    )
    for marker in _LEAK_MARKERS:
        assert marker not in response.text


def test_invalid_kind_is_rejected(client):
    set_session(client, unlocked=True)
    response = client.get("/files/other/x.txt")
    assert response.status_code == 400


def test_locked_download_redirects_to_unlock(client):
    response = client.get("/files/export/x.txt")
    assert response.status_code == 303
    assert "/unlock" in str(response.headers.get("location") or "")


def test_legit_export_download_still_works(client, web_env):
    target = web_env["export_dir"] / "report.txt"
    target.write_text("hello export", encoding="utf-8")
    set_session(client, unlocked=True)
    response = client.get("/files/export/report.txt")
    assert response.status_code == 200
    assert response.text == "hello export"
    assert response.headers.get("x-content-type-options") == "nosniff"


def test_symlink_escape_is_rejected(client, web_env):
    outside = web_env["tmp_path"] / "outside-secret.txt"
    outside.write_text("outside secret", encoding="utf-8")
    link = web_env["export_dir"] / "escape.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not supported on this platform/filesystem")
    set_session(client, unlocked=True)
    response = client.get("/files/export/escape.txt")
    assert response.status_code == 400
    assert "outside secret" not in response.text
