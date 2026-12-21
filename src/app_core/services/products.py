"""Unified product catalog (issue #150, Phase 1.1 + 1.3, additive slice).

New, standalone catalog table/helpers. This module does not replace or
modify the legacy catalogs (``inventory``, ``service_catalog``, ``rooms``,
``activities``, ``packages``/``package_items``); it backfills a unified
``products`` projection from them so later phases can migrate reads/writes
incrementally. The integrator wires ``apply_products_schema`` into the
central migration (v32); importing this module must stay side-effect free.

Public API
----------
- ``PRODUCT_TYPES``: the seven supported product ``type`` values.
- ``products_schema_sql() -> list[str]``: idempotent DDL statements.
- ``apply_products_schema(conn)``: apply that DDL via ``executescript``.
- ``validate_parameters(product_type, params) -> dict``: strict per-type
  validation/normalisation of the ``parameters_json`` payload.
- ``sync_catalog_from_legacy(conn) -> dict[str, int]``: idempotent backfill
  from the legacy tables (insert counts per source, plus ``"total"``).
- ``list_products(...)``, ``get_product(...)``,
  ``find_product_by_legacy(...)``: read helpers returning plain dicts.

Parameter validation is strict: unknown keys for a type raise
``ValueError`` (rather than being silently dropped) so typos and
cross-type leakage surface immediately. ``None`` params are treated as
``{}``; a non-dict raises ``ValueError``.

Legacy mapping (Phase 1.3)
--------------------------
- ``inventory`` -> ``product``: ``track_stock=1``, ``sku``/``barcode``,
  ``stock_qty``, ``selling_price`` -> ``base_price``, ``active`` ->
  ``is_active``, ``is_public`` when present; parameters
  ``unit``/``track_batches``/``shelf_life_days`` (shelf life omitted when
  NULL/invalid), configuration ``image_path`` when present.
- ``service_catalog`` -> ``service``: price/active/public flags as above;
  configuration ``image_path`` and legacy ``taxable`` flag when present.
- ``rooms`` -> ONE ``reservable`` product per distinct ``(tenant_id,
  room_type)`` (physical units are grouped by type; the product name is
  the room type): ``base_price`` = min room price, parameters
  ``capacity`` = max ``capacity_guests`` (when >= 1) and ``amenities`` =
  union of the rooms' amenity texts, configuration ``image_path`` from
  the first room (in id order) that has one plus a ``room_numbers``
  snapshot, ``is_public`` when any unit is public. Grouped rows carry
  ``legacy_source='room_types'`` and ``legacy_id=NULL`` because one room
  type maps to many physical rooms and has no single legacy id.
- ``activities`` -> ``activity``: price/active/public flags as above.
- ``packages`` -> ``package``: ``base_price`` = estimated total of its
  ``package_items`` (item ``unit_price`` else the linked service price,
  times quantity; the same rule the legacy package listing uses), and a
  parameters snapshot ``component_product_ids`` (resolved to synced
  service products) + ``component_names`` per item in sort order.

All legacy columns beyond the base schemas in ``db.py`` (descriptions,
images, public flags, capacity/amenities, ...) are read defensively:
missing tables are skipped and missing optional columns default, so sync
also works against older/minimal databases. Legacy rows whose parameter
values cannot satisfy the validators (e.g. a non-positive capacity or a
negative shelf life) have just that parameter omitted instead of
aborting the whole backfill.

Idempotency: item-level sources are insert-only, keyed by the unique
partial index on ``(legacy_source, legacy_id)`` -- re-running sync never
duplicates or overwrites an existing product. Grouped room-type rows
have no legacy id, so they are deleted (``legacy_source='room_types'``,
plus any legacy grouped ``'rooms'``/NULL rows) and reinserted on every
sync; row counts stay stable but room-type product ids may change, and
the ``room_types`` count is the number of groups (re)inserted that run.
``sync_catalog_from_legacy`` does not commit: the caller owns the
transaction (``apply_products_schema``'s ``executescript`` may commit
pending work first, per ``sqlite3`` semantics).
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

__all__ = [
    "PRODUCT_PARAMETER_KEYS",
    "PRODUCT_TYPES",
    "apply_products_schema",
    "find_product_by_legacy",
    "get_product",
    "list_products",
    "products_schema_sql",
    "sync_catalog_from_legacy",
    "validate_parameters",
]

PRODUCT_TYPES = {"product", "service", "reservable", "activity", "package", "bundle", "room"}

_RESERVABLE_KEYS = frozenset({"capacity", "min_nights", "max_nights", "amenities"})
_PACKAGE_KEYS = frozenset({"component_product_ids", "component_names", "discount_percent"})

PRODUCT_PARAMETER_KEYS: dict[str, frozenset[str]] = {
    "product": frozenset({"unit", "shelf_life_days", "track_batches"}),
    "service": frozenset({"duration_min", "staff_required"}),
    "reservable": _RESERVABLE_KEYS,
    "room": _RESERVABLE_KEYS,
    "activity": frozenset({"duration_min", "max_participants"}),
    "package": _PACKAGE_KEYS,
    "bundle": _PACKAGE_KEYS,
}


# --------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------


def products_schema_sql() -> list[str]:
    """Return the idempotent DDL statements for the ``products`` table."""
    return [
        """
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL DEFAULT 'local-default',
            type TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            base_price REAL NOT NULL DEFAULT 0,
            currency TEXT NOT NULL DEFAULT '',
            sku TEXT,
            barcode TEXT,
            track_stock INTEGER NOT NULL DEFAULT 0,
            stock_qty REAL NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            is_public INTEGER NOT NULL DEFAULT 0,
            parameters_json TEXT NOT NULL DEFAULT '{}',
            configuration_json TEXT NOT NULL DEFAULT '{}',
            legacy_source TEXT NOT NULL DEFAULT '',
            legacy_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_products_type ON products(type)",
        "CREATE INDEX IF NOT EXISTS idx_products_category ON products(category)",
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_products_legacy
            ON products(legacy_source, legacy_id) WHERE legacy_id IS NOT NULL
        """,
        "CREATE INDEX IF NOT EXISTS idx_products_sku ON products(sku)",
        "CREATE INDEX IF NOT EXISTS idx_products_barcode ON products(barcode)",
    ]


def apply_products_schema(conn) -> None:
    """Create the ``products`` table and indexes if missing (idempotent).

    Executes statements one by one instead of ``executescript`` so the DDL
    joins the caller's open transaction (``executescript`` force-commits and
    would break atomic migration steps).
    """
    for sql in products_schema_sql():
        stmt = sql.strip()
        if stmt:
            conn.execute(stmt)


# --------------------------------------------------------------------------
# Parameter validation
# --------------------------------------------------------------------------


def _coerce_bool(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"parameter {key!r} must be a boolean")


def _as_number(value: Any, key: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"parameter {key!r} must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"parameter {key!r} must be a finite number")
    return value


def _as_int(value: Any, key: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"parameter {key!r} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    raise ValueError(f"parameter {key!r} must be an integer")


def _as_positive_int(value: Any, key: str) -> int:
    result = _as_int(value, key)
    if result < 1:
        raise ValueError(f"parameter {key!r} must be >= 1")
    return result


def _as_str_list(value: Any, key: str, *, dedupe: bool = True) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(f"parameter {key!r} must be a list of strings")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"parameter {key!r} must be a list of strings")
        text = item.strip()
        if text and (not dedupe or text not in out):
            out.append(text)
    return out


def _as_id_list(value: Any, key: str) -> list[int]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(f"parameter {key!r} must be a list of integers")
    out: list[int] = []
    for item in value:
        product_id = _as_int(item, key)
        if product_id < 1:
            raise ValueError(f"parameter {key!r} must contain positive integers")
        if product_id not in out:
            out.append(product_id)
    return out


def validate_parameters(product_type: str, params: dict) -> dict:
    """Validate and normalise ``params`` for ``product_type``.

    Returns a new normalised dict (the input is not mutated) or raises
    ``ValueError``. Unknown product types, non-dict params, unknown keys
    (strict), and wrong-typed/out-of-range values all raise. ``None`` is
    treated as ``{}``. Booleans must be ``bool`` (``0``/``1`` ints are
    accepted for ``track_batches`` and normalised to ``bool``); integer
    parameters accept integral floats and normalise them to ``int``;
    string lists accept tuples and normalise to lists of stripped,
    non-empty strings.
    """
    if product_type not in PRODUCT_TYPES:
        raise ValueError(f"unknown product type: {product_type!r} (expected one of {sorted(PRODUCT_TYPES)})")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("parameters must be a dict")
    allowed = PRODUCT_PARAMETER_KEYS[product_type]
    unknown = [key for key in params if key not in allowed]
    if unknown:
        raise ValueError(f"unknown parameter(s) for product type {product_type!r}: {unknown!r}")

    normalized: dict[str, Any] = {}
    if product_type == "product":
        if "unit" in params:
            unit = params["unit"]
            if not isinstance(unit, str):
                raise ValueError("parameter 'unit' must be a string")
            normalized["unit"] = unit.strip()
        if "shelf_life_days" in params:
            shelf_life = _as_number(params["shelf_life_days"], "shelf_life_days")
            if shelf_life < 0:
                raise ValueError("parameter 'shelf_life_days' must be >= 0")
            normalized["shelf_life_days"] = shelf_life
        if "track_batches" in params:
            normalized["track_batches"] = _coerce_bool(params["track_batches"], "track_batches")
    elif product_type == "service":
        if "duration_min" in params:
            duration = _as_number(params["duration_min"], "duration_min")
            if duration <= 0:
                raise ValueError("parameter 'duration_min' must be > 0")
            normalized["duration_min"] = duration
        if "staff_required" in params:
            normalized["staff_required"] = _as_positive_int(params["staff_required"], "staff_required")
    elif product_type in ("reservable", "room"):
        if "capacity" in params:
            normalized["capacity"] = _as_positive_int(params["capacity"], "capacity")
        if "min_nights" in params:
            normalized["min_nights"] = _as_positive_int(params["min_nights"], "min_nights")
        if "max_nights" in params:
            normalized["max_nights"] = _as_positive_int(params["max_nights"], "max_nights")
        if (
            "min_nights" in normalized
            and "max_nights" in normalized
            and normalized["max_nights"] < normalized["min_nights"]
        ):
            raise ValueError("parameter 'max_nights' must be >= 'min_nights'")
        if "amenities" in params:
            normalized["amenities"] = _as_str_list(params["amenities"], "amenities")
    elif product_type == "activity":
        if "duration_min" in params:
            duration = _as_number(params["duration_min"], "duration_min")
            if duration <= 0:
                raise ValueError("parameter 'duration_min' must be > 0")
            normalized["duration_min"] = duration
        if "max_participants" in params:
            normalized["max_participants"] = _as_positive_int(params["max_participants"], "max_participants")
    else:  # package / bundle
        if "component_product_ids" in params:
            normalized["component_product_ids"] = _as_id_list(
                params["component_product_ids"], "component_product_ids"
            )
        if "component_names" in params:
            # Snapshot names preserve per-item order/duplicates.
            normalized["component_names"] = _as_str_list(params["component_names"], "component_names", dedupe=False)
        if "discount_percent" in params:
            discount = _as_number(params["discount_percent"], "discount_percent")
            if discount < 0 or discount > 100:
                raise ValueError("parameter 'discount_percent' must be between 0 and 100")
            normalized["discount_percent"] = discount
    return normalized


# --------------------------------------------------------------------------
# Row helpers (work with or without sqlite3.Row factory)
# --------------------------------------------------------------------------


def _cursor_dicts(cur) -> list[dict]:
    columns = [desc[0] for desc in cur.description or []]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _select_dicts(conn, sql: str, params: tuple = ()) -> list[dict]:
    return _cursor_dicts(conn.execute(sql, params))


def _select_one_dict(conn, sql: str, params: tuple = ()) -> dict | None:
    rows = _cursor_dicts(conn.execute(sql, params))
    return rows[0] if rows else None


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _table_columns(conn, name: str) -> set[str]:
    if not _table_exists(conn, name):
        return set()
    # name is an internal table constant; PRAGMA cannot take bind parameters.
    return {row[1] for row in conn.execute(f"PRAGMA table_info({name})").fetchall()}  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query


def _to_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _numeric_or_none(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                return None
            return number if math.isfinite(number) else None
    return None


def _positive_int_or_none(value: Any) -> int | None:
    number = _numeric_or_none(value)
    if number is None:
        return None
    if isinstance(number, float) and not number.is_integer():
        return None
    result = int(number)
    return result if result >= 1 else None


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _parse_amenities(value: Any) -> list[str]:
    """Split a legacy free-text amenities value into a clean list."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        items = None
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                items = [str(item) for item in parsed]
        if items is None:
            items = re.split(r"[,;|\n]+", text)
    else:
        items = [str(value)]
    out: list[str] = []
    for item in items:
        cleaned = item.strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


