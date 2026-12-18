"""Application runtime mode configuration (local/demo/cloud).

Additive scaffold: default behavior remains local unless explicitly configured.
"""

from __future__ import annotations

import os
from typing import Any

SPMS_MODE_ENV = "SPMS_MODE"
FEATURE_ENV_PREFIX = "SPMS_FEATURE_"
SUPPORTED_MODES = ("local", "demo", "cloud")
DEFAULT_MODE = "local"


def _normalize_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    if value in SUPPORTED_MODES:
        return value
    return DEFAULT_MODE


def _mode_source(raw: str | None) -> str:
    if raw is None:
        return "default"
    value = raw.strip()
    if not value:
        return "default"
    if value.lower() in SUPPORTED_MODES:
        return "env"
    return "invalid_env"


def get_mode() -> str:
    """Return the active SPMS mode, normalized to a supported value."""
    return _normalize_mode(os.environ.get(SPMS_MODE_ENV))


def is_local() -> bool:
    return get_mode() == "local"


def is_demo() -> bool:
    return get_mode() == "demo"


def is_cloud() -> bool:
    return get_mode() == "cloud"


def mode_diagnostics() -> dict[str, Any]:
    """Return a small, safe diagnostics snapshot for mode configuration."""
    raw = os.environ.get(SPMS_MODE_ENV)
    return {
        "mode": _normalize_mode(raw),
        "source": _mode_source(raw),
        "supported_modes": list(SUPPORTED_MODES),
        "default": DEFAULT_MODE,
    }


def _parse_bool_env(raw: str | None, default: bool) -> bool:
    if raw is None:
        return bool(default)
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return bool(default)


def feature_enabled(name: str, default: bool = False) -> bool:
    """Check a simple env-driven feature flag, bounded by the active plan.

    Reads SPMS_FEATURE_<NAME> where <NAME> is normalized to upper-case and
    non-alphanumeric characters are replaced with underscores. A feature the
    deployment enabled can still be denied by the subscription plan
    (app_core.entitlements.check_feature); local mode is unrestricted.
    """
    normalized = "".join(ch if ch.isalnum() else "_" for ch in str(name).upper()).strip("_")
    if not normalized:
        return bool(default)
    if not _parse_bool_env(os.environ.get(f"{FEATURE_ENV_PREFIX}{normalized}"), default):
        return False
    try:
        from . import entitlements

        if not entitlements.check_feature(normalized.lower()).get("allowed", True):
            return False
    except Exception:
        pass
    return True