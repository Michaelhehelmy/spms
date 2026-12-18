"""W3C trace-context propagation (dependency-free).

Implements the ``traceparent`` header format (W3C Trace Context level 1) so
SPMS requests can be correlated across the edge, app, and an optional
OpenTelemetry collector without adding an OTel dependency:

- Incoming ``traceparent`` is validated and continued (same trace id, new
  span id); invalid or missing headers start a new trace.
- ``current_traceparent()`` returns the active context for outbound calls and
  structured logs.
- ``x-request-id`` remains the user-facing correlation id; ``trace_id`` is the
  distributed-tracing id and is logged alongside it.

Header format: ``version-trace_id-parent_id-flags`` e.g.
``00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01``.
"""

from __future__ import annotations

import re
import secrets
from contextvars import ContextVar, Token
from typing import Any

TRACEPARENT_HEADER = "traceparent"
_TRACEPARENT_RE = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

_current: ContextVar[dict[str, str] | None] = ContextVar("spms_trace_context", default=None)


def _valid_hex(value: str, length: int) -> bool:
    return bool(value) and len(value) == length and value != "0" * length and all(
        ch in "0123456789abcdef" for ch in value
    )


def parse_traceparent(value: Any) -> dict[str, str] | None:
    """Validate a traceparent header; return its parts or ``None``.

    Rejects wrong shapes, uppercase/hex-invalid ids, all-zero trace/span ids,
    and unsupported versions (only version ``00`` is accepted; ``ff`` is
    explicitly invalid per spec).
    """
    match = _TRACEPARENT_RE.match(str(value or "").strip().lower())
    if not match:
        return None
    version, trace_id, parent_id, flags = match.groups()
    if version == "ff":
        return None
    if not _valid_hex(trace_id, 32) or not _valid_hex(parent_id, 16):
        return None
    return {
        "version": version,
        "trace_id": trace_id,
        "parent_id": parent_id,
        "span_id": secrets.token_hex(8),
        "flags": flags,
    }


def new_trace_context() -> dict[str, str]:
    """Start a brand-new trace (random trace id, fresh span id, sampled flag)."""
    return {
        "version": "00",
        "trace_id": secrets.token_hex(16),
        "parent_id": "0" * 16,
        "span_id": secrets.token_hex(8),
        "flags": "01",
    }


def start_span(incoming: Any = None) -> tuple[dict[str, str], Token]:
    """Continue an incoming trace or start a new one; returns (context, token)."""
    context = parse_traceparent(incoming) or new_trace_context()
    return context, _current.set(context)


def reset_span(token: Token) -> None:
    try:
        _current.reset(token)
    except Exception:
        _current.set(None)


def current() -> dict[str, str] | None:
    return _current.get()


def trace_id() -> str:
    context = _current.get() or {}
    return str(context.get("trace_id") or "")


def span_id() -> str:
    context = _current.get() or {}
    return str(context.get("span_id") or "")


def current_traceparent() -> str:
    """Format the active context as a traceparent header for outbound calls."""
    return format_traceparent(_current.get())


def format_traceparent(context: dict[str, str] | None) -> str:
    """Format a trace context dict as a ``traceparent`` header value."""
    if not context:
        return ""
    return "-".join(
        [
            str(context.get("version") or "00"),
            str(context.get("trace_id") or ""),
            str(context.get("span_id") or ""),
            str(context.get("flags") or "01"),
        ]
    )
