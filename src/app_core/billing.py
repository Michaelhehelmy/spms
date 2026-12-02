"""Stripe billing scaffold (P2 hardened, additive).

Provides a small billing interface with a local-safe MockBillingAdapter default.
Real Stripe integration is optional: StripeBillingAdapter uses the `stripe` SDK
when installed/configured; no hard stripe dependency is bundled.

Webhook processing is idempotent by event id and logged to `saas_billing_events`.
Common Stripe events are normalized to an internal shape for future entitlement sync.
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
STRIPE_PLAN_MAP_ENV = "SPMS_STRIPE_PLAN_MAP"  # JSON: {"starter":{"price_id":"price_...","product_id":"..."}}

# Common Stripe event types we normalize for entitlement sync scaffolding.
NORMALIZED_STRIPE_EVENT_TYPES: set[str] = {
    "checkout.session.completed",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.paid",
    "invoice.payment_failed",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _json_loads_maybe(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except Exception:
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return json.loads(s)
        except Exception:
            return None
    return None


def _coerce_event_dict(event: dict[str, Any] | Any) -> dict[str, Any]:
    """Accept dict, JSON str/bytes, or Stripe-like object with to_dict()."""
    if isinstance(event, dict):
        return dict(event)
    parsed = _json_loads_maybe(event)
    if isinstance(parsed, dict):
        return parsed
    to_dict = getattr(event, "to_dict", None)
    if callable(to_dict):
        try:
            d = to_dict()
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    # Last resort: wrap as opaque payload; _event_id will hash it.
    return {"id": _event_id({"raw": str(event)}), "type": "unknown", "data": {"object": {"raw": str(event)}}}


def _event_id(event: dict[str, Any] | Any) -> str:
    if isinstance(event, dict):
        eid = event.get("id") or event.get("event_id")
        if eid:
            return str(eid)
        digest = hashlib.sha256(_json_dumps(event).encode("utf-8")).hexdigest()
        return f"evt_{digest[:24]}"
    parsed = _json_loads_maybe(event)
    if isinstance(parsed, dict):
        return _event_id(parsed)
    return f"evt_{hashlib.sha256(str(event).encode('utf-8')).hexdigest()[:24]}"


def _deep_get(d: Any, *keys: str, default: Any = None) -> Any:
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return default if cur is None else cur


def _first_nonempty(*values: Any) -> Any:
    for v in values:
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        return v
    return None


def _extract_plan_name(obj: dict[str, Any]) -> str | None:
    """Best-effort plan/price name extraction from Stripe-like objects."""
    candidates = [
        _deep_get(obj, "metadata", "plan_name"),
        _deep_get(obj, "metadata", "plan"),
        _deep_get(obj, "plan", "metadata", "plan_name"),
        _deep_get(obj, "plan", "nickname"),
        _deep_get(obj, "plan", "id"),
        _deep_get(obj, "price", "metadata", "plan_name"),
        _deep_get(obj, "price", "nickname"),
        _deep_get(obj, "price", "lookup_key"),
        _deep_get(obj, "price", "id"),
    ]
    # items.data[0].price...
    items = _deep_get(obj, "items", "data")
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        price = first.get("price") if isinstance(first.get("price"), dict) else {}
        plan = first.get("plan") if isinstance(first.get("plan"), dict) else {}
        candidates.extend([
            _deep_get(first, "metadata", "plan_name"),
            price.get("metadata", {}).get("plan_name") if isinstance(price.get("metadata"), dict) else None,
            price.get("nickname"),
            price.get("lookup_key"),
            price.get("id"),
            plan.get("nickname"),
            plan.get("id"),
        ])
    val = _first_nonempty(*candidates)
    return str(val) if val is not None else None


def _extract_tenant_key(obj: dict[str, Any]) -> str | None:
    candidates = [
        _deep_get(obj, "metadata", "tenant_key"),
        _deep_get(obj, "metadata", "tenant"),
        _deep_get(obj, "client_reference_id"),
        _deep_get(obj, "subscription_details", "metadata", "tenant_key"),
        _deep_get(obj, "customer_metadata", "tenant_key"),
    ]
    val = _first_nonempty(*candidates)
    return str(val) if val is not None else None


def _subscription_status_to_entitlement(status: str | None) -> str:
    s = str(status or "").strip().lower()
    if s in {"active", "trialing"}:
        return "active"
    if s in {"past_due", "unpaid", "incomplete"}:
        return "past_due"
    if s in {"canceled", "cancelled"}:
        return "canceled"
    if s in {"incomplete_expired"}:
        return "expired"
    if s in {"paused"}:
        return "paused"
    return s or "unknown"


def normalize_webhook_event(event: dict[str, Any] | Any) -> dict[str, Any]:
    """Normalize Stripe/webhook events into a stable internal shape.

    This is additive and best-effort; unknown events are preserved with a generic shape.
    Normalized fields are intended for future entitlement sync.
    """
    ev = _coerce_event_dict(event)
    etype = str(ev.get("type") or ev.get("event_type") or "unknown")
    obj = _deep_get(ev, "data", "object")
    if not isinstance(obj, dict):
        # Some callers may pass the object itself as the event.
        obj = ev if isinstance(ev, dict) else {}

    normalized: dict[str, Any] = {
        "event_id": _event_id(ev),
        "event_type": etype,
        "provider": "stripe" if str(ev.get("id", "")).startswith("evt_") or "stripe" in str(ev.get("object", "")) else "generic",
        "occurred_at": ev.get("created"),
        "livemode": bool(ev.get("livemode", False)),
        "tenant_key": _extract_tenant_key(obj) or _extract_tenant_key(ev),
        "customer_id": _first_nonempty(obj.get("customer"), _deep_get(obj, "customer", "id")),
        "subscription_id": None,
        "checkout_session_id": None,
        "invoice_id": None,
        "plan_name": _extract_plan_name(obj),
        "status": None,
        "entitlement_status": None,
        "amount_paid": None,
        "currency": obj.get("currency"),
        "raw_object_id": obj.get("id"),
        "handled": etype in NORMALIZED_STRIPE_EVENT_TYPES,
    }

    if etype == "checkout.session.completed":
        normalized["checkout_session_id"] = obj.get("id")
        normalized["subscription_id"] = _first_nonempty(obj.get("subscription"), _deep_get(obj, "subscription", "id"))
        normalized["status"] = str(obj.get("status") or "completed")
        normalized["entitlement_status"] = "pending_subscription" if normalized["subscription_id"] else "checkout_completed"
        normalized["amount_paid"] = obj.get("amount_total")
    elif etype in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
        normalized["subscription_id"] = obj.get("id")
        sub_status = str(obj.get("status") or ("canceled" if etype.endswith("deleted") else "unknown"))
        normalized["status"] = sub_status
        normalized["entitlement_status"] = _subscription_status_to_entitlement(sub_status)
        # Stripe sometimes nests plan/price under items.data[0]
        if not normalized["plan_name"]:
            normalized["plan_name"] = _extract_plan_name(obj)
    elif etype == "invoice.paid":
        normalized["invoice_id"] = obj.get("id")
        normalized["subscription_id"] = _first_nonempty(obj.get("subscription"), _deep_get(obj, "subscription", "id"))
        normalized["status"] = str(obj.get("status") or "paid")
        normalized["entitlement_status"] = "active"
        normalized["amount_paid"] = obj.get("amount_paid", obj.get("amount_due"))
    elif etype == "invoice.payment_failed":
        normalized["invoice_id"] = obj.get("id")
        normalized["subscription_id"] = _first_nonempty(obj.get("subscription"), _deep_get(obj, "subscription", "id"))
        normalized["status"] = str(obj.get("status") or "payment_failed")
        normalized["entitlement_status"] = "past_due"
        normalized["amount_paid"] = obj.get("amount_paid")
    else:
        # Generic best-effort mapping
        normalized["subscription_id"] = _first_nonempty(obj.get("subscription"), obj.get("id") if obj.get("object") == "subscription" else None)
        normalized["invoice_id"] = obj.get("id") if obj.get("object") == "invoice" else None
        normalized["checkout_session_id"] = obj.get("id") if obj.get("object") == "checkout.session" else None
        if obj.get("status"):
            normalized["status"] = str(obj.get("status"))
            normalized["entitlement_status"] = _subscription_status_to_entitlement(str(obj.get("status")))

    # Normalize IDs to strings when present
    for k in ("customer_id", "subscription_id", "checkout_session_id", "invoice_id", "raw_object_id"):
        if normalized.get(k) is not None:
            normalized[k] = str(normalized[k])
    return normalized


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
        if provided.lower().startswith("sha256="):
            provided = provided.split("=", 1)[1].strip()
        return hmac.compare_digest(expected, provided)

    def process_webhook(self, event: dict[str, Any], signature: str | None = None) -> dict[str, Any]:
        return process_webhook(event, signature=signature, adapter=self)


def _load_stripe_plan_map(raw: str | None = None) -> dict[str, dict[str, Any]]:
    """Load optional plan->Stripe mapping from JSON env/config.

    Format: {"starter": {"price_id":"price_...", "product_id":"prod_...", "label":"Starter", ...}}
    """
    src = raw if raw is not None else os.environ.get(STRIPE_PLAN_MAP_ENV)
    if not src:
        return {}
    try:
        data = json.loads(src) if isinstance(src, str) else src
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            out[str(k)] = dict(v)
        elif isinstance(v, str):
            out[str(k)] = {"price_id": v}
    return out


class StripeBillingAdapter:
    """Optional Stripe adapter.

    Dependency-light: imports stripe only when needed. Real Stripe API calls are
    performed when the `stripe` SDK is installed and the adapter is configured.
    If the SDK is not installed, methods raise a clear RuntimeError (or use
    configured mapping fallback for list_plans when available).
    """

    name = "stripe"

    def __init__(self, api_key: str | None = None, webhook_secret: str | None = None, plan_map: dict[str, Any] | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get(STRIPE_API_KEY_ENV)
        self.webhook_secret = webhook_secret if webhook_secret is not None else os.environ.get(STRIPE_WEBHOOK_SECRET_ENV)
        self.plan_map = _load_stripe_plan_map() if plan_map is None else _load_stripe_plan_map(_json_dumps(plan_map) if isinstance(plan_map, dict) else str(plan_map))

    def _require_configured(self) -> None:
        if not self.api_key:
            raise RuntimeError(
                f"StripeBillingAdapter is not configured: set {STRIPE_API_KEY_ENV} or pass api_key. "
                "This adapter requires Stripe configuration for API operations."
            )

    def _stripe_module(self):
        try:
            import stripe  # type: ignore
        except Exception as e:
            raise RuntimeError(
                "Stripe SDK is not installed. Install 'stripe' and configure "
                f"{STRIPE_API_KEY_ENV} to use StripeBillingAdapter."
            ) from e
        return stripe

    def _stripe_client_or_module(self):
        stripe = self._stripe_module()
        # Support both module-level api_key style and newer client style where available.
        if self.api_key:
            try:
                stripe.api_key = self.api_key
            except Exception:
                pass
        return stripe

    def _resolve_price_id(self, plan_name: str, *, stripe: Any = None) -> str | None:
        pm = self.plan_map.get(str(plan_name)) or {}
        pid = pm.get("price_id") or pm.get("id")
        if pid:
            return str(pid)
        # Best-effort lookup by Stripe Price lookup_key/nickname/product metadata when SDK available.
        if stripe is None:
            try:
                stripe = self._stripe_client_or_module()
            except Exception:
                return None
        try:
            prices = stripe.Price.list(active=True, limit=100, expand=["data.product"])
            data = getattr(prices, "data", None) or prices.get("data", []) if isinstance(prices, dict) else []
            for p in data:
                pd = p if isinstance(p, dict) else getattr(p, "to_dict", lambda: {})()
                if not isinstance(pd, dict):
                    continue
                prod = pd.get("product")
                prod_d = prod if isinstance(prod, dict) else (getattr(prod, "to_dict", lambda: {})() if prod else {})
                meta = pd.get("metadata") if isinstance(pd.get("metadata"), dict) else {}
                prod_meta = prod_d.get("metadata") if isinstance(prod_d.get("metadata"), dict) else {}
                candidates = {
                    str(pd.get("lookup_key") or ""),
                    str(pd.get("nickname") or ""),
                    str(meta.get("plan_name") or ""),
                    str(prod_meta.get("plan_name") or ""),
                    str(prod_d.get("name") or ""),
                }
                if str(plan_name) in candidates:
                    return str(pd.get("id")) if pd.get("id") else None
        except Exception:
            return None
        return None

    def list_plans(self) -> list[dict[str, Any]]:
        """List plans from Stripe Prices/Products when configured, else configured mapping.

        Raises clear RuntimeError when neither Stripe SDK+config nor mapping is available.
        """
        # Configured mapping fallback is safe/simple even without SDK.
        if self.plan_map and not self.api_key:
            return [
                {
                    "name": name,
                    "label": str(cfg.get("label") or name),
                    "currency": str(cfg.get("currency") or "usd"),
                    "amount_cents": cfg.get("amount_cents"),
                    "interval": str(cfg.get("interval") or "month"),
                    "active": bool(cfg.get("active", True)),
                    "price_id": cfg.get("price_id"),
                    "product_id": cfg.get("product_id"),
                    "adapter": self.name,
                    "source": "configured_map",
                }
                for name, cfg in self.plan_map.items()
            ]

        self._require_configured()
        try:
            stripe = self._stripe_client_or_module()
        except RuntimeError:
            # If API key is set but SDK missing, allow configured map fallback.
            if self.plan_map:
                return [
                    {
                        "name": name,
                        "label": str(cfg.get("label") or name),
                        "currency": str(cfg.get("currency") or "usd"),
                        "amount_cents": cfg.get("amount_cents"),
                        "interval": str(cfg.get("interval") or "month"),
                        "active": bool(cfg.get("active", True)),
                        "price_id": cfg.get("price_id"),
                        "product_id": cfg.get("product_id"),
                        "adapter": self.name,
                        "source": "configured_map",
                    }
                    for name, cfg in self.plan_map.items()
                ]
            raise

        # Try Stripe Prices/Products. Be tolerant to SDK response shapes.
        try:
            prices = stripe.Price.list(active=True, limit=100, expand=["data.product"])
        except Exception as e:
            if self.plan_map:
                return [
                    {
                        "name": name,
                        "label": str(cfg.get("label") or name),
                        "currency": str(cfg.get("currency") or "usd"),
                        "amount_cents": cfg.get("amount_cents"),
                        "interval": str(cfg.get("interval") or "month"),
                        "active": bool(cfg.get("active", True)),
                        "price_id": cfg.get("price_id"),
                        "product_id": cfg.get("product_id"),
                        "adapter": self.name,
                        "source": "configured_map",
                    }
                    for name, cfg in self.plan_map.items()
                ]
            raise RuntimeError(f"Stripe list_plans failed: {e}") from e

        data = getattr(prices, "data", None)
        if data is None and isinstance(prices, dict):
            data = prices.get("data", [])
        data = data or []
        plans: list[dict[str, Any]] = []
        for p in data:
            pd = p if isinstance(p, dict) else getattr(p, "to_dict", lambda: {})()
            if not isinstance(pd, dict):
                continue
            prod = pd.get("product")
            prod_d = prod if isinstance(prod, dict) else (getattr(prod, "to_dict", lambda: {})() if hasattr(prod, "to_dict") else {})
            if not isinstance(prod_d, dict):
                prod_d = {}
            recurring = pd.get("recurring") if isinstance(pd.get("recurring"), dict) else {}
            meta = pd.get("metadata") if isinstance(pd.get("metadata"), dict) else {}
            prod_meta = prod_d.get("metadata") if isinstance(prod_d.get("metadata"), dict) else {}
            name = str(_first_nonempty(meta.get("plan_name"), prod_meta.get("plan_name"), pd.get("lookup_key"), pd.get("nickname"), prod_d.get("name"), pd.get("id")) or pd.get("id") or "plan")
            plans.append({
                "name": name,
                "label": str(_first_nonempty(prod_d.get("name"), pd.get("nickname"), name)),
                "currency": str(pd.get("currency") or "usd"),
                "amount_cents": pd.get("unit_amount"),
                "interval": str(recurring.get("interval") or "month"),
                "active": bool(pd.get("active", True)),
                "price_id": pd.get("id"),
                "product_id": prod_d.get("id") if prod_d.get("id") else (prod if isinstance(prod, str) else None),
                "adapter": self.name,
                "source": "stripe",
            })
        # Overlay configured mapping metadata (e.g. friendly names) when names match price_id
        for name, cfg in self.plan_map.items():
            pid = cfg.get("price_id")
            matched = False
            for p in plans:
                if pid and p.get("price_id") == pid:
                    p["name"] = name
                    p["label"] = str(cfg.get("label") or p.get("label") or name)
                    matched = True
            if not matched:
                plans.append({
                    "name": name,
                    "label": str(cfg.get("label") or name),
                    "currency": str(cfg.get("currency") or "usd"),
                    "amount_cents": cfg.get("amount_cents"),
                    "interval": str(cfg.get("interval") or "month"),
                    "active": bool(cfg.get("active", True)),
                    "price_id": cfg.get("price_id"),
                    "product_id": cfg.get("product_id"),
                    "adapter": self.name,
                    "source": "configured_map",
                })
        return plans

    @staticmethod
    def _to_plain_dict(obj: Any) -> dict[str, Any]:
        if isinstance(obj, dict):
            return dict(obj)
        to_dict = getattr(obj, "to_dict", None)
        if callable(to_dict):
            try:
                d = to_dict()
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
        # Fallback: try __dict__ or string
        try:
            return json.loads(json.dumps(obj, default=str))
        except Exception:
            return {"id": getattr(obj, "id", None), "object": getattr(obj, "object", None), "raw": str(obj)}

    def create_subscription(self, *, tenant_key: str, plan_name: str, customer_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self._require_configured()
        stripe = self._stripe_client_or_module()
        price_id = kwargs.get("price_id") or self._resolve_price_id(plan_name, stripe=stripe)
        if not customer_id:
            customer_id = kwargs.get("customer")
        if not customer_id:
            raise ValueError("Stripe create_subscription requires customer_id")
        if not price_id and not kwargs.get("items"):
            raise ValueError(f"Stripe create_subscription could not resolve price_id for plan_name={plan_name!r}; provide price_id or items")

        items = kwargs.get("items")
        if not items:
            items = [{"price": str(price_id)}]
        metadata = {"tenant_key": str(tenant_key), "plan_name": str(plan_name)}
        metadata.update(dict(kwargs.get("metadata") or {}))
        payload: dict[str, Any] = {
            "customer": str(customer_id),
            "items": items,
            "metadata": metadata,
        }
        for k in ("trial_period_days", "default_payment_method", "payment_behavior", "collection_method", "coupon", "promotion_code"):
            if k in kwargs and kwargs[k] is not None:
                payload[k] = kwargs[k]
        # Allow passthrough for advanced cases
        extra = kwargs.get("stripe_params")
        if isinstance(extra, dict):
            payload.update(extra)
        sub = stripe.Subscription.create(**payload)
        out = self._to_plain_dict(sub)
        out.setdefault("tenant_key", str(tenant_key))
        out.setdefault("plan_name", str(plan_name))
        out["adapter"] = self.name
        return out

    def get_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        self._require_configured()
        stripe = self._stripe_client_or_module()
        try:
            sub = stripe.Subscription.retrieve(str(subscription_id))
        except Exception as e:
            # Stripe SDK often raises stripe.error.InvalidRequestError for missing; normalize to None
            msg = str(e).lower()
            if "no such subscription" in msg or "resource_missing" in msg or "not found" in msg:
                return None
            raise
        out = self._to_plain_dict(sub)
        out["adapter"] = self.name
        return out

    def cancel_subscription(self, subscription_id: str, *, at_period_end: bool = True) -> dict[str, Any]:
        self._require_configured()
        stripe = self._stripe_client_or_module()
        sid = str(subscription_id)
        if at_period_end:
            sub = stripe.Subscription.modify(sid, cancel_at_period_end=True)
        else:
            # Stripe SDK v8+: Subscription.cancel; older: delete
            cancel_fn = getattr(stripe.Subscription, "cancel", None)
            if callable(cancel_fn):
                sub = cancel_fn(sid)
            else:
                sub = stripe.Subscription.delete(sid)
        out = self._to_plain_dict(sub)
        out["adapter"] = self.name
        return out

    def create_checkout_session(self, *, tenant_key: str, plan_name: str, success_url: str, cancel_url: str, **kwargs: Any) -> dict[str, Any]:
        self._require_configured()
        stripe = self._stripe_client_or_module()
        price_id = kwargs.get("price_id") or self._resolve_price_id(plan_name, stripe=stripe)
        line_items = kwargs.get("line_items")
        if not line_items:
            if not price_id:
                raise ValueError(f"Stripe create_checkout_session could not resolve price_id for plan_name={plan_name!r}; provide price_id or line_items")
            line_items = [{"price": str(price_id), "quantity": int(kwargs.get("quantity", 1))}]
        metadata = {"tenant_key": str(tenant_key), "plan_name": str(plan_name)}
        metadata.update(dict(kwargs.get("metadata") or {}))
        payload: dict[str, Any] = {
            "mode": str(kwargs.get("mode") or "subscription"),
            "success_url": str(success_url),
            "cancel_url": str(cancel_url),
            "line_items": line_items,
            "metadata": metadata,
            "client_reference_id": str(kwargs.get("client_reference_id") or tenant_key),
        }
        if kwargs.get("customer_id") or kwargs.get("customer"):
            payload["customer"] = str(kwargs.get("customer_id") or kwargs.get("customer"))
        if kwargs.get("customer_email"):
            payload["customer_email"] = str(kwargs["customer_email"])
        # Allow subscription metadata for subscription mode
        if payload["mode"] == "subscription":
            sub_meta = {"tenant_key": str(tenant_key), "plan_name": str(plan_name)}
            sub_meta.update(dict(kwargs.get("subscription_metadata") or {}))
            payload["subscription_data"] = dict(kwargs.get("subscription_data") or {})
            payload["subscription_data"].setdefault("metadata", {}).update(sub_meta)
        extra = kwargs.get("stripe_params")
        if isinstance(extra, dict):
            payload.update(extra)
        session = stripe.checkout.Session.create(**payload)
        out = self._to_plain_dict(session)
        out.setdefault("tenant_key", str(tenant_key))
        out.setdefault("plan_name", str(plan_name))
        out["adapter"] = self.name
        return out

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

    Additive: returns `normalized_event` with a stable internal shape for future
    entitlement sync (common Stripe events mapped).
    """
    if isinstance(event, (bytes, bytearray, str)):
        parsed = _json_loads_maybe(event)
        if isinstance(parsed, dict):
            event_dict = parsed
        else:
            raise TypeError("event must be a dict or JSON object")
    elif isinstance(event, dict):
        event_dict = dict(event)
    else:
        # Accept Stripe-like objects with to_dict() for normalization robustness
        coerced = _coerce_event_dict(event)
        if coerced and coerced.get("type") == "unknown" and not isinstance(event, dict):
            raise TypeError("event must be a dict")
        event_dict = coerced

    ad = adapter or get_billing_adapter()
    normalized = normalize_webhook_event(event_dict)
    eid = str(normalized.get("event_id") or _event_id(event_dict))
    etype = str(normalized.get("event_type") or event_dict.get("type") or event_dict.get("event_type") or "")
    payload_json = _json_dumps(event_dict)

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
                "normalized_event": normalized,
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
        "normalized_event": normalized,
    }
