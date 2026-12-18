"""Property tests: pricing-rule resolution invariants.

Every valid rule type must resolve without raising and must never produce a
negative unit price for non-negative money inputs. The returned subtotal must
be consistent with the returned (rounded) unit price.
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, example, given, settings, strategies as st

from app_core import db
from app_core.services import pricing, products

_nonneg_money = st.floats(min_value=0, max_value=1000, allow_nan=False, allow_infinity=False)
_qty = st.integers(min_value=1, max_value=10)


def _insert_product(price):
    conn = db.connect()
    product_id = products._insert_product(
        conn,
        {"type": "product", "name": f"prop-{price!r}", "base_price": price, "is_active": 1},
    )
    conn.commit()
    return product_id


@st.composite
def pricing_cases(draw):
    """(kind, base_price, rule_price, params, context) for one valid rule."""
    kind = draw(st.sampled_from(pricing.PRICING_RULE_TYPES))
    base = draw(_nonneg_money)
    price = draw(st.one_of(st.none(), _nonneg_money))
    context = {}
    if kind == "per_unit":
        params = {
            "tiers": draw(
                st.lists(
                    st.fixed_dictionaries(
                        {
                            "min_qty": st.integers(min_value=0, max_value=10),
                            "price": _nonneg_money,
                        }
                    ),
                    max_size=3,
                )
            )
        }
    elif kind == "time_based":
        params = {
            "unit": draw(st.sampled_from(["hourly", "daily", "nightly"])),
            "price_per_unit": draw(_nonneg_money),
        }
        context = {
            "duration": draw(
                st.floats(min_value=0, max_value=24, allow_nan=False, allow_infinity=False)
            )
        }
    elif kind == "dynamic":
        params = {
            "multiplier": draw(_nonneg_money),
            "peak_dates": draw(st.lists(st.dates().map(str), max_size=2)),
            "peak_multiplier": draw(_nonneg_money),
        }
    else:  # fixed
        params = {}
    return kind, base, price, params, context


def _resolve(case, qty):
    kind, base, price, params, context = case
    product_id = _insert_product(base)
    product = products.get_product(db.connect(), product_id)
    pricing.add_pricing_rule(
        "property rule", kind, product_id=product_id, price=price, params=params
    )
    return pricing.resolve_price(product, qty=qty, context=context)


@given(case=pricing_cases(), qty=_qty)
@settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_valid_rules_resolve_nonnegative_unit_price(clean_db, case, qty):
    result = _resolve(case, qty)
    assert result["unit_price"] >= 0
    assert result["quantity"] == qty
    assert isinstance(result["subtotal"], float)


@example(case=("fixed", 10.0, 1.125, {}, {}), qty=2)
@given(case=pricing_cases(), qty=_qty)
@settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_subtotal_matches_rounded_unit_price(clean_db, case, qty):
    result = _resolve(case, qty)
    assert result["subtotal"] == round(result["unit_price"] * qty, 2)


@given(
    bad_type=st.text().filter(lambda s: s.strip().lower() not in pricing.PRICING_RULE_TYPES)
)
@settings(max_examples=50)
def test_invalid_rule_type_always_raises_value_error(bad_type):
    with pytest.raises(ValueError):
        pricing.add_pricing_rule("bad rule", bad_type, product_type="product")
