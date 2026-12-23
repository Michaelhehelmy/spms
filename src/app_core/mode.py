"""Application runtime mode configuration (local/demo/cloud).

Additive scaffold: default behavior remains local unless explicitly configured.
"""

from __future__ import annotations

import os
from typing import Any

SPMS_MODE_ENV = "SPMS_MODE"
SPMS_EDITION_ENV = "SPMS_EDITION"
FEATURE_ENV_PREFIX = "SPMS_FEATURE_"
SUPPORTED_MODES = ("local", "demo", "cloud")
DEFAULT_MODE = "local"
SUPPORTED_EDITIONS = ("local", "hosted")
DEFAULT_EDITION = "local"

# Capabilities describe product surfaces rather than runtime modes:
# - a "local" install keeps every surface;
# - a "hosted" multi-tenant deployment (tenants at <tenant>.spmsos.com) hides
#   platform-level surfaces because the SPMS operator manages them centrally
#   (admin.spmsos.com), not per tenant.
KNOWN_CAPABILITIES: frozenset[str] = frozenset(
    {
        # Tenant-facing surfaces, available in every edition.
        "assistant_chat",
        "tenant_admin",
        "property_settings",
        "support_reports",
        "seed_export",
        # Platform/operator surfaces, only kept on a local install.
        "assistant_training",
        "assistant_bundles",
        "model_ops",
        "training_data_share",
        "app_updates",
        "demo_data",
        "seed_import",
        "backups",
        "platform_settings",
        "saas_admin_local",
    }
)

# Surfaces a hosted multi-tenant deployment does not expose to tenants.
HOSTED_DISABLED_CAPABILITIES: frozenset[str] = frozenset(
    {
        "assistant_training",
        "assistant_bundles",
        "model_ops",
        "training_data_share",
        "app_updates",
        "demo_data",
        "seed_import",
        "backups",
        "platform_settings",
        "saas_admin_local",
    }
)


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


def _edition_override() -> str | None:
    raw = (os.environ.get(SPMS_EDITION_ENV) or "").strip().lower()
    return raw if raw in SUPPORTED_EDITIONS else None


def get_edition() -> str:
    """Return the active edition: ``local`` (full install) or ``hosted``.

    ``SPMS_EDITION`` overrides; otherwise any non-local ``SPMS_MODE`` implies
    a hosted multi-tenant deployment.
    """
    override = _edition_override()
    if override:
        return override
    return "hosted" if get_mode() != "local" else "local"


def is_hosted() -> bool:
    return get_edition() == "hosted"


def capabilities() -> frozenset[str]:
    """Return the capability names enabled for the active edition."""
    if get_edition() == "local":
        return KNOWN_CAPABILITIES
    return KNOWN_CAPABILITIES - HOSTED_DISABLED_CAPABILITIES


def capability_enabled(name: str) -> bool:
    """Return True when capability ``name`` is enabled for the active edition.

    Local installs keep every capability (including names added later), so an
    unknown name is enabled there; hosted deployments only enable what
    :func:`capabilities` lists.
    """
    cap = str(name or "").strip().lower()
    if not cap:
        return False
    if get_edition() == "local":
        return True
    return cap in capabilities()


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