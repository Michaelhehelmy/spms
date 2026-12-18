"""Property tests: W3C traceparent parsing/formatting.

``parse_traceparent`` is fed untrusted request headers, so it must never raise
and must only ever return ``None`` or a fully valid context (32-hex trace id,
16-hex span id). Formatting a valid context and re-parsing must preserve the
trace id so a distributed trace stays correlated across hops.
"""

from __future__ import annotations

import re

from hypothesis import given, settings, strategies as st

from app_core import tracing

_TRACE_ID = re.compile(r"[0-9a-f]{32}\Z")
_SPAN_ID = re.compile(r"[0-9a-f]{16}\Z")

_hex_trace_id = st.text(alphabet="0123456789abcdef", min_size=32, max_size=32).filter(
    lambda s: s != "0" * 32
)
_hex_span_id = st.text(alphabet="0123456789abcdef", min_size=16, max_size=16).filter(
    lambda s: s != "0" * 16
)
_hex_flags = st.text(alphabet="0123456789abcdef", min_size=2, max_size=2)
_hex_version = st.text(alphabet="0123456789abcdef", min_size=2, max_size=2).filter(
    lambda s: s != "ff"
)


@given(value=st.text())
@settings(max_examples=100)
def test_parse_traceparent_never_raises_and_returns_valid_context(value):
    context = tracing.parse_traceparent(value)
    if context is None:
        return
    assert _TRACE_ID.fullmatch(context["trace_id"])
    assert _SPAN_ID.fullmatch(context["span_id"])
    assert context["trace_id"] != "0" * 32
    assert context["span_id"] != "0" * 16


@given(
    trace_id=_hex_trace_id,
    span_id=_hex_span_id,
    flags=_hex_flags,
    version=_hex_version,
)
@settings(max_examples=100)
def test_format_then_parse_preserves_trace_id(trace_id, span_id, flags, version):
    context = {
        "version": version,
        "trace_id": trace_id,
        "span_id": span_id,
        "flags": flags,
    }
    header = tracing.format_traceparent(context)
    parsed = tracing.parse_traceparent(header)
    assert parsed is not None
    assert parsed["trace_id"] == trace_id
    assert parsed["parent_id"] == span_id


@given(value=st.text())
@settings(max_examples=50)
def test_start_span_always_yields_usable_context(value):
    context, token = tracing.start_span(value)
    try:
        assert _TRACE_ID.fullmatch(context["trace_id"])
        assert _SPAN_ID.fullmatch(context["span_id"])
        assert tracing.current() is context
        reparsed = tracing.parse_traceparent(tracing.current_traceparent())
        assert reparsed is not None
        assert reparsed["trace_id"] == context["trace_id"]
    finally:
        tracing.reset_span(token)
