"""Stripe billing scaffold (C1 cloud prep, additive).

Provides a small billing interface with a local-safe MockBillingAdapter default.
Real Stripe integration is an optional stub behind config; no hard stripe dependency.
Webhook processing is idempotent by event id and logged to `saas_billing_events`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable


BILLING_ADAPTER_ENV = "SPMS_BILLING_ADAPTER"  # mock|stripe
STRIPE_API_KEY_ENV = "SPMS_STRIPE_API_KEY"
STRIPE_WEBHOOK_SECRET_ENV = "SPMS_STRIPE_WEBHOOK_SECRET"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _event_id(event: dict[str, Any] | Any) -> str:
    if isinstance(event, dict):
        eid = event.get("id") or event.get("event_id")
        if eid:
            return str(eid)
        # Deterministic fallback for dict events without explicit id.
        digest = hashlib.sha256(_json_dumps(event).encode("utf-8")).hexdigest()
        return f"evt_{digest[:24]}"
    return f"evt_{hashlib.sha256(str(event).encode('utf-8')).hexdigest()[:24]}"


@runtime_checkable
class BillingAdapter(Protocol):
    """Minimal billing contract for cloud prep scaffolding."""

    def list_plans(self) -> list[dict[str, Any]]: ...

    def create_subscription(self, *, tenant_key: str, plan_name: str, customer_id: str | None = None, **kwargs: Any) -> dict[str, Any]: ...

    def get_subscription(self, subscription_id: str) -> dict[str, Any] | None: ...

    def cancel_subscription(self, subscription_id: str, *, at_period_end: bool = True) -> dict[str, Any]: ...

    def create_checkout_session(self, *, tenant_key: str, plan_name: str, success_url: str, cancel_url: str, **kwargs: Any) -> dict[str, Any]: ...

    def verify_webhook_signature(self, payload: bytes | str, signature: str | None, *, secret: str | None = None) -> bool: ...

    def process_webhook(self, event: dict[str, Any], signature: str | None = None) -> dict[str, Any]: ...


class MockBillingAdapter:
    """Local-safe mock billing adapter. No external dependencies."""

    name = "mock"

    def __init__(self) -> None:
        self._subscriptions: dict[str, dict[str, Any]] = {}
        self._checkout_sessions: dict[str, dict[str, Any]] = {}
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_mock_{self._seq:06d}"

    def list_plans(self) -> list[dict[str, Any]]:
        return [
            {"name": "starter", "label": "Starter", "currency": "usd", "amount_cents": 2900, "interval": "month", "active": True},
            {"name": "pro", "label": "Pro", "currency": "usd", "amount_cents": 7900, "interval": "month", "active": True},
            {"name": "enterprise", "label": "Enterprise", "currency": "usd", "amount_cents": None, "interval": "month", "active": True},
        ]

    def create_subscription(self, *, tenant_key: str, plan_name: str, customer_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        sub_id = str(kwargs.get("subscription_id") or self._next_id("sub"))
        sub = {
            "id": sub_id,
            "object": "subscription",
            "tenant_key": str(tenant_key),
            "plan_name": str(plan_name),
            "customer_id": customer_id or f"cus_mock_{tenant_key}",
            "status": "active",
            "at_period_end": False,
            "created_at": _utc_now_iso(),
            "metadata": dict(kwargs.get("metadata") or {}),
            "adapter": self.name,
        }
        self._subscriptions[sub_id] = sub
        return dict(sub)

    def get_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        sub = self._subscriptions.get(str(subscription_id))
        return dict(sub) if sub else None

    def cancel_subscription(self, subscription_id: str, *, at_period_end: bool = True) -> dict[str, Any]:
        sid = str(subscription_id)
        sub = self._subscriptions.get(sid)
        if sub is None:
            return {"id": sid, "object": "subscription", "status": "not_found", "adapter": self.name}
        sub["at_period_end"] = bool(at_period_end)
        sub["status"] = "active" if at_period_end else "canceled"
        sub["canceled_at"] = _utc_now_iso()
        self._subscriptions[sid] = sub
        return dict(sub)

    def create_checkout_session(self, *, tenant_key: str, plan_name: str, success_url: str, cancel_url: str, **kwargs: Any) -> dict[str, Any]:
        session_id = str(kwargs.get("session_id") or self._next_id("cs"))
        session = {
            "id": session_id,
            "object": "checkout.session",
            "tenant_key": str(tenant_key),
            "plan_name": str(plan_name),
            "success_url": str(success_url),
            "cancel_url": str(cancel_url),
            "status": "open",
            "url": f"https://billing.mock/checkout/{session_id}",
            "created_at": _utc_now_iso(),
            "adapter": self.name,
        }
        self._checkout_sessions[session_id] = session
        return dict(session)

    def verify_webhook_signature(self, payload: bytes | str, signature: str | None, *, secret: str | None = None) -> bool:
        """Mock verification.

        - If no secret is configured/provided, accepts (local dev scaffold).
        - If secret is provided, expects signature == hex HMAC-SHA256(secret, payload).
        """
        sec = secret if secret is not None else os.environ.get(STRIPE_WEBHOOK_SECRET_ENV)
        if not sec:
            return True
        body = payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode("utf-8")
        expected = hmac.new(str(sec).encode("utf-8"), bytes(body), hashlib.sha256).hexdigest()
        provided = str(signature or "").strip()
        # Accept common formats: raw hex or "sha256=<hex>"
        if provided.lower().startswith("sha256="):
            provided = provided.split("=", 1)[1].strip()
        return hmac.compare_digest(expected, provided)

    def process_webhook(self, event: dict[str, Any], signature: str | None = None) -> dict[str, Any]:
        return process_webhook(event, signature=signature, adapter=self)


class StripeBillingAdapter:
    """Optional Stripe adapter stub.

    This is intentionally dependency-light: it does not import stripe at module import
    time unless configured/used in a way that requires it. Real API calls are not
    implemented in this C1 scaffold; methods raise clear errors when invoked without
    configuration.
    """

    name = "stripe"

    def __init__(self, api_key: str | None = None, webhook_secret: str | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get(STRIPE_API_KEY_ENV)
        self.webhook_secret = webhook_secret if webhook_secret is not None else os.environ.get(STRIPE_WEBHOOK_SECRET_ENV)

    def _require_configured(self) -> None:
        if not self.api_key:
            raise RuntimeError(
                f"StripeBillingAdapter is not configured: set {STRIPE_API_KEY_ENV} or pass api_key. "
                "This is a C1 scaffold stub; no hard stripe dependency is bundled."
            )

    def _stripe_module(self):
        try:
            import stripe  # type: ignore
        except Exception as e:  # pragma: no cover - depends on optional env
            raise RuntimeError(
                "Stripe SDK is not installed. Install 'stripe' and configure "
                f"{STRIPE_API_KEY_ENV} to use StripeBillingAdapter."
            ) from e
        return stripe

    def list_plans(self) -> list[dict[str, Any]]:
        self._require_configured()
        raise NotImplementedError("StripeBillingAdapter.list_plans is a C1 scaffold stub; wire Stripe Price/Product listing in C2+")

    def create_subscription(self, *, tenant_key: str, plan_name: str, customer_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self._require_configured()
        raise NotImplementedError("StripeBillingAdapter.create_subscription is a C1 scaffold stub")

    def get_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        self._require_configured()
        raise NotImplementedError("StripeBillingAdapter.get_subscription is a C1 scaffold stub")

    def cancel_subscription(self, subscription_id: str, *, at_period_end: bool = True) -> dict[str, Any]:
        self._require_configured()
        raise NotImplementedError("StripeBillingAdapter.cancel_subscription is a C1 scaffold stub")

    def create_checkout_session(self, *, tenant_key: str, plan_name: str, success_url: str, cancel_url: str, **kwargs: Any) -> dict[str, Any]:
        self._require_configured()
        raise NotImplementedError("StripeBillingAdapter.create_checkout_session is a C1 scaffold stub")

    def verify_webhook_signature(self, payload: bytes | str, signature: str | None, *, secret: str | None = None) -> bool:
        sec = secret if secret is not None else self.webhook_secret
        if not sec:
            return False
        body = payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode("utf-8")
        # Prefer Stripe SDK verification when available; fallback to HMAC hex comparison.
        try:
            stripe = self._stripe_module()
            verifier = getattr(getattr(stripe, "Webhook", None), "construct_event", None)
            if callable(verifier):
                try:
                    verifier(body, signature, sec)
                    return True
                except Exception:
                    return False
        except Exception:
            pass
        expected = hmac.new(str(sec).encode("utf-8"), bytes(body), hashlib.sha256).hexdigest()
        provided = str(signature or "").strip()
        if provided.lower().startswith("sha256="):
            provided = provided.split("=", 1)[1].strip()
        return bool(provided) and hmac.compare_digest(expected, provided)

    def process_webhook(self, event: dict[str, Any], signature: str | None = None) -> dict[str, Any]:
        return process_webhook(event, signature=signature, adapter=self)


_default_billing_adapter: BillingAdapter | None = None


def get_billing_adapter(*, refresh: bool = False) -> BillingAdapter:
    """Return configured billing adapter. Default is MockBillingAdapter."""
    global _default_billing_adapter
    if _default_billing_adapter is not None and not refresh:
        return _default_billing_adapter
    name = str(os.environ.get(BILLING_ADAPTER_ENV, "mock") or "mock").strip().lower()
    if name in ("", "mock", "local", "default"):
        _default_billing_adapter = MockBillingAdapter()
    elif name == "stripe":
        _default_billing_adapter = StripeBillingAdapter()
    else:
        raise ValueError(f"Unsupported {BILLING_ADAPTER_ENV}={name!r}; expected 'mock' or 'stripe'")
    return _default_billing_adapter


def reset_billing_adapter_for_tests() -> None:
    global _default_billing_adapter
    _default_billing_adapter = None


def _ensure_billing_events_table(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS saas_billing_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            event_type TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            signature_valid INTEGER,
            status TEXT NOT NULL DEFAULT 'received',
            adapter TEXT NOT NULL DEFAULT '',
            received_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            processed_at TEXT,
            error TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_saas_billing_events_type ON saas_billing_events(event_type, received_at)")


def process_webhook(event: dict[str, Any], signature: str | None = None, *, adapter: BillingAdapter | None = None) -> dict[str, Any]:
    """Idempotently process/log a billing webhook event.

    Idempotency key: event id. If the event was already recorded, returns the
    existing record status without applying side effects again.
    """
    if not isinstance(event, dict):
        raise TypeError("event must be a dict")
    ad = adapter or get_billing_adapter()
    eid = _event_id(event)
    etype = str(event.get("type") or event.get("event_type") or "")
    payload_json = _json_dumps(event)

    sig_valid: bool | None = None
    try:
        sig_valid = bool(ad.verify_webhook_signature(payload_json, signature))
    except Exception:
        # Verification failures should not crash logging; mark unknown/false.
        sig_valid = False

    try:
        from . import db  # local import to keep module light/additive
    except Exception as e:
        raise RuntimeError("billing webhook persistence requires app_core.db") from e

    conn = db.connect()
    lock = getattr(db, "_lock", None)
    if lock is None:
        # Fallback: no shared lock exposed; still try serialized transaction.
        class _Noop:
            def __enter__(self): return None
            def __exit__(self, *a): return False
        lock = _Noop()

    with lock:
        _ensure_billing_events_table(conn)
        existing = conn.execute(
            "SELECT id, event_id, event_type, status, received_at, processed_at, adapter FROM saas_billing_events WHERE event_id=?",
            (eid,),
        ).fetchone()
        if existing:
            row = dict(existing) if hasattr(existing, "keys") else {
                "id": existing[0], "event_id": existing[1], "event_type": existing[2],
                "status": existing[3], "received_at": existing[4], "processed_at": existing[5], "adapter": existing[6],
            }
            return {
                "ok": True,
                "idempotent": True,
                "duplicate": True,
                "event_id": eid,
                "event_type": row.get("event_type", etype),
                "status": row.get("status", "duplicate"),
                "signature_valid": sig_valid,
                "adapter": row.get("adapter") or getattr(ad, "name", ""),
            }

        now = _utc_now_iso()
        status = "processed" if sig_valid else "invalid_signature"
        error = "" if sig_valid else "webhook signature verification failed"
        conn.execute(
            """
            INSERT INTO saas_billing_events
            (event_id, event_type, payload_json, signature_valid, status, adapter, received_at, processed_at, error)
            VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), ?, ?)
            """,
            (
                eid,
                etype,
                payload_json,
                1 if sig_valid else 0,
                status,
                str(getattr(ad, "name", "")),
                now,
                error,
            ),
        )
        # Commit if we're not in an explicit transaction managed elsewhere.
        try:
            if not getattr(conn, "in_transaction", False):
                conn.commit()
        except Exception:
            pass

    return {
        "ok": bool(sig_valid),
        "idempotent": True,
        "duplicate": False,
        "event_id": eid,
        "event_type": etype,
        "status": status,
        "signature_valid": sig_valid,
        "adapter": str(getattr(ad, "name", "")),
        "error": error,
    }
