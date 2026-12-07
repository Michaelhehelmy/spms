"""Explicit callable-signature compatibility helpers.

Legacy callers are supported by inspecting which keyword arguments a callable
actually accepts.  These helpers never invoke a callable and never retry an
operation after an internal ``TypeError``.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any


_KEYWORD_KINDS = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def inspect_parameters(fn: Callable[..., Any]) -> dict[str, inspect.Parameter]:
    """Return inspectable parameters or require a canonical signature."""
    try:
        return dict(inspect.signature(fn).parameters)
    except (TypeError, ValueError) as exc:
        name = getattr(fn, "__name__", type(fn).__name__)
        raise TypeError(f"{name} requires an inspectable canonical signature") from exc


def has_keyword_parameter(fn: Callable[..., Any], name: str) -> bool:
    """Whether ``name`` is explicitly accepted as a keyword argument."""
    param = inspect_parameters(fn).get(name)
    return param is not None and param.kind in _KEYWORD_KINDS


def has_var_keyword(fn: Callable[..., Any]) -> bool:
    """Whether ``fn`` accepts arbitrary keyword arguments (``**kwargs``)."""
    return any(param.kind == inspect.Parameter.VAR_KEYWORD for param in inspect_parameters(fn).values())


def accepts_keyword(fn: Callable[..., Any], name: str) -> bool:
    """Whether ``name`` can be passed as a keyword argument to ``fn``."""
    params = inspect_parameters(fn)
    param = params.get(name)
    if param is not None and param.kind in _KEYWORD_KINDS:
        return True
    return any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values())