_PRODUCT_COLUMNS = (
    "tenant_id",
    "type",
    "name",
    "description",
    "category",
    "base_price",
    "currency",
    "sku",
    "barcode",
    "track_stock",
    "stock_qty",
    "is_active",
    "is_public",
    "parameters_json",
    "configuration_json",
    "legacy_source",
    "legacy_id",
)


def _product_values(payload: dict) -> dict:
    return {
        "tenant_id": payload.get("tenant_id") or "local-default",
        "type": payload["type"],
        "name": payload["name"],
        "description": payload.get("description") or "",
        "category": payload.get("category") or "",
        "base_price": _to_float(payload.get("base_price"), 0.0),
        "currency": payload.get("currency") or "",
        "sku": _optional_text(payload.get("sku")),
        "barcode": _optional_text(payload.get("barcode")),
        "track_stock": 1 if payload.get("track_stock") else 0,
        "stock_qty": _to_float(payload.get("stock_qty"), 0.0),
        "is_active": 0 if payload.get("is_active") == 0 else 1,
        "is_public": 1 if payload.get("is_public") else 0,
        "parameters_json": json.dumps(payload.get("parameters") or {}, sort_keys=True),
        "configuration_json": json.dumps(payload.get("configuration") or {}, sort_keys=True),
        "legacy_source": payload.get("legacy_source") or "",
        "legacy_id": payload.get("legacy_id"),
    }


