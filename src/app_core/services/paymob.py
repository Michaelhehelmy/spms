"""Compatibility shim exposing ``app_core.paymob`` as ``app_core.services.paymob``."""

import sys

from app_core import paymob as _paymob

sys.modules[__name__] = _paymob
