"""Property tests: seed-config importers reject bad input with ValueError only.

``import_seed_config`` (JSON seed config) and ``_parse_inventory_seed_csv``
(inventory CSV) consume user-uploaded files. Malformed uploads must surface as
``ValueError`` with a clear message -- never as AttributeError/TypeError/
OverflowError leaking out of the parser.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import HealthCheck, example, given, settings, strategies as st

from app_core import services

_KNOWN_SECTIONS = [
    "rooms",
    "rate_plans",
    "inventory",
    "expense_categories",
    "meals",
    "activities",
    "rate_rules",
    "service_catalog",
    "packages",
    "settings",
]
_top_level_keys = st.sampled_from(_KNOWN_SECTIONS + ["format", "version", "unknown"])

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
        st.lists(children, max_size=3),
        st.dictionaries(st.text(max_size=8), children, max_size=3),
    ),
    max_leaves=8,
)
_seed_payloads = st.one_of(
    _json_values,
    st.dictionaries(_top_level_keys, _json_values, max_size=3),
)

_db_test_settings = settings(
    max_examples=10,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


@_db_test_settings
@given(payload=_seed_payloads)
@example(payload={"rooms": [True]})
@example(payload={"rate_plans": [True]})
@example(payload={"inventory": [True]})
def test_import_seed_config_only_raises_value_error(clean_db, tmp_path, payload):
    path = tmp_path / "seed.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    try:
        services.import_seed_config(path, "testpass", "APPLY SEED CONFIG")
    except ValueError:
        pass  # expected rejection path


@_db_test_settings
@given(text=st.text())
def test_parse_inventory_seed_csv_only_raises_value_error(tmp_path, text):
    path = tmp_path / "inventory.csv"
    path.write_text(text, encoding="utf-8")
    try:
        services._parse_inventory_seed_csv(path)
    except ValueError:
        pass  # expected rejection path


def test_parse_inventory_seed_csv_missing_file():
    with pytest.raises(ValueError):
        services._parse_inventory_seed_csv("/nonexistent/definitely-missing.csv")
