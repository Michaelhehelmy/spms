"""Canonical application action/command layer.

Web, CLI, assistant, and MCP adapters call :func:`execute_action`.  This module
owns transport-independent input normalization and delegates every state change
to the existing ``app_core.services`` transaction boundary.  Domain invariants
remain enforced again by the service inside its transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from contextvars import ContextVar
import math
from typing import Any, Callable, Mapping

from . import services

_SERVICE_PROVIDER: ContextVar[Any] = ContextVar("spms_service_provider", default=None)


def _service_provider() -> Any:
    """Return explicitly injected services, or the shared services facade."""
    provider = _SERVICE_PROVIDER.get()
    return services if provider is None else provider


# ---------------------------------------------------------------------------
# Canonical proof kinds (from app_core.action_registry canonical specs).
# Proofs are read ONLY from trusted ActionContext; never from raw model input.
# ---------------------------------------------------------------------------

PROOF_UI_CONFIRMATION = "ui_confirmation"
PROOF_PAYMENT_CONFIRMATION = "payment_confirmation"
PROOF_SESSION_OR_AUTH_CONTEXT = "session_or_auth_context"
PROOF_SERVICE_PASSWORD = "service_password"
PROOF_UNLOCK = "unlock"

# Trusted proof-key aliases per canonical proof kind.
_PROOF_ALIASES: dict[str, tuple[str, ...]] = {
    PROOF_UI_CONFIRMATION: ("ui_confirmation", "ui_confirmed", "confirmed", "approved", "ack", "acknowledged"),
    PROOF_PAYMENT_CONFIRMATION: (
        "payment_confirmation",
        "payment_confirmed",
        "payment_confirmation_received",
        "payment_proof",
    ),
    PROOF_SESSION_OR_AUTH_CONTEXT: (
        "session_or_auth_context",
        "session_or_auth",
        "authenticated",
        "session_valid",
        "auth_context",
    ),
    PROOF_SERVICE_PASSWORD: ("service_password", "password", "proof_password", "service_password_proof"),
    PROOF_UNLOCK: ("unlock", "unlocked", "unlock_proof", "proof_password"),
}

# Actors that are not an authenticated identity; never satisfy auth proofs.
_ANONYMOUS_ACTORS = frozenset({"", "anonymous", "unknown", "none", "null", "model", "llm", "agent", "unauthenticated"})


class ActionError(ValueError):
    """A canonical action rejected invalid input or execution."""

    def __init__(self, message: str, *, code: str = "invalid_input", details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class ActionContext:
    source: str = "app"
    actor: str = "manager"
    actor_user_id: int | None = None
    actor_role: str = ""
    tenant_id: str = "local-default"
    session_id: str = ""
    unlocked: bool = False
    confirmed: bool = False
    proofs: Mapping[str, Any] = field(default_factory=dict)
    permissions: frozenset[str] | None = None
    demo_mode: bool = False
    request_id: str = ""
    idempotency_key: str = ""
    enforce_confirmation: bool = False
    enforce_unlock: bool = False
    enforce_permissions: bool = False


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    status: str
    action: str
    data: Any = None
    effects: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    error: ActionError | None = None
    verification: Mapping[str, Any] | None = None
    idempotency_key: str = ""

    @property
    def result(self) -> Any:
        """Compatibility alias used by assistant callers."""
        return self.data

    def unwrap(self) -> Any:
        if not self.ok:
            assert self.error is not None
            raise self.error
        return self.data


@dataclass(frozen=True)
class ActionSpec:
    name: str
    handler: Callable[[Mapping[str, Any], ActionContext], Any]
    read_only: bool = False
    permission: str = ""
    requires_confirmation: bool = False
    requires_unlock: bool = False
    proofs: tuple[str, ...] = ()
    tier: str = "read"
    sensitive: bool = False


def _get(raw: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return default


def _keys(action: str, name: str, *extra: str) -> tuple[str, ...]:
    """Canonical source key list for an input, sourced from the unified registry."""
    from . import action_registry as _ar

    keys = list(_ar.source_keys(action, name))
    for k in extra:
        if k not in keys:
            keys.append(k)
    return tuple(keys)


def _default(action: str, name: str, fallback: Any = None) -> Any:
    """Canonical default for an input, sourced from the unified registry."""
    from . import action_registry as _ar

    return _ar.input_default(action, name, fallback)


def _validation(action: str, name: str) -> Mapping[str, Any]:
    """Canonical validation metadata for an input, sourced from the unified registry."""
    from . import action_registry as _ar

    return _ar.input_validation(action, name)


def _minimum(action: str, name: str, default: float) -> float:
    try:
        return float(_validation(action, name).get("minimum", default))
    except (TypeError, ValueError):
        return default


def _text(value: Any, *, field_name: str, required: bool = False, default: str = "") -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    if required and not value:
        raise ActionError(f"{field_name} is required")
    return value or default


def _int(value: Any, *, field_name: str, required: bool = False, default: int | None = None) -> int | None:
    if value is None or value == "":
        if required:
            raise ActionError(f"{field_name} is required")
        return default
    if isinstance(value, bool):
        raise ActionError(f"{field_name} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ActionError(f"{field_name} must be an integer")
        return int(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            if required:
                raise ActionError(f"{field_name} is required")
            return default
        # Accept transport strings representing integers only; never strip junk or truncate.
        if s.startswith(("+", "-")) and len(s) > 1:
            digits = s[1:]
        else:
            digits = s
        if not digits.isdigit():
            raise ActionError(f"{field_name} must be an integer")
        return int(s)
    raise ActionError(f"{field_name} must be an integer")


def _float(value: Any, *, field_name: str, required: bool = False, default: float | None = None) -> float | None:
    if value is None or value == "":
        if required:
            raise ActionError(f"{field_name} is required")
        return default
    if isinstance(value, bool):
        raise ActionError(f"{field_name} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ActionError(f"{field_name} must be numeric") from exc
    if not math.isfinite(result):
        raise ActionError(f"{field_name} must be finite")
    return result


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    raise ActionError("boolean value expected")


def _mapping(value: Any, *, field_name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ActionError(f"{field_name} must be an object")
    return dict(value)


def _inventory_for(inv_id: int | None) -> Mapping[str, Any]:
    if inv_id is None:
        return {}
    try:
        row = services.get_inventory_item(inv_id)
        if isinstance(row, Mapping):
            return row
        if row is not None and hasattr(row, "keys"):
            return {k: row[k] for k in row.keys()}
    except Exception:
        # Service inside the transaction remains authoritative for missing/active inventory.
        return {}
    return {}


def _infer_price(inv_id: int | None) -> float | None:
    item = _inventory_for(inv_id)
    return _float(item.get("selling_price"), field_name="selling_price", default=None)


def _infer_desc(inv_id: int | None) -> str:
    item = _inventory_for(inv_id)
    return _text(item.get("item_name") or item.get("name"), field_name="desc", default="")


def _resolve_barcode(value: str) -> int | None:
    if not value:
        return None
    try:
        resolved = services.resolve_barcode(value)
        if isinstance(resolved, Mapping):
            item = resolved.get("item") or resolved.get("inventory") or resolved.get("batch")
            if isinstance(item, Mapping):
                raw_id = item.get("inventory_item_id") or item.get("item_id") or item.get("id")
                # A barcode can identify a batch; its item_id is authoritative in that case.
                if resolved.get("type") == "batch":
                    raw_id = item.get("item_id") or raw_id
                return _int(raw_id, field_name="barcode", default=None)
            return _int(
                resolved.get("inventory_item_id") or resolved.get("item_id"), field_name="barcode", default=None
            )
    except Exception:
        return None
    return None


def _reservation_id(raw: Mapping[str, Any], *, required: bool, action: str = "add_pos_item") -> int | None:
    value = _get(raw, *_keys(action, "reservation_id", "reservation_id", "rid", "res_id"), default=None)
    if value is None or value == "":
        if required:
            raise ActionError("reservation_id is required")
        return None
    return _int(value, field_name="reservation_id", required=required)


def _add_pos_item(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "add_pos_item"
    rid = _reservation_id(raw, required=False, action=action)
    inv_id = _int(
        _get(raw, *_keys(action, "item_id", "inventory_item_id", "item_id", "inv_id"), default=None),
        field_name="inventory_item_id",
        default=None,
    )
    if inv_id is None:
        inv_id = _resolve_barcode(
            _text(_get(raw, *_keys(action, "barcode", "barcode", "sku"), default=""), field_name="barcode")
        )
    quantity = _int(_get(raw, *_keys(action, "qty", "qty", "quantity"), default=None), field_name="qty", required=True)
    assert quantity is not None
    if quantity < _minimum(action, "qty", 1):
        raise ActionError("qty must be a positive integer")
    desc = _text(
        _get(raw, *_keys(action, "desc", "desc", "item_description", "description", "item_name", "name"), default=""),
        field_name="desc",
    )
    if not desc:
        desc = _infer_desc(inv_id)
    if not desc:
        raise ActionError("desc is required")
    explicit_price = _float(
        _get(raw, *_keys(action, "price", "price", "unit_price", "selling_price"), default=None),
        field_name="price",
        default=None,
    )
    price = explicit_price if explicit_price is not None else _infer_price(inv_id)
    if price is None:
        # Preserve the service's non-inventory POS ability, but app routes should
        # explicitly send 0 for intentionally free custom lines.
        raise ActionError("price is required when inventory selling_price cannot be inferred")
    if price < _minimum(action, "price", 0):
        raise ActionError("price cannot be negative")
    batch_id = _int(
        _get(raw, *_keys(action, "batch_id", "batch_id"), default=None), field_name="batch_id", default=None
    )
    lot_code = (
        _text(_get(raw, *_keys(action, "lot_code", "lot_code"), default=""), field_name="lot_code", default="") or None
    )
    activity_id = _int(
        _get(raw, *_keys(action, "activity_id", "activity_id"), default=None), field_name="activity_id", default=None
    )
    kwargs: dict[str, Any] = {"inv_id": inv_id, "batch_id": batch_id, "lot_code": lot_code}
    if activity_id is not None:
        kwargs["activity_id"] = activity_id
    result = services.add_pos_item(rid, desc, quantity, price, **kwargs)
    effects: dict[str, Any] = {"reservation_id": rid, "inventory_item_id": inv_id}
    if batch_id is not None:
        effects["batch_id"] = batch_id
    if isinstance(result, Mapping):
        if result.get("pos_id") is not None:
            effects["pos_id"] = result.get("pos_id")
        if result.get("pos_ids") is not None:
            effects["pos_ids"] = result.get("pos_ids")
    return {"result": result, "effects": effects}


def _walkin_keys(name: str, *extra: str) -> tuple[str, ...]:
    """Generated nested source keys for `complete_walkin_sale.items[]`."""
    keys: list[str] = [name]
    from . import action_registry as _ar

    items = _ar.input_spec("complete_walkin_sale", "items")
    for nested in items.nested if items else ():
        if nested.name != name:
            continue
        if nested.command_key:
            keys.append(nested.command_key)
        keys.extend(nested.aliases or ())
        break
    for key in extra:
        if key not in keys:
            keys.append(key)
    out: list[str] = []
    for key in keys:
        if key and key not in out:
            out.append(key)
    return tuple(out)


def _walkin_item(value: Any, idx: int) -> dict[str, Any]:
    raw = _mapping(value, field_name=f"items[{idx}]")
    # nested canonical schema for `items` (complete_walkin_sale)
    inv_keys = _walkin_keys("inv_id")
    qty_keys = _walkin_keys("qty")
    desc_keys = _walkin_keys("desc")
    price_keys = _walkin_keys("price")
    inv_id = _int(_get(raw, *inv_keys, default=None), field_name=f"items[{idx}].inv_id", default=None)
    if inv_id is None:
        inv_id = _resolve_barcode(_text(_get(raw, *_walkin_keys("barcode"), default=""), field_name="barcode"))
    quantity = _int(_get(raw, *qty_keys, default=None), field_name=f"items[{idx}].qty", required=True)
    assert quantity is not None
    if quantity <= 0:
        raise ActionError(f"items[{idx}].qty must be a positive integer")
    desc = _text(_get(raw, *desc_keys, default=""), field_name=f"items[{idx}].desc")
    if not desc:
        desc = _infer_desc(inv_id)
    if not desc:
        raise ActionError(f"items[{idx}].desc is required")
    explicit_price = _float(_get(raw, *price_keys, default=None), field_name=f"items[{idx}].price", default=None)
    price = explicit_price if explicit_price is not None else _infer_price(inv_id)
    if price is None:
        raise ActionError(f"items[{idx}].price is required when inventory selling_price cannot be inferred")
    if price < 0:
        raise ActionError(f"items[{idx}].price cannot be negative")
    return {
        "desc": desc,
        "qty": quantity,
        "price": price,
        "inv_id": inv_id,
        "batch_id": _int(
            _get(raw, *_walkin_keys("batch_id"), default=None), field_name=f"items[{idx}].batch_id", default=None
        ),
        "lot_code": _text(
            _get(raw, *_walkin_keys("lot_code"), default=""), field_name=f"items[{idx}].lot_code", default=""
        )
        or None,
    }


def _complete_walkin_sale(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    items_in = raw.get("items")
    if not isinstance(items_in, list) or not items_in:
        raise ActionError("items must be a non-empty list")
    payload = [_walkin_item(item, idx) for idx, item in enumerate(items_in)]
    method = _text(
        _get(raw, *_keys("complete_walkin_sale", "method", "method", "payment_method"), default=""),
        field_name="method",
        required=True,
    )
    notes = _text(raw.get("notes"), field_name="notes")
    payment_type = _text(
        raw.get("payment_type"),
        field_name="payment_type",
        default=_default("complete_walkin_sale", "payment_type", "Payment"),
    ) or _default("complete_walkin_sale", "payment_type", "Payment")
    result = services.complete_walkin_sale(payload, method, notes=notes, payment_type=payment_type)
    effects: dict[str, Any] = {}
    if isinstance(result, Mapping):
        if result.get("payment_id") is not None:
            effects["payment_id"] = result.get("payment_id")
        if result.get("pos_ids") is not None:
            effects["pos_ids"] = result.get("pos_ids")
    return {"result": result, "effects": effects}


def _record_payment(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "record_payment"
    rid = _reservation_id(raw, required=False, action=action)
    amount = _float(raw.get("amount"), field_name="amount", required=True)
    assert amount is not None
    if amount <= _validation(action, "amount").get("exclusive_minimum", 0):
        raise ActionError("amount must be positive")
    method = _text(
        _get(raw, *_keys(action, "method", "method", "payment_method"), default=""), field_name="method", required=True
    )
    notes = _text(raw.get("notes"), field_name="notes")
    payment_type = _text(
        raw.get("payment_type"), field_name="payment_type", default=_default(action, "payment_type", "Payment")
    ) or _default(action, "payment_type", "Payment")
    reference = _text(raw.get("reference"), field_name="reference")
    allocation_json = _get(
        raw, *_keys(action, "allocation_json", "allocation_json"), default=_default(action, "allocation_json", "{}")
    )
    shift_id = _int(raw.get("shift_id"), field_name="shift_id", default=None)
    idempotency_key = _text(
        _get(raw, *_keys(action, "idempotency_key", "idempotency_key"), default=ctx.idempotency_key),
        field_name="idempotency_key",
    )
    payment_result = services.record_payment(
        rid,
        amount,
        method,
        notes=notes,
        payment_type=payment_type,
        idempotency_key=idempotency_key,
        reference=reference,
        allocation_json=allocation_json,
        shift_id=shift_id,
    )
    pid = payment_result
    if isinstance(payment_result, Mapping):
        pid = payment_result.get("payment_id", payment_result.get("id", payment_result))
    effects: dict[str, Any] = {"reservation_id": rid, "payment_id": pid}
    return {"result": pid, "effects": effects}


def _book_activity(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "book_activity"
    rid = _int(
        _get(raw, *_keys(action, "reservation_id", "reservation_id"), default=None),
        field_name="reservation_id",
        required=True,
    )
    aid = _int(
        _get(raw, *_keys(action, "activity_id", "activity_id", "id"), default=None),
        field_name="activity_id",
        required=True,
    )
    quantity = _int(
        _get(raw, *_keys(action, "quantity", "quantity", "qty"), default=_default(action, "quantity", 1)),
        field_name="quantity",
        required=True,
        default=_default(action, "quantity", 1),
    )
    assert rid is not None and aid is not None and quantity is not None
    if quantity < _minimum(action, "quantity", 1):
        raise ActionError("quantity must be a positive integer")
    scheduled_at = raw.get("scheduled_at")
    if scheduled_at is not None and not isinstance(scheduled_at, str):
        scheduled_at = str(scheduled_at)
    notes = _text(raw.get("notes"), field_name="notes")
    result = services.book_activity(rid, aid, quantity=quantity, scheduled_at=scheduled_at, notes=notes)
    effects: dict[str, Any] = {"reservation_id": rid, "activity_id": aid}
    if isinstance(result, Mapping):
        if result.get("pos_id") is not None:
            effects["pos_id"] = result.get("pos_id")
        if result.get("pos_ids") is not None:
            effects["pos_ids"] = result.get("pos_ids")
    return {"result": result, "effects": effects}


def _create_reservation(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "create_reservation"
    guest_id = _int(
        _get(raw, *_keys(action, "guest_id", "guest_id"), default=None), field_name="guest_id", default=None
    )
    guest_name = _text(
        _get(raw, *_keys(action, "guest_name", "guest_name", "name"), default=""), field_name="guest_name"
    )
    if not guest_name and guest_id is not None:
        guest = services.get_guest_by_id(guest_id) or {}
        guest_name = _text(guest.get("name") or guest.get("canonical_name"), field_name="guest_name")
    if not guest_name and not guest_id:
        raise ActionError("guest_name or guest_id is required")

    room_id = _int(_get(raw, *_keys(action, "room_id", "room_id"), default=None), field_name="room_id", default=None)
    room: Mapping[str, Any] = {}
    if room_id is None:
        room_number = _text(
            _get(raw, *_keys(action, "room_number", "room_number", "room"), default=""), field_name="room_number"
        )
        if room_number:
            for candidate in services.get_all_rooms() or []:
                if str(candidate.get("room_number", "")).strip() == room_number:
                    room = candidate
                    room_id = _int(candidate.get("id"), field_name="room_id", default=None)
                    break
    if room_id is None:
        raise ActionError("room_id or room_number is required")
    if not room:
        try:
            room = services.get_room(room_id) or {}
        except Exception:
            room = {}
    # Service still performs authoritative room-type/existence checks inside transaction.
    rate = _float(
        _get(raw, *_keys(action, "rate", "rate", "agreed_nightly_rate", "nightly_rate"), default=None),
        field_name="rate",
        default=None,
    )
    if rate is None:
        rate = _float(room.get("base_price"), field_name="base_price", default=None)
    if rate is None:
        raise ActionError("rate is required when room base_price cannot be inferred")
    if rate < _minimum(action, "rate", 0):
        raise ActionError("rate cannot be negative")
    check_in = _text(
        _get(raw, *_keys(action, "check_in", "check_in", "check_in_date"), default=""),
        field_name="check_in",
        required=True,
    )
    check_out = _text(
        _get(raw, *_keys(action, "check_out", "check_out", "check_out_date"), default=""),
        field_name="check_out",
        required=True,
    )
    deposit = (
        _float(
            _get(raw, *_keys(action, "deposit", "deposit", "deposit_amount"), default=_default(action, "deposit", 0.0)),
            field_name="deposit",
            default=_default(action, "deposit", 0.0),
        )
        or 0.0
    )
    if deposit < _minimum(action, "deposit", 0):
        raise ActionError("deposit cannot be negative")
    source = _text(
        _get(raw, *_keys(action, "source", "source"), default=None),
        field_name="source",
        default=_default(action, "source", "Direct"),
    ) or _default(action, "source", "Direct")
    rate_plan_id = _int(
        _get(raw, *_keys(action, "rate_plan_id", "rate_plan_id", "plan_id"), default=None),
        field_name="rate_plan_id",
        default=None,
    )
    source_detail = _text(raw.get("source_detail"), field_name="source_detail")
    market_segment = _text(raw.get("market_segment"), field_name="market_segment")
    booking_notes = _text(raw.get("booking_notes"), field_name="booking_notes")
    notes = _text(raw.get("notes"), field_name="notes", default=booking_notes) or booking_notes
    rid = services.create_reservation(
        guest_name=guest_name,
        source=source,
        room_id=room_id,
        rate_plan_id=rate_plan_id,
        agreed_nightly_rate=rate,
        ci=check_in,
        co=check_out,
        deposit_amount=deposit,
        guest_id=guest_id,
        source_detail=source_detail,
        market_segment=market_segment,
        booking_notes=booking_notes,
        notes=notes,
    )
    effects: dict[str, Any] = {"reservation_id": rid, "room_id": room_id}
    if guest_id is not None:
        effects["guest_id"] = guest_id
    return {"result": rid, "effects": effects}


def _order_items(raw: Mapping[str, Any], *, action: str) -> list[dict[str, Any]]:
    """Strictly validate canonical order lines ({product_id, quantity})."""
    items_in = _get(raw, *_keys(action, "items", "items"), default=None)
    if not isinstance(items_in, (list, tuple)) or not items_in:
        raise ActionError("items must be a non-empty list")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items_in):
        data = _mapping(item, field_name=f"items[{idx}]")
        product_id = _int(
            _get(data, "product_id", "item_id", "inv_id", "inventory_item_id"),
            field_name=f"items[{idx}].product_id",
            required=True,
        )
        quantity = _int(_get(data, "quantity", "qty"), field_name=f"items[{idx}].quantity", required=True)
        assert product_id is not None and quantity is not None
        if quantity < 1:
            raise ActionError(f"items[{idx}].quantity must be a positive integer")
        line: dict[str, Any] = {"product_id": product_id, "quantity": quantity}
        context = data.get("context")
        if context is None:
            context = data.get("dynamic_parameters")
        if context is not None:
            line["context"] = _mapping(context, field_name=f"items[{idx}].context")
        out.append(line)
    return out


def _create_order(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "create_order"
    customer_name = _text(
        _get(raw, *_keys(action, "customer_name", "name", "customer"), default=""),
        field_name="customer_name",
        required=True,
    )
    customer_email = _text(
        _get(raw, *_keys(action, "customer_email", "email"), default=""), field_name="customer_email"
    )
    customer_phone = _text(
        _get(raw, *_keys(action, "customer_phone", "phone"), default=""), field_name="customer_phone"
    )
    customer_id = _int(
        _get(raw, *_keys(action, "customer_id"), default=None), field_name="customer_id", default=None
    )
    items = _order_items(raw, action=action)
    fulfillment_types = tuple(getattr(services, "FULFILLMENT_TYPES", ()) or ())
    fulfillment_type = (
        _text(
            _get(raw, *_keys(action, "fulfillment_type", "fulfillment"), default=None),
            field_name="fulfillment_type",
            default=_default(action, "fulfillment_type", "pickup"),
        )
        or "pickup"
    ).lower()
    if fulfillment_types and fulfillment_type not in fulfillment_types:
        raise ActionError(
            f"unknown fulfillment_type '{fulfillment_type}'; expected one of {', '.join(fulfillment_types)}"
        )
    shipping_address = _text(
        _get(raw, *_keys(action, "shipping_address"), default=""), field_name="shipping_address"
    )
    billing_address = _text(_get(raw, *_keys(action, "billing_address"), default=""), field_name="billing_address")
    scheduled_at = _text(_get(raw, *_keys(action, "scheduled_at"), default=""), field_name="scheduled_at")
    check_in_date = _text(_get(raw, *_keys(action, "check_in_date"), default=""), field_name="check_in_date")
    check_out_date = _text(_get(raw, *_keys(action, "check_out_date"), default=""), field_name="check_out_date")
    notes = _text(_get(raw, *_keys(action, "notes"), default=""), field_name="notes")
    currency = _text(_get(raw, *_keys(action, "currency"), default=""), field_name="currency")
    payment_method = _text(
        _get(raw, *_keys(action, "payment_method", "method"), default=""), field_name="payment_method"
    )
    source = _text(
        _get(raw, *_keys(action, "source"), default=None),
        field_name="source",
        default=_default(action, "source", "web"),
    ) or _default(action, "source", "web")
    customer: dict[str, Any] = {"name": customer_name, "email": customer_email, "phone": customer_phone}
    if customer_id is not None:
        customer["id"] = customer_id
    order = services.create_web_order(
        customer,
        items,
        fulfillment_type=fulfillment_type,
        shipping_address=shipping_address,
        billing_address=billing_address,
        scheduled_at=scheduled_at or None,
        check_in_date=check_in_date or None,
        check_out_date=check_out_date or None,
        notes=notes,
        currency=currency,
        source=source,
        payment_method=payment_method,
    )
    order_data = order if isinstance(order, Mapping) else {}
    effects: dict[str, Any] = {
        "order_id": order_data.get("id"),
        "order_number": order_data.get("order_number"),
        "total": order_data.get("total"),
    }
    return {"result": order, "effects": effects}


def _record_order_payment(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "record_order_payment"
    order_id = _int(
        _get(raw, *_keys(action, "order_id", "order"), default=None), field_name="order_id", required=True
    )
    method = _text(
        _get(raw, *_keys(action, "method", "payment_method"), default=""), field_name="method", required=True
    )
    amount = _float(_get(raw, *_keys(action, "amount"), default=None), field_name="amount", default=None)
    if amount is not None and amount < 0:
        raise ActionError("amount cannot be negative")
    staff = _text(_get(raw, *_keys(action, "staff"), default=""), field_name="staff") or (ctx.actor or "")
    currency = _text(_get(raw, *_keys(action, "currency"), default=""), field_name="currency")
    assert order_id is not None
    order = services.set_order_payment(order_id, method, amount, staff=staff, currency=currency)
    order_data = order if isinstance(order, Mapping) else {}
    effects: dict[str, Any] = {
        "order_id": order_id,
        "order_status": order_data.get("order_status"),
        "payment_amount": order_data.get("payment_amount"),
    }
    return {"result": order, "effects": effects}


def _update_order_status(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    action = "update_order_status"
    order_id = _int(
        _get(raw, *_keys(action, "order_id", "order"), default=None), field_name="order_id", required=True
    )
    status = _text(
        _get(raw, *_keys(action, "status", "order_status", "new_status"), default=""),
        field_name="status",
        required=True,
    ).lower()
    order_statuses = tuple(getattr(services, "ORDER_STATUSES", ()) or ())
    if order_statuses and status not in order_statuses:
        raise ActionError(f"unknown order status '{status}'; expected one of {', '.join(order_statuses)}")
    note = _text(_get(raw, *_keys(action, "note", "status_note"), default=""), field_name="note")
    assert order_id is not None
    order = services.update_order_status(order_id, status, note=note)
    order_data = order if isinstance(order, Mapping) else {}
    effects: dict[str, Any] = {"order_id": order_id, "order_status": order_data.get("order_status")}
    return {"result": order, "effects": effects}


def _get_app_update_status(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import updater

    local = updater.get_local_state() or {}
    return {"result": {"app_version": local.get("app_version"), "local": local}, "effects": {}}


def _check_for_updates(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import updater

    branch = _text(raw.get("branch"), field_name="branch", default="main")
    limit = _int(raw.get("limit"), field_name="limit", default=20)
    if limit is None:
        limit = 20
    timeout = _int(raw.get("timeout"), field_name="timeout", default=12)
    if timeout is None:
        timeout = 12
    return {"result": updater.check_for_updates(branch=branch, limit=limit, timeout=timeout), "effects": {}}


def _apply_update(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import updater

    if _text(raw.get("confirm"), field_name="confirm").upper() != "UPDATE APP":
        raise ActionError("Confirmation text must be exactly: UPDATE APP")
    branch = _text(raw.get("branch"), field_name="branch", default="") or None
    result = updater.apply_update(branch=branch) if branch else updater.apply_update()
    return {"result": result, "effects": {}}


def _get_health_diagnostics(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import doctor

    report = doctor.collect_health(check_updates=_bool(raw.get("check_updates", False)))
    return {"result": report, "effects": {}}


def _verify_ledger_integrity(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    return {"result": services.verify_ledger_integrity(), "effects": {}}


def _verify_reservation_financials(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    rid = _int(raw.get("reservation_id"), field_name="reservation_id", required=True)
    provider = _service_provider()
    fn = getattr(provider, "verify_reservation_financials", None)
    if not callable(fn):
        raise ActionError("reservation financial integrity check unavailable", code="failed")
    return {"result": fn(rid), "effects": {"reservation_id": rid}}


def _create_backup(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import doctor

    return {"result": doctor.create_backup(raw.get("backup_to") or raw.get("destination")), "effects": {}}


def _verify_backup(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    from . import doctor

    path = _text(_get(raw, "path", "backup_path", default=""), field_name="path", required=True)
    return {"result": doctor.verify_backup_file(path), "effects": {}}


def _restore_precheck(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """Read-only restore precheck; verification + readiness remain in one command."""
    from . import doctor

    path = _text(
        _get(raw, *_keys("restore_precheck", "path", "backup_path", "restore_precheck_path"), default=""),
        field_name="path",
        required=True,
    )
    return {"result": doctor.restore_precheck(path), "effects": {}}


# ---------------------------------------------------------------------------
# Canonical read actions (R1-R14).  Thin adapters over the shared
# ``app_core.services`` read models; app and assistant callers go through
# :func:`execute_action` instead of querying services directly.
# ---------------------------------------------------------------------------


def _optional_bool(value: Any, *, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return _bool(value)


def _read_limit(value: Any, *, field_name: str, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    result = _int(value, field_name=field_name, default=default)
    if result is None:
        result = default
    result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def _start_end(raw: Mapping[str, Any]) -> tuple[str, str]:
    start = _text(_get(raw, "start", "start_date", default=""), field_name="start", required=True)
    end = _text(_get(raw, "end", "end_date", default=""), field_name="end", required=True)
    return start, end


def _read_search_reservations(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R1: shared reservation search; explicit filters/order/pagination."""
    rid = _int(_get(raw, "reservation_id", "id", default=None), field_name="reservation_id", default=None)
    order = _text(raw.get("order"), field_name="order", default="id_desc") or "id_desc"
    return {
        "result": services.search_reservations(
            _text(_get(raw, "query", "q", default=""), field_name="query"),
            reservation_id=rid,
            status=_text(raw.get("status"), field_name="status"),
            source=_text(raw.get("source"), field_name="source"),
            market_segment=_text(_get(raw, "market_segment", "segment", default=""), field_name="market_segment"),
            start=_text(raw.get("start"), field_name="start"),
            end=_text(raw.get("end"), field_name="end"),
            limit=_read_limit(raw.get("limit"), field_name="limit", default=30, maximum=200),
            offset=_read_limit(raw.get("offset"), field_name="offset", default=0, minimum=0),
            include_deleted=_optional_bool(raw.get("include_deleted"), default=False),
            order=order,
        ),
        "effects": {},
    }


