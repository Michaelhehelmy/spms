"""Session cookie payload protection tests (issue #150 phase 4.6)."""

from __future__ import annotations

from ui.web import deps


def test_session_roundtrip_and_legacy_compat():
    data = {"csrf": "tok", "walkin_cart": [{"desc": "x", "qty": 1}], "web_unlock_last": 123}
    encoded = deps._encode_session(data)
    assert isinstance(encoded, str) and encoded
    assert deps._decode_session(encoded) == data

    # Legacy signed-only cookies still decode after the encryption upgrade.
    legacy = deps._serializer.dumps(data)
    assert deps._decode_session(legacy) == data

    # Tampered/garbage cookies never raise, they decode to an empty session.
    assert deps._decode_session("v2.not-a-token") == {}
    assert deps._decode_session("garbage") == {}


def test_encryption_is_honest_about_backend():
    # With cryptography installed the payload is encrypted; without it the
    # signed-only fallback is explicitly reported (documented limitation).
    assert isinstance(deps.session_cookie_encrypted(), bool)
    if deps.session_cookie_encrypted():
        encoded = deps._encode_session({"secret": "value"})
        assert encoded.startswith("v2.")
        assert "secret" not in encoded