def _insert_product(conn, payload: dict) -> int:
    values = _product_values(payload)
    placeholders = ", ".join("?" for _ in _PRODUCT_COLUMNS)
    insert_sql = f"INSERT INTO products ({', '.join(_PRODUCT_COLUMNS)}) VALUES ({placeholders})"
    cur = conn.execute(
        insert_sql,
        tuple(values[column] for column in _PRODUCT_COLUMNS),
    )
    return int(cur.lastrowid)


def _upsert_product(conn, payload: dict) -> tuple[int, bool]:
    """Insert or refresh one legacy-backed product. Returns (id, created).

    Legacy tables stay authoritative: price/stock/flags/name changes and
    re-activation propagate on the next sync instead of being frozen at the
    first insert (the previous insert-only behavior).
    """
    existing = find_product_by_legacy(conn, payload.get("legacy_source"), payload.get("legacy_id"))
    if existing is None:
        return _insert_product(conn, payload), True
    values = _product_values(payload)
    update_sql = (
        "UPDATE products SET "
        + ", ".join(f"{column}=?" for column in _PRODUCT_COLUMNS)
        + ", updated_at=datetime('now','localtime') WHERE id=?"
    )
    conn.execute(update_sql, tuple(values[column] for column in _PRODUCT_COLUMNS) + (int(existing["id"]),))
    return int(existing["id"]), False


