"""Paymob (Accept) integration client and configuration scaffold.

This module is intentionally a thin, additive client. It does not wire routes
or change existing payment behaviour. Network calls use the standard library so
there is no new hard dependency; ``requests`` is not required.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

# -- Environment variable names ----------------------------------------------
PAYMOB_API_KEY_ENV = "PAYMOB_API_KEY"
PAYMOB_SECRET_KEY_ENV = "PAYMOB_SECRET_KEY"
PAYMOB_PUBLIC_KEY_ENV = "PAYMOB_PUBLIC_KEY"
PAYMOB_HMAC_SECRET_ENV = "PAYMOB_HMAC_SECRET"
PAYMOB_BASE_URL_ENV = "PAYMOB_BASE_URL"
PAYMOB_REGION_ENV = "PAYMOB_REGION"
PAYMOB_PAYOUT_ENABLED_ENV = "PAYMOB_PAYOUT_ENABLED"
PAYMOB_MOTO_INTEGRATION_ID_ENV = "PAYMOB_MOTO_INTEGRATION_ID"
PAYMOB_PAYOUT_BASE_URL_ENV = "PAYMOB_PAYOUT_BASE_URL"

API_KEY_ENV = PAYMOB_API_KEY_ENV
SECRET_KEY_ENV = PAYMOB_SECRET_KEY_ENV
PUBLIC_KEY_ENV = PAYMOB_PUBLIC_KEY_ENV
HMAC_SECRET_ENV = PAYMOB_HMAC_SECRET_ENV
BASE_URL_ENV = PAYMOB_BASE_URL_ENV
REGION_ENV = PAYMOB_REGION_ENV
PAYOUT_ENABLED_ENV = PAYMOB_PAYOUT_ENABLED_ENV
MOTO_INTEGRATION_ID_ENV = PAYMOB_MOTO_INTEGRATION_ID_ENV
PAYOUT_BASE_URL_ENV = PAYMOB_PAYOUT_BASE_URL_ENV

DEFAULT_BASE_URL = "https://accept.paymob.com"
DEFAULT_PAYOUT_BASE_URL = "https://payouts.paymobsolutions.com"
DEFAULT_REGION = "egypt"

TRANSACTION_HMAC_FIELDS = [
    "amount_cents",
    "created_at",
    "currency",
    "error_occured",
    "has_parent_transaction",
    "id",
    "integration_id",
    "is_3d_secure",
    "is_auth",
    "is_capture",
    "is_refunded",
    "is_standalone_payment",
    "is_voided",
    "order.id",
    "owner",
    "pending",
    "source_data.pan",
    "source_data.sub_type",
    "source_data.type",
    "success",
]

TOKEN_HMAC_FIELDS = [
    "card_subtype",
    "created_at",
    "email",
    "id",
    "masked_pan",
    "merchant_id",
    "order_id",
    "token",
]

HMAC_FIELDS = {
    "TRANSACTION": TRANSACTION_HMAC_FIELDS,
    "TOKEN": TOKEN_HMAC_FIELDS,
}


class PaymobError(Exception):
    """Raised for Paymob configuration or HTTP errors."""


def _env(name, default=""):
    raw = os.environ.get(name)
    if raw is None:
        return default
    val = str(raw).strip()
    return val if val != "" else default


def _parse_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(default)
    v = str(value).strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off", ""}:
        return False
    return bool(default)


def _coerce_payload(payload):
    if isinstance(payload, (bytes, bytearray)):
        try:
            return json.loads(payload.decode("utf-8"))
        except Exception:
            try:
                return json.loads(bytes(payload).decode("utf-8"))
            except Exception:
                return {}
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except Exception:
            return {}
    return payload


def _dig(obj, path):
    if not isinstance(obj, dict):
        return None
    if path == "order.id":
        if isinstance(obj.get("order"), dict):
            return obj["order"].get("id")
        if "order" in obj and not isinstance(obj.get("order"), dict):
            return obj.get("order")
        if "order_id" in obj:
            return obj.get("order_id")
    if path in obj:
        return obj.get(path)
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _value(obj, path):
    v = _dig(obj, path)
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return ""
    return str(v)


def _base_url(base_url=None):
    if base_url is not None and str(base_url).strip() != "":
        raw = str(base_url).strip()
    else:
        raw = _env(PAYMOB_BASE_URL_ENV, DEFAULT_BASE_URL)
    return raw.rstrip("/")


def _payout_base_url(base_url=None):
    if base_url is not None and str(base_url).strip() != "":
        raw = str(base_url).strip()
    else:
        raw = _env(PAYMOB_PAYOUT_BASE_URL_ENV, DEFAULT_PAYOUT_BASE_URL)
    return raw.rstrip("/")


def _api_key(api_key=None):
    if api_key is not None and str(api_key).strip() != "":
        return str(api_key).strip()
    return _env(PAYMOB_API_KEY_ENV)


def _secret_key(secret_key=None):
    if secret_key is not None and str(secret_key).strip() != "":
        return str(secret_key).strip()
    return _env(PAYMOB_SECRET_KEY_ENV)


def _hmac_secret(secret=None):
    if secret is not None and str(secret).strip() != "":
        return str(secret).strip()
    return _env(PAYMOB_HMAC_SECRET_ENV)


def _request_json(method, path, *, json_body=None, headers=None, base_url=None, timeout=30):
    url = _base_url(base_url) + (path if path.startswith("/") else "/" + path)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise PaymobError("Invalid Paymob base URL: %r" % url)

    data = None
    if json_body is not None:
        try:
            data = json.dumps(json_body).encode("utf-8")
        except Exception as e:
            raise PaymobError("Failed to encode request body: %s" % e) from e

    req_headers = {"Accept": "application/json"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})

    req = urllib.request.Request(url, data=data, headers=req_headers, method=str(method).upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        raise PaymobError("Paymob HTTP %s: %s" % (e.code, body)) from e
    except urllib.error.URLError as e:
        raise PaymobError("Paymob request failed: %s" % e) from e
    except Exception as e:
        raise PaymobError("Paymob request failed: %s" % e) from e

    text = raw.decode("utf-8", errors="replace").strip() if raw else ""
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise PaymobError("Invalid JSON response from Paymob: %s" % e) from e


@dataclass
class PaymobConfig:
    api_key = None
    secret_key = None
    public_key = None
    hmac_secret = None
    base_url = None
    region = None
    payout_enabled = None
    moto_integration_id = None

    def __init__(
        self,
        api_key=None,
        secret_key=None,
        public_key=None,
        hmac_secret=None,
        base_url=None,
        region=None,
        payout_enabled=None,
        moto_integration_id=None,
    ):
        self.api_key = api_key
        self.secret_key = secret_key
        self.public_key = public_key
        self.hmac_secret = hmac_secret
        self.base_url = base_url
        self.region = region
        self.payout_enabled = payout_enabled
        self.moto_integration_id = moto_integration_id
        self._normalize()

    def _normalize(self):
        if self.api_key is None:
            self.api_key = _env(PAYMOB_API_KEY_ENV)
        if self.secret_key is None:
            self.secret_key = _env(PAYMOB_SECRET_KEY_ENV)
        if self.public_key is None:
            self.public_key = _env(PAYMOB_PUBLIC_KEY_ENV)
        if self.hmac_secret is None:
            self.hmac_secret = _env(PAYMOB_HMAC_SECRET_ENV)
        if self.base_url is None or str(self.base_url).strip() == "":
            self.base_url = _env(PAYMOB_BASE_URL_ENV, DEFAULT_BASE_URL)
        self.base_url = str(self.base_url).strip().rstrip("/") or DEFAULT_BASE_URL
        if self.region is None or str(self.region).strip() == "":
            self.region = _env(PAYMOB_REGION_ENV, DEFAULT_REGION)
        self.region = str(self.region).strip() or DEFAULT_REGION
        if self.payout_enabled is None:
            self.payout_enabled = _env(PAYMOB_PAYOUT_ENABLED_ENV, "")
        self.payout_enabled = _parse_bool(self.payout_enabled, False)
        if self.moto_integration_id is None:
            self.moto_integration_id = _env(PAYMOB_MOTO_INTEGRATION_ID_ENV)

    @classmethod
    def from_env(cls, env=None):
        if isinstance(env, dict):
            saved = {}
            for k, v in env.items():
                saved[k] = os.environ.get(k)
                os.environ[str(k)] = str(v)
            try:
                return cls()
            finally:
                for k in env:
                    if saved[k] is None:
                        os.environ.pop(str(k), None)
                    else:
                        os.environ[str(k)] = saved[k]
        return cls()

    def is_configured(self):
        return bool(self.api_key or self.secret_key or self.public_key)

    def to_dict(self):
        return {
            "api_key": self.api_key,
            "secret_key": self.secret_key,
            "public_key": self.public_key,
            "hmac_secret": self.hmac_secret,
            "base_url": self.base_url,
            "region": self.region,
            "payout_enabled": self.payout_enabled,
            "moto_integration_id": self.moto_integration_id,
        }


PaymobSettings = PaymobConfig


def get_config(env=None):
    if isinstance(env, dict):
        return PaymobConfig.from_env(env)
    return PaymobConfig()


def load_config(env=None):
    if isinstance(env, dict):
        return PaymobConfig.from_env(env)
    return PaymobConfig()


def get_paymob_config(env=None):
    if isinstance(env, dict):
        return PaymobConfig.from_env(env)
    return PaymobConfig()


def get_auth_token(*, api_key=None, base_url=None, timeout=30):
    key = _api_key(api_key)
    if not key:
        raise PaymobError("PAYMOB_API_KEY is not configured")
    resp = _request_json(
        "POST",
        "/api/auth/tokens",
        json_body={"api_key": key},
        base_url=base_url,
        timeout=timeout,
    )
    token = None
    if isinstance(resp, dict):
        for field in ("token", "access_token", "auth_token"):
            if resp.get(field):
                token = resp.get(field)
                break
    if not token:
        raise PaymobError("Paymob auth token response did not include a token")
    return str(token)


def _default_billing_data():
    return {
        "apartment": "NA",
        "floor": "NA",
        "first_name": "Customer",
        "last_name": "Customer",
        "street": "NA",
        "building": "NA",
        "phone_number": "NA",
        "shipping_method": "NA",
        "postal_code": "NA",
        "city": "NA",
        "country": "NA",
        "state": "NA",
        "email": "customer@example.com",
    }


def _first_integration(integration_id):
    if isinstance(integration_id, (list, tuple)):
        for item in integration_id:
            if item not in (None, ""):
                return item
        return None
    return integration_id


def create_payment_key(payload, *, auth_token=None, base_url=None, timeout=30):
    body = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    token = auth_token
    if token is not None:
        body.setdefault("auth_token", token)
    return _request_json(
        "POST",
        "/api/acceptance/payment_keys",
        json_body=body,
        base_url=base_url,
        timeout=timeout,
    )


def create_payment_intention(
    amount_cents,
    currency="EGP",
    metadata=None,
    integration_id=None,
    *,
    tenant_metadata=None,
    tenant=None,
    public_key=None,
    secret_key=None,
    api_key=None,
    auth_token=None,
    base_url=None,
    timeout=30,
    items=None,
    billing_data=None,
    payment_methods=None,
    extras=None,
    special_reference=None,
    **kwargs,
):
    # Backwards-compatible payload handling.
    if isinstance(amount_cents, dict):
        payload = dict(amount_cents)
        amount_cents = payload.get("amount_cents", payload.get("amount", 0))
        currency = payload.get("currency", currency)
        metadata = payload.get("metadata", payload.get("tenant_metadata", payload.get("tenant", metadata)))
        integration_id = payload.get(
            "integration_id",
            payload.get("integration", payload.get("payment_methods", integration_id)),
        )
        if auth_token is None:
            auth_token = payload.get("auth_token")
        if secret_key is None:
            secret_key = payload.get("secret_key")
        if api_key is None:
            api_key = payload.get("api_key")
        if base_url is None:
            base_url = payload.get("base_url")
        if items is None:
            items = payload.get("items")
        if billing_data is None:
            billing_data = payload.get("billing_data")
        if extras is None:
            extras = payload.get("extras")
        if special_reference is None:
            special_reference = payload.get("special_reference", payload.get("merchant_order_id"))
        if payment_methods is None:
            payment_methods = payload.get("payment_methods")
        if integration_id is None and payment_methods is not None:
            integration_id = payment_methods
        if metadata is None:
            metadata = payload.get("metadata", payload.get("extras"))

    if tenant_metadata is not None:
        metadata = tenant_metadata
    if tenant is not None and metadata is None:
        metadata = {"tenant_id": tenant}
    if metadata is None:
        metadata = kwargs.get("metadata", kwargs.get("tenant_metadata"))

    integration = _first_integration(integration_id if integration_id is not None else payment_methods)
    if integration is None and payment_methods is not None:
        integration = _first_integration(payment_methods)

    amt = int(amount_cents or 0)
    if billing_data is None:
        billing_data = _default_billing_data()
    if items is None:
        items = []

    # Auth token for the legacy order/payment-key flow.
    token = auth_token
    if token is None:
        token = get_auth_token(api_key=api_key, base_url=base_url, timeout=timeout)

    order_body = {
        "auth_token": token,
        "delivery_needed": False,
        "amount_cents": amt,
        "currency": currency,
        "items": items,
    }
    if metadata is not None:
        order_body["metadata"] = metadata
    if extras is not None:
        order_body.setdefault("extras", extras)
    if special_reference is not None:
        order_body["merchant_order_id"] = special_reference
    elif metadata is not None:
        try:
            order_body["merchant_order_id"] = json.dumps(metadata, sort_keys=True, default=str)
        except Exception:
            order_body["merchant_order_id"] = str(metadata)

    order_resp = create_order(order_body, auth_token=token, base_url=base_url, timeout=timeout)
    order_id = None
    if isinstance(order_resp, dict):
        order_id = order_resp.get("id") or order_resp.get("order_id") or order_resp.get("orderId")
    if order_id is None:
        raise PaymobError("Paymob order response did not include an order id")

    payment_key_body = {
        "auth_token": token,
        "amount_cents": amt,
        "currency": currency,
        "order_id": order_id,
        "billing_data": billing_data,
        "integration_id": integration,
        "expiration": 3600,
    }
    if metadata is not None:
        payment_key_body["metadata"] = metadata
    if extras is not None:
        payment_key_body.setdefault("extras", extras)
    if special_reference is not None:
        payment_key_body["special_reference"] = special_reference

    pk_resp = create_payment_key(payment_key_body, auth_token=token, base_url=base_url, timeout=timeout)
    payment_key = None
    if isinstance(pk_resp, dict):
        for field in ("token", "payment_key", "access_token", "key"):
            if pk_resp.get(field):
                payment_key = pk_resp.get(field)
                break
        if payment_key is None:
            pks = pk_resp.get("payment_keys")
            if isinstance(pks, list) and pks:
                first = pks[0] if isinstance(pks[0], dict) else {}
                payment_key = first.get("token") or first.get("key") or first.get("payment_key")
    if not payment_key:
        raise PaymobError("Paymob payment key response did not include a token")

    base = _base_url(base_url)
    return "%s/api/acceptance/iframes/%s?payment_token=%s" % (base, integration, payment_key)


def create_order(payload, *, auth_token=None, base_url=None, timeout=30):
    body = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    token = auth_token
    if token is not None:
        body.setdefault("auth_token", token)
    return _request_json(
        "POST",
        "/api/ecommerce/orders",
        json_body=body,
        base_url=base_url,
        timeout=timeout,
    )


create_payment_order = create_order


def create_subscription_plan(payload, *, auth_token=None, api_key=None, base_url=None, timeout=30, **kwargs):
    body = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    token = auth_token
    if token is None:
        token = get_auth_token(api_key=api_key, base_url=base_url, timeout=timeout)
    headers = {"Authorization": "Bearer %s" % token}
    # Allow common kwargs to be merged.
    for k, v in kwargs.items():
        body.setdefault(k, v)
    return _request_json(
        "POST",
        "/api/acceptance/subscription-plans",
        json_body=body,
        headers=headers,
        base_url=base_url,
        timeout=timeout,
    )


def enroll_subscription(payload, *, secret_key=None, public_key=None, base_url=None, timeout=30, **kwargs):
    sk = _secret_key(secret_key)
    headers = {}
    if sk:
        headers["Authorization"] = "Token %s" % sk
    body = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    for k, v in kwargs.items():
        body.setdefault(k, v)
    resp = _request_json(
        "POST",
        "/v1/intention/",
        json_body=body,
        headers=headers or None,
        base_url=base_url,
        timeout=timeout,
    )
    if isinstance(resp, dict) and public_key and resp.get("client_secret"):
        base = _base_url(base_url)
        return "%s/unifiedcheckout/?publicKey=%s&clientSecret=%s" % (
            base,
            public_key,
            resp.get("client_secret"),
        )
    return resp


def create_payout(destination=None, amount=None, *, payload=None, base_url=None, payout_base_url=None, timeout=30, auth_token=None, access_token=None, api_key=None, secret_key=None, issuer=None, **kwargs):
    # Backwards-compatible payload handling.
    if payload is None and isinstance(destination, dict) and amount is None:
        payload = destination
        destination = None

    body = {}
    if isinstance(payload, dict):
        body.update(payload)
    if isinstance(destination, dict):
        body.setdefault("destination", destination)
        for k, v in destination.items():
            body.setdefault(k, v)
    elif destination is not None:
        body.setdefault("destination", destination)

    if amount is not None:
        body.setdefault("amount", amount)
        if "amount_cents" not in body:
            try:
                f = float(amount)
                body["amount_cents"] = int(round(f * 100)) if not float(f).is_integer() else int(f)
            except (TypeError, ValueError):
                body["amount_cents"] = amount

    for k, v in kwargs.items():
        body.setdefault(k, v)
    if issuer is not None:
        body.setdefault("issuer", issuer)

    if payout_base_url is not None:
        base = _payout_base_url(payout_base_url)
    elif base_url is not None:
        base = _payout_base_url(base_url)
    else:
        base = _payout_base_url(None)

    headers = {}
    token = auth_token or access_token
    if token is None:
        sk = _secret_key(secret_key)
        if sk:
            token = sk
        elif api_key:
            token = api_key
    if token:
        headers["Authorization"] = "Bearer %s" % token

    return _request_json(
        "POST",
        "/api/secure/disburse/",
        json_body=body,
        headers=headers or None,
        base_url=base,
        timeout=timeout,
    )


def get_budget():
    raise NotImplementedError(
        "Paymob get_budget is a scaffold stub; "
        "wire the exact Paymob endpoint before use."
    )


def verify_webhook_hmac(payload, received_hmac, *, secret=None, hmac_secret=None):
    sec = _hmac_secret(secret if secret is not None else hmac_secret)
    if not sec:
        return False
    received = str(received_hmac or "").strip()
    if not received:
        return False

    data = _coerce_payload(payload)
    if not isinstance(data, dict):
        return False

    if "trigger_type" in data and isinstance(data.get("subscription_data"), dict):
        signed = "%sfor%s" % (data.get("trigger_type"), data["subscription_data"].get("id"))
        expected = hmac.new(sec.encode("utf-8"), signed.encode("utf-8"), hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, received.lower())

    obj = data.get("obj")
    cb_type = data.get("type")
    if not isinstance(obj, dict):
        obj = data
        cb_type = cb_type or ("TOKEN" if ("masked_pan" in data or "card_subtype" in data) else "TRANSACTION")

    fields = HMAC_FIELDS.get(str(cb_type).upper()) if cb_type else None
    if not fields:
        if "amount_cents" in obj or "currency" in obj:
            fields = TRANSACTION_HMAC_FIELDS
        elif "masked_pan" in obj or "card_subtype" in obj:
            fields = TOKEN_HMAC_FIELDS
        else:
            return False
    if not obj:
        return False

    signed = "".join(_value(obj, f) for f in fields)
    expected = hmac.new(sec.encode("utf-8"), signed.encode("utf-8"), hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, received.lower())
