"""Property tests: shared read-model helpers are total on hostile input."""

from __future__ import annotations

from hypothesis import given, settings, strategies as st

from app_core.services import read_models

_any_value = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.floats(allow_nan=False, allow_infinity=False),
        st.text(),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(st.text(), children, max_size=4),
    ),
    max_leaves=10,
)


@given(value=_any_value)
@settings(max_examples=100)
def test_status_list_never_raises_and_returns_clean_strings(value):
    statuses = read_models._status_list(value)
    assert isinstance(statuses, list)
    for status in statuses:
        assert isinstance(status, str)
        assert status
        assert status == status.strip()


# Comma is the list separator, so it is not part of a status value.
_status_text = st.text().filter(lambda s: "," not in s)


@given(values=st.lists(_status_text, max_size=8))
@settings(max_examples=100)
def test_status_list_is_idempotent_on_text_lists(values):
    once = read_models._status_list(values)
    assert read_models._status_list(once) == once