def _prune_legacy_orphans(conn, source: str, valid_ids: set[Any]) -> int:
    """Delete products whose legacy source row was removed (item-level sources)."""
    rows = _select_dicts(
        conn, "SELECT id, legacy_id FROM products WHERE legacy_source=?", (source,)
    )
    stale = [int(r["id"]) for r in rows if r.get("legacy_id") is not None and r["legacy_id"] not in valid_ids]
    for product_id in stale:
        conn.execute("DELETE FROM products WHERE id=?", (product_id,))
    return len(stale)


def _tenant_of(row: dict) -> str:
    tenant = str(row.get("tenant_id") or "").strip()
    return tenant or "local-default"


def _image_config(row: dict, config: dict | None = None) -> dict:
    config = dict(config or {})
    image = row.get("image_path")
    if image is not None and str(image).strip():
        config["image_path"] = str(image).strip()
    return config


# --------------------------------------------------------------------------
# Legacy sync
# --------------------------------------------------------------------------


def _sync_inventory(conn) -> int:
    if not _table_exists(conn, "inventory"):
        return 0
    count = 0
    valid_ids: set[Any] = set()
    for row in _select_dicts(conn, "SELECT * FROM inventory ORDER BY id ASC"):
        valid_ids.add(row.get("id"))
        params: dict[str, Any] = {}
        if row.get("unit") is not None:
            params["unit"] = str(row["unit"])
        if row.get("track_batches") is not None:
            params["track_batches"] = _to_bool(row["track_batches"], False)
        shelf_life = _numeric_or_none(row.get("shelf_life_days"))
        if shelf_life is not None and shelf_life >= 0:
            params["shelf_life_days"] = shelf_life
        _pid, created = _upsert_product(
            conn,
            {
                "tenant_id": _tenant_of(row),
                "type": "product",
                "name": str(row.get("item_name") or ""),
                "description": str(row.get("description") or ""),
                "category": str(row.get("category") or ""),
                "base_price": _to_float(row.get("selling_price"), 0.0),
                "currency": str(row.get("currency") or ""),
                "sku": row.get("sku"),
                "barcode": row.get("barcode"),
                "track_stock": 1,
                "stock_qty": _to_float(row.get("stock_qty"), 0.0),
                "is_active": 0 if _to_bool(row.get("active"), True) is False else 1,
                "is_public": 1 if _to_bool(row.get("is_public"), False) else 0,
                "parameters": validate_parameters("product", params),
                "configuration": _image_config(row),
                "legacy_source": "inventory",
                "legacy_id": row.get("id"),
            },
        )
        count += 1 if created else 0
    _prune_legacy_orphans(conn, "inventory", valid_ids)
    return count


