"""Property tests: web session cookie encode/decode round-trip.

The session serializer must be lossless for any JSON-safe payload: whatever
the web layer puts in the cookie dict must come back identical after a
browser round-trip (encode -> wire -> decode).
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from ui.web import deps

# JSON-safe scalars: no NaN/infinity (not valid JSON, and NaN != NaN).
_json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(),
)
_json_values = st.recursive(
    _json_scalars,
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(st.text(), children, max_size=5),
    ),
    max_leaves=20,
)
_session_payloads = st.dictionaries(st.text(), _json_values, max_size=5)


@given(data=_session_payloads)
@settings(max_examples=50, deadline=None)
def test_session_cookie_round_trip(data):
    encoded = deps._encode_session(data)
    assert isinstance(encoded, str)
    assert deps._decode_session(encoded) == data


@given(raw=st.text())
@settings(max_examples=50, deadline=None)
def test_decode_session_never_raises_on_garbage(raw):
    assert isinstance(deps._decode_session(raw), dict)
