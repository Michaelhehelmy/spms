"""Services package facade (decomposed from monolith, preserves public API)."""

from __future__ import annotations

import logging

from . import _monolith as _m
from ._monolith import *  # noqa: F401,F403

logger = logging.getLogger(__name__)

# Preserve/re-export module-level objects and internal helpers for backward compatibility
for _k, _v in vars(_m).items():
    if _k in {"__name__", "__package__", "__loader__", "__spec__", "__file__", "__cached__", "__builtins__"}:
        continue
    globals().setdefault(_k, _v)

# Ensure commonly imported names are present
from ._monolith import (  # noqa: F401
    SETTINGS_CATALOG,
    ANALYTICS_EXPORT_DIR,
    EXPORT_SCHEMA_VERSION,
    ANALYTICS_PRESETS,
    SEED_CONFIG_FORMAT,
    SEED_CONFIG_VERSION,
    _session,
    _lang,
)


# Shared read models used identically by app and assistant adapters.
from .reports_metrics import (  # noqa: F401,E402
    arrivals_in_house_departures,
    occupancy_adr_revpar,
    outstanding_balances,
    outstanding_summary,
    reservation_outstanding,
)
from .read_models import (  # noqa: F401,E402
    get_business_profile,
    get_expenses_summary,
    get_housekeeping_summary,
    get_outstanding_balances,
    get_payments_summary,
    get_pos_items_for_reservation,
    get_property_stats,
    get_reservation_pipeline,
    get_sales_breakdown,
    get_top_selling_items,
    get_today_ops,
    get_walkin_sales_summary,
    list_rate_plans,
    search_reservations,
    trace_barcode,
)
from .pricing import (  # noqa: F401,E402
    PRICING_RULE_TYPES,
    add_pricing_rule,
    delete_pricing_rule,
    get_pricing_rule,
    list_pricing_rules,
    quote_product_price,
    resolve_price,
    set_pricing_rule_active,
)
from .products import (  # noqa: F401,E402
    get_public_product,
    list_product_categories,
    list_public_products,
    product_types,
)
from .web_orders import (  # noqa: F401,E402
    FULFILLMENT_TYPES,
    ORDER_STATUSES,
    create_web_order,
    get_order_by_number,
    get_web_order,
    list_abandoned_orders,
    list_web_orders,
    mark_order_notified,
    order_stats,
    set_order_payment,
    update_order_status,
)
# Canonical order facade (reservation/POS/service/activity/package composition).
# Exported so application code can `from app_core.services import orders`.
from . import orders  # noqa: F401,E402
# Commission billing service.
from . import commission  # noqa: F401,E402
try:
    from .commission import *  # noqa: F401,F403
except Exception:
    pass

# Payout service module
from . import payouts  # noqa: F401,E402

# Common aliases (best-effort compatibility)
try:
    if "net_types" not in globals() and hasattr(_m, "net_types"):
        globals()["net_types"] = getattr(_m, "net_types")
    elif "net_types" not in globals() and hasattr(_m, "_net_types"):
        globals()["net_types"] = getattr(_m, "_net_types")
    if "_print_raw" not in globals() and hasattr(_m, "_print_raw"):
        globals()["_print_raw"] = getattr(_m, "_print_raw")
    elif "_print_raw" not in globals() and hasattr(_m, "_print_raw_socket"):
        globals()["_print_raw"] = getattr(_m, "_print_raw_socket")
except Exception:
    logger.debug("services facade: failed to set compatibility aliases", exc_info=True)