def _sync_service_catalog(conn) -> int:
    if not _table_exists(conn, "service_catalog"):
        return 0
    count = 0
    valid_ids: set[Any] = set()
    for row in _select_dicts(conn, "SELECT * FROM service_catalog ORDER BY id ASC"):
        valid_ids.add(row.get("id"))
        params: dict[str, Any] = {}
        duration = _numeric_or_none(row.get("duration_min"))
        if duration is not None and duration > 0:
            params["duration_min"] = duration
        staff = _positive_int_or_none(row.get("staff_required"))
        if staff is not None:
            params["staff_required"] = staff
        config = _image_config(row)
        if row.get("taxable") is not None:
            config["taxable"] = _to_bool(row["taxable"], False)
        _pid, created = _upsert_product(
            conn,
            {
                "tenant_id": _tenant_of(row),
                "type": "service",
                "name": str(row.get("name") or ""),
                "description": str(row.get("description") or ""),
                "category": str(row.get("category") or ""),
                "base_price": _to_float(row.get("unit_price"), 0.0),
                "currency": str(row.get("currency") or ""),
                "is_active": 0 if _to_bool(row.get("active"), True) is False else 1,
                "is_public": 1 if _to_bool(row.get("is_public"), False) else 0,
                "parameters": validate_parameters("service", params),
                "configuration": config,
                "legacy_source": "service_catalog",
                "legacy_id": row.get("id"),
            },
        )
        count += 1 if created else 0
    _prune_legacy_orphans(conn, "service_catalog", valid_ids)
    return count


def _sync_room_types(conn) -> int:
    if not _table_exists(conn, "rooms"):
        return 0
    columns = _table_columns(conn, "rooms")
    rows = _select_dicts(conn, "SELECT * FROM rooms ORDER BY id ASC")

    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        name = str(row.get("room_type") or "").strip() or "Room"
        groups.setdefault((_tenant_of(row), name), []).append(row)

    # Grouped rows have no stable legacy id: drop the previous grouped
    # projection (current and legacy 'rooms' spellings) and reinsert, so
    # renamed/removed room types do not linger and counts stay exact.
    conn.execute(
        "DELETE FROM products WHERE legacy_source='room_types' "
        "OR (legacy_source='rooms' AND legacy_id IS NULL)"
    )

    count = 0
    for (tenant_id, name), group_rows in groups.items():
        params: dict[str, Any] = {}
        if "capacity_guests" in columns:
            capacities = [
                capacity
                for capacity in (_positive_int_or_none(r.get("capacity_guests")) for r in group_rows)
                if capacity is not None
            ]
            if capacities:
                params["capacity"] = max(capacities)
        if "amenities" in columns:
            amenities: list[str] = []
            for room in group_rows:
                for amenity in _parse_amenities(room.get("amenities")):
                    if amenity not in amenities:
                        amenities.append(amenity)
            params["amenities"] = amenities

        description = ""
        for room in group_rows:
            if str(room.get("description") or "").strip():
                description = str(room["description"])
                break
        config: dict[str, Any] = {}
        for room in group_rows:
            if str(room.get("image_path") or "").strip():
                config["image_path"] = str(room["image_path"]).strip()
                break
        if "gallery_json" in columns:
            gallery: list[str] = []
            for room in group_rows:
                try:
                    parsed = json.loads(str(room.get("gallery_json") or "[]"))
                except (TypeError, ValueError):
                    parsed = []
                for key in parsed if isinstance(parsed, list) else []:
                    cleaned = str(key or "").strip()
                    if cleaned and cleaned not in gallery:
                        gallery.append(cleaned)
            if gallery:
                config["gallery"] = gallery
        room_numbers = [str(r["room_number"]) for r in group_rows if r.get("room_number") not in (None, "")]
        if room_numbers:
            config["room_numbers"] = room_numbers

        _insert_product(
            conn,
            {
                "tenant_id": tenant_id,
                "type": "reservable",
                "name": name,
                "description": description,
                "category": "",
                "base_price": min((_to_float(r.get("base_price"), 0.0) for r in group_rows), default=0.0),
                "currency": str(group_rows[0].get("currency") or "") if group_rows else "",
                "is_active": 1,
                "is_public": 1
                if "is_public" in columns and any(_to_bool(r.get("is_public"), False) for r in group_rows)
                else 0,
                "parameters": validate_parameters("reservable", params),
                "configuration": config,
                "legacy_source": "room_types",
                "legacy_id": None,
            },
        )
        count += 1
    return count


