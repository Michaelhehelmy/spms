"""Type-safe extraction of scalar values from Starlette form data.

FastAPI form fields can contain uploaded files.  Business routes must not call
``int`` / ``float`` / ``.strip`` on ``UploadFile`` values.  These helpers reject
unsupported field types instead of coercing arbitrary objects.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _value(form: Mapping[str, Any], key: str) -> Any:
    return form.get(key)


def form_str(form: Mapping[str, Any], key: str, default: str = "", *, strip: bool = False) -> str:
    value = _value(form, key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a text field, not an uploaded file")
    return value.strip() if strip else value


def form_optional_str(
    form: Mapping[str, Any], key: str, default: str | None = None, *, strip: bool = False
) -> str | None:
    value = _value(form, key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a text field, not an uploaded file")
    return value.strip() if strip else value


def form_int(form: Mapping[str, Any], key: str, default: int = 0, *, required: bool = False) -> int:
    raw = form_str(form, key, "", strip=True)
    if raw == "":
        if required:
            raise ValueError(f"{key} is required")
        return default
    try:
        return int(raw, 10)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} must be an integer") from exc


def form_optional_int(form: Mapping[str, Any], key: str, default: int | None = None) -> int | None:
    raw = form_str(form, key, "", strip=True)
    if raw == "":
        return default
    try:
        return int(raw, 10)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} must be an integer") from exc


def form_float(form: Mapping[str, Any], key: str, default: float = 0.0, *, required: bool = False) -> float:
    raw = form_str(form, key, "", strip=True)
    if raw == "":
        if required:
            raise ValueError(f"{key} is required")
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} must be numeric") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{key} must be finite")
    return value


def form_optional_float(form: Mapping[str, Any], key: str, default: float | None = None) -> float | None:
    raw = form_str(form, key, "", strip=True)
    if raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} must be numeric") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{key} must be finite")
    return value


def form_bool(form: Mapping[str, Any], key: str, default: bool = False) -> bool:
    raw_value = _value(form, key)
    if raw_value is None or raw_value == "":
        return default
    if isinstance(raw_value, bool):
        return raw_value
    if not isinstance(raw_value, str):
        raise ValueError(f"{key} must be a text field, not an uploaded file")
    normalized = raw_value.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise ValueError(f"{key} must be a boolean")
