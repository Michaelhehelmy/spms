"""Canonical unified action registry.

One source of truth for every action.  The historical per-module registries are
kept as **backward-compatible generated views** over the canonical specs here:

* ``app_core.commands._ACTIONS``            -> canonical app/CLI action specs
* ``app_core.assistant.tools.TOOLS``        -> generated read-tool schemas
* ``app_core.assistant.actions.ACTION_METADATA``
* ``app_core.assistant.actions._EXECUTORS``
* ``app_core.assistant.actions.REQUIRED_PROOFS``
* ``app_core.assistant.action_validation.ACTION_MAP``
* ``app_core.assistant.action_validation._PREVIEW_BUILDERS``
* ``app_core.assistant.policy.SENSITIVE_ACTION_TYPES``
* ``app_core.mcp_server.ACTION_PLACEHOLDER_TOOLS``  (MCP actions)
* ``app_core.assistant.tool_registry.REGISTRY``     (read-tool registry view)

Canonical write actions (W1-W5 + guarded update/backup commands) live in
:data:`CANONICAL_WRITES`.  Assistant read tools are canonical read-tool specs.
Nothing else re-declares proofs, tiers, sensitivity, preview keys, executor
keys, or MCP action schemas independently.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, SupportsFloat, SupportsIndex, TypeGuard

from typing_extensions import Buffer

# ---------------------------------------------------------------------------
# Canonical spec model
# ---------------------------------------------------------------------------

TOOL_TIERS = ("read", "safe_write", "critical_write")

# Read-only assistant tool metadata defaults (B1 canonical metadata).
READ_TOOL_METADATA_DEFAULTS: dict[str, Any] = {
    "tier": "read",
    "required_slots": [],
    "optional_slots": [],
    "requires_confirmation": False,
    "requires_unlock": False,
    "idempotency_required": False,
    "mcp_exposed": True,
    "read_only": True,
}

# ---------------------------------------------------------------------------
# Canonical input schema (one shared schema for preview + execution)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionInputSpec:
    """One canonical input field shared by every workflow of a canonical action.

    Preview (``preview_*``), proposal (``propose_*``), and execution
    (``execute_*``) are workflow names over the *same* canonical schema; this
    record is the single source for aliases, defaults, and validation metadata.
    """

    name: str
    aliases: tuple[str, ...] = ()  # accepted source keys (non-destructive)
    default: Any = None  # canonical default when absent
    has_default: bool = False
    required: bool = False  # canonical requirement
    schema_type: str = ""  # JSON-schema type: integer|number|string|boolean|array|object
    description: str = ""
    validation: Mapping[str, Any] = field(
        default_factory=dict
    )  # e.g. {"minimum": 1, "integer": True, "non_empty": True}
    command_key: str = ""  # canonical execution key when it differs from `name`
    resolved_fallbacks: tuple[str, ...] = ()  # executor mapping: dotted paths under `resolved`
    normalize_aliases: tuple[str, ...] | None = None  # subset applied by normalize_action_args; None => no key added
    normalize_truthy: bool = False  # alias source must be truthy (not merely non-None)
    normalize_int: bool = False  # `_int_or_none(v) or v` coercion on alias fill
    normalize_applies_to: tuple[str, ...] | None = None  # workflow restriction for normalization; None => applies_to
    applies_to: tuple[str, ...] = ()  # workflow names/phases restriction; empty => all workflows
    nested: tuple["ActionInputSpec", ...] = ()  # nested inputs for array-of-object inputs


# Unified registry metadata for a single canonical action.
@dataclass(frozen=True)
class UnifiedActionSpec:
    """One canonical action; every legacy view is generated from this."""

    name: str
    kind: str = "command"  # "command" | "read_tool" | "mcp_action"
    description: str = ""
    # canonical dispatch
    handler_ref: str = ""  # "app_core.commands:_add_pos_item"
    read_only: bool = False
    permission: str = ""
    requires_confirmation: bool = False
    requires_unlock: bool = False
    # policy
    tier: str = "read"
    sensitive: bool = False
    proofs: tuple[str, ...] = ()
    idempotency_required: bool = False
    mcp_exposed: bool = True
    audit_action: str = ""
    # assistant workflow names (propose_/preview_/execute_ are workflow names,
    # not duplicate implementations)
    preview_type: str = ""
    proposal_type: str = ""
    execute_type: str = ""
    preview_builder_ref: str = ""  # "app_core.assistant.action_validation:preview_x"
    executor_ref: str = ""  # "app_core.assistant.actions:_exec_x"
    required_slots: tuple[str, ...] = ()
    optional_slots: tuple[str, ...] = ()
    # per-phase metadata overrides for generated ACTION_METADATA views
    phase_metadata: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # canonical shared input schema (aliases/defaults/validation); preview and
    # execution are generated from this one schema
    inputs: tuple[ActionInputSpec, ...] = ()
    # read-tool schema
    fn_ref: str = ""  # "app_core.assistant.tools:tool_search_guests"
    parameters: Mapping[str, Any] | None = None
    fn: Callable | None = None
    # MCP action schema (for kind == "mcp_action")
    input_schema: Mapping[str, Any] | None = None
    placeholder: bool = False


# ---------------------------------------------------------------------------
# Callable resolution (lazy; avoids circular imports)
# ---------------------------------------------------------------------------


def _load_allowed_module(module_name: str):
    """Import one of the known callable-ref modules (literal imports only).

    Registry refs are developer-controlled "module:attr" strings; resolving
    them through this fixed literal loader map avoids dynamic import of
    arbitrary module names while preserving lazy loading.
    """
    loaders = {
        "app_core.action_registry": lambda: importlib.import_module("app_core.action_registry"),
        "app_core.assistant.actions": lambda: importlib.import_module("app_core.assistant.actions"),
        "app_core.assistant.action_validation": lambda: importlib.import_module("app_core.assistant.action_validation"),
        "app_core.assistant.tools": lambda: importlib.import_module("app_core.assistant.tools"),
        "app_core.commands": lambda: importlib.import_module("app_core.commands"),
    }
    loader = loaders.get(module_name)
    return loader() if loader is not None else None


def resolve_callable(ref: str | Callable | None) -> Callable | None:
    if ref is None:
        return None
    if callable(ref):
        return ref
    module_name, _, attr = str(ref).partition(":")
    if not module_name or not attr:
        return None
    module = _load_allowed_module(module_name)
    if module is None:
        return None
    return getattr(module, attr, None)


# ---------------------------------------------------------------------------
# Canonical write actions (W1-W5 + guarded update/backup/read commands)
# ---------------------------------------------------------------------------


def _phase(
    tier: str,
    required: tuple[str, ...],
    optional: tuple[str, ...],
    *,
    confirm: bool,
    unlock: bool = False,
    idem: bool = True,
    audit: str,
) -> dict[str, Any]:
    return {
        "tier": tier,
        "required_slots": list(required),
        "optional_slots": list(optional),
        "requires_confirmation": confirm,
        "requires_unlock": unlock,
        "idempotency_required": idem,
        "audit_action": audit,
    }


def _inp(name: str, **kwargs: Any) -> ActionInputSpec:
    return ActionInputSpec(name=name, **kwargs)


def _write(
    name: str,
    *,
    handler_ref: str,
    tier: str,
    proofs: tuple[str, ...],
    preview_type: str,
    proposal_type: str,
    execute_type: str,
    preview_builder_ref: str,
    executor_ref: str,
    required_slots: tuple[str, ...],
    optional_slots: tuple[str, ...],
    propose_phase: Mapping[str, Any],
    execute_phase: Mapping[str, Any],
    preview_phase: Mapping[str, Any] | None = None,
    read_only: bool = False,
    requires_confirmation: bool = True,
    requires_unlock: bool = True,
    permission: str = "",
    sensitive: bool = True,
    idempotency_required: bool = True,
    audit_action: str = "",
    mcp_exposed: bool = False,
    kind: str = "command",
    inputs: tuple[ActionInputSpec, ...] = (),
) -> UnifiedActionSpec:
    phases: dict[str, Any] = {
        proposal_type: dict(propose_phase),
        execute_type: dict(execute_phase),
    }
    if preview_phase is not None:
        phases[preview_type] = dict(preview_phase)
    return UnifiedActionSpec(
        name=name,
        kind=kind,
        read_only=read_only,
        requires_confirmation=requires_confirmation,
        requires_unlock=requires_unlock,
        permission=permission,
        tier=tier,
        sensitive=sensitive,
        proofs=tuple(proofs),
        idempotency_required=idempotency_required,
        mcp_exposed=mcp_exposed,
        audit_action=audit_action or f"assistant.{name}",
        handler_ref=handler_ref,
        preview_type=preview_type,
        proposal_type=proposal_type,
        execute_type=execute_type,
        preview_builder_ref=preview_builder_ref,
        executor_ref=executor_ref,
        required_slots=tuple(required_slots),
        optional_slots=tuple(optional_slots),
        phase_metadata=phases,
        inputs=tuple(inputs),
    )


# Unified order-flow workflow names (propose/preview/execute share one schema).
_CREATE_ORDER_WORKFLOWS = ("propose_create_order", "preview_create_order", "execute_create_order")
_RECORD_ORDER_PAYMENT_WORKFLOWS = (
    "propose_record_order_payment",
    "preview_record_order_payment",
    "execute_record_order_payment",
)
_UPDATE_ORDER_STATUS_WORKFLOWS = (
    "propose_update_order_status",
    "preview_update_order_status",
    "execute_update_order_status",
)

# Canonical write actions.  Single source for metadata/proofs/sensitive names.
CANONICAL_WRITES: dict[str, UnifiedActionSpec] = {
    "add_pos_item": _write(
        "add_pos_item",
        handler_ref="app_core.commands:_add_pos_item",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_add_pos_item",
        proposal_type="propose_add_pos_item",
        execute_type="execute_add_pos_item",
        preview_builder_ref="app_core.assistant.action_validation:preview_add_pos_item",
        executor_ref="app_core.assistant.actions:_exec_add_pos_item",
        required_slots=("reservation_id", "item_id", "qty"),
        optional_slots=("price", "desc", "batch_id", "lot_code"),
        propose_phase=_phase(
            "safe_write",
            ("reservation_id", "item_id", "qty"),
            ("price", "desc", "batch_id", "lot_code"),
            confirm=True,
            audit="assistant.propose_add_pos_item",
        ),
        execute_phase=_phase(
            "safe_write",
            ("reservation_id", "item_id", "qty", "price", "desc"),
            ("batch_id", "lot_code"),
            confirm=True,
            audit="assistant.execute_add_pos_item",
        ),
        preview_phase=_phase(
            "read",
            ("reservation_id", "item_id", "qty"),
            ("price", "desc", "batch_id", "lot_code"),
            confirm=False,
            idem=False,
            audit="assistant.preview_add_pos_item",
        ),
        inputs=(
            _inp(
                "reservation_id",
                aliases=("rid", "res_id"),
                schema_type="integer",
                description="Reservation to post to; omitted/None means walk-in POS.",
                validation={"integer": True},
                resolved_fallbacks=("reservation.id",),
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "item_id",
                aliases=("inv_id", "inventory_item_id", "product_id"),
                command_key="inventory_item_id",
                schema_type="integer",
                description="Inventory item id.",
                validation={"integer": True},
                resolved_fallbacks=("item.id",),
                normalize_aliases=("inv_id",),
                normalize_int=True,
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "barcode",
                aliases=("sku",),
                schema_type="string",
                description="Barcode/SKU resolved to an inventory item (and optional batch/lot).",
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "qty",
                aliases=("quantity",),
                schema_type="integer",
                required=True,
                description="Quantity; strict positive integer.",
                validation={"integer": True, "minimum": 1},
                normalize_aliases=("quantity",),
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "price",
                aliases=("unit_price", "selling_price"),
                schema_type="number",
                description="Unit price; falls back to inventory selling_price when omitted.",
                validation={"minimum": 0},
                resolved_fallbacks=("item.selling_price",),
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "desc",
                aliases=("item_description", "description", "item_name", "name"),
                schema_type="string",
                description="Line description; falls back to inventory item name when omitted.",
                validation={"non_empty": True},
                resolved_fallbacks=("item.item_name", "item.name"),
                normalize_aliases=("item_description", "description", "item_name", "name"),
                normalize_truthy=True,
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "batch_id",
                schema_type="integer",
                description="Explicit batch/lot id.",
                validation={"integer": True},
                resolved_fallbacks=("batch.id",),
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "lot_code",
                aliases=("lot",),
                schema_type="string",
                description="Explicit lot code.",
                resolved_fallbacks=("batch.lot_code",),
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
            _inp(
                "activity_id",
                schema_type="integer",
                description="Activity id when this POS line represents a booked activity.",
                validation={"integer": True},
                applies_to=("propose_add_pos_item", "preview_add_pos_item", "execute_add_pos_item"),
            ),
        ),
    ),
    "complete_walkin_sale": _write(
        "complete_walkin_sale",
        handler_ref="app_core.commands:_complete_walkin_sale",
        tier="critical_write",
        proofs=("ui_confirmation", "payment_confirmation", "session_or_auth_context"),
        preview_type="preview_complete_walkin_sale",
        proposal_type="propose_complete_walkin_sale",
        execute_type="execute_complete_walkin_sale",
        preview_builder_ref="app_core.assistant.action_validation:preview_complete_walkin_sale",
        executor_ref="app_core.assistant.actions:_exec_complete_walkin_sale",
        required_slots=("items", "method"),
        optional_slots=("notes", "payment_type"),
        propose_phase=_phase(
            "critical_write",
            ("items", "method"),
            ("notes", "payment_type"),
            confirm=True,
            audit="assistant.propose_complete_walkin_sale",
        ),
        execute_phase=_phase(
            "critical_write",
            ("items", "method"),
            ("notes", "payment_type"),
            confirm=True,
            audit="assistant.execute_complete_walkin_sale",
        ),
        inputs=(
            _inp(
                "items",
                schema_type="array",
                required=True,
                description="Non-empty list of sale line items.",
                validation={"non_empty": True},
                applies_to=(
                    "propose_complete_walkin_sale",
                    "preview_complete_walkin_sale",
                    "execute_complete_walkin_sale",
                ),
                nested=(
                    _inp(
                        "inv_id",
                        aliases=("inventory_item_id", "item_id"),
                        schema_type="integer",
                        description="Inventory item id.",
                        validation={"integer": True},
                    ),
                    _inp(
                        "barcode",
                        aliases=("sku",),
                        schema_type="string",
                        description="Barcode/SKU resolved to an inventory item.",
                    ),
                    _inp(
                        "desc",
                        aliases=("item_description", "item_name", "name", "description"),
                        schema_type="string",
                        description="Line description; inventory name fallback.",
                    ),
                    _inp(
                        "qty",
                        aliases=("quantity",),
                        schema_type="integer",
                        required=True,
                        description="Strict positive integer.",
                        validation={"integer": True, "minimum": 1},
                    ),
                    _inp(
                        "price",
                        aliases=("unit_price",),
                        schema_type="number",
                        description="Unit price; explicit at execution; inventory fallback at preview.",
                        validation={"minimum": 0},
                    ),
                    _inp(
                        "batch_id",
                        schema_type="integer",
                        description="Explicit batch id.",
                        validation={"integer": True},
                    ),
                    _inp("lot_code", schema_type="string", description="Explicit lot code."),
                ),
            ),
            _inp(
                "method",
                aliases=("payment_method",),
                schema_type="string",
                required=True,
                description="Payment method.",
                validation={"non_empty": True},
                applies_to=(
                    "propose_complete_walkin_sale",
                    "preview_complete_walkin_sale",
                    "execute_complete_walkin_sale",
                ),
            ),
            _inp(
                "notes",
                schema_type="string",
                description="Sale notes.",
                applies_to=(
                    "propose_complete_walkin_sale",
                    "preview_complete_walkin_sale",
                    "execute_complete_walkin_sale",
                ),
            ),
            _inp(
                "payment_type",
                schema_type="string",
                default="Payment",
                has_default=True,
                description="Payment type; defaults to 'Payment'.",
                applies_to=(
                    "propose_complete_walkin_sale",
                    "preview_complete_walkin_sale",
                    "execute_complete_walkin_sale",
                ),
                normalize_applies_to=("propose_complete_walkin_sale", "execute_complete_walkin_sale"),
            ),
        ),
    ),
    "record_payment": _write(
        "record_payment",
        handler_ref="app_core.commands:_record_payment",
        tier="critical_write",
        proofs=("ui_confirmation", "payment_confirmation", "session_or_auth_context"),
        preview_type="preview_record_payment",
        proposal_type="propose_record_payment",
        execute_type="execute_record_payment",
        preview_builder_ref="app_core.assistant.action_validation:preview_record_payment",
        executor_ref="app_core.assistant.actions:_exec_record_payment",
        required_slots=("reservation_id", "amount", "method"),
        optional_slots=("notes", "payment_type"),
        propose_phase=_phase(
            "critical_write",
            ("reservation_id", "amount", "method"),
            ("notes", "payment_type"),
            confirm=True,
            audit="assistant.propose_record_payment",
        ),
        execute_phase=_phase(
            "critical_write",
            ("reservation_id", "amount", "method"),
            ("notes", "payment_type"),
            confirm=True,
            audit="assistant.execute_record_payment",
        ),
        inputs=(
            _inp(
                "reservation_id",
                aliases=("rid", "res_id"),
                schema_type="integer",
                description="Reservation to record payment against; None/omitted records a walk-in payment.",
                validation={"integer": True},
                resolved_fallbacks=("reservation.id",),
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "amount",
                schema_type="number",
                required=True,
                description="Payment amount; strictly positive.",
                validation={"exclusive_minimum": 0},
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "method",
                aliases=("payment_method",),
                schema_type="string",
                required=True,
                description="Payment method.",
                validation={"non_empty": True},
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "notes",
                schema_type="string",
                description="Payment notes.",
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "payment_type",
                schema_type="string",
                default="Payment",
                has_default=True,
                description="Payment type; defaults to 'Payment'.",
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
                normalize_applies_to=("propose_record_payment", "execute_record_payment"),
            ),
            _inp(
                "reference",
                schema_type="string",
                description="Optional payment reference.",
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "allocation_json",
                schema_type="object",
                default={},
                has_default=True,
                description="Payment allocation payload.",
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "shift_id",
                schema_type="integer",
                description="Cash shift id.",
                validation={"integer": True},
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
            _inp(
                "idempotency_key",
                schema_type="string",
                description="Service-level idempotency key; falls back to trusted context.",
                applies_to=("propose_record_payment", "preview_record_payment", "execute_record_payment"),
            ),
        ),
    ),
    "book_activity": _write(
        "book_activity",
        handler_ref="app_core.commands:_book_activity",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_book_activity",
        proposal_type="propose_book_activity",
        execute_type="execute_book_activity",
        preview_builder_ref="app_core.assistant.action_validation:preview_book_activity",
        executor_ref="app_core.assistant.actions:_exec_book_activity",
        required_slots=("reservation_id", "activity_id"),
        optional_slots=("quantity", "scheduled_at", "notes"),
        propose_phase=_phase(
            "safe_write",
            ("reservation_id", "activity_id"),
            ("quantity", "scheduled_at", "notes"),
            confirm=True,
            audit="assistant.propose_book_activity",
        ),
        execute_phase=_phase(
            "safe_write",
            ("reservation_id", "activity_id"),
            ("quantity", "scheduled_at", "notes"),
            confirm=True,
            audit="assistant.execute_book_activity",
        ),
        inputs=(
            _inp(
                "reservation_id",
                aliases=("rid", "res_id"),
                schema_type="integer",
                required=True,
                description="Reservation to attach the activity to.",
                validation={"integer": True},
                resolved_fallbacks=("reservation.id",),
                applies_to=("propose_book_activity", "preview_book_activity", "execute_book_activity"),
            ),
            _inp(
                "activity_id",
                aliases=("id",),
                schema_type="integer",
                required=True,
                description="Activity id.",
                validation={"integer": True},
                resolved_fallbacks=("activity.id",),
                applies_to=("propose_book_activity", "preview_book_activity", "execute_book_activity"),
            ),
            _inp(
                "quantity",
                aliases=("qty",),
                schema_type="integer",
                default=1,
                has_default=True,
                description="Number of bookings; strict positive integer; defaults to 1.",
                validation={"integer": True, "minimum": 1},
                applies_to=("propose_book_activity", "preview_book_activity", "execute_book_activity"),
            ),
            _inp(
                "scheduled_at",
                schema_type="string",
                description="Optional scheduled timestamp.",
                applies_to=("propose_book_activity", "preview_book_activity", "execute_book_activity"),
            ),
            _inp(
                "notes",
                schema_type="string",
                description="Optional booking notes.",
                applies_to=("propose_book_activity", "preview_book_activity", "execute_book_activity"),
            ),
        ),
    ),
    "create_reservation": _write(
        "create_reservation",
        handler_ref="app_core.commands:_create_reservation",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_create_reservation",
        proposal_type="propose_create_reservation",
        execute_type="execute_create_reservation",
        preview_builder_ref="app_core.assistant.action_validation:preview_create_reservation",
        executor_ref="app_core.assistant.actions:_exec_create_reservation",
        required_slots=("guest_name", "room_id", "check_in", "check_out", "rate"),
        optional_slots=("guest_id", "source", "rate_plan_id", "deposit"),
        propose_phase=_phase(
            "safe_write",
            ("guest_name", "room_id", "check_in", "check_out", "rate"),
            ("guest_id", "source", "rate_plan_id", "deposit"),
            confirm=True,
            audit="assistant.propose_create_reservation",
        ),
        execute_phase=_phase(
            "safe_write",
            ("guest_name", "room_id", "check_in", "check_out", "rate"),
            ("guest_id", "source", "rate_plan_id", "deposit"),
            confirm=True,
            audit="assistant.execute_create_reservation",
        ),
        inputs=(
            _inp(
                "guest_name",
                aliases=("name",),
                schema_type="string",
                description="Guest name; falls back to resolved guest name; guest_id alternative.",
                resolved_fallbacks=(
                    "guest.canonical_name",
                    "guest.name",
                    "guest_resolution.guest.canonical_name",
                    "guest_resolution.guest.name",
                ),
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "guest_id",
                schema_type="integer",
                description="Existing guest id; 'id' alias honored for propose/preview.",
                validation={"integer": True},
                resolved_fallbacks=("guest.id", "guest_resolution.guest.id"),
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "room_id",
                schema_type="integer",
                required=True,
                description="Room id; room/room_number alternative.",
                validation={"integer": True},
                resolved_fallbacks=("room.id",),
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "room_number",
                aliases=("room",),
                schema_type="string",
                description="Room number alternative to room_id.",
                resolved_fallbacks=("room.room_number",),
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "check_in",
                aliases=("check_in_date",),
                schema_type="string",
                required=True,
                description="Check-in date YYYY-MM-DD.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "check_out",
                aliases=("check_out_date",),
                schema_type="string",
                required=True,
                description="Check-out date YYYY-MM-DD.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "rate",
                aliases=("agreed_nightly_rate", "nightly_rate"),
                schema_type="number",
                required=True,
                description="Agreed nightly rate; falls back to room base_price; must be non-negative.",
                validation={"minimum": 0},
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "source",
                schema_type="string",
                default="Direct",
                has_default=True,
                description="Reservation source; defaults to 'Direct'.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "rate_plan_id",
                aliases=("plan_id",),
                schema_type="integer",
                description="Rate plan id.",
                validation={"integer": True},
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "deposit",
                aliases=("deposit_amount",),
                schema_type="number",
                default=0.0,
                has_default=True,
                description="Deposit amount; defaults to 0; must be non-negative.",
                validation={"minimum": 0},
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "source_detail",
                schema_type="string",
                description="Optional source detail.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "market_segment",
                schema_type="string",
                description="Optional market segment.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "booking_notes",
                schema_type="string",
                description="Optional booking notes.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
            _inp(
                "notes",
                schema_type="string",
                description="Optional notes; defaults to booking_notes.",
                applies_to=("propose_create_reservation", "preview_create_reservation", "execute_create_reservation"),
            ),
        ),
    ),
    "create_order": _write(
        "create_order",
        handler_ref="app_core.commands:_create_order",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_create_order",
        proposal_type="propose_create_order",
        execute_type="execute_create_order",
        preview_builder_ref="app_core.assistant.action_validation:preview_create_order",
        executor_ref="app_core.assistant.actions:_exec_create_order",
        required_slots=("customer_name", "items"),
        optional_slots=(
            "customer_email",
            "customer_phone",
            "fulfillment_type",
            "shipping_address",
            "billing_address",
            "scheduled_at",
            "check_in_date",
            "check_out_date",
            "notes",
            "currency",
            "payment_method",
            "source",
        ),
        propose_phase=_phase(
            "safe_write",
            ("customer_name", "items"),
            (
                "customer_email",
                "customer_phone",
                "fulfillment_type",
                "shipping_address",
                "billing_address",
                "scheduled_at",
                "check_in_date",
                "check_out_date",
                "notes",
                "currency",
                "payment_method",
                "source",
            ),
            confirm=True,
            audit="assistant.propose_create_order",
        ),
        execute_phase=_phase(
            "safe_write",
            ("customer_name", "items"),
            (
                "customer_email",
                "customer_phone",
                "fulfillment_type",
                "shipping_address",
                "billing_address",
                "scheduled_at",
                "check_in_date",
                "check_out_date",
                "notes",
                "currency",
                "payment_method",
                "source",
            ),
            confirm=True,
            audit="assistant.execute_create_order",
        ),
        inputs=(
            _inp(
                "customer_name",
                aliases=("name", "customer"),
                schema_type="string",
                required=True,
                description="Customer name.",
                validation={"non_empty": True},
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "customer_email",
                aliases=("email",),
                schema_type="string",
                description="Customer email.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "customer_phone",
                aliases=("phone",),
                schema_type="string",
                description="Customer phone.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "customer_id",
                schema_type="integer",
                description="Existing customer id, when known.",
                validation={"integer": True},
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "items",
                schema_type="array",
                required=True,
                description="Non-empty list of order lines: {product_id, quantity}.",
                validation={"non_empty": True},
                applies_to=_CREATE_ORDER_WORKFLOWS,
                nested=(
                    _inp(
                        "product_id",
                        aliases=("item_id", "inv_id", "inventory_item_id"),
                        schema_type="integer",
                        required=True,
                        description="Catalog product id.",
                        validation={"integer": True},
                    ),
                    _inp(
                        "quantity",
                        aliases=("qty",),
                        schema_type="integer",
                        required=True,
                        description="Strict positive integer.",
                        validation={"integer": True, "minimum": 1},
                    ),
                    _inp(
                        "context",
                        schema_type="object",
                        description="Optional per-line pricing parameters.",
                    ),
                    _inp(
                        "dynamic_parameters",
                        schema_type="object",
                        description="Optional per-line pricing parameters (alias of context).",
                    ),
                ),
            ),
            _inp(
                "fulfillment_type",
                aliases=("fulfillment",),
                schema_type="string",
                default="pickup",
                has_default=True,
                description="pickup | delivery | on_site | service; defaults to pickup.",
                validation={"non_empty": True},
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "shipping_address",
                schema_type="string",
                description="Required by the service for delivery orders.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "billing_address",
                schema_type="string",
                description="Optional billing address.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "scheduled_at",
                schema_type="string",
                description="Optional scheduled timestamp.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "check_in_date",
                schema_type="string",
                description="Optional stay check-in date for room orders.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "check_out_date",
                schema_type="string",
                description="Optional stay check-out date for room orders.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "notes",
                schema_type="string",
                description="Optional order notes.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "currency",
                schema_type="string",
                description="Optional currency override; defaults to the property currency.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "payment_method",
                aliases=("method",),
                schema_type="string",
                description="Optional payment method recorded on the order.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
            _inp(
                "source",
                schema_type="string",
                default="web",
                has_default=True,
                description="Order source; defaults to web.",
                applies_to=_CREATE_ORDER_WORKFLOWS,
            ),
        ),
    ),
    "record_order_payment": _write(
        "record_order_payment",
        handler_ref="app_core.commands:_record_order_payment",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_record_order_payment",
        proposal_type="propose_record_order_payment",
        execute_type="execute_record_order_payment",
        preview_builder_ref="app_core.assistant.action_validation:preview_record_order_payment",
        executor_ref="app_core.assistant.actions:_exec_record_order_payment",
        required_slots=("order_id", "method"),
        optional_slots=("amount", "staff", "currency"),
        propose_phase=_phase(
            "safe_write",
            ("order_id", "method"),
            ("amount", "staff", "currency"),
            confirm=True,
            audit="assistant.propose_record_order_payment",
        ),
        execute_phase=_phase(
            "safe_write",
            ("order_id", "method"),
            ("amount", "staff", "currency"),
            confirm=True,
            audit="assistant.execute_record_order_payment",
        ),
        inputs=(
            _inp(
                "order_id",
                aliases=("order",),
                schema_type="integer",
                required=True,
                description="Order to record payment against.",
                validation={"integer": True},
                resolved_fallbacks=("order.id",),
                applies_to=_RECORD_ORDER_PAYMENT_WORKFLOWS,
            ),
            _inp(
                "method",
                aliases=("payment_method",),
                schema_type="string",
                required=True,
                description="Payment method.",
                validation={"non_empty": True},
                applies_to=_RECORD_ORDER_PAYMENT_WORKFLOWS,
            ),
            _inp(
                "amount",
                schema_type="number",
                description="Payment amount; defaults to the order total; must be non-negative.",
                validation={"minimum": 0},
                applies_to=_RECORD_ORDER_PAYMENT_WORKFLOWS,
            ),
            _inp(
                "staff",
                schema_type="string",
                description="Staff member recording the payment; defaults to the acting user.",
                applies_to=_RECORD_ORDER_PAYMENT_WORKFLOWS,
            ),
            _inp(
                "currency",
                schema_type="string",
                description="Optional currency override.",
                applies_to=_RECORD_ORDER_PAYMENT_WORKFLOWS,
            ),
        ),
    ),
    "update_order_status": _write(
        "update_order_status",
        handler_ref="app_core.commands:_update_order_status",
        tier="safe_write",
        proofs=("ui_confirmation", "session_or_auth_context"),
        preview_type="preview_update_order_status",
        proposal_type="propose_update_order_status",
        execute_type="execute_update_order_status",
        preview_builder_ref="app_core.assistant.action_validation:preview_update_order_status",
        executor_ref="app_core.assistant.actions:_exec_update_order_status",
        required_slots=("order_id", "status"),
        optional_slots=("note",),
        propose_phase=_phase(
            "safe_write",
            ("order_id", "status"),
            ("note",),
            confirm=True,
            audit="assistant.propose_update_order_status",
        ),
        execute_phase=_phase(
            "safe_write",
            ("order_id", "status"),
            ("note",),
            confirm=True,
            audit="assistant.execute_update_order_status",
        ),
        inputs=(
            _inp(
                "order_id",
                aliases=("order",),
                schema_type="integer",
                required=True,
                description="Order to advance.",
                validation={"integer": True},
                resolved_fallbacks=("order.id",),
                applies_to=_UPDATE_ORDER_STATUS_WORKFLOWS,
            ),
            _inp(
                "status",
                aliases=("order_status", "new_status"),
                schema_type="string",
                required=True,
                description="Target status (forward-only lifecycle).",
                validation={"non_empty": True},
                applies_to=_UPDATE_ORDER_STATUS_WORKFLOWS,
            ),
            _inp(
                "note",
                aliases=("status_note",),
                schema_type="string",
                description="Optional status note.",
                applies_to=_UPDATE_ORDER_STATUS_WORKFLOWS,
            ),
        ),
    ),
}


# Canonical names that are sensitive (policy).  Generated, not re-listed.
def sensitive_action_types() -> set[str]:
    names: set[str] = set()
    for spec in CANONICAL_WRITES.values():
        names.add(spec.name)
        if spec.proposal_type:
            names.add(spec.proposal_type)
        if spec.execute_type:
            names.add(spec.execute_type)
    return names


def required_proofs() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for spec in CANONICAL_WRITES.values():
        proofs = list(spec.proofs)
        if spec.proposal_type:
            out[spec.proposal_type] = list(proofs)
        if spec.execute_type:
            out[spec.execute_type] = list(proofs)
    return out


def action_metadata() -> dict[str, dict[str, Any]]:
    """Generated ACTION_METADATA view over canonical write specs."""
    out: dict[str, dict[str, Any]] = {}
    for spec in CANONICAL_WRITES.values():
        for key, meta in spec.phase_metadata.items():
            out[key] = dict(meta)
    return out


def preview_builder_keys() -> list[str]:
    """Generated _PREVIEW_BUILDERS keys (preview/propose/execute workflow names)."""
    keys: list[str] = []
    for spec in CANONICAL_WRITES.values():
        for key in (spec.preview_type, spec.proposal_type, spec.execute_type):
            if key and key not in keys:
                keys.append(key)
    return keys


def action_map() -> dict[str, tuple[str, str | None]]:
    """Generated action_validation.ACTION_MAP view."""
    out: dict[str, tuple[str, str | None]] = {}
    for spec in CANONICAL_WRITES.values():
        # `preview_*`-only entries exist only where proposal-less preview is a
        # first-class action; preserve the original ACTION_MAP shape.
        if spec.preview_type and spec.preview_type in spec.phase_metadata:
            out[spec.preview_type] = (spec.preview_type, None)
        if spec.proposal_type:
            out[spec.proposal_type] = (spec.preview_type, spec.execute_type or None)
    return out


def executor_keys() -> list[str]:
    return [s.execute_type for s in CANONICAL_WRITES.values() if s.execute_type]


# ---------------------------------------------------------------------------
# Canonical shared input schema: aliases / defaults / validation
#
# One canonical schema per action; preview, proposal, and execution workflows
# are generated from it.  Helpers below are the single accessors; consumers
# (assistant schemas, normalization, executor argument mapping, execution
# validation, read-only preview) all read canonical `inputs`.
# ---------------------------------------------------------------------------

_WORKFLOW_PHASES = ("propose", "preview", "execute")

# `id` aliases honored outside canonical `aliases`, preserved from current
# consumers; kept canonical here, not re-listed per call site.
_GLOBAL_INPUT_ALIASES: dict[str, tuple[str, ...]] = {}


def canonical_action_name(action_type: str) -> str:
    """Map a workflow name (preview_/propose_/execute_/canonical) to canonical action."""
    at = str(action_type or "").strip()
    if not at:
        return ""
    for spec in CANONICAL_WRITES.values():
        if at == spec.name or at in (spec.preview_type, spec.proposal_type, spec.execute_type):
            return spec.name
    # conservative prefix strip for generated/unknown workflow names
    for prefix in _WORKFLOW_PHASES:
        marker = prefix + "_"
        if at.startswith(marker):
            return at[len(marker) :]
    return at


def canonical_write(action_type: str) -> UnifiedActionSpec | None:
    """Canonical write spec for a workflow/canonical name, if any."""
    return CANONICAL_WRITES.get(canonical_action_name(action_type))


def workflow_phase(action_type: str) -> str:
    at = str(action_type or "").strip()
    for prefix in _WORKFLOW_PHASES:
        if at.startswith(prefix + "_"):
            return prefix
    return ""


def canonical_inputs(action_type: str) -> tuple[ActionInputSpec, ...]:
    """Canonical shared input schema for a workflow/canonical name."""
    spec = canonical_write(action_type)
    return tuple(spec.inputs) if spec else ()


def input_spec(action_type: str, name: str) -> ActionInputSpec | None:
    for inp in canonical_inputs(action_type):
        if inp.name == name:
            return inp
    return None


def input_aliases(action_type: str, name: str) -> tuple[str, ...]:
    inp = input_spec(action_type, name)
    return tuple(inp.aliases) if inp else ()


def source_keys(action_type: str, name: str) -> tuple[str, ...]:
    """Canonical key + accepted aliases for reading an input (order-stable, deduped)."""
    inp = input_spec(action_type, name)
    keys: list[str] = []
    if inp is not None and inp.command_key:
        keys.append(inp.command_key)
    keys.append(name)
    if inp is not None:
        keys.extend(inp.aliases)
    keys.extend(_GLOBAL_INPUT_ALIASES.get(name, ()))
    out: list[str] = []
    for k in keys:
        if k and k not in out:
            out.append(k)
    return tuple(out)


def normalize_aliases(action_type: str, name: str) -> tuple[str, ...]:
    inp = input_spec(action_type, name)
    if inp is None or inp.normalize_aliases is None:
        return ()
    return tuple(inp.normalize_aliases)


def input_default(action_type: str, name: str, default: Any = None) -> Any:
    inp = input_spec(action_type, name)
    if inp is not None and inp.has_default:
        return inp.default
    return default


def input_validation(action_type: str, name: str) -> Mapping[str, Any]:
    inp = input_spec(action_type, name)
    return dict(inp.validation) if inp else {}


def _float_checked(value: object) -> float:
    if isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex)):
        return float(value)
    raise TypeError(f"Unsupported float conversion source: {type(value).__name__}")


def _is_integer_input(value: object) -> TypeGuard[int | float | str]:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        try:
            return value.is_integer()
        except (ValueError, OverflowError):
            return False
    if isinstance(value, str):
        s = value.strip()
        digits = s[1:] if s.startswith(("+", "-")) and len(s) > 1 else s
        return bool(digits) and digits.isdigit()
    return False


def _input_applies(inp: ActionInputSpec, action_type: str, attr: str) -> bool:
    restriction = getattr(inp, attr)
    if restriction is None:
        restriction = inp.applies_to
    if not restriction:
        return True
    at = str(action_type or "").strip()
    canonical = canonical_action_name(at)
    # Bare canonical-name queries address the whole action; workflows match
    # exactly by name or by phase keyword.
    if not at or at == canonical:
        return True
    phase = workflow_phase(at)
    return at in restriction or phase in restriction or canonical in restriction


def _json_schema_for_input(inp: ActionInputSpec) -> dict[str, Any]:
    """Render one canonical input as JSON Schema (plus canonical ``x-`` hints).

    The canonical ``validation`` mapping uses the shared checker's snake_case
    keys.  Standard JSON-Schema keywords are emitted *in addition* to the
    legacy ``x-validation`` payload so generated preview/execution consumers
    can validate without a second hand-maintained schema.  Unknown validation
    keys remain available under ``x-validation``.
    """
    schema: dict[str, Any] = {}
    if inp.schema_type:
        schema["type"] = inp.schema_type
    if inp.description:
        schema["description"] = inp.description
    if inp.has_default:
        schema["default"] = inp.default

    validation = dict(inp.validation or {})
    if validation:
        schema["x-validation"] = dict(validation)
    if "minimum" in validation:
        schema["minimum"] = validation["minimum"]
    if "maximum" in validation:
        schema["maximum"] = validation["maximum"]
    if "exclusive_minimum" in validation:
        schema["exclusiveMinimum"] = validation["exclusive_minimum"]
    if "exclusiveMinimum" in validation:
        schema["exclusiveMinimum"] = validation["exclusiveMinimum"]
    if "minLength" in validation:
        schema["minLength"] = validation["minLength"]
    if "maxLength" in validation:
        schema["maxLength"] = validation["maxLength"]
    if "minItems" in validation:
        schema["minItems"] = validation["minItems"]
    if "maxItems" in validation:
        schema["maxItems"] = validation["maxItems"]
    if validation.get("non_empty"):
        if inp.schema_type == "array":
            schema.setdefault("minItems", 1)
        elif inp.schema_type == "string":
            schema.setdefault("minLength", 1)
    for passthrough in ("enum", "pattern", "format"):
        if passthrough in validation:
            schema[passthrough] = validation[passthrough]

    if inp.aliases:
        schema["x-aliases"] = list(inp.aliases)
    if inp.command_key:
        schema["x-command-key"] = inp.command_key
    if inp.resolved_fallbacks:
        schema["x-resolved-fallbacks"] = list(inp.resolved_fallbacks)
    if inp.applies_to:
        schema["x-applies-to"] = list(inp.applies_to)

    if inp.nested:
        items: dict[str, Any] = {
            "type": "object",
            "properties": {n.name: _json_schema_for_input(n) for n in inp.nested},
            "additionalProperties": True,
        }
        nested_required = [n.name for n in inp.nested if n.required]
        if nested_required:
            items["required"] = nested_required
        schema["items"] = items
    return schema


def assistant_schema(action_type: str) -> dict[str, Any] | None:
    """Generated assistant JSON schema for a canonical action or workflow name.

    One canonical schema drives preview and execution; `required` reflects the
    workflow phase metadata when present, falling back to canonical `required`.
    Preview workflows never require execution-only proofs; schemas are pure
    data.  Read-only; generating a schema never mutates state.
    """
    at = str(action_type or "").strip()
    spec = canonical_write(at)
    if spec is None:
        return None
    applicable = [inp for inp in spec.inputs if _input_applies(inp, at, "applies_to")]
    properties = {inp.name: _json_schema_for_input(inp) for inp in applicable}
    required: list[str] = []
    # phase-level required slots (assistant metadata) first...
    phase = spec.phase_metadata.get(at) if isinstance(spec.phase_metadata, Mapping) else None
    if isinstance(phase, Mapping) and phase.get("required_slots"):
        required = [str(s) for s in phase.get("required_slots") or []]
    else:
        required = [inp.name for inp in applicable if inp.required]
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": True,
    }


def assistant_schemas() -> dict[str, dict[str, Any]]:
    """Generated assistant schemas for every canonical workflow name."""
    out: dict[str, dict[str, Any]] = {}
    for key in preview_builder_keys():
        schema = assistant_schema(key)
        if schema is not None:
            out[key] = schema
    return out


def _workflow_for_phase(action_type: str, phase: str) -> str:
    """Canonical workflow name for `phase` (``preview``/``execute``/``propose``)."""
    at = str(action_type or "").strip()
    spec = canonical_write(at)
    if spec is None:
        return ""
    if workflow_phase(at) == phase:
        return at
    if phase == "preview":
        return spec.preview_type
    if phase == "execute":
        return spec.execute_type
    if phase == "propose":
        return spec.proposal_type
    return ""


def preview_schema(action_type: str) -> dict[str, Any] | None:
    """Generated read-only preview schema for a canonical action/workflow name."""
    workflow = _workflow_for_phase(action_type, "preview")
    return assistant_schema(workflow) if workflow else None


def execution_schema(action_type: str) -> dict[str, Any] | None:
    """Generated execution schema for a canonical action/workflow name."""
    workflow = _workflow_for_phase(action_type, "execute")
    return assistant_schema(workflow) if workflow else None


def proposal_schema(action_type: str) -> dict[str, Any] | None:
    """Generated proposal schema for a canonical action/workflow name."""
    workflow = _workflow_for_phase(action_type, "propose")
    return assistant_schema(workflow) if workflow else None


def preview_schemas() -> dict[str, dict[str, Any]]:
    """Generated schemas for every ``preview_*`` workflow."""
    out: dict[str, dict[str, Any]] = {}
    for spec in CANONICAL_WRITES.values():
        if not spec.preview_type:
            continue
        schema = assistant_schema(spec.preview_type)
        if schema is not None:
            out[spec.preview_type] = schema
    return out


def execution_schemas() -> dict[str, dict[str, Any]]:
    """Generated schemas for every ``execute_*`` workflow."""
    out: dict[str, dict[str, Any]] = {}
    for spec in CANONICAL_WRITES.values():
        if not spec.execute_type:
            continue
        schema = assistant_schema(spec.execute_type)
        if schema is not None:
            out[spec.execute_type] = schema
    return out


def proposal_schemas() -> dict[str, dict[str, Any]]:
    """Generated schemas for every ``propose_*`` workflow."""
    out: dict[str, dict[str, Any]] = {}
    for spec in CANONICAL_WRITES.values():
        if not spec.proposal_type:
            continue
        schema = assistant_schema(spec.proposal_type)
        if schema is not None:
            out[spec.proposal_type] = schema
    return out


def executor_argument_map(execute_type: str) -> list[dict[str, Any]]:
    """Generated executor argument mapping from canonical inputs.

    Each entry: canonical execution `command_key`, accepted source keys
    (`source_keys`), `resolved_fallbacks`, `default`, `has_default`, and
    `validation`.  Pure data; used to build canonical execution arguments.
    """
    out: list[dict[str, Any]] = []
    for inp in canonical_inputs(execute_type):
        out.append(
            {
                "name": inp.name,
                "command_key": inp.command_key or inp.name,
                "source_keys": list(source_keys(execute_type, inp.name)),
                "aliases": list(inp.aliases),
                "default": inp.default,
                "has_default": inp.has_default,
                "required": inp.required,
                "resolved_fallbacks": list(inp.resolved_fallbacks),
                "validation": dict(inp.validation),
                "schema_type": inp.schema_type,
            }
        )
    return out


def resolve_resolved_path(resolved: Mapping[str, Any] | None, dotted: str) -> Any:
    """Read a dotted path (e.g. 'reservation.id', 'guest_resolution.guest.name') under `resolved`."""
    if not isinstance(resolved, Mapping):
        return None
    cur: Any = resolved
    for part in str(dotted).split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def pick_input(raw: Mapping[str, Any] | None, action_type: str, name: str, default: Any = None) -> Any:
    """Read a canonical input from raw args via canonical name + aliases (non-destructive)."""
    if not isinstance(raw, Mapping):
        return default
    for key in source_keys(action_type, name):
        if key in raw and raw[key] is not None:
            return raw[key]
    return default


def validate_action_inputs(action_type: str, raw: Mapping[str, Any] | None) -> list[str]:
    """Structural execution-validation messages derived from canonical inputs.

    This is a non-mutating, read-only check over canonical `inputs`.  The
    canonical command handlers remain authoritative for domain invariants
    (inside their transactions); this only reports canonical schema violations.
    """
    at = str(action_type or "").strip()
    spec = canonical_write(at)
    if spec is None or not spec.inputs:
        return []
    data = raw if isinstance(raw, Mapping) else {}
    errors: list[str] = []
    for inp in spec.inputs:
        if not _input_applies(inp, at, "applies_to"):
            continue
        value = pick_input(data, at, inp.name, default=None)
        if value is None or value == "":
            present = False
        elif inp.schema_type == "string":
            present = bool(str(value).strip())
        else:
            present = True
        if inp.required and not present:
            errors.append(f"{inp.name} is required")
            continue
        if not present:
            continue
        st = inp.schema_type
        numeric: float | None = None
        if st == "string":
            if not isinstance(value, str):
                errors.append(f"{inp.name} must be a string")
                continue
        elif st == "boolean":
            if not isinstance(value, bool):
                errors.append(f"{inp.name} must be a boolean")
                continue
        elif st == "array":
            if not isinstance(value, (list, tuple)):
                errors.append(f"{inp.name} must be an array")
                continue
        elif st == "object":
            if not isinstance(value, Mapping):
                errors.append(f"{inp.name} must be an object")
                continue
        if st == "integer":
            if not _is_integer_input(value):
                errors.append(f"{inp.name} must be an integer")
                continue
            try:
                numeric = float(value)
            except OverflowError:
                errors.append(f"{inp.name} must be finite")
                continue
            except (TypeError, ValueError):
                numeric = None
        elif st == "number":
            if isinstance(value, bool):
                errors.append(f"{inp.name} must be numeric")
                continue
            try:
                numeric = _float_checked(value)
            except OverflowError:
                errors.append(f"{inp.name} must be finite")
                continue
            except (TypeError, ValueError):
                errors.append(f"{inp.name} must be numeric")
                continue
            import math

            if not math.isfinite(numeric):
                errors.append(f"{inp.name} must be finite")
                continue
        if inp.validation.get("non_empty"):
            if st == "array":
                if not isinstance(value, (list, tuple)) or len(value) == 0:
                    errors.append(f"{inp.name} is required")
                    continue
            elif st == "object":
                if not isinstance(value, Mapping) or len(value) == 0:
                    errors.append(f"{inp.name} is required")
                    continue
            elif not str(value).strip():
                errors.append(f"{inp.name} is required")
                continue
        if numeric is None and st in {"integer", "number"}:
            try:
                numeric = _float_checked(value)
            except (TypeError, ValueError, OverflowError):
                numeric = None
        if numeric is not None:
            import math

            if not math.isfinite(numeric):
                errors.append(f"{inp.name} must be finite")
                continue
            if "minimum" in inp.validation and numeric < float(inp.validation["minimum"]):
                errors.append(f"{inp.name} must be >= {inp.validation['minimum']}")
            if "exclusive_minimum" in inp.validation and numeric <= float(inp.validation["exclusive_minimum"]):
                errors.append(f"{inp.name} must be > {inp.validation['exclusive_minimum']}")
            if "maximum" in inp.validation and numeric > float(inp.validation["maximum"]):
                errors.append(f"{inp.name} must be <= {inp.validation['maximum']}")
    return errors


# ---------------------------------------------------------------------------
# MCP actions (write-tier action tools; generated, never hand-listed)
# ---------------------------------------------------------------------------


def mcp_action_tools() -> dict[str, dict[str, Any]]:
    """Generated MCP action tools (formerly mcp_server.ACTION_PLACEHOLDER_TOOLS)."""
    return {
        "propose_action": {
            "name": "propose_action",
            "description": "Propose a write action for confirmation. Disabled unless SPMS_MCP_ALLOW_WRITES=true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action_type": {"type": "string", "description": "Action type to propose."},
                    "args": {"type": "object", "description": "Action arguments."},
                },
                "required": ["action_type"],
                "additionalProperties": True,
                # Generated canonical per-action schemas.  The MCP transport
                # keeps one `propose_action` tool; `action_type` selects which
                # generated preview/execution schema applies to `args`.
                "x-preview-schemas": preview_schemas(),
                "x-execution-schemas": execution_schemas(),
                "x-proposal-schemas": proposal_schemas(),
                "x-schemas": assistant_schemas(),
            },
            "read_only": False,
            "placeholder": True,
        },
        "confirm_action": {
            "name": "confirm_action",
            "description": "Confirm and execute a previously proposed action. Disabled unless SPMS_MCP_ALLOW_WRITES=true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action_id": {"type": "string", "description": "Pending action id."},
                    "proofs": {"type": "object", "description": "Confirmation/proof payload."},
                },
                "required": ["action_id"],
                "additionalProperties": True,
            },
            "read_only": False,
            "placeholder": True,
        },
        "cancel_action": {
            "name": "cancel_action",
            "description": "Cancel a previously proposed action. Disabled unless SPMS_MCP_ALLOW_WRITES=true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action_id": {"type": "string", "description": "Pending action id."},
                    "reason": {"type": "string", "description": "Optional cancellation reason."},
                },
                "required": ["action_id"],
                "additionalProperties": True,
            },
            "read_only": False,
            "placeholder": True,
        },
        "get_action_status": {
            "name": "get_action_status",
            "description": "Get status for a proposed/executed action. Disabled unless SPMS_MCP_ALLOW_WRITES=true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action_id": {"type": "string", "description": "Action id."},
                },
                "required": ["action_id"],
                "additionalProperties": True,
            },
            "read_only": False,
            "placeholder": True,
        },
    }


MCP_ACTION_NAMES = tuple(mcp_action_tools().keys())


# ---------------------------------------------------------------------------
# Unified registry: one object holding canonical specs from every layer.
# ---------------------------------------------------------------------------


@dataclass
class UnifiedRegistry:
    """One generated unified action registry.

    Canonical specs are registered once; every legacy name is a generated
    backward-compatible view, not a second source of truth.
    """

    _specs: dict[str, UnifiedActionSpec] = field(default_factory=dict)

    def register(self, spec: UnifiedActionSpec) -> UnifiedActionSpec:
        self._specs[spec.name] = spec
        return spec

    def attach_read_tool(self, spec: UnifiedActionSpec) -> UnifiedActionSpec:
        """Attach a read-tool schema to a name without clobbering a canonical command."""
        existing = self._specs.get(spec.name)
        if existing is not None and existing.kind == "command":
            merged = UnifiedActionSpec(
                name=existing.name,
                kind="command",
                description=existing.description or spec.description,
                handler_ref=existing.handler_ref,
                read_only=existing.read_only,
                permission=existing.permission,
                requires_confirmation=existing.requires_confirmation,
                requires_unlock=existing.requires_unlock,
                tier=existing.tier,
                sensitive=existing.sensitive,
                proofs=existing.proofs,
                idempotency_required=existing.idempotency_required,
                mcp_exposed=existing.mcp_exposed or spec.mcp_exposed,
                audit_action=existing.audit_action or spec.audit_action,
                preview_type=existing.preview_type,
                proposal_type=existing.proposal_type,
                execute_type=existing.execute_type,
                preview_builder_ref=existing.preview_builder_ref,
                executor_ref=existing.executor_ref,
                required_slots=existing.required_slots,
                optional_slots=existing.optional_slots,
                phase_metadata=existing.phase_metadata,
                inputs=existing.inputs,
                fn_ref=spec.fn_ref,
                parameters=spec.parameters,
                fn=spec.fn if spec.fn is not None else existing.fn,
                input_schema=existing.input_schema,
                placeholder=existing.placeholder,
            )
            self._specs[spec.name] = merged
            return merged
        self._specs[spec.name] = spec
        return spec

    def get(self, name: str) -> UnifiedActionSpec | None:
        return self._specs.get(str(name or "").strip())

    def has(self, name: str) -> bool:
        return str(name or "").strip() in self._specs

    def names(self) -> list[str]:
        return sorted(self._specs)

    def all(self) -> list[UnifiedActionSpec]:
        return [self._specs[k] for k in sorted(self._specs)]

    def where(
        self, *, kind: str | None = None, read_only: bool | None = None, mcp_exposed: bool | None = None
    ) -> list[UnifiedActionSpec]:
        out = self.all()
        if kind is not None:
            out = [s for s in out if s.kind == kind]
        if read_only is not None:
            out = [s for s in out if s.read_only == read_only]
        if mcp_exposed is not None:
            out = [s for s in out if s.mcp_exposed == mcp_exposed]
        return out


UNIFIED = UnifiedRegistry()

# Canonical write commands are registered once.
for _w in CANONICAL_WRITES.values():
    UNIFIED.register(_w)

# Canonical MCP action tools are generated, not hand-listed.
for _mcp_name, _mcp_schema in mcp_action_tools().items():
    UNIFIED.register(
        UnifiedActionSpec(
            name=_mcp_name,
            kind="mcp_action",
            description=str(_mcp_schema.get("description") or ""),
            read_only=False,
            mcp_exposed=True,
            placeholder=bool(_mcp_schema.get("placeholder", True)),
            input_schema=_mcp_schema.get("inputSchema"),
            tier="safe_write",
        )
    )