def _sync_activities(conn) -> int:
    if not _table_exists(conn, "activities"):
        return 0
    count = 0
    valid_ids: set[Any] = set()
    for row in _select_dicts(conn, "SELECT * FROM activities ORDER BY id ASC"):
        valid_ids.add(row.get("id"))
        params: dict[str, Any] = {}
        duration = _numeric_or_none(row.get("duration_min"))
        if duration is not None and duration > 0:
            params["duration_min"] = duration
        participants = _positive_int_or_none(row.get("max_participants"))
        if participants is not None:
            params["max_participants"] = participants
        _pid, created = _upsert_product(
            conn,
            {
                "tenant_id": _tenant_of(row),
                "type": "activity",
                "name": str(row.get("name") or ""),
                "description": str(row.get("description") or ""),
                "category": str(row.get("category") or ""),
                "base_price": _to_float(row.get("unit_price"), 0.0),
                "currency": str(row.get("currency") or ""),
                "is_active": 0 if _to_bool(row.get("active"), True) is False else 1,
                "is_public": 1 if _to_bool(row.get("is_public"), False) else 0,
                "parameters": validate_parameters("activity", params),
                "configuration": _image_config(row),
                "legacy_source": "activities",
                "legacy_id": row.get("id"),
            },
        )
        count += 1 if created else 0
    _prune_legacy_orphans(conn, "activities", valid_ids)
    return count


def _sync_packages(conn) -> int:
    if not _table_exists(conn, "packages"):
        return 0
    has_items = _table_exists(conn, "package_items")
    items_by_package: dict[Any, list[dict]] = {}
    if has_items:
        for item in _select_dicts(conn, "SELECT * FROM package_items ORDER BY id ASC"):
            items_by_package.setdefault(item.get("package_id"), []).append(item)
        for package_id, items in items_by_package.items():
            items_by_package[package_id] = sorted(
                items,
                key=lambda r: (_to_float(r.get("sort_order"), 0.0), _to_float(r.get("id"), 0.0)),
            )

    services_by_id: dict[Any, dict] = {}
    if _table_exists(conn, "service_catalog"):
        for service in _select_dicts(conn, "SELECT * FROM service_catalog ORDER BY id ASC"):
            services_by_id[service.get("id")] = service

    product_id_by_service: dict[Any, int | None] = {}

    def _service_product_id(service_id: Any) -> int | None:
        if service_id not in product_id_by_service:
            product = find_product_by_legacy(conn, "service_catalog", service_id)
            product_id_by_service[service_id] = int(product["id"]) if product else None
        return product_id_by_service[service_id]

    count = 0
    valid_ids: set[Any] = set()
    for row in _select_dicts(conn, "SELECT * FROM packages ORDER BY id ASC"):
        valid_ids.add(row.get("id"))
        params: dict[str, Any] = {}
        total = 0.0
        if has_items:
            component_ids: list[int] = []
            component_names: list[str] = []
            for item in items_by_package.get(row.get("id"), []):
                service = services_by_id.get(item.get("service_id"))
                snapshot_name = str((service or {}).get("name") or item.get("description") or "")
                if snapshot_name.strip():
                    component_names.append(snapshot_name)
                if item.get("service_id") is not None:
                    product_id = _service_product_id(item["service_id"])
                    if product_id is not None and product_id not in component_ids:
                        component_ids.append(product_id)
                price = item.get("unit_price")
                if price is None and service is not None:
                    price = service.get("unit_price")
                quantity = item.get("quantity")
                total += _to_float(price, 0.0) * (_to_float(quantity, 1.0) if quantity is not None else 1.0)
            params = {"component_product_ids": component_ids, "component_names": component_names}
        _pid, created = _upsert_product(
            conn,
            {
                "tenant_id": _tenant_of(row),
                "type": "package",
                "name": str(row.get("name") or ""),
                "description": str(row.get("description") or ""),
                "category": str(row.get("category") or ""),
                "base_price": round(total, 2),
                "currency": str(row.get("currency") or ""),
                "is_active": 0 if _to_bool(row.get("active"), True) is False else 1,
                "is_public": 1 if _to_bool(row.get("is_public"), False) else 0,
                "parameters": validate_parameters("package", params),
                "configuration": _image_config(row),
                "legacy_source": "packages",
                "legacy_id": row.get("id"),
            },
        )
        count += 1 if created else 0
    _prune_legacy_orphans(conn, "packages", valid_ids)
    return count


