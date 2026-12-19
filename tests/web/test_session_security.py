"""Session-cookie security: flags, tampering, encrypted/legacy formats, size bound."""

from __future__ import annotations

import base64
import hashlib
import time
from http.cookies import SimpleCookie

import pytest

from tests.web.conftest import make_session_cookie
from ui.web import deps


def _session_morsel(response):
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(deps.SESSION_COOKIE + "="):
            jar = SimpleCookie()
            jar.load(header)
            return jar[deps.SESSION_COOKIE]
    raise AssertionError(f"no {deps.SESSION_COOKIE} Set-Cookie header in response")


def _blob(size: int, salt: str = "") -> str:
    """Incompressible-ish payload so trimming actually has to drop data.

    ``salt`` keeps separate blobs distinct; identical blobs compress well in
    the legacy zlib-compressed serializer and would never hit the size limit.
    """
    out: list[str] = []
    seed = 0
    while sum(len(x) for x in out) < size:
        out.append(hashlib.sha256(f"blob-{salt}-{seed}".encode()).hexdigest())
        seed += 1
    return "".join(out)[:size]


# ── Cookie flags ─────────────────────────────────────────────────────────
def test_session_cookie_flags_default(client):
    morsel = _session_morsel(client.get("/unlock"))
    assert morsel["httponly"] is True
    assert str(morsel["samesite"]).lower() == "lax"
    assert morsel["path"] == "/"
    assert not morsel["secure"]
    assert int(morsel["max-age"]) > 0


def test_secure_flag_follows_pm_web_cookie_secure(client, monkeypatch):
    monkeypatch.setenv("PM_WEB_COOKIE_SECURE", "1")
    assert _session_morsel(client.get("/unlock"))["secure"] is True
    monkeypatch.setenv("PM_WEB_COOKIE_SECURE", "0")
    assert not _session_morsel(client.get("/unlock"))["secure"]


def test_samesite_none_requires_secure(client, monkeypatch):
    monkeypatch.setenv("PM_WEB_COOKIE_SAMESITE", "none")
    monkeypatch.setenv("PM_WEB_COOKIE_SECURE", "0")
    # Insecure SameSite=None is invalid in browsers; deps falls back to lax.
    assert str(_session_morsel(client.get("/unlock"))["samesite"]).lower() == "lax"
    monkeypatch.setenv("PM_WEB_COOKIE_SECURE", "1")
    assert str(_session_morsel(client.get("/unlock"))["samesite"]).lower() == "none"


# ── Tampering ────────────────────────────────────────────────────────────
def _assert_locked(client) -> None:
    # /orders has a handler-level unlock gate (independent of the optional
    # SPMS_REQUIRE_UNLOCK_FOR_APP global gate).
    response = client.get("/orders")
    assert response.status_code == 303
    assert "/unlock" in str(response.headers.get("location") or "")


def test_tampered_cookie_is_rejected(client):
    good = make_session_cookie(unlocked=True)
    # Flip a char in the middle: altering the last base64 char can decode to
    # the same bytes and leave the signature valid.
    mid = len(good) // 2
    tampered = good[:mid] + ("A" if good[mid] != "A" else "B") + good[mid + 1 :]
    assert tampered != good
    client.cookies.set(deps.SESSION_COOKIE, tampered)
    _assert_locked(client)


def test_garbage_cookie_is_rejected(client):
    client.cookies.set(deps.SESSION_COOKIE, "not-a-valid-cookie")
    _assert_locked(client)


# ── Encrypted (v2) vs legacy signed formats ──────────────────────────────
@pytest.mark.skipif(not deps.session_cookie_encrypted(), reason="cryptography not installed")
def test_v2_encrypted_cookie_roundtrip(client):
    data = {"csrf": "tok-v2", "web_unlock_last": int(time.time())}
    raw = deps._encode_session(data)
    assert raw.startswith("v2.")
    # Payload is encrypted, not merely signed: plaintext keys are not visible.
    decoded_token = base64.urlsafe_b64decode(raw[len("v2.") :])
    assert b"web_unlock_last" not in decoded_token
    assert b"csrf" not in decoded_token
    assert deps._decode_session(raw) == data
    client.cookies.set(deps.SESSION_COOKIE, raw)
    assert client.get("/settings/health").status_code == 200


def test_legacy_signed_cookie_still_accepted(client):
    raw = deps._serializer.dumps({"csrf": "legacy", "web_unlock_last": int(time.time())})
    assert not raw.startswith("v2.")
    client.cookies.set(deps.SESSION_COOKIE, raw)
    assert client.get("/settings/health").status_code == 200


# ── Cookie size bound ────────────────────────────────────────────────────
def test_oversized_session_is_trimmed_below_browser_limit():
    history = [
        {
            "role": "assistant",
            "content": _blob(4000, salt=str(i)),
            "proposed_action": {"action_id": f"a{i}", "preview": {"blob": _blob(1500)}},
        }
        for i in range(12)
    ]
    data = {
        "csrf": "keep-me",
        "web_unlock_last": 123,
        "assistant_history": history,
        "assistant_pending_action": {"action_id": "act-1", "preview": {"blob": _blob(3000)}, "summary": "s"},
    }
    trimmed = deps._trim_session_for_cookie(data)
    encoded = deps._encode_session(trimmed)
    assert len(encoded) <= deps._SESSION_COOKIE_MAX
    assert len(encoded) < 4096
    # Core auth state and the pending-action pointer survive.
    assert trimmed["csrf"] == "keep-me"
    assert trimmed["web_unlock_last"] == 123
    assert trimmed["assistant_pending_action"]["action_id"] == "act-1"
    assert "preview" not in trimmed["assistant_pending_action"]


def test_saved_cookie_stays_under_limit(client):
    huge = {
        "csrf": "KEEPME",
        "web_unlock_last": int(time.time()),
        "assistant_history": [{"role": "assistant", "content": _blob(3000, salt=str(i))} for i in range(8)],
        "assistant_pending_action": {"action_id": "act-9", "preview": {"blob": _blob(2000)}},
    }
    raw = deps._encode_session(huge)
    assert len(raw) > 4096
    client.cookies.set(deps.SESSION_COOKIE, raw)
    value = _session_morsel(client.get("/unlock")).value
    assert len(value) < 4096
    assert deps._decode_session(value)["csrf"] == "KEEPME"
