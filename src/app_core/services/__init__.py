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
    outstanding_balances,
    outstanding_summary,
    reservation_outstanding,
)
from .read_models import (  # noqa: F401,E402
    get_expenses_summary,
    get_housekeeping_summary,
    get_outstanding_balances,
    get_payments_summary,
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