def _read_property_stats(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R2: shared property statistics."""
    return {"result": services.get_property_stats(), "effects": {}}


def _read_today_ops(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R3: composed daily operations from shared services."""
    day = _text(_get(raw, "day", "date", default=""), field_name="day") or None
    return {"result": services.get_today_ops(day), "effects": {}}


def _read_front_desk_ops(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R3: shared front-desk operations."""
    day = _text(_get(raw, "day", "date", default=""), field_name="day") or None
    return {"result": services.get_front_desk_ops(day), "effects": {}}


def _read_housekeeping_summary(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R3: shared housekeeping summary."""
    return {"result": services.get_housekeeping_summary(), "effects": {}}


def _read_outstanding_balances(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R4: shared outstanding-balance query."""
    return {
        "result": services.get_outstanding_balances(
            limit=_read_limit(raw.get("limit"), field_name="limit", default=50)
        ),
        "effects": {},
    }


def _read_payments_summary(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R5: shared payments summary."""
    start, end = _start_end(raw)
    return {"result": services.get_payments_summary(start, end), "effects": {}}


def _read_top_selling_items(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R6: shared top-seller query."""
    start, end = _start_end(raw)
    return {
        "result": services.get_top_selling_items(
            start, end, limit=_read_limit(raw.get("limit"), field_name="limit", default=10)
        ),
        "effects": {},
    }


def _read_expenses_summary(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R7: shared expense summary."""
    start, end = _start_end(raw)
    return {"result": services.get_expenses_summary(start, end), "effects": {}}


def _read_sales_breakdown(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R8: shared sales breakdown."""
    start, end = _start_end(raw)
    return {"result": services.get_sales_breakdown(start, end), "effects": {}}


def _read_reservation_pipeline(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R9: shared reservation pipeline."""
    return {"result": services.get_reservation_pipeline(), "effects": {}}


def _read_walkin_sales_summary(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R10: shared walk-in sales summary."""
    return {
        "result": services.get_walkin_sales_summary(
            limit_pos=_read_limit(
                raw.get("limit_pos") or raw.get("limit"), field_name="limit_pos", default=30, maximum=100
            ),
            limit_payments=_read_limit(raw.get("limit_payments"), field_name="limit_payments", default=20, maximum=100),
        ),
        "effects": {},
    }


def _read_trace_barcode(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R11: canonical barcode trace with optional batch movements."""
    code = _text(_get(raw, "code", "barcode", "sku", default=""), field_name="code", required=True)
    return {
        "result": services.trace_barcode(
            code,
            include_movements=_optional_bool(raw.get("include_movements"), default=True),
            movement_limit=_read_limit(raw.get("movement_limit"), field_name="movement_limit", default=20),
        ),
        "effects": {},
    }


def _read_list_rate_plans(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R12: shared rate-plan listing with optional usage counts."""
    return {
        "result": services.list_rate_plans(include_usage=_optional_bool(raw.get("include_usage"), default=False)),
        "effects": {},
    }


def _read_search_inventory(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R13: always call the shared ``services.search_inventory``."""
    raw_limit = raw.get("limit")
    limit = None if raw_limit in (None, "") else _read_limit(raw_limit, field_name="limit", default=40)
    return {
        "result": services.search_inventory(
            query=_text(_get(raw, "query", "q", default=""), field_name="query"),
            category=_text(raw.get("category"), field_name="category"),
            stock_filter=_text(raw.get("stock_filter"), field_name="stock_filter"),
            limit=limit,
        ),
        "effects": {},
    }


def _read_list_meals(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R14: canonical meal listing."""
    return {
        "result": services.list_meals(active_only=_optional_bool(raw.get("active_only"), default=False)),
        "effects": {},
    }


def _read_business_profile(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """R17: allowlisted business profile (type, identity, catalog mix)."""
    return {"result": services.get_business_profile(), "effects": {}}


# P5-11: explicit allow-list of read-only ``app_core.services`` entry points
# reachable through the generic ``service_read`` passthrough.  Extend this
# curated tuple when a new read model is needed; never widen it to writes.
_SERVICE_READ_ALLOWLIST: tuple[str, ...] = (
    "assistant_find_guests",
    "assistant_get_guest_last_visit",
    "assistant_get_top_items_for_reservation",
    "assistant_get_top_items_last_visit",
    "assistant_reservation_summary",
    "calculate_guest_balance",
    "calculate_tax",
    "check_room_availability",
    "dataset_decision_support_v1",
    "dataset_financial_summary",
    "get_activity",
    "get_activity_stats",
    "get_all_guests",
    "get_all_rate_plans",
    "get_all_rooms",
    "get_approval",
    "get_audit_log",
    "get_balance_breakdown",
    "get_business_profile",
    "get_cash_shift_reconciliation",
    "get_expense_categories",
    "get_expiring_batches",
    "get_front_desk_arrivals",
    "get_front_desk_departures",
    "get_front_desk_in_house",
    "get_front_desk_summary",
    "get_general_ledger_summary",
    "get_guest_by_id",
    "get_guest_history_by_id",
    "get_guest_portfolio",
    "get_inventory_batch",
    "get_inventory_item",
    "get_inventory_items",
    "get_inventory_warnings",
    "get_occupancy_for_window",
    "get_open_cash_shift",
    "get_order_by_number",
    "get_payment",
    "get_payments_for_reservation",
    "get_pos_items_for_reservation",
    "get_public_product",
    "get_recent_expenses",
    "get_recent_ledger",
    "get_recent_payments",
    "get_reservation",
    "get_reservation_group",
    "get_reservation_group_membership",
    "get_room",
    "get_rooms_available_between",
    "get_setting",
    "get_web_order",
    "list_activities",
    "list_activity_bookings",
    "list_analytics_presets",
    "list_approvals",
    "list_cash_movements",
    "list_cash_shifts",
    "list_discount_vouchers",
    "list_housekeeping_tasks",
    "list_inventory_batches",
    "list_meals",
    "list_night_audit_runs",
    "list_packages",
    "list_pricing_rules",
    "list_public_products",
    "list_rate_plans",
    "list_rate_rules",
    "list_reservation_discounts",
    "list_reservation_groups",
    "list_reservation_packages",
    "list_reservation_services",
    "list_room_blocks",
    "list_service_catalog",
    "list_walkin_payments",
    "list_walkin_pos",
    "list_web_orders",
    "order_stats",
    "quote_product_price",
    "report_cash_flow",
    "report_cash_shifts_summary",
    "report_daily_ops",
    "report_front_desk_summary",
    "report_housekeeping_ops",
    "report_night_audit_summary",
    "report_occupancy",
    "report_packages_summary",
    "report_payment_methods",
    "report_pl_statement",
    "report_reservation_group_folio",
    "report_reservation_groups",
    "report_vat",
    "resolve_barcode",
    "search_inventory",
    "search_reservations",
    "trace_barcode",
    "verify_ledger_integrity",
)

# Verb tokens that mark a method as mutating regardless of prefix games.
_SERVICE_READ_WRITE_VERBS = frozenset(
    {
        "add",
        "apply",
        "approve",
        "assign",
        "cancel",
        "charge",
        "clear",
        "close",
        "create",
        "delete",
        "disable",
        "drop",
        "edit",
        "enable",
        "execute",
        "import",
        "increment",
        "decrement",
        "insert",
        "issue",
        "mark",
        "merge",
        "move",
        "open",
        "pay",
        "post",
        "process",
        "record",
        "refund",
        "reject",
        "remove",
        "rename",
        "reset",
        "restore",
        "save",
        "send",
        "set",
        "submit",
        "toggle",
        "truncate",
        "update",
        "upload",
        "upsert",
        "void",
        "write",
    }
)
_SERVICE_READ_DESTRUCTIVE_TOKENS = frozenset({"delete", "drop", "truncate", "void", "purge", "wipe"})


def _is_mutating_service_name(name: str) -> bool:
    lowered = (name or "").lower()
    tokens = [t for t in lowered.split("_") if t]
    if not tokens:
        return True
    if tokens[0] in _SERVICE_READ_WRITE_VERBS:
        return True
    return any(t in _SERVICE_READ_DESTRUCTIVE_TOKENS for t in tokens[1:])


def _read_service(raw: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
    """Read-only passthrough to an allowlisted ``app_core.services`` read function.

    P5-11: only explicit read methods are reachable.  Unknown names and
    mutating methods (``add_*``, ``delete_*``, ``set_*``, ``update_*``,
    ``void_*``, ...) are rejected even though the action itself is read-only.
    """
    name = _text(raw.get("service"), field_name="service", required=True)
    if name.startswith("_") or _is_mutating_service_name(name):
        raise ActionError(f"unknown read service '{name}'", code="unknown_action")
    provider = _service_provider()
    if provider is services and name not in _SERVICE_READ_ALLOWLIST:
        raise ActionError(f"unknown read service '{name}'", code="unknown_action")
    fn = getattr(provider, name, None)
    if not callable(fn):
        raise ActionError(f"unknown read service '{name}'", code="unknown_action")
    args = raw.get("args")
    kwargs = raw.get("kwargs")
    if args is None:
        args = []
    if kwargs is None:
        kwargs = {}
    if not isinstance(args, (list, tuple)):
        raise ActionError("args must be a list")
    if not isinstance(kwargs, Mapping):
        raise ActionError("kwargs must be an object")
    return {"result": fn(*list(args), **dict(kwargs)), "effects": {}}


# Canonical command specs (single source). `_ACTIONS` below is a generated
# backward-compatible view, not an independently maintained registry.
# (name, handler, read_only, permission, requires_confirmation, requires_unlock)
_CANONICAL_COMMAND_SPECS: list[tuple[str, Callable[[Mapping[str, Any], ActionContext], Any], bool, str, bool, bool]] = [
    # W1-W5 canonical writes come from app_core.action_registry.CANONICAL_WRITES.
    # R15/R16 canonical read + separately guarded update/backup commands.
    ("get_app_update_status", _get_app_update_status, True, "", False, False),
    ("check_for_updates", _check_for_updates, True, "", False, False),
    ("apply_update", _apply_update, False, "settings.manage", True, True),
    ("get_health_diagnostics", _get_health_diagnostics, True, "", False, False),
    ("verify_ledger_integrity", _verify_ledger_integrity, True, "", False, False),
    ("verify_reservation_financials", _verify_reservation_financials, True, "", False, False),
    ("create_backup", _create_backup, False, "settings.manage", True, True),
    ("verify_backup", _verify_backup, True, "", False, False),
    ("restore_precheck", _restore_precheck, True, "", False, False),
    # Canonical reads R1-R14; shared app_core.services read models, thin adapters.
    ("search_reservations", _read_search_reservations, True, "", False, False),
    ("get_property_stats", _read_property_stats, True, "", False, False),
    ("get_today_ops", _read_today_ops, True, "", False, False),
    ("get_front_desk_ops", _read_front_desk_ops, True, "", False, False),
    ("get_housekeeping_summary", _read_housekeeping_summary, True, "", False, False),
    ("get_outstanding_balances", _read_outstanding_balances, True, "", False, False),
    ("get_payments_summary", _read_payments_summary, True, "", False, False),
    ("get_top_selling_items", _read_top_selling_items, True, "", False, False),
    ("get_expenses_summary", _read_expenses_summary, True, "", False, False),
    ("get_sales_breakdown", _read_sales_breakdown, True, "", False, False),
    ("get_reservation_pipeline", _read_reservation_pipeline, True, "", False, False),
    ("get_walkin_sales_summary", _read_walkin_sales_summary, True, "", False, False),
    ("trace_barcode", _read_trace_barcode, True, "", False, False),
    ("list_rate_plans", _read_list_rate_plans, True, "", False, False),
    ("search_inventory", _read_search_inventory, True, "", False, False),
    ("list_meals", _read_list_meals, True, "", False, False),
    ("get_business_profile", _read_business_profile, True, "", False, False),
    # R14 alias: `get_menu_info` converges on the canonical `list_meals`.
    ("get_menu_info", _read_list_meals, True, "", False, False),
    # Generic read-only passthrough for read operations not in R1-R14; still
    # routed through execute_action so no app/assistant read bypasses it.
    ("service_read", _read_service, True, "", False, False),
]

# Map canonical write names to their local handlers (defined above).
_WRITE_HANDLERS: dict[str, Callable[[Mapping[str, Any], ActionContext], Any]] = {
    "add_pos_item": _add_pos_item,
    "complete_walkin_sale": _complete_walkin_sale,
    "record_payment": _record_payment,
    "book_activity": _book_activity,
    "create_reservation": _create_reservation,
    "create_order": _create_order,
    "record_order_payment": _record_order_payment,
    "update_order_status": _update_order_status,
}


def _build_actions() -> dict[str, ActionSpec]:
    from . import action_registry

    out: dict[str, ActionSpec] = {}
    # W1-W5 canonical writes: metadata (policy/proofs/...) from canonical specs.
    for name, write in action_registry.CANONICAL_WRITES.items():
        handler = _WRITE_HANDLERS.get(name)
        if handler is None:
            resolved = action_registry.resolve_callable(write.handler_ref)
            if resolved is None:
                raise ActionError(f"canonical write '{name}' has no handler", code="failed")
            handler = resolved
        out[name] = ActionSpec(
            name,
            handler,
            read_only=write.read_only,
            permission=write.permission,
            requires_confirmation=write.requires_confirmation,
            requires_unlock=write.requires_unlock,
            proofs=tuple(write.proofs),
            tier=write.tier,
            sensitive=write.sensitive,
        )
    for name, handler, read_only, permission, requires_confirmation, requires_unlock in _CANONICAL_COMMAND_SPECS:
        out[name] = ActionSpec(
            name,
            handler,
            read_only=read_only,
            permission=permission,
            requires_confirmation=requires_confirmation,
            requires_unlock=requires_unlock,
        )
    _register_unified(out)
    return out


def _register_unified(actions: Mapping[str, ActionSpec]) -> None:
    """Register canonical command specs into the one unified registry."""
    from . import action_registry

    for name, spec in actions.items():
        existing = action_registry.UNIFIED.get(name)
        action_registry.UNIFIED.register(
            action_registry.UnifiedActionSpec(
                name=name,
                kind="command",
                read_only=spec.read_only,
                permission=spec.permission,
                requires_confirmation=spec.requires_confirmation,
                requires_unlock=spec.requires_unlock,
                tier=(existing.tier if existing else "read"),
                sensitive=(existing.sensitive if existing else False),
                proofs=(tuple(spec.proofs) or (tuple(existing.proofs) if existing else ())),
                idempotency_required=(existing.idempotency_required if existing else False),
                mcp_exposed=(existing.mcp_exposed if existing else True),
                audit_action=(existing.audit_action if existing else ""),
                preview_type=(existing.preview_type if existing else ""),
                proposal_type=(existing.proposal_type if existing else ""),
                execute_type=(existing.execute_type if existing else ""),
                preview_builder_ref=(existing.preview_builder_ref if existing else ""),
                executor_ref=(existing.executor_ref if existing else ""),
                required_slots=(tuple(existing.required_slots) if existing else ()),
                optional_slots=(tuple(existing.optional_slots) if existing else ()),
                phase_metadata=(existing.phase_metadata if existing else {}),
                inputs=(tuple(existing.inputs) if existing else ()),
                handler_ref=(existing.handler_ref if existing else f"app_core.commands:{spec.handler.__name__}"),
                fn=spec.handler,
            )
        )


# Generated unified view (backward-compatible name).
_ACTIONS: dict[str, ActionSpec] = _build_actions()


def generated_schemas() -> dict[str, dict[str, Any]]:
    """Generated canonical preview + execution schemas from action_registry."""
    from . import action_registry

    return action_registry.assistant_schemas()


def preview_schemas() -> dict[str, dict[str, Any]]:
    """Generated read-only preview schemas for canonical write actions."""
    from . import action_registry

    return action_registry.preview_schemas()


def execution_schemas() -> dict[str, dict[str, Any]]:
    """Generated execution schemas for canonical write actions."""
    from . import action_registry

    return action_registry.execution_schemas()


def action_names() -> list[str]:
    return sorted(_ACTIONS)


def _check_policy(name: str, spec: ActionSpec, ctx: ActionContext) -> None:
    """Canonical permission/proof enforcement in one core path.

    Every transport (app web, assistant, MCP, CLI, service) funnels through
    :func:`execute_action`; policy is evaluated here exactly once against the
    canonical action spec (``app_core.action_registry``).  All authority comes
    from the trusted :class:`ActionContext`; nothing is read from model- or
    caller-supplied ``raw_input``.  A model can never grant itself proofs,
    unlock, confirmation, permissions, demo bypass, or service-password proof.
    """
    proofs = _norm_proofs(ctx.proofs)
    canonical = _canonical_spec(name) or spec

    # 1) Every canonical proof listed in the spec is enforced.
    for proof in canonical.proofs:
        if not _proof_satisfied(proof, ctx, proofs):
            raise ActionError(f"proof required: {proof}", code="proof_required", details={"proof": proof})

    # 2) Confirmation (canonical + explicitly requested by caller).
    requires_confirmation = canonical.requires_confirmation or ctx.enforce_confirmation
    if requires_confirmation and not _confirmation_satisfied(ctx, proofs):
        raise ActionError("confirmation is required", code="proof_required", details={"proof": PROOF_UI_CONFIRMATION})

    # 3) Unlock.  Canonical ``requires_unlock``; satisfied by a trusted unlocked
    #    session, in-process session unlock, or a *verified* service-password proof.
    #    Never by confirmation alone or raw model input.
    requires_unlock = canonical.requires_unlock or ctx.enforce_unlock
    if requires_unlock and not _unlock_satisfied(ctx, proofs):
        raise ActionError("unlock is required", code="proof_required", details={"proof": PROOF_UNLOCK})

    # 4) Permission.  Canonical permission enforced once here.
    permission = canonical.permission
    if permission and not _permission_granted(ctx, permission):
        raise ActionError(f"permission required: {permission}", code="denied", details={"permission": permission})

    # 5) Demo mode.  Non-read actions are disabled in demo; never a bypass.
    if (ctx.demo_mode or _demo_mode_active()) and not canonical.read_only:
        raise ActionError("destructive actions are disabled in demo mode", code="denied")


def _norm_proofs(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        out: dict[str, Any] = {}
        for key, value in raw.items():
            out[str(key).strip().lower()] = value
        return out
    return {}


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "confirmed", "approved"}
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


def _proof_key(proofs: Mapping[str, Any], names: tuple[str, ...]) -> bool:
    for name in names:
        if _truthy(proofs.get(name)):
            return True
    return False


def _confirmation_satisfied(ctx: ActionContext, proofs: Mapping[str, Any]) -> bool:
    if ctx.confirmed:
        return True
    return _proof_key(proofs, _PROOF_ALIASES[PROOF_UI_CONFIRMATION])


def _session_unlocked() -> bool:
    try:
        provider = _service_provider()
        fn = getattr(provider, "is_session_unlocked", None)
        if callable(fn):
            return bool(fn())
    except Exception:
        return False
    return False


def _service_password_verified(ctx: ActionContext, proofs: Mapping[str, Any]) -> bool:
    """Service-password proof verified in this core path against the real store."""
    candidates: list[str] = []
    for name in _PROOF_ALIASES[PROOF_SERVICE_PASSWORD]:
        value = proofs.get(name)
        if isinstance(value, str) and value:
            candidates.append(value)
        elif value is not None and not isinstance(value, (bool, Mapping, list, tuple)):
            candidates.append(str(value))
    if not candidates:
        return False
    provider = _service_provider()
    verifier = getattr(provider, "verify_password", None)
    if not callable(verifier):
        return False
    for candidate in candidates:
        try:
            if verifier(candidate):
                return True
        except Exception:
            continue
    return False


def _unlock_satisfied(ctx: ActionContext, proofs: Mapping[str, Any]) -> bool:
    if ctx.unlocked:
        return True
    # ctx.confirmed alone must NOT satisfy unlock: confirmation is a transport-level
    # signal that can be caller-supplied; unlock requires a server-issued unlock proof
    # (PROOF_UNLOCK aliases) or a verified service password.
    if _session_unlocked():
        return True
    if _service_password_verified(ctx, proofs):
        return True
    return _proof_key(proofs, _PROOF_ALIASES[PROOF_UNLOCK])


def _permission_matches(granted: Any, permission: str) -> bool:
    """Wildcard-aware permission match (``*`` and ``ns.*``)."""
    want = str(permission or "").strip().lower()
    if not want:
        return False
    for entry in granted or ():
        have = str(entry or "").strip().lower()
        if not have:
            continue
        if have == "*" or have == want:
            return True
        if have.endswith(".*") and (want == have[:-2] or want.startswith(have[:-1])):
            return True
    return False


def _permission_granted(ctx: ActionContext, permission: str) -> bool:
    perms = ctx.permissions
    if perms is None:
        # No explicit canonical permission set on the trusted context; fall back
        # to legacy role semantics that never grant less than before.
        role = (ctx.actor_role or "").strip().lower()
        if role in ("admin", "owner", "manager"):
            return True
        # Unlocked transports historically imply admin-equivalent manager.
        if ctx.unlocked or ctx.confirmed:
            return True
        # RBAC groundwork: a named non-privileged role can still be granted by
        # its roles-table permissions (wildcards expanded by the service).
        if role:
            try:
                role_perms = _service_provider().user_permissions({"role": role})
            except Exception:
                role_perms = None
            if role_perms and _permission_matches(role_perms, permission):
                return True
        return False
    if isinstance(perms, str):
        perms = frozenset({perms})
    return _permission_matches(perms, permission)


def _proof_satisfied(proof: str, ctx: ActionContext, proofs: Mapping[str, Any]) -> bool:
    kind = str(proof or "").strip().lower()
    if kind == PROOF_UI_CONFIRMATION:
        return _confirmation_satisfied(ctx, proofs)
    if kind == PROOF_PAYMENT_CONFIRMATION:
        return _proof_key(proofs, _PROOF_ALIASES[PROOF_PAYMENT_CONFIRMATION]) or ctx.confirmed
    if kind == PROOF_SESSION_OR_AUTH_CONTEXT:
        return _session_or_auth_satisfied(ctx, proofs)
    if kind == PROOF_SERVICE_PASSWORD:
        return _service_password_verified(ctx, proofs) or _proof_key(
            proofs, _PROOF_ALIASES[PROOF_SERVICE_PASSWORD] + (PROOF_SERVICE_PASSWORD,)
        )
    if kind == PROOF_UNLOCK:
        return _unlock_satisfied(ctx, proofs)
    # Unknown canonical proof kinds require an explicit trusted key.
    return _proof_key(proofs, (kind,))


def _session_or_auth_satisfied(ctx: ActionContext, proofs: Mapping[str, Any]) -> bool:
    if ctx.session_id and ctx.session_id.strip():
        return True
    if ctx.actor_user_id is not None:
        return True
    if ctx.unlocked:
        return True
    actor = (ctx.actor or "").strip().lower()
    if actor and actor not in _ANONYMOUS_ACTORS:
        return True
    if _proof_key(proofs, _PROOF_ALIASES[PROOF_SESSION_OR_AUTH_CONTEXT]):
        return True
    return _session_unlocked()


def _canonical_spec(name: str):
    try:
        from . import action_registry

        return action_registry.UNIFIED.get(name)
    except Exception:
        return None


def _demo_mode_active() -> bool:
    try:
        from . import mode

        return bool(mode.is_demo())
    except Exception:
        return False


def execute_action(
    name: str,
    raw_input: Mapping[str, Any] | None = None,
    context: ActionContext | None = None,
    *,
    service_provider: Any = None,
) -> ActionResult:
    """Execute one canonical action and return a structured, non-throwing result.

    Existing service exceptions are converted to :class:`ActionError`; callers
    that need legacy exception behavior can call ``result.unwrap()``.
    """
    ctx = context or ActionContext()
    key = _text(name, field_name="action", required=True)
    spec = _ACTIONS.get(key)
    if spec is None:
        return ActionResult(False, "invalid", key, error=ActionError(f"Unknown action '{key}'", code="unknown_action"))
    raw = dict(raw_input or {})
    provider_token = _SERVICE_PROVIDER.set(service_provider) if service_provider is not None else None
    try:
        _check_policy(key, spec, ctx)
        if ctx.demo_mode and not spec.read_only:
            raise ActionError("destructive actions are disabled in demo mode", code="denied")
        output = spec.handler(raw, ctx)
        if isinstance(output, Mapping) and "result" in output:
            data = output.get("result")
            effects = output.get("effects") or {}
        else:
            data = output
            effects = {}
        idem = _text(_get(raw, "idempotency_key", default=ctx.idempotency_key), field_name="idempotency_key")
        return ActionResult(True, "executed", key, data=data, effects=effects, idempotency_key=idem)
    except ActionError as exc:
        status = exc.code if exc.code in {"proof_required", "denied"} else "validation_failed"
        return ActionResult(False, status, key, error=exc, idempotency_key=ctx.idempotency_key)
    except (ValueError, TypeError, OverflowError) as exc:
        error = ActionError(str(exc), code="domain_error")
        return ActionResult(False, "failed", key, error=error, idempotency_key=ctx.idempotency_key)
    except PermissionError as exc:
        error = ActionError(str(exc), code="denied")
        return ActionResult(False, "denied", key, error=error, idempotency_key=ctx.idempotency_key)
    except Exception as exc:
        error = ActionError(str(exc), code="failed")
        return ActionResult(False, "failed", key, error=error, idempotency_key=ctx.idempotency_key)
    finally:
        if provider_token is not None:
            _SERVICE_PROVIDER.reset(provider_token)


def read_service(
    service: str,
    *args: Any,
    context: ActionContext | None = None,
    service_provider: Any = None,
    **kwargs: Any,
) -> Any:
    """Route any app read through :func:`execute_action` (`service_read`).

    Thin adapter: returns exactly what the named shared service returns and
    re-raises its failure as :class:`ActionError`.
    """
    outcome = execute_action(
        "service_read",
        {"service": service, "args": list(args), "kwargs": kwargs},
        context or ActionContext(source="app"),
        service_provider=service_provider,
    )
    return outcome.unwrap()
