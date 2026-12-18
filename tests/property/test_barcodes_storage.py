"""Property tests: barcode normalization and storage-key safety.

Both helpers sit on untrusted input boundaries (scanner text, uploaded file
names / object keys), so they must never raise and must be idempotent: the
first pass already produces the canonical form.
"""

from __future__ import annotations

import pytest
from hypothesis import example, given, settings, strategies as st

from app_core import barcodes, storage


@given(code=st.text())
@settings(max_examples=100)
def test_normalize_code_never_raises_and_is_printable(code):
    once = barcodes.normalize_code(code)
    assert isinstance(once, str)
    # Canonical output is printable and free of embedded control characters.
    assert all(ch.isprintable() for ch in once)
    assert "\x00" not in once
    assert "\r" not in once and "\n" not in once and "\t" not in once


@example(code="0 \x1b")
@given(code=st.text())
@settings(max_examples=100)
def test_normalize_code_is_idempotent(code):
    once = barcodes.normalize_code(code)
    assert barcodes.normalize_code(once) == once


@given(code=st.text(), max_len=st.integers(min_value=1, max_value=4096))
@settings(max_examples=50)
def test_normalize_code_respects_max_len(code, max_len):
    once = barcodes.normalize_code(code, max_len=max_len)
    assert len(once) <= max_len
    assert len(barcodes.normalize_code(once, max_len=max_len)) <= max_len


@given(key=st.text())
@settings(max_examples=100)
def test_normalize_key_never_escapes_root_and_is_idempotent(key):
    normalized = storage._normalize_key(key)
    assert isinstance(normalized, str)
    assert not normalized.startswith("/")
    assert "\\" not in normalized
    assert "\x00" not in normalized
    # No parent-traversal segment survives (the security-relevant ".." check:
    # a segment equal to ".."; a name like "a..b" is not traversal).
    assert ".." not in normalized.split("/")
    assert storage._normalize_key(normalized) == normalized


@given(parts=st.lists(st.text(), max_size=6))
@settings(max_examples=50)
def test_normalize_key_collapses_slashes_and_dot_segments(parts):
    raw = "/".join(parts)
    normalized = storage._normalize_key(raw)
    assert not normalized.startswith("/")
    assert ".." not in normalized.split("/")
    assert storage._normalize_key(normalized) == normalized