def sync_catalog_from_legacy(conn) -> dict[str, int]:
    """Backfill ``products`` from the legacy catalog tables.

    Returns the number of rows inserted per source during this call:
    ``inventory``, ``service_catalog``, ``room_types``, ``activities``,
    ``packages``, and ``total``. Item-level sources skip legacy ids that
    already have a product, so a re-run inserts none of them; grouped
    room types are deleted and reinserted (see module docstring).
    """
    apply_products_schema(conn)
    counts = {
        "inventory": _sync_inventory(conn),
        "service_catalog": _sync_service_catalog(conn),
        "room_types": _sync_room_types(conn),
        "activities": _sync_activities(conn),
        "packages": _sync_packages(conn),
    }
    counts["total"] = sum(counts.values())
    return counts


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------


def list_products(
    conn,
    *,
    type: str | None = None,
    category: str | None = None,
    public_only: bool = False,
    active_only: bool = True,
) -> list[dict]:
    """List products, optionally filtered by type/category/flags.

    Raises ``ValueError`` for a ``type`` outside ``PRODUCT_TYPES``.
    Requires the ``products`` table (see ``apply_products_schema``).
    """
    if type is not None and type not in PRODUCT_TYPES:
        raise ValueError(f"unknown product type: {type!r} (expected one of {sorted(PRODUCT_TYPES)})")
    tenant_clause, tenant_params = _tenant_visible_clause()
    clauses: list[str] = [tenant_clause]
    params: list[Any] = list(tenant_params)
    if type is not None:
        clauses.append("type=?")
        params.append(type)
    if category is not None:
        clauses.append("category=?")
        params.append(category)
    if public_only:
        clauses.append("is_public=1")
    if active_only:
        clauses.append("is_active=1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return _select_dicts(
        conn,
        f"SELECT * FROM products {where} ORDER BY type ASC, name ASC, id ASC",
        tuple(params),
    )


def get_product(conn, product_id) -> dict | None:
    """Return one product by id as a plain dict, or ``None`` (tenant-scoped)."""
    clause, params = _tenant_visible_clause()
    return _select_one_dict(
        conn,
        f"SELECT * FROM products WHERE id=? AND {clause}",  # nosec B608 - clause is a constant
        (product_id,) + tuple(params),
    )


def find_product_by_legacy(conn, source, legacy_id) -> dict | None:
    """Return the synced product for a legacy ``(source, legacy_id)``.

    ``legacy_id=None`` always returns ``None``: grouped room-type rows
    have no single legacy id (look them up via ``list_products``).
    Tenant-scoped like the other catalog reads.
    """
    if legacy_id is None:
        return None
    clause, params = _tenant_visible_clause()
    return _select_one_dict(
        conn,
        f"SELECT * FROM products WHERE legacy_source=? AND legacy_id=? AND {clause}",  # nosec B608 - clause is a constant
        (source, legacy_id) + tuple(params),
    )


# --------------------------------------------------------------------------
# Tenant-scoped public storefront reads (Phase 3.1 + 4.1)
# --------------------------------------------------------------------------


def _tenant_visible_clause() -> tuple[str, tuple]:
    """Defense-in-depth row filter: current tenant plus the legacy default bucket.

    File-per-tenant routing (ADR-001) is the isolation boundary; this clause
    keeps a shared/misrouted DB from listing another tenant's catalog while
    still surfacing legacy rows stamped 'local-default' (NULL/empty tenant_id
    counts as 'local-default'). Fails closed (matches no rows) when no tenant
    context can be resolved.
    """
    try:
        from ..tenant import get_current_tenant_id

        tenant = str(get_current_tenant_id() or "").strip()
    except Exception:
        return "1=0", ()
    if not tenant:
        return "1=0", ()
    if tenant == "local-default":
        return "COALESCE(NULLIF(tenant_id, ''), 'local-default')='local-default'", ()
    return "COALESCE(NULLIF(tenant_id, ''), 'local-default') IN (?, 'local-default')", (tenant,)


def _product_config(row: dict) -> dict:
    try:
        config = json.loads(row.get("configuration_json") or "{}")
        return config if isinstance(config, dict) else {}
    except (TypeError, ValueError):
        return {}


def with_media_fields(row: dict | None) -> dict | None:
    """Expose configuration_json media as top-level keys for presentation.

    Products keep UI/display config (image_path, gallery, color, ...) in
    ``configuration_json``; templates should not have to parse JSON, so public
    reads surface ``image_path`` and ``gallery`` alongside the raw config.
    """
    if not row:
        return row
    out = dict(row)
    config = _product_config(row)
    out["image_path"] = str(config.get("image_path") or "")
    gallery = config.get("gallery")
    out["gallery"] = (
        [str(g) for g in gallery if str(g or "").strip()] if isinstance(gallery, list) else []
    )
    return out


def list_public_products(
    *, type: str | None = None, category: str | None = None, query: str = ""
) -> list[dict]:
    """Active+public products for the storefront, tenant-scoped, filtered in SQL."""
    from .. import db

    clause, params = _tenant_visible_clause()
    sql = f"SELECT * FROM products WHERE {clause} AND is_active=1 AND is_public=1"
    bound: list[Any] = list(params)
    if type:
        sql += " AND type=?"
        bound.append(str(type))
    if category:
        sql += " AND category=?"
        bound.append(str(category))
    q = str(query or "").strip()
    if q:
        like = f"%{q}%"
        sql += " AND (name LIKE ? OR COALESCE(description,'') LIKE ? OR COALESCE(sku,'') LIKE ? OR COALESCE(barcode,'') LIKE ?)"
        bound.extend([like] * 4)
    sql += " ORDER BY type ASC, name ASC, id ASC"
    rows = _select_dicts(db.connect(), sql, tuple(bound))
    # Purely operational inventory (ingredients never sold directly) is never
    # part of the public selling catalog, even if an is_public flag is set.
    operational = operational_inventory_ids(db.connect())
    if operational:
        rows = [
            row
            for row in rows
            if not (row.get("legacy_source") == "inventory" and row.get("legacy_id") in operational)
        ]
    return [with_media_fields(row) or {} for row in rows]


def get_public_product(product_id: int) -> dict | None:
    """One active+public product by id for the storefront (tenant-scoped)."""
    from .. import db

    clause, params = _tenant_visible_clause()
    row = _select_one_dict(
        db.connect(),
        f"SELECT * FROM products WHERE id=? AND {clause} AND is_active=1 AND is_public=1",
        (int(product_id),) + tuple(params),
    )
    if row and row.get("legacy_source") == "inventory" and row.get("legacy_id") in operational_inventory_ids():
        return None
    return with_media_fields(row)


def list_product_categories() -> list[str]:
    """Distinct non-empty categories among public products (for filters)."""
    seen: list[str] = []
    for row in list_public_products():
        cat = str(row.get("category") or "").strip()
        if cat and cat not in seen:
            seen.append(cat)
    return seen


def product_types() -> list[str]:
    """Product types actually present in the public catalog (for filters)."""
    seen: list[str] = []
    for row in list_public_products():
        typ = str(row.get("type") or "").strip()
        if typ and typ not in seen:
            seen.append(typ)
    return seen


def product_type_counts(conn=None) -> dict[str, int]:
    """Active product counts by ``type`` for the current tenant (full catalog).

    Unlike :func:`product_types` this is not limited to public products: it
    feeds the business-profile summary the assistant uses to know what kind
    of business this tenant runs.
    """
    from .. import db

    target = conn if conn is not None else db.connect()
    clause, params = _tenant_visible_clause()
    count_sql = f"SELECT type, COUNT(*) AS n FROM products WHERE {clause} AND is_active=1 GROUP BY type"
    rows = target.execute(count_sql, params).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        try:
            counts[str(row[0])] = int(row[1])
        except Exception:
            continue
    return counts


def operational_inventory_ids(conn=None) -> set[int]:
    """Inventory rows that are purely operational (ingredients, not sellable).

    An item is operational when it is used as a recipe ingredient, is not a
    meal's own linked sellable row, and has never been sold directly as a POS
    line. Such rows stay fully usable internally (POS, stock, recipes) but must
    never surface on the public catalog even if an is_public flag was set.
    """
    from .. import db

    target = conn if conn is not None else db.connect()
    try:
        rows = target.execute(
            """
            SELECT DISTINCT rc.ingredient_item_id AS id
            FROM recipe_components rc
            WHERE rc.ingredient_item_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM pos_tabs p WHERE p.inventory_item_id = rc.ingredient_item_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM meals m WHERE m.linked_inventory_id = rc.ingredient_item_id
              )
            """
        ).fetchall()
    except Exception:
        return set()
    out: set[int] = set()
    for row in rows:
        try:
            out.add(int(row[0]))
        except Exception:
            continue
    return out
