"""Property manager — business logic, ledger, validation, security."""

import hashlib
import secrets
import os
import platform
import subprocess
import socket
import re
import difflib
import json
import logging
import sqlite3
import contextvars
import csv
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, TypeVar, cast, overload

from .. import db, paths
from .. import barcodes

import sys as _sys

T = TypeVar("T")

logger = logging.getLogger(__name__)


@overload
def _svc_attr(name: str, default: None = None) -> object | None: ...


@overload
def _svc_attr(name: str, default: T) -> T: ...


def _svc_attr(name: str, default: object | None = None) -> object | None:
    try:
        svc = _sys.modules.get("app_core.services")
        if svc is not None and hasattr(svc, name):
            return getattr(svc, name)
    except Exception:
        pass
    return vars(_sys.modules[__name__]).get(name, default)


BASE_DIR = paths.BASE_DIR
DATA_DIR = paths.DATA_DIR
EXPORT_DIR = paths.EXPORT_DIR
INVOICE_DIR = paths.INVOICE_DIR


def _current_tenant_slug() -> str:
    """Filesystem slug for the current tenant ('' for the default tenant)."""
    try:
        from app_core import tenant as _tenant

        key = _tenant.normalize_tenant_key(_tenant.get_current_tenant_id(), default=_tenant.DEFAULT_TENANT_ID)
        if key == _tenant.DEFAULT_TENANT_ID:
            return ""
        return _tenant.safe_tenant_slug(key)
    except Exception:
        return ""


def _exports_dir():
    # Pure path resolution (no mkdir): creating tenants/<slug>/ here would
    # materialize an unprovisioned tenant DB on the next routed connect().
    slug = _current_tenant_slug()
    if not slug:
        return EXPORT_DIR
    return paths.tenant_export_dir(slug)


def _invoices_dir():
    slug = _current_tenant_slug()
    if not slug:
        return INVOICE_DIR
    return paths.tenant_invoice_dir(slug)


def _analytics_dir():
    slug = _current_tenant_slug()
    if not slug:
        return _svc_attr("ANALYTICS_EXPORT_DIR", ANALYTICS_EXPORT_DIR)
    return _exports_dir() / "analytics"
CURRENCY = "EGP"
DATE_FMT = "%Y-%m-%d"
DATETIME_FMT = "%Y-%m-%d %H:%M:%S"

GIFT_SALT = "_SUKOON_SECURE_SALT_2026"
LEGACY_GIFT_ATTRIBUTION = "Gifted with love from Michael Helmy to Sukoon Camp"
LEGACY_GIFT_HASH = hashlib.sha256((LEGACY_GIFT_ATTRIBUTION + GIFT_SALT).encode()).hexdigest()
# Backward-compatible aliases
GIFT_ATTRIBUTION = LEGACY_GIFT_ATTRIBUTION
GIFT_HASH = LEGACY_GIFT_HASH

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


def gift_attribution_for(name):
    name = (name or "My Property").strip() or "My Property"
    return f"Gifted with love from Michael Helmy to {name}"


def gift_hash_for(attribution_text):
    return hashlib.sha256(((attribution_text or "") + GIFT_SALT).encode()).hexdigest()


def get_app_display_name():
    for key in ("app_display_name", "property_name"):
        val = (get_setting(key, "") or "").strip()
        if val and val != "Sukoon Camp":
            return val
    val = (get_setting("property_name", "") or "").strip()
    return val or "My Property"


def get_app_tagline():
    return (get_setting("app_tagline", "") or "").strip()


def get_loading_animation():
    val = (get_setting("loading_animation", "reveal") or "reveal").strip().lower()
    return val if val in {"reveal", "typewriter", "wave", "pulse", "none"} else "reveal"


def is_branding_configured():
    return (get_setting("branding_configured", "false") or "false").lower() == "true"


def get_gift_attribution():
    return gift_attribution_for(get_app_display_name())


# ═══════════════════════════════════════════════════════════════════════════
# HARDENING HELPERS (rounding / traceability / safe file+print boundaries)
# ═══════════════════════════════════════════════════════════════════════════

_MONEY_Q = 0.01
_QTY_Q = 0.0001


def _round_money(value):
    try:
        return round(float(value or 0) + 0.0, 2)
    except Exception:
        return 0.0


def _round_qty(value):
    try:
        return round(float(value or 0) + 0.0, 4)
    except Exception:
        return 0.0


def _qty_eq(a, b, eps=1e-9):
    return abs(float(a or 0) - float(b or 0)) <= eps


def _traceability_text(lot_code=None, batch_id=None, expiry_date=None, received_at=None):
    parts = []
    if lot_code:
        parts.append(f"lot {lot_code}")
    if batch_id not in (None, "", 0):
        parts.append(f"batch #{batch_id}")
    if expiry_date:
        parts.append(f"exp {expiry_date}")
    if received_at:
        recv = str(received_at)
        parts.append(f"rcv {recv[:19]}")
    return ", ".join(parts)


def _allowed_print_roots():
    roots = [EXPORT_DIR, INVOICE_DIR, DATA_DIR, _exports_dir(), _invoices_dir()]
    try:
        roots.extend([paths.DATA_DIR, paths.EXPORT_DIR, paths.INVOICE_DIR])
    except Exception:
        pass
    out = []
    for r in roots:
        try:
            rr = Path(r).resolve()
            # never allow filesystem root as an approved print root
            if rr == rr.parent:
                continue
            out.append(rr)
        except Exception:
            pass
    # de-dup while preserving order
    seen = set()
    uniq = []
    for r in out:
        s = str(r)
        if s not in seen:
            uniq.append(r)
            seen.add(s)
    return uniq


def _is_under_allowed_root(path_obj):
    try:
        raw = str(path_obj or "")
        if "\x00" in raw:
            return False
        p = Path(raw).resolve()
    except Exception:
        return False
    for root in _allowed_print_roots():
        try:
            rel = p.relative_to(root)
            # Reconstruct from trusted root to avoid using tainted path flows.
            safe_p = (root / rel).resolve()
            if safe_p == p and (safe_p == root or root in safe_p.parents):
                return True
        except Exception:
            continue
    return False


def _sanitize_command_arg(value, label="value"):
    s = str(value or "")
    if "\x00" in s or "\n" in s or "\r" in s:
        raise ValueError(f"Invalid {label}.")
    return s


# ═══════════════════════════════════════════════════════════════════════════
# SETTINGS CATALOG / SEED DATA / i18n (extracted for clarity)
# ═══════════════════════════════════════════════════════════════════════════

from ._seed_data import SETTINGS_CATALOG, _SEED, _AR

_lang = "en"


def t(key: str, **kw) -> str:
    s = _AR.get(key, key) if _lang == "ar" else key
    return s.format(**kw) if kw else s


def set_language(lang):
    global _lang
    _lang = lang if lang in ("en", "ar") else "en"


# ═══════════════════════════════════════════════════════════════════════════
# INIT / SEED
# ═══════════════════════════════════════════════════════════════════════════


def get_language():
    return _lang


def init_db():
    """Create/migrate schema. Seeds only on first-ever launch."""
    fresh = db.is_fresh()
    action = db.migrate()
    if fresh:
        _seed_defaults()
    elif action == "created":
        _seed_defaults()
    _ensure_metadata()
    migrate_branding_if_needed()
    # Keep the unified products projection in step with the legacy catalog
    # (fresh installs seed AFTER the v32 migration ran, so without this the
    # storefront/product catalog would stay empty forever).
    try:
        from app_core.services.products import sync_catalog_from_legacy

        with db.transaction() as conn:
            sync_catalog_from_legacy(conn)
    except Exception:
        pass  # best-effort projection; legacy tables stay authoritative


def migrate_branding_if_needed():
    """Preserve legacy installs; avoid forcing wizard on existing branded DBs."""
    try:
        if (get_setting("branding_configured", "false") or "false").lower() == "true":
            return
        prop = (get_setting("property_name", "") or "").strip()
        if prop == "Sukoon Camp":
            apply_branding_settings(
                prop,
                get_setting("app_tagline", ""),
                get_setting("loading_animation", "reveal"),
                sync_property_name=False,
            )
            return
        if prop and prop not in ("", "My Property"):
            set_setting("app_display_name", get_setting("app_display_name", "") or prop)
            set_setting("branding_configured", "true")
    except Exception:
        pass


def _ensure_metadata():
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO app_metadata (key, value, hash_signature) VALUES ('gift_attribution', ?, ?)",
            (LEGACY_GIFT_ATTRIBUTION, LEGACY_GIFT_HASH),
        )


def apply_branding_settings(display_name, tagline="", animation="reveal", sync_property_name=True):
    display_name = (display_name or "").strip()
    if not display_name:
        raise ValueError("Display name is required.")
    animation = (animation or "reveal").strip().lower()
    if animation not in {"reveal", "typewriter", "wave", "pulse", "none"}:
        animation = "reveal"
    attribution = gift_attribution_for(display_name)
    sig = gift_hash_for(attribution)
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('app_display_name', ?)", (display_name,))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('app_tagline', ?)", ((tagline or "").strip(),)
        )
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('loading_animation', ?)", (animation,))
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('branding_configured', 'true')")
        if sync_property_name:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('property_name', ?)", (display_name,))
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value, hash_signature) VALUES ('gift_attribution', ?, ?)",
            (attribution, sig),
        )
    _audit("branding_update", "settings", "", display_name)
    return {
        "display_name": display_name,
        "tagline": (tagline or "").strip(),
        "animation": animation,
        "attribution": attribution,
    }


def _seed_defaults():
    with db.transaction() as conn:
        for key, spec in SETTINGS_CATALOG.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, spec[2]))
        _seed_tenant_id = "local-default"
        try:
            from app_core.tenant import get_current_tenant_id as _seed_current_tenant

            _seed_tenant_id = _seed_current_tenant() or _seed_tenant_id
        except Exception:
            pass
        for r in _SEED.get("rooms", []):
            _seed_room_type = str(r.get("room_type") or "").strip() or "Standard Room"
            _type_row = conn.execute(
                "SELECT id FROM room_types WHERE name=? LIMIT 1", (_seed_room_type,)
            ).fetchone()
            if _type_row is None:
                _type_cur = conn.execute(
                    "INSERT INTO room_types (name, active, tenant_id) VALUES (?, 1, ?)",
                    (_seed_room_type, _seed_tenant_id),
                )
                _seed_room_type_id = int(_type_cur.lastrowid or 0)
            else:
                _seed_room_type_id = int(_type_row[0])
            conn.execute(
                "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status, tenant_id, room_type_id) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    r["room_number"],
                    _seed_room_type,
                    r["base_price"],
                    r.get("housekeeping_status", "Clean"),
                    _seed_tenant_id,
                    _seed_room_type_id,
                ),
            )
        for p in _SEED.get("rate_plans", []):
            conn.execute(
                "INSERT INTO rate_plans (name, price_modifier) VALUES (?, ?)", (p["name"], p["price_modifier"])
            )
        for i in _SEED.get("inventory", []):
            conn.execute(
                """INSERT INTO inventory
                (item_name, category, stock_qty, unit, unit_cost, selling_price,
                 low_stock_threshold, overstock_threshold, active, sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    i["item_name"],
                    i["category"],
                    i.get("stock_qty", 0),
                    i["unit"],
                    i.get("unit_cost", 0),
                    i.get("selling_price", 0),
                    i.get("low_stock_threshold"),
                    i.get("overstock_threshold"),
                    int(i.get("active", 1)),
                    (i.get("sku") or None),
                    (i.get("barcode") or None),
                    i.get("barcode_type", "code128"),
                    int(i.get("track_batches", 0) or 0),
                    i.get("shelf_life_days"),
                    i.get("default_supplier", ""),
                ),
            )
            item_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            qty = float(i.get("stock_qty") or 0)
            _create_opening_stock_batch(
                conn,
                item_id,
                i["item_name"],
                qty,
                float(i.get("unit_cost") or 0),
                barcode_type=i.get("barcode_type", "code128"),
                shelf_life_days=i.get("shelf_life_days"),
                supplier=i.get("default_supplier", ""),
                reference="seed",
                notes="Initial seed stock",
                log_reference="seed opening batch",
                lot_code=f"SEED-{item_id}",
            )

        for c in _SEED.get("expense_categories", []):
            conn.execute("INSERT OR IGNORE INTO expense_categories (category_name) VALUES (?)", (c,))
        # activities
        try:
            for a in _SEED.get("activities", []):
                conn.execute(
                    """INSERT OR IGNORE INTO activities (name, description, category, unit_price, active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        a["name"],
                        a.get("description", ""),
                        a.get("category", "Trip"),
                        float(a.get("unit_price", 0) or 0),
                        int(a.get("active", 1) or 0),
                    ),
                )
        except Exception:
            pass
        # meals (resolve ingredient names) + sync to inventory/recipes
        try:
            inv_name_to_id = {
                r["item_name"].strip().lower(): r["id"]
                for r in conn.execute("SELECT id, item_name FROM inventory").fetchall()
            }
            for m in _SEED.get("meals", []):
                conn.execute(
                    """INSERT INTO meals (name, description, preparation, selling_price, category, active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        m["name"],
                        m.get("description", ""),
                        m.get("preparation", ""),
                        float(m.get("selling_price", 0) or 0),
                        m.get("category", "Meals"),
                        int(m.get("active", 1) or 0),
                    ),
                )
                meal_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                norm_ings = []
                for ing in m.get("ingredients") or []:
                    iname = str(ing.get("inventory_item_name") or ing.get("item_name") or "").strip().lower()
                    iid = inv_name_to_id.get(iname)
                    if iid is None:
                        continue
                    qps = float(ing.get("qty_per_sale", 0) or 0)
                    conn.execute(
                        "INSERT OR REPLACE INTO meal_ingredients (meal_id, inventory_item_id, qty_per_sale, note) VALUES (?, ?, ?, ?)",
                        (meal_id, iid, qps, ing.get("note", "")),
                    )
                    norm_ings.append({"inventory_item_id": iid, "qty_per_sale": qps, "note": ing.get("note", "")})
                # best-effort sync meal -> sellable inventory item/recipe
                try:
                    menu_name = f"Meal: {m['name']}".strip()
                    existing = conn.execute("SELECT id FROM inventory WHERE item_name=?", (menu_name,)).fetchone()
                    inv_id = existing["id"] if existing else None
                    # total ingredient unit cost
                    total_uc = 0.0
                    for ni in norm_ings:
                        ruc = conn.execute(
                            "SELECT unit_cost FROM inventory WHERE id=?", (ni["inventory_item_id"],)
                        ).fetchone()
                        total_uc += float((ruc["unit_cost"] if ruc else 0) or 0) * float(ni["qty_per_sale"] or 0)
                    if inv_id:
                        conn.execute(
                            "UPDATE inventory SET category=?, selling_price=?, unit_cost=?, active=? WHERE id=?",
                            (
                                m.get("category", "Meals"),
                                float(m.get("selling_price", 0) or 0),
                                round(total_uc, 4),
                                1,
                                inv_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, active)
                                        VALUES (?, ?, 0, 'portion', ?, ?, 1)""",
                            (
                                menu_name,
                                m.get("category", "Meals"),
                                round(total_uc, 4),
                                float(m.get("selling_price", 0) or 0),
                            ),
                        )
                        inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    conn.execute("UPDATE meals SET linked_inventory_id=? WHERE id=?", (inv_id, meal_id))
                    conn.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (inv_id,))
                    for ni in norm_ings:
                        conn.execute(
                            "INSERT OR REPLACE INTO recipe_components (menu_item_id, ingredient_item_id, qty_per_sale) VALUES (?,?,?)",
                            (inv_id, ni["inventory_item_id"], ni["qty_per_sale"]),
                        )
                except Exception:
                    pass
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════
# SETTINGS
# ═══════════════════════════════════════════════════════════════════════════


def get_setting(key, default=""):
    row = db.connect().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))


def get_all_settings():
    return {r["key"]: r["value"] for r in db.connect().execute("SELECT key, value FROM settings").fetchall()}


def _validate_setting(key, raw):
    spec = SETTINGS_CATALOG.get(key)
    if not spec:
        return None, f"Unknown setting: {key}"
    label, typ, _default = spec[:3]
    options = spec[5] if len(spec) > 5 else None
    raw = str(raw).strip()
    try:
        if typ in ("str", "text"):
            return raw, None
        if typ == "int":
            v = int(raw)
            if v < 0:
                return None, f"{label} must be >= 0"
            return str(v), None
        if typ in ("float", "pct"):
            v = float(raw)
            if typ == "pct" and (v < 0 or v > 1):
                return None, f"{label} must be between 0 and 1"
            if v < 0:
                return None, f"{label} must be >= 0"
            return str(v), None
        if typ == "bool":
            return ("true" if raw.lower() in ("true", "1", "yes", "on") else "false"), None
        if typ == "enum":
            if options and raw not in options:
                return None, f"{label} must be one of: {', '.join(options)}"
            return raw, None
        return raw, None
    except ValueError:
        return None, f"{label} has invalid value"


def _require_super_password(password):
    """Validate super password or session proof; raise PermissionError on failure."""
    if not verify_password(password):
        raise PermissionError("Invalid super password.")


def save_settings(changes, password):
    _require_super_password(password)
    errors = []
    normalized = {}
    for key, val in changes.items():
        if key == "schema_version":
            continue
        norm, err = _validate_setting(key, val)
        if err:
            errors.append(err)
        else:
            normalized[key] = norm
    if errors:
        return 0, errors
    with db.transaction() as conn:
        for key, val in normalized.items():
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, val))
    _audit("settings_save", "settings", "", f"{len(normalized)} keys")
    return len(normalized), []


def reset_to_defaults(password):
    _require_super_password(password)
    with db.transaction() as conn:
        for key, spec in SETTINGS_CATALOG.items():
            if key in ("schema_version", "language"):
                continue
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, spec[2]))
    _audit("settings_reset", "settings", "", "")


def delete_all_operational_data(password, confirm_text):
    """Delete all operational/business data for the current tenant workspace.

    High-risk factory-clear operation. Requires an explicit super password
    (the ``__session__`` sentinel is rejected) and the typed confirmation
    ``DELETE ALL DATA``. A verified-style backup is taken first via
    :func:`backup_now`; failure to back up aborts the deletion.

    Scope: reservations and everything attached to them, guests, rooms and
    room types, rate plans/rules, POS/inventory/batches/recipes/meals,
    activities, services/packages/discounts, housekeeping/blocks, cash
    shifts, night audits, expenses, ledger/payments, booking requests,
    approvals, assistant operational tables, and this tenant's
    revenue/commission/payout/subscription rows. Settings, users/roles,
    password metadata, and the tenant registry are preserved so the install
    stays administrable and can be re-seeded.
    """
    if password == "__session__":
        raise PermissionError("Super password required to delete all operational data.")
    _require_super_password(password)
    if str(confirm_text or "").strip().upper() != "DELETE ALL DATA":
        raise ValueError("Confirmation text must be exactly: DELETE ALL DATA")
    backup_path = backup_now()
    tenant_id = _current_tenant_id_safe()
    # Children before parents (FK-safe order); self-referencing columns are
    # nulled first so a single DELETE cannot trip NO-ACTION foreign keys.
    ordered_tables = [
        "assistant_pending_actions",
        "assistant_action_executions",
        "assistant_model_evals",
        "assistant_model_jobs",
        "assistant_session_memory",
        "reservation_package_lines",
        "reservation_packages",
        "reservation_discounts",
        "reservation_services",
        "pos_tabs",
        "revenue_entries",
        "general_ledger",
        "payments",
        "booking_requests",
        "housekeeping_tasks",
        "room_blocks",
        "cash_movements",
        "cash_shifts",
        "night_audit_runs",
        "operational_expenses",
        "reservation_group_members",
        "reservation_groups",
        "reservations",
        "inventory_logs",
        "inventory_batches",
        "recipe_components",
        "meal_ingredients",
        "meals",
        "inventory",
        "package_items",
        "packages",
        "service_catalog",
        "activities",
        "rate_rules",
        "rate_plans",
        "discount_vouchers",
        "expense_categories",
        "rooms",
        "room_types",
        "guests",
        "approvals",
        "assistant_feedback",
        "assistant_policy_audit",
    ]
    tenant_scoped_tables = [
        "commission_invoices",
        "payouts",
        "tenant_subscriptions",
        "tenant_payment_settings",
    ]
    deleted: dict[str, int] = {}
    with db.transaction() as conn:
        existing = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "general_ledger" in existing:
            try:
                conn.execute("UPDATE general_ledger SET reverses_id=NULL WHERE reverses_id IS NOT NULL")
            except Exception:
                pass
        if "payments" in existing:
            try:
                conn.execute(
                    "UPDATE payments SET refund_of_payment_id=NULL WHERE refund_of_payment_id IS NOT NULL"
                )
            except Exception:
                pass
        for table in ordered_tables:
            if table not in existing:
                continue
            cur = conn.execute(f'DELETE FROM "{table}"')  # nosec B608 - table from internal allowlist; values bound
            deleted[table] = int(cur.rowcount or 0)
        for table in tenant_scoped_tables:
            if table not in existing:
                continue
            cols = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}  # nosec B608 - internal allowlist
            if "tenant_id" in cols:
                cur = conn.execute(f'DELETE FROM "{table}" WHERE tenant_id=?', (tenant_id,))  # nosec B608 - internal allowlist; value bound
            else:
                cur = conn.execute(f'DELETE FROM "{table}"')  # nosec B608 - internal allowlist
            deleted[table] = int(cur.rowcount or 0)
        if "audit_log" in existing:
            cur = conn.execute("DELETE FROM audit_log")
            deleted["audit_log"] = int(cur.rowcount or 0)
    _audit("operational_data_deleted", "db", tenant_id, f"backup={backup_path}")
    return {"backup": backup_path, "deleted": deleted, "tenant_id": tenant_id}


def export_settings_to_json():
    _exports_dir().mkdir(exist_ok=True)
    data = {
        k: v for k, v in get_all_settings().items() if k in SETTINGS_CATALOG and SETTINGS_CATALOG[k][1] != "internal"
    }
    path = _exports_dir() / f"settings_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(path)


def import_settings_from_json(filepath, password):
    _require_super_password(password)
    p = Path(filepath)
    if not p.exists():
        raise ValueError(f"File not found: {filepath}")
    data = json.loads(p.read_text(encoding="utf-8"))
    staging, errors, skipped = {}, [], []
    for key, val in data.items():
        if key not in SETTINGS_CATALOG or SETTINGS_CATALOG[key][1] == "internal":
            skipped.append(key)
            continue
        norm, err = _validate_setting(key, val)
        if err:
            errors.append(f"{key}: {err}")
        else:
            staging[key] = norm
    if errors:
        return {"ok": False, "errors": errors, "skipped": skipped, "changes": {}}
    with db.transaction() as conn:
        for k, v in staging.items():
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v))
    _audit("settings_import", "settings", "", f"{len(staging)} keys")
    return {"ok": True, "errors": [], "skipped": skipped, "changes": staging}


def get_tax_config():
    return {
        "vat_rate": float(get_setting("vat_rate", "0.14")),
        "service_rate": float(get_setting("service_charge_rate", "0.10")),
        "city_per_night": float(get_setting("city_tax_per_night", "0.0")),
        "usd_to_egp": float(get_setting("usd_to_egp", "50.0")),
    }


def calculate_tax(net, nights):
    """Tax breakdown for a net amount using Decimal ROUND_HALF_UP at 2dp.

    Every component is quantized before gross is summed, so gross is exactly
    the sum of the returned components (matching what ``_post`` stores).
    Values are returned as floats for backward compatibility with callers.
    """
    from ..domain.money import money_add, money_mul, quantize_money, to_decimal
    from ..domain.tax import gross_from_net

    cfg = get_tax_config()
    net_d = quantize_money(net)
    # gross_from_net applies the rate as a percent; config rates are fractions.
    after_service_d = gross_from_net(net_d, (to_decimal(cfg["service_rate"]) or 0) * 100)
    service_d = quantize_money(after_service_d - net_d)
    after_vat_d = gross_from_net(after_service_d, (to_decimal(cfg["vat_rate"]) or 0) * 100)
    vat_d = quantize_money(after_vat_d - after_service_d)
    city_d = money_mul(to_decimal(nights) or 0, to_decimal(cfg["city_per_night"]) or 0)
    gross_d = money_add(after_vat_d, city_d)
    return {
        "net": float(net_d),
        "service": float(service_d),
        "vat": float(vat_d),
        "city_tax": float(city_d),
        "gross": float(gross_d),
    }


# ═══════════════════════════════════════════════════════════════════════════
# AUDIT LOG
# ═══════════════════════════════════════════════════════════════════════════

_CURRENT_ACTOR: contextvars.ContextVar[dict[str, object] | None] = contextvars.ContextVar(
    "pm_current_actor", default=None
)


def set_current_actor(actor=None, actor_user_id=None, actor_role=""):
    return _CURRENT_ACTOR.set(
        {"actor": actor or "manager", "actor_user_id": actor_user_id, "actor_role": actor_role or ""}
    )


def reset_current_actor(token):
    try:
        _CURRENT_ACTOR.reset(token)
    except Exception:
        pass


def get_current_actor():
    try:
        return _CURRENT_ACTOR.get() or {}
    except Exception:
        return {}


def _audit_insert(conn, action, target_type, target_id, details, actor, actor_user_id, actor_role, tenant_id):
    """Insert one audit row, degrading to older column sets on legacy schemas."""
    attempts = (
        (
            "INSERT INTO audit_log (action, target_type, target_id, details, actor, actor_user_id, actor_role, tenant_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                action,
                target_type,
                str(target_id),
                details,
                actor or "manager",
                actor_user_id,
                actor_role or "",
                tenant_id,
            ),
        ),
        (
            "INSERT INTO audit_log (action, target_type, target_id, details, actor, actor_user_id, actor_role) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (action, target_type, str(target_id), details, actor or "manager", actor_user_id, actor_role or ""),
        ),
        (
            "INSERT INTO audit_log (action, target_type, target_id, details) VALUES (?, ?, ?, ?)",
            (action, target_type, str(target_id), details),
        ),
    )
    last_exc = None
    for sql, params in attempts:
        try:
            conn.execute(sql, params)
            return
        except sqlite3.OperationalError as exc:
            # Legacy schema (missing tenant/actor columns): try the next shape.
            last_exc = exc
    if last_exc is not None:
        raise last_exc


def _audit(
    action,
    target_type="",
    target_id: str | int | None = "",
    details="",
    actor: str | None = "manager",
    actor_user_id=None,
    actor_role="",
):
    """Write an audit row, never silently dropping it.

    Transaction semantics:
    - Inside an open write transaction the row is inserted on that same
      connection, so it commits or rolls back with the business operation. If
      the insert fails we re-raise and the operation rolls back: a compliance
      row that cannot be written must abort the write, not vanish.
    - Outside a transaction the row gets its own transaction. A failure is
      logged at error level with a traceback but not raised, because the
      business write has already committed and must not be reported as failed.
    """
    ctx = get_current_actor() or {}
    # prefer explicit non-default actor context, else fall back to request/context actor
    if (actor in (None, "", "manager")) and (actor_user_id is None) and (not actor_role) and ctx:
        actor = cast(str | None, ctx.get("actor") or actor or "manager")
        actor_user_id = ctx.get("actor_user_id") if ctx.get("actor_user_id") is not None else actor_user_id
        actor_role = ctx.get("actor_role") or actor_role or ""
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        logger.debug("audit: could not resolve tenant id; using local-default", exc_info=True)
    try:
        in_caller_txn = bool(getattr(db.connect(), "in_transaction", False))
    except Exception:
        logger.error("audit: database connection unavailable for %s", action, exc_info=True)
        return
    try:
        if in_caller_txn:
            _audit_insert(
                db.connect(), action, target_type, target_id, details, actor, actor_user_id, actor_role, tenant_id
            )
        else:
            with db.transaction() as conn:
                _audit_insert(conn, action, target_type, target_id, details, actor, actor_user_id, actor_role, tenant_id)
    except Exception:
        logger.error("audit write failed: action=%s target=%s:%s", action, target_type, target_id, exc_info=True)
        if in_caller_txn:
            raise


def get_audit_log(limit=200):
    try:
        return (
            db.connect()
            .execute(
                "SELECT id, at, actor, actor_user_id, actor_role, action, target_type, target_id, details FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            .fetchall()
        )
    except Exception:
        return (
            db.connect()
            .execute(
                "SELECT id, at, actor, action, target_type, target_id, details FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            .fetchall()
        )


# ═══════════════════════════════════════════════════════════════════════════
# AUTH — scrypt, session, lockout, recovery
# ═══════════════════════════════════════════════════════════════════════════

_session = {"unlocked": False, "last_activity": None}


def _scrypt_hash(password, salt_hex):
    salt = bytes.fromhex(salt_hex)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return dk.hex()


def has_super_password():
    row = db.connect().execute("SELECT value FROM app_metadata WHERE key='super_password_hash'").fetchone()
    return bool(row and row["value"])


def set_super_password(password):
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    if has_super_password():
        raise ValueError("Super password is already set.")
    return _write_super_password(password, reason="initial-set")


def reset_super_password(password, reason="email-reset"):
    """Privileged password replacement (verified reset token / recovery flow).

    Unlike ``set_super_password`` this overwrites an existing password, clears
    lockout state, and rotates all recovery codes. Callers must have verified
    the requester (e.g. single-use emailed token) before calling.
    """
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    return _write_super_password(password, reason=reason)


def _write_super_password(password, reason="set"):
    salt = secrets.token_hex(16)
    pw_hash = _scrypt_hash(password, salt)
    recovery_codes = []
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('super_password_salt', ?)", (salt,))
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('super_password_hash', ?)", (pw_hash,))
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('failed_attempts', '0')")
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_until', '')")
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_count', '0')")
        conn.execute("DELETE FROM app_metadata WHERE key LIKE 'recovery_%'")
        for _ in range(8):
            code = secrets.token_hex(4).upper()
            ch = hashlib.sha256(code.encode()).hexdigest()
            conn.execute("INSERT INTO app_metadata (key, value) VALUES (?, ?)", (f"recovery_{ch}", "1"))
            recovery_codes.append(code)
        if reason != "initial-set":
            # A verified reset restores access even without the old factors.
            for key in ("mfa_totp_secret", "mfa_pending_secret", "mfa_backup_codes", "mfa_last_counter"):
                conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES (?, '')", (key,))
            conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_enabled', '0')")
    _audit("password_set" if reason == "initial-set" else "password_reset", "admin", None, str(reason))
    # Plaintext codes are returned ONCE for the caller to display; only their
    # hashes are stored, so they cannot be retrieved again afterwards.
    return recovery_codes


def verify_password(password):
    if not password:
        return False
    # Web/per-session unlock flows may pass __session__ as a password-proof token.
    # Treat as valid only when the in-process session is currently unlocked.
    if password == "__session__":
        return is_session_unlocked()
    conn = db.connect()
    rows = {
        r["key"]: r["value"]
        for r in conn.execute(
            "SELECT key, value FROM app_metadata WHERE key IN ('super_password_salt','super_password_hash','failed_attempts','lockout_until')"
        )
    }
    salt = rows.get("super_password_salt")
    stored = rows.get("super_password_hash")
    if not salt or not stored:
        return False
    lockout = rows.get("lockout_until", "")
    if lockout:
        try:
            until = datetime.fromisoformat(lockout)
            if datetime.now() < until:
                return False
        except Exception:
            pass
    actual = _scrypt_hash(password, salt)
    if secrets.compare_digest(actual, stored):
        with db.transaction() as c:
            c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('failed_attempts', '0')")
            c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_until', '')")
            c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_count', '0')")
        return True
    attempts = int(rows.get("failed_attempts", "0")) + 1
    limit = int(get_setting("lockout_attempts", "5"))
    with db.transaction() as c:
        c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('failed_attempts', ?)", (str(attempts),))
        if attempts >= limit:
            # Progressive lockout: each consecutive lockout doubles the wait,
            # capped by lockout_max_minutes (default 24h). A successful unlock
            # resets the escalation (see lockout_count reset above).
            row = c.execute("SELECT value FROM app_metadata WHERE key='lockout_count'").fetchone()
            try:
                count = int((row["value"] if row else 0) or 0) + 1
            except (TypeError, ValueError):
                count = 1
            try:
                base = max(1, int(get_setting("lockout_minutes", "15")))
            except (TypeError, ValueError):
                base = 15
            try:
                cap = max(base, int(get_setting("lockout_max_minutes", "1440")))
            except (TypeError, ValueError):
                cap = max(base, 1440)
            minutes = min(base * (2 ** min(count - 1, 16)), cap)
            until = (datetime.now() + timedelta(minutes=minutes)).isoformat()
            c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_until', ?)", (until,))
            c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_count', ?)", (str(count),))
    return False


def change_password(current, new, confirm):
    if not verify_password(current):
        raise PermissionError("Current password incorrect.")
    if new != confirm:
        raise ValueError("New passwords do not match.")
    if len(new) < 6:
        raise ValueError("Password must be at least 6 characters.")
    if new == current:
        raise ValueError("New password must differ.")
    salt = secrets.token_hex(16)
    pw_hash = _scrypt_hash(new, salt)
    with db.transaction() as conn:
        conn.execute("UPDATE app_metadata SET value=? WHERE key='super_password_salt'", (salt,))
        conn.execute("UPDATE app_metadata SET value=? WHERE key='super_password_hash'", (pw_hash,))
    _audit("password_change")


def generate_recovery_codes(password):
    _require_super_password(password)
    codes = []
    with db.transaction() as conn:
        conn.execute("DELETE FROM app_metadata WHERE key LIKE 'recovery_%'")
        for _ in range(8):
            code = secrets.token_hex(4).upper()
            ch = hashlib.sha256(code.encode()).hexdigest()
            conn.execute("INSERT INTO app_metadata (key, value) VALUES (?, '1')", (f"recovery_{ch}",))
            codes.append(code)
    _audit("recovery_codes_generated")
    return codes


def verify_recovery_code(code):
    ch = hashlib.sha256(code.strip().upper().encode()).hexdigest()
    row = db.connect().execute("SELECT 1 FROM app_metadata WHERE key=?", (f"recovery_{ch}",)).fetchone()
    return bool(row)


def use_recovery_code(code, new_password, confirm_password):
    """Consume a recovery code and set a new super password."""
    code_norm = (code or "").strip().upper()
    if not code_norm:
        raise ValueError("Recovery code is required.")
    if new_password != confirm_password:
        raise ValueError("Passwords do not match.")
    if not new_password or len(new_password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    ch = hashlib.sha256(code_norm.encode()).hexdigest()
    key = f"recovery_{ch}"
    conn = db.connect()
    row = conn.execute("SELECT 1 FROM app_metadata WHERE key=?", (key,)).fetchone()
    if not row:
        raise ValueError("Invalid or already-used recovery code.")
    salt = secrets.token_hex(16)
    pw_hash = _scrypt_hash(new_password, salt)
    with db.transaction() as c:
        c.execute("DELETE FROM app_metadata WHERE key=?", (key,))
        c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('super_password_salt', ?)", (salt,))
        c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('super_password_hash', ?)", (pw_hash,))
        c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('failed_attempts', '0')")
        c.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('lockout_until', '')")
    _audit("recovery_code_used")
    return True


# In-memory session (per-run)
def unlock_session(password):
    # Explicit password unlock must use real credentials (not __session__ proof token).
    if password == "__session__" or not verify_password(password):
        return False
    _session["unlocked"] = True
    _session["last_activity"] = datetime.now()
    _audit("session_unlock")
    return True


def lock_session():
    _session["unlocked"] = False
    _session["last_activity"] = None


def is_session_unlocked():
    if not _session["unlocked"]:
        return False
    try:
        timeout = int(get_setting("session_timeout_minutes", "20") or 20)
    except Exception:
        timeout = 20
    if timeout < 0:
        timeout = 0
    if _session["last_activity"] and (datetime.now() - _session["last_activity"]).total_seconds() > timeout * 60:
        lock_session()
        return False
    return True


def touch_session():
    if _session["unlocked"]:
        _session["last_activity"] = datetime.now()


# ═══════════════════════════════════════════════════════════════════════════
# LEDGER — append-only with reversals
# ═══════════════════════════════════════════════════════════════════════════


def _post(
    cur,
    ref_type,
    ref_id,
    entry_type,
    category,
    net,
    service,
    vat,
    city_tax,
    method,
    description,
    reverses_id=None,
    gross_override=None,
):
    """Single ledger write. Returns the new row id.

    Money: every component is quantized with Decimal ROUND_HALF_UP (2dp) before
    it is stored, and gross is the exact sum of those stored components unless
    an explicit ``gross_override`` is supplied (payments/expenses/asset rows
    whose gross is not a tax breakdown). This keeps
    ``gross == net + service + vat + city_tax`` for every stored row.
    """
    from ..domain.money import quantize_money

    net_d = quantize_money(net)
    service_d = quantize_money(service)
    vat_d = quantize_money(vat)
    city_d = quantize_money(city_tax)
    gross_d = (
        quantize_money(gross_override)
        if gross_override is not None
        else quantize_money(net_d + service_d + vat_d + city_d)
    )
    cur.execute(
        """INSERT INTO general_ledger
        (at, ref_type, ref_id, entry_type, category, net, service, vat, city_tax, gross, method, description, reverses_id)
        VALUES (datetime('now','localtime'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ref_type,
            ref_id,
            entry_type,
            category,
            float(net_d),
            float(service_d),
            float(vat_d),
            float(city_d),
            float(gross_d),
            method,
            description,
            reverses_id,
        ),
    )
    return cur.lastrowid


def _reverse(cur, ref_type, ref_id, entry_type_filter=None):
    """Reverse all active ledger rows for a given ref exactly once.

    Idempotent: rows that already have a reversal are skipped (NOT EXISTS on
    ``reverses_id``), so retries and races cannot post a second reversal /
    double refund. Returns the number of reversal rows that exist for the ref
    after the call (existing ones included), matching the historical int
    contract.
    """
    filter_sql = ""
    orig_filter_sql = ""
    params = [ref_type, ref_id]
    if entry_type_filter:
        placeholders = ",".join("?" * len(entry_type_filter))
        filter_sql = f" AND entry_type IN ({placeholders})"
        orig_filter_sql = f" AND orig.entry_type IN ({placeholders})"
        params.extend(entry_type_filter)
    rows_sql = (
        "SELECT * FROM general_ledger gl WHERE ref_type=? AND ref_id=? AND reverses_id IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM general_ledger rev WHERE rev.reverses_id = gl.id)" + filter_sql
    )
    rows = cur.execute(rows_sql, params).fetchall()
    for r in rows:
        _post(
            cur,
            r["ref_type"],
            r["ref_id"],
            f"VOID_{r['entry_type']}",
            r["category"],
            -r["net"],
            -r["service"],
            -r["vat"],
            -r["city_tax"],
            r["method"],
            f"Reversal: {r['description']}",
            reverses_id=r["id"],
            gross_override=-r["gross"],
        )
    count_sql = (
        "SELECT COUNT(*) FROM general_ledger rev JOIN general_ledger orig ON orig.id = rev.reverses_id"
        " WHERE orig.ref_type=? AND orig.ref_id=? AND rev.reverses_id IS NOT NULL" + orig_filter_sql
    )
    existing = cur.execute(count_sql, params).fetchone()[0]
    return int(existing or 0)


def _net_types(base_types):
    """Expand entry types to include VOID_* counterparts for signed-net queries."""
    if isinstance(base_types, str):
        base_types = (base_types,)
    out = []
    for t in base_types:
        out.append(t)
        if not t.startswith("VOID_"):
            out.append(f"VOID_{t}")
    return tuple(out)


_LEDGER_SCALAR_QUERIES = {
    ("SUM(net)", "1=1"): "SELECT COALESCE(SUM(net), 0) AS v FROM general_ledger WHERE 1=1",
    ("SUM(gross)", "1=1"): "SELECT COALESCE(SUM(gross), 0) AS v FROM general_ledger WHERE 1=1",
    ("SUM(vat)", "1=1"): "SELECT COALESCE(SUM(vat), 0) AS v FROM general_ledger WHERE 1=1",
    ("COUNT(*)", "1=1"): "SELECT COALESCE(COUNT(*), 0) AS v FROM general_ledger WHERE 1=1",
    ("MAX(net)", "1=1"): "SELECT COALESCE(MAX(net), 0) AS v FROM general_ledger WHERE 1=1",
    ("MIN(net)", "1=1"): "SELECT COALESCE(MIN(net), 0) AS v FROM general_ledger WHERE 1=1",
    # Reservation-charge component sums (entry types bound as CHARGE/VOID_CHARGE).
    ("SUM(net)", "ref_type='RES' AND ref_id=? AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(net), 0) AS v FROM general_ledger "
        "WHERE ref_type='RES' AND ref_id=? AND entry_type IN (?,?)"
    ),
    ("SUM(gross)", "ref_type='RES' AND ref_id=? AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(gross), 0) AS v FROM general_ledger "
        "WHERE ref_type='RES' AND ref_id=? AND entry_type IN (?,?)"
    ),
    ("SUM(net)", "ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(net), 0) AS v FROM general_ledger "
        "WHERE ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
    ("SUM(gross)", "ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(gross), 0) AS v FROM general_ledger "
        "WHERE ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
    ("SUM(net)", "ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(net), 0) AS v FROM general_ledger "
        "WHERE ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
    ("SUM(gross)", "ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(gross), 0) AS v FROM general_ledger "
        "WHERE ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
    ("SUM(net)", "ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(net), 0) AS v FROM general_ledger "
        "WHERE ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
    ("SUM(gross)", "ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?) AND entry_type IN (?,?)"): (
        "SELECT COALESCE(SUM(gross), 0) AS v FROM general_ledger "
        "WHERE ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?) AND entry_type IN (?,?)"
    ),
}


def _ledger_scalar(conn, expr, where, params=()):
    # Complete constant statements only (allowlisted combinations); values
    # stay parameterized. No dynamically built SQL.
    sql = _LEDGER_SCALAR_QUERIES.get((str(expr), str(where)))
    if sql is None:
        raise ValueError("Unsupported ledger scalar query")
    row = conn.execute(sql, params).fetchone()
    return row["v"] if row else 0


def _reservation_charge_net(conn, rid):
    """Net accommodation + POS + extra service + discount adjustment gross for a reservation."""
    # Compatibility wrapper; balance + folio shared reads use _reservation_balance_query.
    return round(float(_reservation_charge_components(conn, rid).get("total_charges") or 0), 2)


def _reservation_charge_components(conn, rid):
    """Net accommodation/POS/extra-service components for a reservation (includes VOID_*)."""
    types = _net_types(("CHARGE",))

    def q(expr, ref_sql, ref_params):
        return (
            _ledger_scalar(conn, f"SUM({expr})", f"{ref_sql} AND entry_type IN (?,?)", (*ref_params, *types))
            or 0
        )

    accom_net = q("net", "ref_type='RES' AND ref_id=?", (rid,))
    accom_gross = q("gross", "ref_type='RES' AND ref_id=?", (rid,))
    pos_net = q(
        "net",
        "ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?)",
        (rid,),
    )
    pos_gross = q(
        "gross",
        "ref_type='POS' AND ref_id IN (SELECT id FROM pos_tabs WHERE reservation_id=?)",
        (rid,),
    )
    svc_net = q(
        "net",
        "ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?)",
        (rid,),
    )
    svc_gross = q(
        "gross",
        "ref_type='RSVC' AND ref_id IN (SELECT id FROM reservation_services WHERE reservation_id=?)",
        (rid,),
    )
    disc_net = q(
        "net",
        "ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?)",
        (rid,),
    )
    disc_gross = q(
        "gross",
        "ref_type='DISC' AND ref_id IN (SELECT id FROM reservation_discounts WHERE reservation_id=?)",
        (rid,),
    )
    total = round(accom_gross + pos_gross + svc_gross + disc_gross, 2)
    return {
        "accommodation_net": round(accom_net, 2),
        "accommodation_gross": round(accom_gross, 2),
        "accommodation_tax": round(accom_gross - accom_net, 2),
        "pos_net": round(pos_net, 2),
        "pos_gross": round(pos_gross, 2),
        "pos_tax": round(pos_gross - pos_net, 2),
        "services_net": round(svc_net, 2),
        "services_gross": round(svc_gross, 2),
        "services_tax": round(svc_gross - svc_net, 2),
        "discounts_net": round(disc_net, 2),
        "discounts_gross": round(disc_gross, 2),
        "discounts_tax": round(disc_gross - disc_net, 2),
        "total_charges": total,
    }


# ═══════════════════════════════════════════════════════════════════════════
# GUESTS — Arabic-aware fuzzy matching
# ═══════════════════════════════════════════════════════════════════════════

_AR_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06DC\u06DF-\u06E4\u06E7\u06E8\u06EA-\u06ED]")


def _norm_text(s):
    if not s:
        return ""
    s = _AR_DIACRITICS.sub("", s)
    s = (
        s.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ى", "ي")
        .replace("ة", "ه")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
    )
    return " ".join(s.lower().split())


def _norm_phone(p):
    if not p:
        return ""
    digits = "".join(c for c in p if c.isdigit())
    if digits.startswith("0020"):
        digits = digits[4:]
    elif digits.startswith("20") and len(digits) > 10:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) > 10:
        digits = digits[1:]
    return digits[-10:]


def _name_score(a, b):
    a_n, b_n = _norm_text(a), _norm_text(b)
    if not a_n or not b_n:
        return 0.0
    direct = difflib.SequenceMatcher(None, a_n, b_n).ratio()
    tok = difflib.SequenceMatcher(None, " ".join(sorted(a_n.split())), " ".join(sorted(b_n.split()))).ratio()
    return max(direct, tok)


def find_guest_matches(name, phone="", email="", threshold=0.82):
    if not name or not name.strip():
        return []
    p_norm = _norm_phone(phone)
    e_norm = (email or "").lower().strip()
    candidates = db.connect().execute("SELECT id, canonical_name, phone, email FROM guests").fetchall()
    scored = []
    for c in candidates:
        score = _name_score(name, c["canonical_name"])
        if p_norm and _norm_phone(c["phone"]) == p_norm:
            score = 1.0
        elif e_norm and (c["email"] or "").lower().strip() == e_norm:
            score = max(score, 0.98)
        if score >= threshold:
            stays = (
                db.connect()
                .execute("SELECT COUNT(*), MAX(check_in_date) FROM reservations WHERE guest_id=?", (c["id"],))
                .fetchone()
            )
            scored.append(
                {
                    "id": c["id"],
                    "name": c["canonical_name"],
                    "phone": c["phone"],
                    "email": c["email"],
                    "score": round(score, 3),
                    "stays": stays[0] or 0,
                    "last_stay": stays[1] or "",
                }
            )
    scored.sort(key=lambda x: (-x["score"], -x["stays"]))
    return scored


def find_or_create_guest(name, phone="", email=""):
    if not name or not name.strip():
        raise ValueError("Guest name is required.")
    matches = find_guest_matches(name, phone, email, threshold=0.95)
    if matches:
        return matches[0]["id"], matches[0]["name"], False
    try:
        from app_core.entitlements import require_limit
    except Exception:
        require_limit = None
    if require_limit is not None:
        require_limit("guests", requested=1, label="Guest")
    with db.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO guests (canonical_name, phone, email) VALUES (?, ?, ?)",
            (name.strip(), phone.strip(), email.strip()),
        )
        return cur.lastrowid, name.strip(), True


def get_all_guests(search=""):
    q = f"%{search}%" if search else None
    _guest_sql_head = """
        SELECT g.id, g.canonical_name, g.phone, g.email, g.notes,
               COUNT(r.id) AS stays,
               MAX(r.check_in_date) AS last_stay,
               COALESCE(SUM(CASE WHEN r.status NOT IN ('Cancelled','No-Show','Deleted') THEN
                   r.agreed_nightly_rate * MAX(1, CAST(julianday(r.check_out_date)-julianday(r.check_in_date) AS INT)) + r.tax_amount
               ELSE 0 END), 0) AS total
        FROM guests g LEFT JOIN reservations r ON r.guest_id = g.id
    """
    _guest_sql_tail = """
        GROUP BY g.id ORDER BY g.canonical_name
    """
    if q:
        rows = (
            db.connect()
            .execute(
                _guest_sql_head + "WHERE g.canonical_name LIKE ? OR g.phone LIKE ? OR g.email LIKE ?" + _guest_sql_tail,
                (q, q, q),
            )
            .fetchall()
        )
    else:
        rows = db.connect().execute(_guest_sql_head + _guest_sql_tail).fetchall()
    # enrich with real outstanding (sum balances across non-deleted/cancelled/no-show? balance func already handles)
    out = []
    for r in rows:
        d = dict(r)
        try:
            due = 0.0
            res_ids = db.connect().execute("SELECT id FROM reservations WHERE guest_id=?", (r["id"],)).fetchall()
            for rr in res_ids:
                try:
                    b = calculate_guest_balance(rr["id"])
                    if b and b > 0:
                        due += b
                except Exception:
                    pass
            d["outstanding"] = round(due, 2)
        except Exception:
            d["outstanding"] = 0.0
        out.append(d)
    return out


def get_guest_by_id(guest_id):
    row = (
        db.connect()
        .execute("SELECT id, canonical_name, phone, email, notes FROM guests WHERE id=?", (guest_id,))
        .fetchone()
    )
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["canonical_name"],
        "phone": row["phone"],
        "email": row["email"],
        "notes": row["notes"],
    }


def get_guest_history_by_id(guest_id):
    return (
        db.connect()
        .execute(
            """
        SELECT r.id, rm.room_number, r.check_in_date, r.check_out_date, r.status,
               r.agreed_nightly_rate, r.tax_amount
        FROM reservations r JOIN rooms rm ON r.room_id = rm.id
        WHERE r.guest_id=? ORDER BY r.check_in_date DESC
    """,
            (guest_id,),
        )
        .fetchall()
    )


def assistant_find_guests(query, limit=10):
    """Read-only guest search for manager assistant (real backend)."""
    q = (query or "").strip()
    if not q:
        return []
    limit = max(1, min(int(limit or 10), 25))
    rows = get_all_guests(q)
    out = []
    for r in rows[:limit]:
        out.append(
            {
                "id": r["id"],
                "name": r["canonical_name"],
                "phone": r["phone"],
                "email": r["email"],
                "stays": r["stays"],
                "last_stay": r["last_stay"],
                "total_billed": round(float(r["total"] or 0), 2),
            }
        )
    return out


def assistant_get_guest_last_visit(guest_id):
    """Return the guest's last visit reservation (real backend)."""
    guest = get_guest_by_id(guest_id)
    if not guest:
        return None
    row = (
        db.connect()
        .execute(
            """
        SELECT r.id, r.guest_id, r.guest_name, rm.room_number, r.check_in_date, r.check_out_date,
               r.status, r.agreed_nightly_rate, r.tax_amount, rp.name AS rate_plan_name
        FROM reservations r
        JOIN rooms rm ON r.room_id = rm.id
        LEFT JOIN rate_plans rp ON r.rate_plan_id = rp.id
        WHERE r.guest_id=? AND r.status != 'Deleted'
        ORDER BY CASE WHEN r.status='Checked Out' THEN 0 ELSE 1 END,
                 r.check_out_date DESC, r.check_in_date DESC, r.id DESC
        LIMIT 1
    """,
            (guest_id,),
        )
        .fetchone()
    )
    if not row:
        return {"guest": guest, "last_visit": None, "reason": "No reservations found for this guest."}
    return {
        "guest": guest,
        "last_visit": {k: row[k] for k in row.keys()},
        "definition": "Most recent Checked Out reservation by check-out date; otherwise most recent non-deleted reservation.",
    }


def assistant_get_top_items_for_reservation(reservation_id, limit=5):
    """Top ordered POS items for a reservation, excluding voided items (real backend)."""
    rid = int(reservation_id)
    limit = max(1, min(int(limit or 5), 25))
    rows = (
        db.connect()
        .execute(
            """
        SELECT COALESCE(NULLIF(item_description, ''), 'Item') AS item_name,
               COALESCE(inventory_item_id, 0) AS inventory_item_id,
               SUM(quantity) AS total_qty,
               ROUND(SUM(quantity * unit_price), 2) AS net_amount,
               ROUND(SUM(tax_amount), 2) AS tax_amount
        FROM pos_tabs
        WHERE reservation_id=? AND voided_at IS NULL
        GROUP BY COALESCE(inventory_item_id, 0), COALESCE(NULLIF(item_description, ''), 'Item')
        ORDER BY total_qty DESC, net_amount DESC, item_name ASC
        LIMIT ?
    """,
            (rid, limit),
        )
        .fetchall()
    )
    return [dict(r) for r in rows]


def assistant_get_top_items_last_visit(guest_id, limit=5):
    """What a guest ordered most on their last visit (real backend)."""
    visit = assistant_get_guest_last_visit(guest_id)
    if not visit or not visit.get("last_visit"):
        return {
            "guest": (visit or {}).get("guest") or get_guest_by_id(guest_id),
            "last_visit": None,
            "items": [],
            "reason": (visit or {}).get("reason") or "No last visit found.",
        }
    rid = visit["last_visit"]["id"]
    items = assistant_get_top_items_for_reservation(rid, limit=limit)
    return {
        "guest": visit["guest"],
        "last_visit": visit["last_visit"],
        "reservation_id": rid,
        "items": items,
        "note": "Non-voided POS items for the last visit reservation, ranked by total quantity."
        if items
        else "No non-voided POS items found for the last visit.",
    }


def assistant_reservation_summary(reservation_id):
    """Read-only reservation summary with balance and POS totals (real backend)."""
    rid = int(reservation_id)
    row = (
        db.connect()
        .execute(
            """
        SELECT r.*, rm.room_number, rp.name AS rate_plan_name, g.canonical_name AS guest_canonical_name
        FROM reservations r
        JOIN rooms rm ON r.room_id = rm.id
        LEFT JOIN rate_plans rp ON r.rate_plan_id = rp.id
        LEFT JOIN guests g ON r.guest_id = g.id
        WHERE r.id=?
    """,
            (rid,),
        )
        .fetchone()
    )
    if not row:
        return None
    bal = None
    try:
        bal = _svc_attr("calculate_guest_balance", calculate_guest_balance)(rid)
    except Exception as e:
        bal = {"error": str(e)}
    pos_count = (
        db.connect()
        .execute("SELECT COUNT(*) FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL", (rid,))
        .fetchone()[0]
    )
    return {"reservation": {k: row[k] for k in row.keys()}, "balance": bal, "active_pos_item_lines": pos_count}


def update_guest(guest_id, name, phone, email, notes, password):
    _require_super_password(password)
    if not name or not name.strip():
        raise ValueError("Name is required.")
    with db.transaction() as conn:
        conn.execute(
            """UPDATE guests SET canonical_name=?, phone=?, email=?, notes=?,
                        updated_at=datetime('now','localtime') WHERE id=?""",
            (name.strip(), phone.strip(), email.strip(), notes.strip(), guest_id),
        )
    _audit("guest_update", "guest", guest_id, name)


def get_duplicate_suggestions():
    """Fast: only compares same first-letter + same phone-tail buckets."""
    guests = db.connect().execute("SELECT id, canonical_name, phone FROM guests").fetchall()
    buckets = {}
    for g in guests:
        key = (_norm_text(g["canonical_name"])[:1] or "?", _norm_phone(g["phone"])[-4:] or "")
        buckets.setdefault(key, []).append(g)
    suggestions = []
    for bucket in buckets.values():
        if len(bucket) < 2:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                a, b = bucket[i], bucket[j]
                score = _name_score(a["canonical_name"], b["canonical_name"])
                if _norm_phone(a["phone"]) and _norm_phone(a["phone"]) == _norm_phone(b["phone"]):
                    score = max(score, 1.0)
                if score >= 0.90:
                    suggestions.append(
                        {
                            "id_a": a["id"],
                            "name_a": a["canonical_name"],
                            "id_b": b["id"],
                            "name_b": b["canonical_name"],
                            "score": round(score, 3),
                        }
                    )
    suggestions.sort(key=lambda x: -x["score"])
    return suggestions[:20]


def merge_guests(winner_id, loser_id, password):
    _require_super_password(password)
    if winner_id == loser_id:
        raise ValueError("Cannot merge into self.")
    w = get_guest_by_id(winner_id)
    l = get_guest_by_id(loser_id)
    if not w or not l:
        raise ValueError("Guest not found.")
    with db.transaction() as conn:
        cur = conn.execute("UPDATE reservations SET guest_id=? WHERE guest_id=?", (winner_id, loser_id))
        moved = cur.rowcount
        if l["name"].lower() not in w["notes"].lower():
            nn = (w["notes"] + "\n" if w["notes"] else "") + f"aka: {l['name']}"
            conn.execute("UPDATE guests SET notes=? WHERE id=?", (nn, winner_id))
        conn.execute("DELETE FROM guests WHERE id=?", (loser_id,))
    _audit("guest_merge", "guest", winner_id, f"merged {loser_id}, {moved} reservations")
    return moved


def _list_invoice_files_for_reservation(rid):
    rid = int(rid)
    files = []
    try:
        inv_dir = _invoices_dir()
        inv_dir.mkdir(exist_ok=True)
        for pat in (f"invoice_Res{rid}_*.txt", f"invoice_Res{rid}_*.pdf"):
            for fp in sorted(inv_dir.glob(pat), reverse=True):
                if not _is_under_allowed_root(fp):
                    continue
                try:
                    st = fp.stat()
                    files.append(
                        {
                            "name": fp.name,
                            "path": str(fp),
                            "size": st.st_size,
                            "modified": datetime.fromtimestamp(st.st_mtime).strftime(DATETIME_FMT),
                        }
                    )
                except Exception:
                    files.append({"name": fp.name, "path": str(fp)})
    except Exception:
        pass
    return files


def get_guest_portfolio(guest_id):
    """Comprehensive guest portfolio: profile, stats, trips/reservations, POS, payments, invoices (real data)."""
    gid = int(guest_id)
    guest = get_guest_by_id(gid)
    if not guest:
        return None
    conn = db.connect()
    # reservations/trips (all, including cancelled/no-show for history; mark clearly)
    rows = conn.execute(
        """
        SELECT r.*, rm.room_number, rm.room_type, rp.name AS rate_plan_name
        FROM reservations r
        LEFT JOIN rooms rm ON r.room_id = rm.id
        LEFT JOIN rate_plans rp ON r.rate_plan_id = rp.id
        WHERE r.guest_id=?
        ORDER BY r.check_in_date DESC, r.id DESC
    """,
        (gid,),
    ).fetchall()

    trips = []
    all_pos = []
    all_payments = []
    total_nights = 0
    total_charges = 0.0
    total_paid = 0.0
    total_outstanding = 0.0
    completed_stays = 0
    room_counts = {}
    first_visit = None
    last_visit = None

    for r in rows:
        rid = r["id"]
        try:
            nights = _nights(r["check_in_date"], r["check_out_date"])
        except Exception:
            nights = 0
        bd = get_balance_breakdown(rid) or {}
        pos = [
            dict(x)
            for x in conn.execute(
                "SELECT id, item_description, quantity, unit_price, tax_amount, voided_at, created_at, batch_id, lot_code, inventory_item_id, activity_id, cost_at_sale FROM pos_tabs WHERE reservation_id=? ORDER BY id",
                (rid,),
            ).fetchall()
        ]
        pos_active = [x for x in pos if not x.get("voided_at")]
        pays = [
            dict(x)
            for x in conn.execute(
                "SELECT id, amount, method, payment_type, notes, voided_at, at FROM payments WHERE reservation_id=? ORDER BY id",
                (rid,),
            ).fetchall()
        ]
        invoices = _list_invoice_files_for_reservation(rid)
        charges = float(bd.get("total_charges") or 0)
        paid = float(bd.get("total_paid") or 0)
        due = float(bd.get("balance_due") or 0)
        status = r["status"]
        if status not in ("Cancelled", "No-Show", "Deleted"):
            total_charges += charges
            total_paid += paid
            if due > 0:
                total_outstanding += due
            total_nights += max(0, nights)
        if status == "Checked Out":
            completed_stays += 1
        rn = r["room_number"] or ""
        if rn:
            room_counts[rn] = room_counts.get(rn, 0) + 1
        ci = r["check_in_date"]
        if ci:
            first_visit = ci if not first_visit or ci < first_visit else first_visit
            last_visit = ci if not last_visit or ci > last_visit else last_visit

        trip = {
            "id": rid,
            "room_number": r["room_number"],
            "room_type": r["room_type"],
            "check_in_date": r["check_in_date"],
            "check_out_date": r["check_out_date"],
            "nights": max(0, nights),
            "status": status,
            "source": r["source"],
            "rate_plan": r["rate_plan_name"],
            "agreed_nightly_rate": float(r["agreed_nightly_rate"] or 0),
            "tax_amount": float(r["tax_amount"] or 0),
            "notes": r["notes"] or "",
            "created_at": r["created_at"],
            "balance": bd,
            "pos_items": pos,
            "pos_active": pos_active,
            "payments": pays,
            "invoices": invoices,
        }
        trips.append(trip)
        for x in pos_active:
            all_pos.append(
                {**x, "reservation_id": rid, "room_number": r["room_number"], "check_in_date": r["check_in_date"]}
            )
        for x in pays:
            if not x.get("voided_at"):
                all_payments.append(
                    {**x, "reservation_id": rid, "room_number": r["room_number"], "check_in_date": r["check_in_date"]}
                )

    # spend by category (POS items)
    pos_totals = {}
    for x in all_pos:
        name = (x.get("item_description") or "Item").strip()
        qty = float(x.get("quantity") or 0)
        gross = qty * float(x.get("unit_price") or 0) + float(x.get("tax_amount") or 0)
        pos_totals[name] = pos_totals.get(name, 0.0) + gross
    top_items = sorted(
        [{"item": k, "gross": round(v, 2)} for k, v in pos_totals.items()], key=lambda i: i["gross"], reverse=True
    )[:10]

    favorite_room = None
    if room_counts:
        favorite_room = sorted(room_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    stats = {
        "stays_total": len(trips),
        "completed_stays": completed_stays,
        "total_nights": total_nights,
        "total_charges": round(total_charges, 2),
        "total_paid": round(total_paid, 2),
        "total_outstanding": round(total_outstanding, 2),
        "pos_gross_total": round(sum(t["gross"] for t in top_items) if top_items else 0.0, 2),
        "first_visit": first_visit,
        "last_visit": last_visit,
        "favorite_room": favorite_room,
    }
    # add grand pos total accurately
    stats["pos_gross_total"] = round(
        sum(
            float(x.get("quantity") or 0) * float(x.get("unit_price") or 0) + float(x.get("tax_amount") or 0)
            for x in all_pos
        ),
        2,
    )

    return {
        "guest": guest,
        "stats": stats,
        "trips": trips,
        "all_pos": sorted(all_pos, key=lambda x: (x.get("created_at") or "", x.get("id") or 0), reverse=True),
        "all_payments": sorted(all_payments, key=lambda x: (x.get("at") or "", x.get("id") or 0), reverse=True),
        "top_items_overall": top_items,
    }


def _current_tenant_id_safe() -> str:
    try:
        from app_core.tenant import get_current_tenant_id

        return get_current_tenant_id() or "local-default"
    except Exception:
        return "local-default"


def get_all_rooms():
    tid = _current_tenant_id_safe()
    conn = db.connect()
    # Literal queries only (detail columns first, basic-column fallback for
    # older schemas), tenant-scoped with an unscoped fallback.
    attempts = (
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status, "
            "capacity_guests, included_guests, extra_guest_price "
            "FROM rooms WHERE tenant_id=? ORDER BY room_number",
            (tid,),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status, "
            "capacity_guests, included_guests, extra_guest_price "
            "FROM rooms ORDER BY room_number",
            (),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status "
            "FROM rooms WHERE tenant_id=? ORDER BY room_number",
            (tid,),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status "
            "FROM rooms ORDER BY room_number",
            (),
        ),
    )
    for sql, params in attempts:
        try:
            return conn.execute(sql, params).fetchall()
        except Exception:
            continue
    return []


def get_room(room_id):
    tid = _current_tenant_id_safe()
    conn = db.connect()
    attempts = (
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status, "
            "capacity_guests, included_guests, extra_guest_price "
            "FROM rooms WHERE id=? AND tenant_id=?",
            (room_id, tid),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status, "
            "capacity_guests, included_guests, extra_guest_price "
            "FROM rooms WHERE id=?",
            (room_id,),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status "
            "FROM rooms WHERE id=? AND tenant_id=?",
            (room_id, tid),
        ),
        (
            "SELECT id, room_number, room_type, base_price, housekeeping_status "
            "FROM rooms WHERE id=?",
            (room_id,),
        ),
    )
    row = None
    for sql, params in attempts:
        try:
            row = conn.execute(sql, params).fetchone()
            break
        except Exception:
            row = None
            continue
    if not row:
        return None
    out = {
        key: row[key]
        for key in ("id", "room_number", "room_type", "base_price", "housekeeping_status")
    }
    for key in ("capacity_guests", "included_guests", "extra_guest_price"):
        try:
            out[key] = row[key]
        except Exception:
            out[key] = None
    if out.get("extra_guest_price") is None:
        out["extra_guest_price"] = 0
    return out


def update_housekeeping_status(room_id, status):
    allowed = ("Clean", "Dirty", "Maintenance", "Inspected", "Out of Order", "Occupied")
    if status not in allowed:
        raise ValueError("Invalid status.")
    with db.transaction() as conn:
        conn.execute("UPDATE rooms SET housekeeping_status=? WHERE id=?", (status, int(room_id)))
        # P3 automation: keep task lifecycle consistent when room is manually marked clean/inspected
        if status in ("Clean", "Inspected"):
            task_status = "done" if status == "Clean" else "inspected"
            ts_parts = ["status=?"]
            params: list[str | int] = [task_status]
            if task_status == "done":
                ts_parts.append("completed_at=COALESCE(completed_at, datetime('now','localtime'))")
            else:
                ts_parts.append("completed_at=COALESCE(completed_at, datetime('now','localtime'))")
                ts_parts.append("inspected_at=COALESCE(inspected_at, datetime('now','localtime'))")
            params.append(int(room_id))
            _hk_upd_sql = f"UPDATE housekeeping_tasks SET {', '.join(ts_parts)} WHERE room_id=? AND status IN ('pending','in_progress')"  # nosec B608
            conn.execute(_hk_upd_sql, params)


def update_room_price(room_id, new_price, password):
    _require_super_password(password)
    if new_price < 0:
        raise ValueError("Price cannot be negative.")
    with db.transaction() as conn:
        conn.execute("UPDATE rooms SET base_price=? WHERE id=?", (new_price, room_id))
    _audit("room_price_change", "room", room_id, f"new={new_price}")


def update_room_type(room_id, new_type, password):
    _require_super_password(password)
    if not new_type or not new_type.strip():
        raise ValueError("Type cannot be empty.")
    with db.transaction() as conn:
        conn.execute("UPDATE rooms SET room_type=? WHERE id=?", (new_type.strip(), room_id))
    _audit("room_type_change", "room", room_id, new_type)


# ═══════════════════════════════════════════════════════════════════════════
# PUBLIC PAGE DATA + BOOKING REQUESTS (additive; tenant DB scoped)
# ═══════════════════════════════════════════════════════════════════════════


def _room_get(room, key, default=None):
    try:
        return room.get(key, default)
    except Exception:
        try:
            value = room[key]
        except Exception:
            return default
        return default if value is None else value


def effective_included_guests(room) -> int:
    """Guests included in the room's base price.

    Default (``included_guests`` NULL/unset) follows the room's capacity:
    up to ``capacity_guests`` guests are included. An explicit included
    count below capacity enables the extra-guest charge.
    """
    raw_cap = _room_get(room, "capacity_guests", None)
    try:
        cap = int(raw_cap) if raw_cap not in (None, "") else 2
    except Exception:
        cap = 2
    if cap < 0:
        cap = 0
    raw_inc = _room_get(room, "included_guests", None)
    if raw_inc in (None, ""):
        return cap
    try:
        inc = int(raw_inc)
    except Exception:
        return cap
    if inc < 1:
        return cap
    return min(inc, cap) if cap > 0 else inc


def extra_guest_breakdown(room, guests_in_room) -> dict:
    """Per-night extra-guest charge breakdown for ``guests_in_room`` in ``room``."""
    try:
        price = float(_room_get(room, "extra_guest_price", 0) or 0)
    except Exception:
        price = 0.0
    if price < 0:
        price = 0.0
    try:
        assigned = max(0, int(guests_in_room or 0))
    except Exception:
        assigned = 0
    included = effective_included_guests(room)
    extra_guests = max(0, assigned - included)
    raw_cap = _room_get(room, "capacity_guests", None)
    try:
        cap = int(raw_cap) if raw_cap not in (None, "") else 2
    except Exception:
        cap = 2
    return {
        "capacity_guests": cap,
        "included_guests": included,
        "extra_guest_price": round(price, 2),
        "extra_guests": extra_guests,
        "extra_guest_nightly": round(extra_guests * price, 2),
    }


def extra_guest_nightly(room, guests_in_room) -> float:
    """Per-night amount charged for guests beyond the included count."""
    return extra_guest_breakdown(room, guests_in_room)["extra_guest_nightly"]


def update_room_public_fields(
    room_id, password, *, description=None, capacity_guests=None, amenities=None, size_sqm=None, image_path=None, sort_order=None, is_public=None, gallery_keys=None, included_guests=None, extra_guest_price=None
):
    _require_super_password(password)
    updates = []
    if description is not None:
        updates.append(("UPDATE rooms SET description=? WHERE id=?", (str(description).strip()[:2000], int(room_id))))
    if capacity_guests is not None:
        cap = int(capacity_guests)
        if cap < 1:
            raise ValueError("Capacity must be at least 1 guest.")
        updates.append(("UPDATE rooms SET capacity_guests=? WHERE id=?", (cap, int(room_id))))
    if included_guests is not None:
        # 0 resets to the default (included = capacity); otherwise 1..capacity.
        inc = int(included_guests)
        if inc < 0:
            raise ValueError("Included guests cannot be negative.")
        if inc == 0:
            updates.append(("UPDATE rooms SET included_guests=NULL WHERE id=?", (int(room_id),)))
        else:
            updates.append(("UPDATE rooms SET included_guests=? WHERE id=?", (inc, int(room_id))))
    if extra_guest_price is not None:
        extra = float(extra_guest_price)
        if extra < 0:
            raise ValueError("Extra guest price cannot be negative.")
        updates.append(("UPDATE rooms SET extra_guest_price=? WHERE id=?", (round(extra, 2), int(room_id))))
    if amenities is not None:
        updates.append(("UPDATE rooms SET amenities=? WHERE id=?", (str(amenities).strip()[:500], int(room_id))))
    if size_sqm is not None:
        size = float(size_sqm)
        if size < 0:
            raise ValueError("Size cannot be negative.")
        updates.append(("UPDATE rooms SET size_sqm=? WHERE id=?", (size, int(room_id))))
    if image_path is not None:
        updates.append(("UPDATE rooms SET image_path=? WHERE id=?", (str(image_path).strip()[:300], int(room_id))))
    if gallery_keys is not None:
        clean = [str(k).strip()[:300] for k in list(gallery_keys)[:12] if str(k).strip()]
        updates.append(("UPDATE rooms SET gallery_json=? WHERE id=?", (json.dumps(clean), int(room_id))))
    if sort_order is not None:
        updates.append(("UPDATE rooms SET sort_order=? WHERE id=?", (int(sort_order), int(room_id))))
    if is_public is not None:
        updates.append(("UPDATE rooms SET is_public=? WHERE id=?", (1 if is_public else 0, int(room_id))))
    if not updates:
        return
    with db.transaction() as conn:
        for _sql, _params in updates:
            conn.execute(_sql, _params)
    _audit("room_public_update", "room", room_id, f"{len(updates)} field(s)")


_PUBLIC_FIELD_SQL = {
    "inventory": {
        "description": "UPDATE inventory SET description=? WHERE id=?",
        "image_path": "UPDATE inventory SET image_path=? WHERE id=?",
        "is_public": "UPDATE inventory SET is_public=? WHERE id=?",
    },
    "meals": {
        "image_path": "UPDATE meals SET image_path=? WHERE id=?",
        "is_public": "UPDATE meals SET is_public=? WHERE id=?",
    },
    "activities": {
        "image_path": "UPDATE activities SET image_path=? WHERE id=?",
        "is_public": "UPDATE activities SET is_public=? WHERE id=?",
    },
    "service_catalog": {
        "image_path": "UPDATE service_catalog SET image_path=? WHERE id=?",
        "is_public": "UPDATE service_catalog SET is_public=? WHERE id=?",
    },
    "packages": {
        "image_path": "UPDATE packages SET image_path=? WHERE id=?",
        "is_public": "UPDATE packages SET is_public=? WHERE id=?",
    },
}


def _public_field_updater(table):
    def _update(entity_id, password, **fields):
        _require_super_password(password)
        statements = _PUBLIC_FIELD_SQL[table]
        applied = []
        with db.transaction() as conn:
            for key, sql in statements.items():
                if key in fields and fields[key] is not None:
                    value = (1 if fields[key] else 0) if key == "is_public" else fields[key]
                    conn.execute(sql, (value, int(entity_id)))
                    applied.append(key)
        if applied:
            _audit(f"{table}_public_update", table, entity_id, ",".join(applied))

    return _update


update_inventory_public_fields = _public_field_updater("inventory")
update_meal_public_fields = _public_field_updater("meals")
update_activity_public_fields = _public_field_updater("activities")
update_service_public_fields = _public_field_updater("service_catalog")
update_package_public_fields = _public_field_updater("packages")


def list_public_rooms():
    rows = db.connect().execute(
        "SELECT * FROM rooms WHERE is_public=1 ORDER BY sort_order ASC, room_type ASC, room_number ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def public_room_types(check_in=None, check_out=None):
    rooms = list_public_rooms()
    avail_ids = None
    if check_in and check_out:
        try:
            avail_ids = {int(r["id"]) for r in get_rooms_available_between(check_in, check_out)}
        except Exception:
            avail_ids = set()
    grouped: dict[str, dict] = {}
    order: list[str] = []
    for room in rooms:
        rtype = str(room.get("room_type") or "").strip() or "Room"
        if rtype not in grouped:
            grouped[rtype] = {
                "room_type": rtype,
                "description": "",
                "image_path": "",
                "amenities": "",
                "capacity_per_room": 0,
                "units": 0,
                "from_price": None,
                "available_count": 0,
                "rooms": [],
            }
            order.append(rtype)
        g = grouped[rtype]
        g["rooms"].append(room)
        g["units"] += 1
        _inc = effective_included_guests(room)
        _extra = float(_room_get(room, "extra_guest_price", 0) or 0)
        g["included_guests"] = _inc if g.get("included_guests") is None else min(g["included_guests"], _inc)
        g["extra_guest_price"] = _extra if g.get("extra_guest_price") is None else min(g["extra_guest_price"], _extra)
        if not g["description"] and str(room.get("description") or "").strip():
            g["description"] = room["description"]
        if not g["image_path"] and str(room.get("image_path") or "").strip():
            g["image_path"] = room["image_path"]
        if not g["amenities"] and str(room.get("amenities") or "").strip():
            g["amenities"] = room["amenities"]
        cap = int(room.get("capacity_guests") or 0)
        g["capacity_per_room"] = max(g["capacity_per_room"], cap)
        price = float(room.get("base_price") or 0)
        g["from_price"] = price if g["from_price"] is None else min(g["from_price"], price)
        if avail_ids is not None and int(room["id"]) in avail_ids:
            g["available_count"] += 1
    out = []
    for rtype in order:
        g = grouped[rtype]
        g.pop("rooms", None)
        out.append(g)
    return out


def list_public_menu():
    meals = [
        dict(r)
        for r in db.connect()
        .execute(
            "SELECT id, name, description, selling_price, category, image_path FROM meals "
            "WHERE active=1 AND is_public=1 ORDER BY category ASC, name ASC"
        )
        .fetchall()
    ]
    items = [
        dict(r)
        for r in db.connect()
        .execute(
            "SELECT id, item_name AS name, description, category, selling_price, image_path, stock_qty "
            "FROM inventory WHERE active=1 AND is_public=1 ORDER BY category ASC, item_name ASC"
        )
        .fetchall()
    ]
    # A meal's own linked inventory row is represented by the meal itself
    # (avoids duplicates), and purely operational ingredients never surface
    # publicly even if flagged.
    hidden: set[int] = set()
    try:
        for r in db.connect().execute("SELECT linked_inventory_id FROM meals WHERE linked_inventory_id IS NOT NULL"):
            hidden.add(int(r[0]))
    except Exception:
        pass
    try:
        from app_core.services.products import operational_inventory_ids

        hidden |= operational_inventory_ids()
    except Exception:
        pass
    items = [i for i in items if int(i["id"]) not in hidden]
    for item in items:
        item["available"] = float(item.pop("stock_qty") or 0) > 0
    return {"meals": meals, "items": items}


def list_public_activities():
    return [
        dict(r)
        for r in db.connect()
        .execute(
            "SELECT id, name, description, category, unit_price, image_path FROM activities "
            "WHERE active=1 AND is_public=1 ORDER BY category ASC, name ASC"
        )
        .fetchall()
    ]


def public_availability(check_in, check_out, guests=1, rooms_needed=1):
    """Availability + priced estimate over *listed* rooms only (public-safe)."""
    try:
        guests_i = max(1, int(guests or 1))
        rooms_i = max(1, int(rooms_needed or 1))
    except Exception:
        raise ValueError("Guests and rooms must be numbers.")
    _d1 = datetime.strptime(str(check_in), DATE_FMT)
    _d2 = datetime.strptime(str(check_out), DATE_FMT)
    if _d2 <= _d1:
        raise ValueError("Check-out must be after check-in.")
    nights = _nights(check_in, check_out)  # raises ValueError on bad dates
    min_nights = int(get_setting("min_nights", "1") or 1)
    if nights < min_nights:
        raise ValueError(f"Stay must be at least {min_nights} night(s).")
    if guests_i > 200 or rooms_i > 20:
        raise ValueError("Guests/rooms counts are out of supported range.")
    listed = {int(r["id"]): r for r in list_public_rooms()}
    try:
        avail_rows = get_rooms_available_between(check_in, check_out)
    except Exception:
        avail_rows = []
    candidates = [listed[int(r["id"])] for r in avail_rows if int(r["id"]) in listed]
    candidates.sort(
        key=lambda r: (float(r.get("base_price") or 0), -int(r.get("capacity_guests") or 0), int(r.get("sort_order") or 0))
    )
    # Exact allocation: choose rooms_i rooms and distribute guests across
    # them minimizing gross price (DP over count x assigned guests).
    # Nightly rates honor rate plans/rules via resolve_reservation_pricing
    # (seasonal pricing), falling back to base_price; guests beyond a room's
    # included count (default: its capacity) add extra_guest_price/night.
    _rates: dict[int, float] = {}

    def _nightly(room) -> float:
        rid = int(room["id"])
        if rid not in _rates:
            base = float(room.get("base_price") or 0)
            try:
                snap = resolve_reservation_pricing(
                    rid, None, check_in, check_out, base, source="Website"
                )
                _rates[rid] = float((snap.get("pricing") or {}).get("rule_resolved_nightly") or base)
            except Exception:
                _rates[rid] = base
        return _rates[rid]

    def _gross(room, assigned):
        net = round((_nightly(room) + extra_guest_nightly(room, assigned)) * nights, 2)
        return float(calculate_charge_tax("accommodation", net, nights).get("gross") or 0)

    dp: dict[tuple[int, int], tuple[float, tuple]] = {(0, 0): (0.0, ())}
    for room in candidates:
        cap = max(0, int(room.get("capacity_guests") or 0))
        for (count, assigned_sum), (total_cost, pairs) in list(dp.items()):
            if count >= rooms_i:
                continue
            remaining = guests_i - assigned_sum
            if remaining <= 0:
                options = (0,)
            else:
                lo = 1 if guests_i >= rooms_i else 0
                hi = min(cap, remaining)
                options = range(lo, hi + 1) if hi >= lo else ()
            for assigned in options:
                new_key = (count + 1, min(guests_i, assigned_sum + assigned))
                new_cost = total_cost + _gross(room, assigned)
                current = dp.get(new_key)
                if current is None or new_cost < current[0]:
                    dp[new_key] = (new_cost, (*pairs, (room, assigned)))
    best = dp.get((rooms_i, guests_i))
    chosen_pairs = list(best[1]) if best else []
    chosen = [room for room, _assigned in chosen_pairs]
    capacity_sum = sum(int(r.get("capacity_guests") or 0) for r in chosen)
    per_type = public_room_types(check_in, check_out)
    base_result = {
        "check_in": check_in,
        "check_out": check_out,
        "nights": nights,
        "guests": guests_i,
        "rooms_needed": rooms_i,
        "currency": get_setting("currency", "") or CURRENCY,
        "per_type": per_type,
    }
    if len(chosen) < rooms_i or capacity_sum < guests_i:
        return {
            **base_result,
            "available": False,
            "reason": "Not enough listed rooms available for these dates/guests. Please adjust dates or contact us.",
            "rooms": [],
        }
    subtotal = service_amt = vat_amt = city_amt = total = 0.0
    extra_total = 0.0
    chosen_out = []
    for room, assigned in chosen_pairs:
        breakdown = extra_guest_breakdown(room, assigned)
        effective_nightly = round(_nightly(room) + breakdown["extra_guest_nightly"], 2)
        net = round(effective_nightly * nights, 2)
        tax = calculate_charge_tax("accommodation", net, nights)
        subtotal += net
        extra_total += breakdown["extra_guest_nightly"] * nights
        service_amt += float(tax.get("service") or 0)
        vat_amt += float(tax.get("vat") or 0)
        city_amt += float(tax.get("city_tax") or 0)
        total += float(tax.get("gross") or 0)
        chosen_out.append(
            {
                "room_id": int(room["id"]),
                "room_number": room.get("room_number"),
                "room_type": room.get("room_type"),
                "base_price": float(room.get("base_price") or 0),
                "nightly_rate": round(_nightly(room), 2),
                "effective_nightly_rate": effective_nightly,
                "capacity_guests": int(room.get("capacity_guests") or 0),
                "guests_assigned": assigned,
                "included_guests": breakdown["included_guests"],
                "extra_guest_price": breakdown["extra_guest_price"],
                "extra_guests": breakdown["extra_guests"],
                "extra_guest_nightly": breakdown["extra_guest_nightly"],
            }
        )
    return {
        **base_result,
        "available": True,
        "rooms": chosen_out,
        "capacity_total": capacity_sum,
        "estimate": {
            "nightly_subtotal": round(subtotal, 2),
            "extra_guest_amount": round(extra_total, 2),
            "service_amount": round(service_amt, 2),
            "vat_amount": round(vat_amt, 2),
            "city_tax_amount": round(city_amt, 2),
            "total_amount": round(total, 2),
            "currency": get_setting("currency", "") or CURRENCY,
        },
    }


def _booking_request_dict(row):
    if row is None:
        return None
    out = dict(row)
    for key, alias in (("room_ids_json", "room_ids"), ("reservation_ids_json", "reservation_ids")):
        try:
            out[alias] = json.loads(out.pop(key) or "[]")
        except Exception:
            out[alias] = []
    return out


def create_booking_request(
    guest_name, guest_phone, guest_email, check_in, check_out, guests, rooms_needed, room_type="", notes="", utm_json="", gclid=""
):
    name = str(guest_name or "").strip()
    if not name:
        raise ValueError("Guest name is required.")
    avail = public_availability(check_in, check_out, guests, rooms_needed)
    if not avail.get("available"):
        raise ValueError(str(avail.get("reason") or "Not available for these dates."))
    est = avail["estimate"]
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        pass
    reference = ""
    for _ in range(5):
        stamp = datetime.now().strftime("%Y%m%d")
        reference = f"BK-{stamp}-{secrets.token_hex(3).upper()}"
        exists = db.connect().execute("SELECT 1 FROM booking_requests WHERE reference=?", (reference,)).fetchone()
        if not exists:
            break
    else:
        raise ValueError("Could not allocate a booking reference; please retry.")
    chosen_types = sorted({str(r.get("room_type") or "") for r in avail["rooms"]})
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO booking_requests
            (reference, tenant_id, guest_name, guest_phone, guest_email, room_type, room_ids_json,
             check_in_date, check_out_date, nights, guests, rooms_count, nightly_subtotal,
             service_amount, vat_amount, city_tax_amount, total_amount, currency, status, notes, utm_json, gclid)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                reference,
                tenant_id,
                name,
                str(guest_phone or "").strip(),
                str(guest_email or "").strip(),
                str(room_type or ", ".join(chosen_types)).strip(),
                json.dumps([r["room_id"] for r in avail["rooms"]]),
                check_in,
                check_out,
                int(avail["nights"]),
                int(avail["guests"]),
                int(avail["rooms_needed"]),
                est["nightly_subtotal"],
                est["service_amount"],
                est["vat_amount"],
                est["city_tax_amount"],
                est["total_amount"],
                est["currency"],
                "pending",
                str(notes or "").strip()[:1000],
                str(utm_json or "{}")[:2000],
                str(gclid or "").strip()[:200],
            ),
        )
    _audit("booking_request_create", "booking_request", reference, f"rooms={avail['rooms_needed']} guests={avail['guests']}")
    return _booking_request_full(reference)


def _booking_request_full(reference):
    """Full booking-request row (internal use: guest details, rooms, money)."""
    row = db.connect().execute(
        "SELECT * FROM booking_requests WHERE reference=?", (str(reference or "").strip(),)
    ).fetchone()
    return _booking_request_dict(row)


def get_booking_request(reference, phone=None):
    """Look up a booking request by reference.

    P2-16: guest-identifying details are only returned when ``phone`` matches
    the phone on the request (normalized via ``_norm_phone``). Without a phone
    the result is a minimal status: reference, status and dates. A supplied but
    non-matching phone returns ``None`` (the request is hidden).
    """
    out = _booking_request_full(reference)
    if out is None:
        return None
    if not phone:
        return {
            "reference": out.get("reference"),
            "status": out.get("status"),
            "check_in_date": out.get("check_in_date"),
            "check_out_date": out.get("check_out_date"),
            "phone_required": True,
        }
    digits = _norm_phone(phone)
    row_digits = _norm_phone(out.get("guest_phone"))
    if not digits or digits != row_digits:
        return None
    return out


def list_booking_requests(status=None, limit=100):
    q = "SELECT * FROM booking_requests"
    params: tuple = ()
    if status:
        q += " WHERE status=?"
        params = (str(status),)
    q += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params = (*params, max(1, min(int(limit or 100), 500)))
    return [_booking_request_dict(r) for r in db.connect().execute(q, params).fetchall()]


def _quoted_room_nightly_rates(rooms, quoted_nightly_subtotal, nights):
    """Recover per-room nightly rates from a booking request's quoted subtotal.

    The request persists only the aggregate room subtotal (sum of each room's
    quoted effective nightly rate x nights), not the per-room split. Split it
    proportionally to the rooms' current base prices; the last room absorbs
    rounding so the sum is exactly the quoted subtotal. Legacy requests with a
    zero quote fall back to each room's base price.
    """
    total_nightly = round(float(quoted_nightly_subtotal or 0) / max(1, int(nights or 1)), 2)
    if total_nightly <= 0:
        return [round(float(r["base_price"] or 0), 2) for r in rooms]
    weights = [max(0.0, float(r["base_price"] or 0)) for r in rooms]
    if sum(weights) <= 0:
        weights = [1.0 for _ in rooms]
    weight_sum = sum(weights)
    rates = []
    remaining = total_nightly
    for idx, weight in enumerate(weights):
        if idx == len(weights) - 1:
            rate = round(max(0.0, remaining), 2)
        else:
            rate = round(total_nightly * weight / weight_sum, 2)
            remaining = round(remaining - rate, 2)
        rates.append(rate)
    return rates


def _confirm_booking_request(reference):
    """Create reservations for a pending booking request (internal).

    Callers enforce authorization: staff approval goes through
    :func:`decide_booking_request` (super password), while the public web
    flow uses :func:`auto_confirm_booking_request` after availability,
    Turnstile, and rate-limit checks.
    """
    row = _booking_request_full(reference)
    if row is None:
        raise ValueError("Booking request not found.")
    if str(row.get("status") or "") != "pending":
        raise ValueError("Booking request was already decided.")
    decided_at = datetime.now().strftime(DATETIME_FMT)

    # ---- pre-flight (read-only) -------------------------------------------
    room_ids = []
    for raw in row.get("room_ids") or []:
        try:
            room_ids.append(int(raw))
        except (TypeError, ValueError):
            raise ValueError(f"Room {raw} no longer exists.")
    if not room_ids:
        raise ValueError("Booking request has no rooms.")
    rooms = []
    for room_id in room_ids:
        room = db.connect().execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        if room is None:
            raise ValueError(f"Room {room_id} no longer exists.")
        rooms.append(room)
    nights = int(row.get("nights") or 0)
    if nights <= 0:
        nights = _nights(row["check_in_date"], row["check_out_date"])
    rates = _quoted_room_nightly_rates(rooms, row.get("nightly_subtotal"), nights)
    prepared = []
    for room, rate in zip(rooms, rates):
        tax = calculate_charge_tax("accommodation", float(rate * nights), nights)
        try:
            snapshot = resolve_reservation_pricing(
                int(room["id"]), None, row["check_in_date"], row["check_out_date"], float(rate), source="Website"
            )
            snapshot_json = json.dumps(snapshot, ensure_ascii=False)
        except Exception:
            snapshot_json = "{}"
        prepared.append((room, float(rate), tax, snapshot_json))

    # Resolve the guest without creating a row yet: guest creation happens
    # inside the approval transaction so a failed approval leaves no trace.
    guest_name = str(row.get("guest_name") or "").strip()
    matches = find_guest_matches(guest_name, row.get("guest_phone") or "", row.get("guest_email") or "", threshold=0.95)
    if matches:
        gid, canon = int(matches[0]["id"]), matches[0]["name"]
    else:
        gid, canon = None, guest_name

    reservation_ids = []
    try:
        # P2-2: one transaction for every room + the request status update.
        # Any failure (overlap, OOO, missing room) rolls back all reservations.
        with db.transaction() as conn:
            current = conn.execute("SELECT status FROM booking_requests WHERE reference=?", (reference,)).fetchone()
            if not current or str(current["status"] or "") != "pending":
                raise ValueError("Booking request was already decided.")
            if gid is None:
                cur = conn.execute(
                    "INSERT INTO guests (canonical_name, phone, email) VALUES (?, ?, ?)",
                    (guest_name, str(row.get("guest_phone") or "").strip(), str(row.get("guest_email") or "").strip()),
                )
                gid = cur.lastrowid
            for room, rate, tax, snapshot_json in prepared:
                if not check_room_availability(
                    int(room["id"]), row["check_in_date"], row["check_out_date"], conn=conn
                ):
                    raise ValueError(f"Room {room['room_number']} is already booked for these dates.")
                rid = _insert_reservation_tx(
                    conn,
                    guest_id=gid,
                    guest_name=canon,
                    source="Website",
                    source_detail="",
                    market_segment="",
                    room_id=int(room["id"]),
                    rate_plan_id=None,
                    agreed_nightly_rate=rate,
                    tax=tax,
                    check_in=row["check_in_date"],
                    check_out=row["check_out_date"],
                    notes=f"Public booking {reference}",
                    booking_notes=f"Public booking {reference}",
                    pricing_snapshot_json=snapshot_json,
                )
                reservation_ids.append(int(rid))
            cur = conn.execute(
                "UPDATE booking_requests SET status='confirmed', decided_at=?, reservation_ids_json=? "
                "WHERE reference=? AND status='pending'",
                (decided_at, json.dumps(reservation_ids), reference),
            )
            if cur.rowcount == 0:
                raise ValueError("Booking request was already decided.")
    except sqlite3.IntegrityError as exc:
        if db.ROOM_OVERLAP_MESSAGE in str(exc):
            raise ValueError("Room is already booked for these dates.") from exc
        raise
    _audit("booking_request_confirm", "booking_request", reference, f"reservations={reservation_ids}")
    return _booking_request_full(reference)


def decide_booking_request(reference, approve, password):
    _require_super_password(password)
    row = _booking_request_full(reference)
    if row is None:
        raise ValueError("Booking request not found.")
    if str(row.get("status") or "") != "pending":
        raise ValueError("Booking request was already decided.")
    decided_at = datetime.now().strftime(DATETIME_FMT)
    if not approve:
        with db.transaction() as conn:
            cur = conn.execute(
                "UPDATE booking_requests SET status='rejected', decided_at=? WHERE reference=? AND status='pending'",
                (decided_at, reference),
            )
            if cur.rowcount == 0:
                raise ValueError("Booking request was already decided.")
        _audit("booking_request_reject", "booking_request", reference, "")
        return _booking_request_full(reference)
    return _confirm_booking_request(reference)


def auto_confirm_booking_request(reference):
    """Confirm a just-created public booking and email the guest.

    This is the system path used by the public booking form: availability
    was checked when the request was created, and confirmation re-checks it
    transactionally before creating reservations. Email is best-effort and
    never rolls back a confirmed reservation.
    """
    confirmed = _confirm_booking_request(reference)
    if confirmed is None:
        raise ValueError("Booking request not found.")
    try:
        from app_core import emailer

        emailer.notify_booking(confirmed)
    except Exception:
        pass
    _audit(
        "booking_request_auto_confirm",
        "booking_request",
        reference,
        f"reservations={confirmed.get('reservation_ids') or []}",
    )
    return confirmed


def cancel_booking_request(reference, phone):
    """Guest-cancel a booking (phone must match the request's phone).

    Pending requests cancel directly. Confirmed (auto-confirmed) bookings
    cancel their still-Reserved, unpaid reservations; paid or in-house
    bookings must be handled by staff so refunds/checkout stay supervised.
    """
    row = _booking_request_full(reference)
    digits = _norm_phone(phone)
    if row is None or not digits or digits != _norm_phone(row.get("guest_phone")):
        raise ValueError("Booking not found for the given phone.")
    status = str(row.get("status") or "")
    if status not in ("pending", "confirmed"):
        raise ValueError("Only pending or confirmed bookings can be cancelled online.")
    if status == "confirmed":
        reservation_ids = []
        for raw_id in row.get("reservation_ids") or []:
            try:
                reservation_ids.append(int(raw_id))
            except Exception:
                continue
        for rid in reservation_ids:
            res = db.connect().execute(
                "SELECT status FROM reservations WHERE id=?", (rid,)
            ).fetchone()
            if res is not None and str(res["status"]) != "Reserved":
                raise ValueError("Only confirmed bookings before check-in can be cancelled online.")
            paid = db.connect().execute(
                "SELECT 1 FROM payments WHERE reservation_id=? AND voided_at IS NULL LIMIT 1", (rid,)
            ).fetchone()
            if paid is not None:
                raise ValueError("Paid bookings must be cancelled by the property.")
        for rid in reservation_ids:
            cancel_reservation(rid, password=None)
    decided_at = datetime.now().strftime(DATETIME_FMT)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE booking_requests SET status='cancelled', decided_at=? WHERE reference=?",
            (decided_at, reference),
        )
    _audit("booking_request_cancel", "booking_request", reference, "guest")
    return _booking_request_full(reference)


def public_availability_calendar(month: str):
    """Per-day listed-room availability counts for a YYYY-MM month (public-safe)."""
    import calendar as _calendar

    first = datetime.strptime(str(month or ""), "%Y-%m")
    days_in_month = _calendar.monthrange(first.year, first.month)[1]
    from ..domain.dates import date_range as _domain_date_range

    listed_ids = {int(r["id"]) for r in list_public_rooms()}
    days = []
    for day in _domain_date_range(first.strftime(DATE_FMT), first.replace(day=days_in_month).strftime(DATE_FMT)):
        nxt = (datetime.strptime(day, DATE_FMT) + timedelta(days=1)).strftime(DATE_FMT)
        try:
            avail_ids = {int(r["id"]) for r in get_rooms_available_between(day, nxt)}
        except Exception:
            avail_ids = set()
        days.append(
            {
                "date": day,
                "available": len(listed_ids & avail_ids),
                "total": len(listed_ids),
            }
        )
    return {"month": first.strftime("%Y-%m"), "days": days}


def list_public_offers():
    """Public offers: listed services + listed packages with item totals."""
    services_list = [
        dict(r)
        for r in db.connect()
        .execute(
            "SELECT id, name, description, category, unit_price, image_path FROM service_catalog "
            "WHERE active=1 AND is_public=1 ORDER BY category ASC, name ASC"
        )
        .fetchall()
    ]
    packages = []
    for pkg in list_packages(active_only=True):
        if not int(pkg.get("is_public") or 0):
            continue
        packages.append(
            {
                "id": pkg["id"],
                "name": pkg.get("name"),
                "description": pkg.get("description") or "",
                "image_path": pkg.get("image_path") or "",
                "estimated_total": pkg.get("estimated_total") or 0,
                "items": [
                    {
                        "name": i.get("service_name") or i.get("description") or "",
                        "quantity": i.get("quantity") or 1,
                        "unit_price": i.get("unit_price")
                        if i.get("unit_price") is not None
                        else i.get("service_unit_price"),
                    }
                    for i in (pkg.get("items") or [])
                ],
            }
        )
    return {"services": services_list, "packages": packages}


def export_confirmed_bookings_csv() -> str:
    """Ads offline-conversion export: confirmed bookings, no guest PII."""
    import io as _io

    buf = _io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["reference", "created_at", "check_in", "check_out", "status", "total_amount", "currency", "gclid", "utm_source", "utm_medium", "utm_campaign"]
    )
    for row in list_booking_requests(status="confirmed", limit=500):
        if row is None:
            continue
        try:
            utm = json.loads(row.get("utm_json") or "{}")
            if not isinstance(utm, dict):
                utm = {}
        except Exception:
            utm = {}
        writer.writerow(
            [
                row.get("reference"),
                row.get("created_at"),
                row.get("check_in_date"),
                row.get("check_out_date"),
                row.get("status"),
                row.get("total_amount"),
                row.get("currency"),
                row.get("gclid") or "",
                utm.get("utm_source") or "",
                utm.get("utm_medium") or "",
                utm.get("utm_campaign") or "",
            ]
        )
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════════════════
# RATE PLANS
# ═══════════════════════════════════════════════════════════════════════════


def get_all_rate_plans():
    return db.connect().execute("SELECT id, name, price_modifier FROM rate_plans ORDER BY id").fetchall()


def add_rate_plan(name, modifier, password):
    _require_super_password(password)
    if not name or not name.strip():
        raise ValueError("Name is required.")
    if db.connect().execute("SELECT 1 FROM rate_plans WHERE LOWER(name)=LOWER(?)", (name.strip(),)).fetchone():
        raise ValueError("Name already exists.")
    with db.transaction() as conn:
        conn.execute("INSERT INTO rate_plans (name, price_modifier) VALUES (?, ?)", (name.strip(), float(modifier)))
    _audit("rate_plan_add", "rate_plan", "", name)


def update_rate_plan(plan_id, name, modifier, password):
    _require_super_password(password)
    if not name or not name.strip():
        raise ValueError("Name is required.")
    if (
        db.connect()
        .execute("SELECT 1 FROM rate_plans WHERE LOWER(name)=LOWER(?) AND id!=?", (name.strip(), plan_id))
        .fetchone()
    ):
        raise ValueError("Name already exists.")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE rate_plans SET name=?, price_modifier=? WHERE id=?", (name.strip(), float(modifier), plan_id)
        )
    _audit("rate_plan_update", "rate_plan", plan_id, name)


def delete_rate_plan(plan_id, password):
    _require_super_password(password)
    used = db.connect().execute("SELECT COUNT(*) FROM reservations WHERE rate_plan_id=?", (plan_id,)).fetchone()[0]
    if used > 0:
        raise ValueError(f"Cannot delete: {used} reservations use it.")
    with db.transaction() as conn:
        conn.execute("DELETE FROM rate_plans WHERE id=?", (plan_id,))
    _audit("rate_plan_delete", "rate_plan", plan_id, "")


# ═══════════════════════════════════════════════════════════════════════════
# PRICING / RATE RULES / SNAPSHOTS (P2, additive, deterministic)
# ═══════════════════════════════════════════════════════════════════════════


def list_rate_rules(active_only=False):
    q = """SELECT rr.*, rp.name AS rate_plan_name FROM rate_rules rr
           LEFT JOIN rate_plans rp ON rp.id = rr.rate_plan_id WHERE 1=1"""
    if active_only:
        q += " AND rr.active=1"
    q += " ORDER BY rr.active DESC, rr.priority ASC, rr.id DESC"
    return [dict(r) for r in db.connect().execute(q).fetchall()]


def add_rate_rule(
    name,
    adjustment_type="amount",
    adjustment_value=0.0,
    rate_plan_id=None,
    room_type="",
    source="",
    market_segment="",
    start_date="",
    end_date="",
    min_nights=None,
    max_nights=None,
    priority=100,
    active=True,
):
    name = (name or "").strip() or "Rate rule"
    adjustment_type = (adjustment_type or "amount").strip().lower()
    if adjustment_type not in ("amount", "percent", "fixed_night"):
        adjustment_type = "amount"
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO rate_rules
               (name, rate_plan_id, room_type, source, market_segment, start_date, end_date, min_nights, max_nights, adjustment_type, adjustment_value, priority, active)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                name,
                int(rate_plan_id) if rate_plan_id not in (None, "", 0, "0") else None,
                (room_type or "").strip(),
                (source or "").strip(),
                (market_segment or "").strip(),
                (start_date or "").strip(),
                (end_date or "").strip(),
                int(min_nights) if min_nights not in (None, "") else None,
                int(max_nights) if max_nights not in (None, "") else None,
                adjustment_type,
                float(adjustment_value or 0),
                int(priority or 100),
                1 if active else 0,
            ),
        )
        rid = cur.lastrowid
    _audit("rate_rule_add", "rate_rule", rid, name)
    return rid


def update_rate_rule(rule_id, **fields):
    rid = int(rule_id)
    row = db.connect().execute("SELECT * FROM rate_rules WHERE id=?", (rid,)).fetchone()
    if not row:
        raise ValueError("Rate rule not found.")
    allowed = {
        "name",
        "rate_plan_id",
        "room_type",
        "source",
        "market_segment",
        "start_date",
        "end_date",
        "min_nights",
        "max_nights",
        "adjustment_type",
        "adjustment_value",
        "priority",
        "active",
    }
    vals = dict(row)
    for k, v in fields.items():
        if k in allowed:
            vals[k] = v
    if vals.get("adjustment_type") not in ("amount", "percent", "fixed_night"):
        vals["adjustment_type"] = "amount"
    with db.transaction() as conn:
        conn.execute(
            """UPDATE rate_rules SET name=?, rate_plan_id=?, room_type=?, source=?, market_segment=?, start_date=?, end_date=?, min_nights=?, max_nights=?, adjustment_type=?, adjustment_value=?, priority=?, active=?
               WHERE id=?""",
            (
                (vals.get("name") or "Rate rule"),
                vals.get("rate_plan_id"),
                (vals.get("room_type") or ""),
                (vals.get("source") or ""),
                (vals.get("market_segment") or ""),
                (vals.get("start_date") or ""),
                (vals.get("end_date") or ""),
                vals.get("min_nights"),
                vals.get("max_nights"),
                vals.get("adjustment_type"),
                float(vals.get("adjustment_value") or 0),
                int(vals.get("priority") or 100),
                1 if vals.get("active") else 0,
                rid,
            ),
        )
    _audit("rate_rule_update", "rate_rule", rid, vals.get("name") or "")
    return rid


def _rate_rule_applies(
    rule, *, room_type="", rate_plan_id=None, source="", market_segment="", check_in="", check_out="", nights=1
):
    if not rule or not int(rule.get("active") or 0):
        return False
    rt = (room_type or "").strip().lower()
    rrt = (rule.get("room_type") or "").strip().lower()
    if rrt and rrt != rt:
        return False
    rp = rule.get("rate_plan_id")
    if rp not in (None, "", 0, "0") and int(rp) != int(rate_plan_id or 0):
        return False
    rs = (rule.get("source") or "").strip().lower()
    if rs and rs != (source or "").strip().lower():
        return False
    rms = (rule.get("market_segment") or "").strip().lower()
    if rms and rms != (market_segment or "").strip().lower():
        return False
    sd = (rule.get("start_date") or "").strip()
    ed = (rule.get("end_date") or "").strip()
    ci = (check_in or "").strip()
    if sd and ci and ci < sd:
        return False
    if ed and ci and ci > ed:
        return False
    mn = rule.get("min_nights")
    mx = rule.get("max_nights")
    try:
        n = int(nights or 1)
    except Exception:
        n = 1
    if mn not in (None, "") and n < int(mn):
        return False
    if mx not in (None, "") and n > int(mx):
        return False
    return True


def resolve_reservation_pricing(
    room_id, rate_plan_id, check_in, check_out, agreed_nightly_rate, source="", market_segment="", apply_rules=True, guests=None
):
    """Deterministic pricing resolution/snapshot. agreed_nightly_rate remains authoritative input; rules produce suggested/resolved context.

    ``guests`` (optional) adds the extra-guest breakdown for that occupancy;
    the agreed-rate totals are unchanged (quote_reservation_pricing folds the
    extra-guest amount into its suggested-rate totals).
    """
    try:
        room_id = int(room_id)
    except Exception:
        room_id = 0
    try:
        room = (
            db.connect()
            .execute(
                "SELECT id, room_number, room_type, base_price, capacity_guests, "
                "included_guests, extra_guest_price FROM rooms WHERE id=?",
                (room_id,),
            )
            .fetchone()
        )
    except Exception:
        room = (
            db.connect()
            .execute("SELECT id, room_number, room_type, base_price FROM rooms WHERE id=?", (room_id,))
            .fetchone()
        )
    room_type = room["room_type"] if room else ""
    base_price = float(room["base_price"] or 0) if room else 0.0
    plan = None
    modifier = 0.0
    if rate_plan_id not in (None, "", 0, "0"):
        try:
            plan = (
                db.connect()
                .execute("SELECT id, name, price_modifier FROM rate_plans WHERE id=?", (int(rate_plan_id),))
                .fetchone()
            )
            if plan:
                modifier = float(plan["price_modifier"] or 0)
        except Exception:
            plan = None
    try:
        nights = _nights(check_in, check_out)
    except Exception:
        nights = 1
    try:
        agreed = round(float(agreed_nightly_rate or 0), 2)
    except Exception:
        agreed = 0.0
    plan_suggested = round(base_price + modifier, 2) if room else agreed
    resolved = plan_suggested
    applied_rules = []
    if apply_rules:
        rules = db.connect().execute("SELECT * FROM rate_rules WHERE active=1 ORDER BY priority ASC, id ASC").fetchall()
        for rr in rules:
            r = dict(rr)
            if not _rate_rule_applies(
                r,
                room_type=room_type,
                rate_plan_id=rate_plan_id,
                source=source,
                market_segment=market_segment,
                check_in=check_in,
                check_out=check_out,
                nights=nights,
            ):
                continue
            at = r.get("adjustment_type") or "amount"
            av = float(r.get("adjustment_value") or 0)
            before = resolved
            if at == "percent":
                resolved = round(resolved * (1.0 + av / 100.0), 2)
            elif at == "fixed_night":
                resolved = round(av, 2)
            else:
                resolved = round(resolved + av, 2)
            applied_rules.append(
                {"id": r.get("id"), "name": r.get("name"), "type": at, "value": av, "before": before, "after": resolved}
            )
    tax = calculate_charge_tax("accommodation", agreed * nights, nights)
    extra_breakdown = extra_guest_breakdown(room, guests) if room is not None else extra_guest_breakdown({}, guests)
    if guests is None:
        extra_breakdown = {**extra_breakdown, "extra_guests": 0, "extra_guest_nightly": 0.0}
    snapshot = {
        "version": 1,
        "inputs": {
            "room_id": room_id,
            "room_type": room_type,
            "base_price": base_price,
            "guests": guests,
            "rate_plan_id": int(rate_plan_id) if rate_plan_id not in (None, "", 0, "0") else None,
            "rate_plan_name": (plan["name"] if plan else None),
            "rate_plan_modifier": modifier,
            "source": (source or ""),
            "market_segment": (market_segment or ""),
            "check_in": check_in,
            "check_out": check_out,
            "nights": nights,
        },
        "pricing": {
            "plan_suggested_nightly": plan_suggested,
            "rule_resolved_nightly": resolved,
            "agreed_nightly_rate": agreed,
            "applied_rules": applied_rules,
            **extra_breakdown,
            "resolved_with_extra_guest_nightly": round(resolved + extra_breakdown["extra_guest_nightly"], 2),
        },
        "totals": {
            "accommodation_net": round(agreed * nights, 2),
            "tax": tax,
            "accommodation_gross": round((agreed * nights) + tax["service"] + tax["vat"] + tax["city_tax"], 2),
        },
    }
    return snapshot


def quote_reservation_pricing(room_id, rate_plan_id, check_in, check_out, rate=None, source="", market_segment="", guests=None):
    """Return pricing quote/suggestion for UI booking/edit flows (additive, read-only)."""
    try:
        room_id = int(room_id)
    except Exception:
        raise ValueError("Room is required for pricing quote.")
    if not check_in or not check_out:
        raise ValueError("Check-in and check-out dates are required for pricing quote.")
    try:
        nights = _nights(check_in, check_out)
    except Exception as e:
        raise ValueError(str(e))
    # use provided rate if given, else plan-suggested baseline for tax/preview
    try:
        rate_val = float(rate) if rate not in (None, "") else None
    except Exception:
        rate_val = None
    snap = resolve_reservation_pricing(
        room_id,
        rate_plan_id,
        check_in,
        check_out,
        rate_val if rate_val is not None else 0.0,
        source=source or "",
        market_segment=market_segment or "",
        apply_rules=True,
        guests=guests,
    )
    suggested = (
        (snap.get("pricing") or {}).get("rule_resolved_nightly")
        or (snap.get("pricing") or {}).get("plan_suggested_nightly")
        or 0.0
    )
    extra_nightly = float((snap.get("pricing") or {}).get("extra_guest_nightly") or 0)
    if rate_val is None:
        # recompute totals with suggested (+ extra guests) as prospective agreed rate
        effective = float(suggested or 0) + extra_nightly
        tax = calculate_charge_tax("accommodation", effective * nights, nights)
        snap["pricing"]["quoted_nightly_rate"] = round(effective, 2)
        snap["totals"] = {
            "accommodation_net": round(effective * nights, 2),
            "extra_guest_amount": round(extra_nightly * nights, 2),
            "tax": tax,
            "accommodation_gross": round(
                (effective * nights) + tax["service"] + tax["vat"] + tax["city_tax"], 2
            ),
        }
    else:
        snap["pricing"]["quoted_nightly_rate"] = round(float(rate_val), 2)
    snap["quote"] = {
        "nights": nights,
        "suggested_nightly": round(float(suggested or 0), 2),
        "extra_guest_nightly": round(extra_nightly, 2),
        "quoted_nightly": snap["pricing"]["quoted_nightly_rate"],
        "can_apply_suggested": True,
    }
    return snap


# ═══════════════════════════════════════════════════════════════════════════
# RESERVATIONS
# ═══════════════════════════════════════════════════════════════════════════


def count_reservations_using_plan(plan_id):
    return db.connect().execute("SELECT COUNT(*) FROM reservations WHERE rate_plan_id=?", (plan_id,)).fetchone()[0]


STATUS_TRANSITIONS = {
    "Reserved": ["Checked In", "Cancelled", "No-Show"],
    "Checked In": ["Checked Out"],
    "Checked Out": [],
    "Cancelled": [],
    "No-Show": [],
    "Deleted": [],
}


def _nights(ci, co):
    from ..domain.metrics import reservation_nights

    d1 = datetime.strptime(ci, DATE_FMT)
    d2 = datetime.strptime(co, DATE_FMT)
    if d2 < d1:
        raise ValueError("Check-out cannot be before check-in.")
    # Same-day stays keep the historical 1-night minimum; reversed ranges are an error.
    return max(1, reservation_nights(ci, co))


def list_room_blocks(room_id=None, status="active"):
    q = """SELECT rb.*, rm.room_number, rm.room_type FROM room_blocks rb
           LEFT JOIN rooms rm ON rm.id = rb.room_id WHERE 1=1"""
    params = []
    if room_id is not None:
        q += " AND rb.room_id=?"
        params.append(int(room_id))
    if status:
        q += " AND rb.status=?"
        params.append(status)
    q += " ORDER BY rb.start_date DESC, rb.id DESC"
    return [dict(r) for r in db.connect().execute(q, params).fetchall()]


def create_room_block(room_id, block_type, reason, start_date, end_date, notes="", password=None):
    try:
        room_id = int(room_id)
        d1 = datetime.strptime(str(start_date), DATE_FMT)
        d2 = datetime.strptime(str(end_date), DATE_FMT)
    except Exception:
        raise ValueError("Invalid room or dates (YYYY-MM-DD).")
    if d2 <= d1:
        raise ValueError("End date must be after start date.")
    block_type = (block_type or "OOO").strip().upper()
    if block_type not in ("OOO", "OOS"):
        block_type = "OOO"
    room = db.connect().execute("SELECT id FROM rooms WHERE id=?", (room_id,)).fetchone()
    if not room:
        raise ValueError("Room not found.")
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO room_blocks (room_id, block_type, reason, start_date, end_date, status, notes)
               VALUES (?, ?, ?, ?, ?, 'active', ?)""",
            (room_id, block_type, (reason or "").strip(), start_date, end_date, (notes or "").strip()),
        )
        bid = cur.lastrowid
    _audit("room_block_create", "room_block", bid, f"room={room_id} {block_type} {start_date}->{end_date}")
    return bid


def resolve_room_block(block_id, password=None):
    bid = int(block_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT id, status FROM room_blocks WHERE id=?", (bid,)).fetchone()
        if not row:
            raise ValueError("Room block not found.")
        conn.execute(
            "UPDATE room_blocks SET status='resolved', resolved_at=datetime('now','localtime') WHERE id=?", (bid,)
        )
    _audit("room_block_resolve", "room_block", bid, "")
    return bid


def _room_has_active_block(room_id, ci, co, conn=None):
    c = conn or db.connect()
    try:
        row = c.execute(
            """SELECT 1 FROM room_blocks
               WHERE room_id=? AND status='active'
                 AND NOT (end_date <= ? OR start_date >= ?)
               LIMIT 1""",
            (int(room_id), ci, co),
        ).fetchone()
        return bool(row)
    except Exception:
        # table may not exist on very old DB before migration in edge cases
        return False


# Housekeeping statuses that take the room out of inventory regardless of the
# reservation calendar. Compared case-insensitively and trimmed because these
# strings are free-form in legacy databases ('out of order', 'Out Of Order').
_UNAVAILABLE_HOUSEKEEPING_STATUSES = ("out of order", "out of service")


def _room_housekeeping_unavailable(conn, room_id):
    """True when the room is Out of Order / Out of Service (P2-14).

    Also True when the room does not exist: an unknown room is never bookable.
    """
    row = conn.execute("SELECT housekeeping_status FROM rooms WHERE id=?", (int(room_id),)).fetchone()
    if row is None:
        return True
    status = str(row["housekeeping_status"] or "").strip().lower()
    return status in _UNAVAILABLE_HOUSEKEEPING_STATUSES


def check_room_availability(room_id, ci, co, exclude_res_id=None, conn=None):
    from ..domain.availability import is_room_available_for_window, is_window_valid, occupied_night_dates

    c = conn or db.connect()
    if not is_window_valid(ci, co) or not occupied_night_dates(ci, co):
        return False
    if _room_housekeeping_unavailable(c, room_id):
        return False
    rows = c.execute(
        """SELECT id, check_in_date, check_out_date, status FROM reservations
           WHERE room_id=? AND status IN ('Reserved','Checked In')""",
        (room_id,),
    ).fetchall()
    if not is_room_available_for_window(
        [dict(r) for r in rows], ci, co, ignore_reservation_id=exclude_res_id
    ):
        return False
    if _room_has_active_block(room_id, ci, co, conn=c):
        return False
    return True


# ═══════════════════════════════════════════════════════════════════════════
# HOUSEKEEPING TASKS (P3, additive)
# ═══════════════════════════════════════════════════════════════════════════

HK_TASK_STATUSES = {"pending", "in_progress", "done", "inspected", "cancelled"}


def list_housekeeping_tasks(status="", room_id=None, limit=300):
    q = """SELECT ht.*, rm.room_number, rm.room_type, rm.housekeeping_status AS room_housekeeping_status,
                  r.guest_name, r.check_in_date, r.check_out_date, r.status AS reservation_status
           FROM housekeeping_tasks ht
           LEFT JOIN rooms rm ON rm.id = ht.room_id
           LEFT JOIN reservations r ON r.id = ht.reservation_id
           WHERE 1=1"""
    params = []
    if status:
        q += " AND ht.status=?"
        params.append(status)
    if room_id is not None:
        q += " AND ht.room_id=?"
        params.append(int(room_id))
    q += " ORDER BY CASE ht.status WHEN 'pending' THEN 1 WHEN 'in_progress' THEN 2 WHEN 'done' THEN 3 WHEN 'inspected' THEN 4 ELSE 5 END, ht.priority DESC, ht.due_at ASC, ht.id DESC LIMIT ?"
    params.append(int(limit or 300))
    try:
        return [dict(r) for r in db.connect().execute(q, params).fetchall()]
    except Exception:
        return []


def create_housekeeping_task(
    room_id, task_type="cleaning", priority="normal", assignee="", due_at="", notes="", reservation_id=None
):
    room_id = int(room_id)
    room = db.connect().execute("SELECT id, housekeeping_status FROM rooms WHERE id=?", (room_id,)).fetchone()
    if not room:
        raise ValueError("Room not found.")
    task_type = (task_type or "cleaning").strip() or "cleaning"
    priority = (priority or "normal").strip() or "normal"
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO housekeeping_tasks (room_id, reservation_id, task_type, priority, status, assignee, due_at, notes)
               VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)""",
            (
                room_id,
                int(reservation_id) if reservation_id not in (None, "", 0, "0") else None,
                task_type,
                priority,
                (assignee or "").strip(),
                (due_at or "").strip(),
                (notes or "").strip(),
            ),
        )
        tid = cur.lastrowid
        # if creating a cleaning/turnover task, reflect room as Dirty unless already Out of Order
        if room["housekeeping_status"] not in ("Out of Order",):
            try:
                conn.execute("UPDATE rooms SET housekeeping_status='Dirty' WHERE id=?", (room_id,))
            except Exception:
                pass
    _audit("housekeeping_task_create", "housekeeping_task", tid, f"room={room_id} {task_type}")
    return tid


def update_housekeeping_task_status(task_id, status, notes_append=""):
    tid = int(task_id)
    status = (status or "").strip().lower()
    if status not in HK_TASK_STATUSES:
        raise ValueError("Invalid task status.")
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT ht.*, rm.housekeeping_status FROM housekeeping_tasks ht LEFT JOIN rooms rm ON rm.id=ht.room_id WHERE ht.id=?",
            (tid,),
        ).fetchone()
        if not row:
            raise ValueError("Task not found.")
        # Constant SQL per status (no dynamically built UPDATE statements).
        _status_sql = {
            "in_progress": "UPDATE housekeeping_tasks SET status=?, started_at=COALESCE(started_at, datetime('now','localtime')) WHERE id=?",
            "done": "UPDATE housekeeping_tasks SET status=?, completed_at=COALESCE(completed_at, datetime('now','localtime')) WHERE id=?",
            "inspected": "UPDATE housekeeping_tasks SET status=?, completed_at=COALESCE(completed_at, datetime('now','localtime')), inspected_at=COALESCE(inspected_at, datetime('now','localtime')) WHERE id=?",
        }
        _default_sql = _status_sql.get(status, "UPDATE housekeeping_tasks SET status=? WHERE id=?")
        if notes_append:
            conn.execute(
                "UPDATE housekeeping_tasks SET notes=TRIM(COALESCE(notes,'') || CASE WHEN COALESCE(notes,'')<>'' THEN char(10) ELSE '' END || ?) WHERE id=?",
                (str(notes_append), tid),
            )
        conn.execute(_default_sql, (status, tid))
        # reflect room status
        if status == "done":
            conn.execute("UPDATE rooms SET housekeeping_status='Clean' WHERE id=?", (row["room_id"],))
        elif status == "inspected":
            conn.execute("UPDATE rooms SET housekeeping_status='Inspected' WHERE id=?", (row["room_id"],))
        elif status == "in_progress":
            conn.execute("UPDATE rooms SET housekeeping_status='Dirty' WHERE id=?", (row["room_id"],))
    _audit("housekeeping_task_status", "housekeeping_task", tid, status)
    return tid


def update_housekeeping_task(
    task_id, task_type=None, priority=None, assignee=None, due_at=None, notes=None, reservation_id=None
):
    tid = int(task_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM housekeeping_tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            raise ValueError("Housekeeping task not found.")
        # Per-field constant UPDATEs (no dynamically built SQL statements).
        _changed = False
        if task_type is not None:
            conn.execute(
                "UPDATE housekeeping_tasks SET task_type=? WHERE id=?",
                ((task_type or "cleaning").strip() or "cleaning", tid),
            )
            _changed = True
        if priority is not None:
            conn.execute(
                "UPDATE housekeeping_tasks SET priority=? WHERE id=?",
                ((priority or "normal").strip() or "normal", tid),
            )
            _changed = True
        if assignee is not None:
            conn.execute("UPDATE housekeeping_tasks SET assignee=? WHERE id=?", ((assignee or "").strip(), tid))
            _changed = True
        if due_at is not None:
            conn.execute("UPDATE housekeeping_tasks SET due_at=? WHERE id=?", ((due_at or "").strip(), tid))
            _changed = True
        if notes is not None:
            conn.execute("UPDATE housekeeping_tasks SET notes=? WHERE id=?", (str(notes), tid))
            _changed = True
        if reservation_id is not None:
            if reservation_id in ("", 0, "0"):
                rid = None
            else:
                rid = int(reservation_id)
                # validate reservation exists if provided
                r = conn.execute("SELECT id FROM reservations WHERE id=?", (rid,)).fetchone()
                if not r:
                    raise ValueError("Reservation not found.")
            conn.execute("UPDATE housekeeping_tasks SET reservation_id=? WHERE id=?", (rid, tid))
            _changed = True
        if not _changed:
            return tid
    _audit("housekeeping_task_update", "housekeeping_task", tid, "fields_updated")
    return tid


def generate_housekeeping_tasks_for_dirty_rooms(due_at=""):
    """Create pending cleaning tasks for dirty rooms that have no open task (idempotent-ish)."""
    created = 0
    rooms = db.connect().execute("SELECT id, room_number FROM rooms WHERE housekeeping_status='Dirty'").fetchall()
    for rm in rooms:
        existing = (
            db.connect()
            .execute(
                "SELECT 1 FROM housekeeping_tasks WHERE room_id=? AND status IN ('pending','in_progress') LIMIT 1",
                (rm["id"],),
            )
            .fetchone()
        )
        if existing:
            continue
        create_housekeeping_task(
            rm["id"],
            task_type="cleaning",
            priority="normal",
            assignee="",
            due_at=due_at or "",
            notes=f"Auto-generated for dirty room {rm['room_number']}",
        )
        created += 1
    return created


def _insert_reservation_tx(
    conn,
    *,
    guest_id,
    guest_name,
    source,
    source_detail,
    market_segment,
    room_id,
    rate_plan_id,
    agreed_nightly_rate,
    tax,
    check_in,
    check_out,
    notes,
    booking_notes,
    pricing_snapshot_json,
    deposit_amount=0.0,
):
    """INSERT a reservation (+ accommodation charge and optional deposit) on ``conn``.

    The caller owns the transaction. Keeping this separate from
    :func:`create_reservation` lets booking-request approval create every room
    reservation atomically: any failure rolls all of them back. Room-overlap
    aborts raised by the DB guard are translated by the callers.
    """
    cur = conn.execute(
        """INSERT INTO reservations
        (guest_id, guest_name, source, source_detail, market_segment, room_id, rate_plan_id, agreed_nightly_rate, tax_amount,
         check_in_date, check_out_date, status, notes, booking_notes, pricing_snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Reserved', ?, ?, ?)""",
        (
            guest_id,
            guest_name,
            source,
            source_detail,
            market_segment,
            room_id,
            rate_plan_id,
            agreed_nightly_rate,
            tax["service"] + tax["vat"] + tax["city_tax"],
            check_in,
            check_out,
            notes,
            booking_notes,
            pricing_snapshot_json,
        ),
    )
    rid = cur.lastrowid
    _post(
        cur,
        "RES",
        rid,
        "CHARGE",
        "Accommodation",
        tax["net"],
        tax["service"],
        tax["vat"],
        tax["city_tax"],
        "",
        f"Accommodation Res #{rid} - {guest_name}",
    )
    if deposit_amount > 0:
        # Atomic reservation + deposit + ledger share the canonical payment transaction.
        _record_payment_tx(
            conn,
            rid,
            deposit_amount,
            "Cash",
            notes="Deposit at booking",
            payment_type="Deposit",
            allocation_json={"accommodation": round(float(deposit_amount), 2)},
            check_reservation=False,
            ledger_description=f"Deposit Res #{rid}",
        )
    return rid


def create_reservation(
    guest_name,
    source,
    room_id,
    rate_plan_id,
    agreed_nightly_rate,
    ci,
    co,
    deposit_amount=0.0,
    guest_id=None,
    source_detail="",
    market_segment="",
    booking_notes="",
    notes=None,
):
    if not guest_name or not guest_name.strip():
        raise ValueError("Guest name is required.")
    if not isinstance(room_id, int) or room_id <= 0:
        raise ValueError("Room ID must be a positive integer.")
    if agreed_nightly_rate < 0:
        raise ValueError("Rate cannot be negative.")
    from ..domain.money import ZERO, to_decimal, quantize_money

    rate_dec = to_decimal(agreed_nightly_rate, ZERO) or ZERO
    if rate_dec < 0:
        raise ValueError("Rate cannot be negative.")
    agreed_nightly_rate = float(quantize_money(rate_dec))
    try:
        d1 = datetime.strptime(ci, DATE_FMT)
        d2 = datetime.strptime(co, DATE_FMT)
    except ValueError:
        raise ValueError("Dates must be YYYY-MM-DD.")
    if d2 <= d1:
        raise ValueError("Check-out must be after check-in.")
    nights = _nights(ci, co)
    if nights < int(get_setting("min_nights", "1")):
        raise ValueError(f"Stay must be at least {get_setting('min_nights')} nights.")
    if nights > int(get_setting("max_nights", "365")):
        raise ValueError(f"Stay must be at most {get_setting('max_nights')} nights.")
    if rate_plan_id is not None and not isinstance(rate_plan_id, int):
        rate_plan_id = None
    # P2-15: explicit existence checks. Legacy SQLite schemas do not enforce the
    # reservations.room_id FK, so a bad id would otherwise create an orphan row.
    if db.connect().execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone() is None:
        raise ValueError("Room not found.")
    if (
        rate_plan_id is not None
        and db.connect().execute("SELECT 1 FROM rate_plans WHERE id=?", (rate_plan_id,)).fetchone() is None
    ):
        raise ValueError("Rate plan not found.")
    # P2-1: the DB overlap guard (db.py triggers) now always aborts overlapping
    # active reservations, so `allow_overbooking` can no longer bypass a
    # double-booking. The setting is warning-only: keep reading it so operators
    # who still have it enabled see why it has no effect, but never skip the
    # availability check or try to bypass the trigger.
    if get_setting("allow_overbooking", "false") == "true":
        logger.warning(
            "allow_overbooking is enabled but the database room-overlap guard cannot be bypassed; "
            "overlapping reservations will still be rejected."
        )
    if guest_id is None:
        gid, canon, _ = find_or_create_guest(guest_name)
    else:
        gid, canon = guest_id, guest_name
    if deposit_amount < 0:
        raise ValueError("Deposit cannot be negative.")

    source_detail = (source_detail or "").strip()
    market_segment = (market_segment or "").strip()
    if notes is None:
        notes = booking_notes or ""
    booking_notes = (booking_notes or notes or "").strip()
    notes = (notes or booking_notes).strip()

    tax = calculate_charge_tax("accommodation", float(rate_dec * nights), nights)
    try:
        pricing_snapshot = resolve_reservation_pricing(
            room_id, rate_plan_id, ci, co, agreed_nightly_rate, source=source, market_segment=market_segment
        )
        pricing_snapshot_json = json.dumps(pricing_snapshot, ensure_ascii=False)
    except Exception:
        pricing_snapshot_json = "{}"
    try:
        from app_core.entitlements import require_limit
    except Exception:
        require_limit = None
    if require_limit is not None:
        require_limit("reservations", requested=1, label="Reservation")
    try:
        with db.transaction() as conn:
            # P2-1: availability is checked INSIDE the write transaction.
            # BEGIN IMMEDIATE serializes writers, so two concurrent creates for
            # the same room/dates cannot both pass this check; the DB trigger
            # is the final backstop if a writer bypasses this path.
            if not check_room_availability(room_id, ci, co, conn=conn):
                raise ValueError("Room is already booked for these dates.")
            rid = _insert_reservation_tx(
                conn,
                guest_id=gid,
                guest_name=canon,
                source=source,
                source_detail=source_detail,
                market_segment=market_segment,
                room_id=room_id,
                rate_plan_id=rate_plan_id,
                agreed_nightly_rate=agreed_nightly_rate,
                tax=tax,
                check_in=ci,
                check_out=co,
                notes=notes,
                booking_notes=booking_notes,
                pricing_snapshot_json=pricing_snapshot_json,
                deposit_amount=deposit_amount,
            )
    except sqlite3.IntegrityError as exc:
        if db.ROOM_OVERLAP_MESSAGE in str(exc):
            raise ValueError("Room is already booked for these dates.") from exc
        raise
    _audit("reservation_create", "reservation", rid, canon)
    return rid


def _ensure_checkout_housekeeping_task(reservation_id, room_id):
    """P3 automation: ensure a pending cleaning task exists after checkout (idempotent-ish)."""
    try:
        if not room_id:
            return None
        # avoid duplicate open cleaning task for same reservation/room
        row = (
            db.connect()
            .execute(
                """SELECT id FROM housekeeping_tasks
               WHERE room_id=? AND status IN ('pending','in_progress')
                 AND (reservation_id=? OR (reservation_id IS NULL AND task_type='cleaning'))
               ORDER BY id DESC LIMIT 1""",
                (int(room_id), int(reservation_id) if reservation_id else None),
            )
            .fetchone()
        )
        if row:
            return row["id"]
        # create cleaning task (best-effort)
        return create_housekeeping_task(
            room_id=int(room_id),
            task_type="cleaning",
            priority="normal",
            notes=f"Auto-created after checkout (reservation #{reservation_id})"
            if reservation_id
            else "Auto-created after checkout",
            reservation_id=int(reservation_id) if reservation_id else None,
        )
    except Exception:
        return None


def update_reservation_status(rid, new_status, *, override=False, password=None):
    row = db.connect().execute("SELECT status, room_id FROM reservations WHERE id=?", (rid,)).fetchone()
    if not row:
        raise ValueError("Reservation not found.")
    current = row["status"]
    if new_status not in STATUS_TRANSITIONS.get(current, []):
        raise ValueError(f"Cannot move from '{current}' to '{new_status}'.")
    if new_status == "Checked Out":
        # P2-7: enforce checkout_requires_payment at the single status chokepoint
        # (not only in checkout_reservation) so no caller can skip the balance
        # check. An explicit override must carry a valid super password and is
        # recorded in the audit trail.
        needs_override, bal, _thresh = checkout_requires_override(rid)
        if needs_override and not override:
            raise ValueError(f"Unpaid balance {fmt(bal)} requires override.")
        if override:
            if not password or not verify_password(password):
                raise PermissionError("Invalid super password.")
            _audit("checkout_override", "reservation", rid, f"balance {bal}")
    with db.transaction() as conn:
        conn.execute("UPDATE reservations SET status=? WHERE id=?", (new_status, rid))
        if new_status == "Checked In":
            conn.execute("UPDATE rooms SET housekeeping_status='Occupied' WHERE id=?", (row["room_id"],))
        if new_status in ("Checked Out", "Cancelled", "No-Show"):
            conn.execute("UPDATE rooms SET housekeeping_status='Dirty' WHERE id=?", (row["room_id"],))
    _audit("reservation_status", "reservation", rid, f"{current} -> {new_status}")
    # P3 lifecycle automation: auto-create cleaning task after checkout
    try:
        if new_status == "Checked Out":
            _ensure_checkout_housekeeping_task(rid, row["room_id"])
    except Exception:
        pass


def checkout_requires_override(rid):
    bal = calculate_guest_balance(rid)
    requires = get_setting("checkout_requires_payment", "false") == "true"
    thresh = float(get_setting("checkout_unpaid_threshold_egp", "0.01") or 0.01)
    return bool(requires and bal > thresh), round(bal, 2), thresh


def checkout_reservation(rid, override=False, password=None):
    needs_override, bal, _thresh = checkout_requires_override(rid)
    if needs_override and not override:
        raise ValueError(f"Unpaid balance {fmt(bal)} requires override.")
    # update_reservation_status re-checks the setting and records the override
    # (password verification + audit) so every checkout path is covered.
    update_reservation_status(rid, "Checked Out", override=override, password=password)
    return {"rid": rid, "balance": round(bal, 2), "override": bool(override)}


def _cancellation_refund_amount(cur, rid, policy):
    """How much of the payments to refund (0 for full keep, or partial)."""
    paid = (
        cur.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)
        ).fetchone()[0]
        or 0
    )
    if policy == "full_refund":
        return paid, paid
    if policy == "keep_deposit":
        dep = (
            cur.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE reservation_id=? AND payment_type='Deposit' AND voided_at IS NULL",
                (rid,),
            ).fetchone()[0]
            or 0
        )
        return paid, max(0.0, round(paid - dep, 2))
    if policy == "keep_first_night":
        r = cur.execute("SELECT agreed_nightly_rate FROM reservations WHERE id=?", (rid,)).fetchone()
        first = (r["agreed_nightly_rate"] if r else 0) or 0
        return paid, max(0.0, round(paid - first, 2))
    return paid, paid


def estimate_cancellation_outcome(rid, mode):
    """Pure estimate for UI: no mutation, mirrors cancel/no-show policy math."""
    conn = db.connect()
    row = conn.execute(
        "SELECT status, agreed_nightly_rate FROM reservations WHERE id=?",
        (rid,),
    ).fetchone()
    if not row:
        return None
    policy = get_setting("cancel_policy" if mode == "cancel" else "noshow_policy", "full_refund")
    paid, refund = _cancellation_refund_amount(conn, rid, policy)
    return {
        "rid": rid,
        "mode": mode,
        "status": row["status"],
        "policy": policy,
        "total_paid": round(paid, 2),
        "estimated_refund": round(refund, 2),
        "kept_amount": round(max(0.0, paid - refund), 2),
    }


def _reservation_has_payments(rid, conn=None):
    c = conn or db.connect()
    return bool(
        c.execute("SELECT 1 FROM payments WHERE reservation_id=? AND voided_at IS NULL LIMIT 1", (rid,)).fetchone()
    )


def _terminate_reservation_with_policy(
    rid,
    password,
    *,
    target_status,
    policy_setting_key,
    policy_default,
    audit_action,
    not_found_msg,
    invalid_transition_msg,
    password_required_msg,
    refund_note_prefix,
    missing_policy_status_check=None,
):
    # Password gate is state-independent and stays outside the write lock; the
    # status guard is re-read INSIDE the transaction below so two concurrent
    # cancels cannot both pass it (BEGIN IMMEDIATE serializes writers).
    if _reservation_has_payments(rid) and not verify_password(password or ""):
        raise PermissionError(password_required_msg)
    policy = get_setting(policy_setting_key, policy_default)
    with db.transaction() as conn:
        row = conn.execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ValueError(not_found_msg)
        if target_status not in STATUS_TRANSITIONS.get(row["status"], []):
            raise ValueError(invalid_transition_msg(row["status"]))
        cur = conn.cursor()
        paid, refund = _cancellation_refund_amount(cur, rid, policy)
        kept = round(max(0.0, paid - refund), 2)
        _reverse_charges_for_reservation(cur, rid)
        _void_pos_for_reservation(cur, rid)
        _reverse_reservation_services(cur, rid)
        _reverse_reservation_discounts(cur, rid)
        if refund > 0:
            _refund_reservation_payments_tx(
                conn,
                rid,
                refund,
                notes=f"{refund_note_prefix}: {policy}",
                keep_deposits=(policy == "keep_deposit"),
            )
        if kept > 0:
            # Kept deposit/night is revenue, not an orphan PAYMENT row: post the
            # matching charge so P&L shows it and the kept payment is matched.
            _post(
                cur,
                "RES",
                rid,
                "CHARGE",
                "Cancellation Fee",
                kept,
                0,
                0,
                0,
                "",
                f"Cancellation fee Res #{rid} ({policy})",
            )
        conn.execute("UPDATE reservations SET status=? WHERE id=?", (target_status, rid))
        conn.execute(
            "UPDATE rooms SET housekeeping_status='Dirty' WHERE id=(SELECT room_id FROM reservations WHERE id=?)",
            (rid,),
        )
    _audit(audit_action, "reservation", rid, f"policy={policy} refund={refund}")


def cancel_reservation(rid, password=None):
    return _terminate_reservation_with_policy(
        rid,
        password,
        target_status="Cancelled",
        policy_setting_key="cancel_policy",
        policy_default="full_refund",
        audit_action="reservation_cancel",
        not_found_msg="Reservation not found.",
        invalid_transition_msg=lambda st: f"Cannot cancel a '{st}' reservation.",
        password_required_msg="Super password required to cancel a paid or partially paid reservation.",
        refund_note_prefix="Cancel policy",
    )


def mark_no_show(rid, password=None):
    return _terminate_reservation_with_policy(
        rid,
        password,
        target_status="No-Show",
        policy_setting_key="noshow_policy",
        policy_default="keep_first_night",
        audit_action="reservation_no_show",
        not_found_msg="Reservation not found.",
        invalid_transition_msg=lambda st: f"Cannot mark '{st}' as no-show.",
        password_required_msg="Super password required to mark a paid or partially paid reservation as no-show.",
        refund_note_prefix="No-show policy",
    )


def _reverse_charges_for_reservation(cur, rid):
    _reverse(cur, "RES", rid, entry_type_filter=("CHARGE",))


def _void_pos_for_reservation(cur, rid):
    rows = cur.execute("SELECT * FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchall()
    for r in rows:
        _void_pos_item_inner(cur, r)


def _active_charge_gross(cur, ref_type, ref_id):
    """Sum of not-yet-reversed CHARGE gross for a ledger ref (2dp float)."""
    from ..domain.money import quantize_money

    value = (
        cur.execute(
            """SELECT COALESCE(SUM(gl.gross), 0) FROM general_ledger gl
               WHERE gl.ref_type=? AND gl.ref_id=? AND gl.entry_type='CHARGE' AND gl.reverses_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM general_ledger rev WHERE rev.reverses_id = gl.id)""",
            (ref_type, ref_id),
        ).fetchone()[0]
        or 0
    )
    return float(quantize_money(value))


def _walkin_pos_payment(cur, pos_id):
    """Find the walk-in payment covering a POS line (linked at sale time).

    ``complete_walkin_sale`` stores ``WALKIN-POS:<pos ids>`` in the payment
    reference; partial voids rewrite it to the still-active lines. Returns
    ``(payment_row, linked_pos_ids)`` or ``(None, set())`` for unlinked/legacy
    lines (e.g. a walk-in item added without a payment).
    """
    rows = cur.execute(
        """SELECT * FROM payments
           WHERE reservation_id IS NULL AND voided_at IS NULL AND amount > 0
             AND payment_type <> 'Refund' AND reference LIKE 'WALKIN-POS:%'
           ORDER BY id DESC"""
    ).fetchall()
    for row in rows:
        raw = str(row["reference"] or "")[len("WALKIN-POS:") :]
        ids = {int(x) for x in raw.split(",") if x.strip().isdigit()}
        if int(pos_id) in ids:
            return row, ids
    return None, set()


def _compensate_walkin_pos_payment_tx(cur, payment, linked_pos_ids, pos_id, amount):
    """Reverse/refund the walk-in payment behind a voided POS line (same txn).

    Keeps the original payment row: the whole payment is voided through
    ``_void_payment_tx`` when this was its last active line and nothing was
    refunded before; otherwise a linked refund (``refund_of_payment_id``) is
    posted for the voided line so the ledger nets to zero without over-reversing.
    """
    from ..domain.money import quantize_money

    conn = cur.connection
    pay_id = int(payment["id"])
    amount = float(quantize_money(amount))
    if amount <= 0:
        return None
    remaining_ids = {int(i) for i in linked_pos_ids} - {int(pos_id)}
    prior_refunds = conn.execute(
        "SELECT 1 FROM payments WHERE refund_of_payment_id=? AND voided_at IS NULL LIMIT 1", (pay_id,)
    ).fetchone()
    if not remaining_ids and not prior_refunds:
        _void_payment_tx(conn, pay_id)
        return pay_id
    shift_id = _payment_shift_id(payment["method"], payment["shift_id"], auto_link_cash_shift=True)
    refund_id, _created = _record_refund_tx(
        conn,
        None,
        amount,
        payment["method"],
        notes=f"Void walk-in POS #{pos_id}",
        refund_of_payment_id=pay_id,
        shift_id=shift_id,
        check_paid=False,
        ledger_description=f"Void walk-in POS #{pos_id} (payment #{pay_id})",
        ledger_ref_type="PAY",
        normalize_allocation=False,
        allocation_json="{}",
    )
    conn.execute(
        "UPDATE payments SET reference=? WHERE id=?",
        (f"WALKIN-POS:{','.join(str(i) for i in sorted(remaining_ids))}", pay_id),
    )
    return refund_id


def _void_pos_item_inner(cur, pos_row):
    pid = pos_row["id"]
    walkin_payment = None
    walkin_pos_ids: set[int] = set()
    walkin_gross = 0.0
    try:
        is_walkin = pos_row["reservation_id"] is None
    except Exception:
        is_walkin = False
    if is_walkin:
        # Capture the associated walk-in payment/amount before reversing the charge.
        walkin_payment, walkin_pos_ids = _walkin_pos_payment(cur, pid)
        if walkin_payment is not None:
            walkin_gross = _active_charge_gross(cur, "POS", pid)
    _reverse(cur, "POS", pid, entry_type_filter=("CHARGE", "COGS"))

    inv_id = None
    try:
        inv_id = pos_row["inventory_item_id"]
    except Exception:
        inv_id = None
    qty = float(pos_row["quantity"] or 0)

    # Restore recipe ingredient deductions (if any) using recorded OUT_RECIPE logs for this POS.
    # This is required because recipe sales deduct ingredient stock/batches, not the menu item stock.
    try:
        recipe_logs = cur.execute(
            "SELECT id, item_id, quantity, batch_id, unit_cost, reference FROM inventory_logs WHERE change_type='OUT_RECIPE' AND reference LIKE ? ORDER BY id",
            (f"POS #{pid} %",),
        ).fetchall()
    except Exception:
        recipe_logs = []

    if recipe_logs:
        for lg in recipe_logs:
            try:
                lqty = float(lg["quantity"] or 0)
            except Exception:
                lqty = 0.0
            if abs(lqty) <= 1e-12:
                continue
            try:
                bid = lg["batch_id"]
            except Exception:
                bid = None
            if bid:
                cur.execute(
                    "UPDATE inventory_batches SET quantity_remaining = quantity_remaining + ?, status=CASE WHEN quantity_remaining + ? > 0 AND status='depleted' THEN 'active' ELSE status END WHERE id=?",
                    (lqty, lqty, bid),
                )
            cur.execute("UPDATE inventory SET stock_qty = stock_qty + ? WHERE id=?", (lqty, lg["item_id"]))
            cur.execute(
                """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
                   VALUES (?, 'IN_VOID_RECIPE', ?, ?, ?, ?)""",
                (
                    lg["item_id"],
                    lqty,
                    f"void recipe POS #{pid}",
                    bid,
                    lg["unit_cost"] if "unit_cost" in lg.keys() else None,
                ),
            )
        # Menu/recipe item itself does not hold physical stock in recipe sales.
    elif inv_id:
        # Standard inventory (or non-recipe) sale: restore menu/inventory item and its batch if recorded.
        bid = None
        try:
            bid = pos_row["batch_id"]
        except Exception:
            bid = None
        lot = None
        try:
            lot = pos_row["lot_code"]
        except Exception:
            lot = None
        if bid:
            cur.execute(
                "UPDATE inventory_batches SET quantity_remaining = quantity_remaining + ?, status=CASE WHEN quantity_remaining + ? > 0 AND status='depleted' THEN 'active' ELSE status END WHERE id=?",
                (qty, qty, bid),
            )
        cur.execute("UPDATE inventory SET stock_qty = stock_qty + ? WHERE id=?", (qty, inv_id))
        ref = f"void POS #{pid}" + (f" lot {lot}" if lot else "")
        cur.execute(
            """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id)
               VALUES (?, 'IN_VOID', ?, ?, ?)""",
            (inv_id, qty, ref, bid),
        )

    if walkin_payment is not None:
        _compensate_walkin_pos_payment_tx(cur, walkin_payment, walkin_pos_ids, pid, walkin_gross)
    cur.execute("UPDATE pos_tabs SET voided_at=datetime('now','localtime') WHERE id=?", (pid,))


# ── Reservation edit policy / preview (groundwork, additive) ────────────────

RESERVATION_EDIT_POLICY = {
    "Reserved": {
        "editable": True,
        "fields": ["room", "dates", "rate", "source", "segment", "notes"],
        "reprices_accommodation": True,
    },
    "Checked In": {
        "editable": True,
        "fields": ["room", "dates", "rate", "source", "segment", "notes"],
        "reprices_accommodation": True,
        "notes": "In-house modification may affect charges/availability.",
    },
    "Checked Out": {"editable": False, "fields": [], "reprices_accommodation": False},
    "Cancelled": {"editable": False, "fields": [], "reprices_accommodation": False},
    "No-Show": {"editable": False, "fields": [], "reprices_accommodation": False},
    "Deleted": {"editable": False, "fields": [], "reprices_accommodation": False},
}


def get_reservation_edit_policy(rid):
    """Return allowed edits and policy context for a reservation (read-only, additive)."""
    row = (
        db.connect()
        .execute(
            """SELECT r.*, rm.room_number, rm.room_type, rp.name AS rate_plan_name
           FROM reservations r
           LEFT JOIN rooms rm ON r.room_id = rm.id
           LEFT JOIN rate_plans rp ON r.rate_plan_id = rp.id
           WHERE r.id=?""",
            (rid,),
        )
        .fetchone()
    )
    if not row:
        return {"found": False, "editable": False, "reason": "Reservation not found.", "reservation": None}
    r = dict(row)
    status = r.get("status")
    policy_key = status if isinstance(status, str) else ""
    pol = dict(
        RESERVATION_EDIT_POLICY.get(policy_key, {"editable": False, "fields": [], "reprices_accommodation": False})
    )
    reasons = []
    if not pol.get("editable"):
        reasons.append(f"Cannot modify a '{status}' reservation.")
    bal = 0.0
    try:
        bal = float(calculate_guest_balance(rid) or 0)
    except Exception:
        bal = 0.0
    return {
        "found": True,
        "reservation_id": rid,
        "status": status,
        "editable": bool(pol.get("editable")),
        "editable_fields": pol.get("fields", []),
        "reprices_accommodation": bool(pol.get("reprices_accommodation")),
        "reasons": reasons,
        "warnings": ([pol.get("notes")] if pol.get("notes") else []),
        "balance_due": round(bal, 2),
        "reservation": r,
    }


def preview_reservation_modification(
    rid, new_rate, new_ci, new_co, new_room_id, source=None, source_detail=None, market_segment=None, booking_notes=None
):
    """Validate and compute modification impact without mutating data (read-only)."""
    try:
        new_rate = float(new_rate or 0)
        new_room_id = int(new_room_id)
    except Exception:
        return {"ok": False, "error": "Invalid rate or room."}
    try:
        d1 = datetime.strptime(new_ci, DATE_FMT)
        d2 = datetime.strptime(new_co, DATE_FMT)
    except ValueError:
        return {"ok": False, "error": "Dates must be YYYY-MM-DD."}
    if d2 <= d1:
        return {"ok": False, "error": "Check-out must be after check-in."}
    if new_rate < 0:
        return {"ok": False, "error": "Rate cannot be negative."}
    nights = _nights(new_ci, new_co)
    if nights < int(get_setting("min_nights", "1")):
        return {"ok": False, "error": f"Below min nights ({get_setting('min_nights', '1')})."}
    if nights > int(get_setting("max_nights", "365")):
        return {"ok": False, "error": f"Above max nights ({get_setting('max_nights', '365')})."}
    policy = get_reservation_edit_policy(rid)
    if not policy.get("found"):
        return {"ok": False, "error": "Reservation not found."}
    if not policy.get("editable"):
        return {"ok": False, "error": (policy.get("reasons") or ["Reservation is not editable."])[0], "policy": policy}
    row = policy.get("reservation") or {}
    allow_over = get_setting("allow_overbooking", "false") == "true"
    available = True if allow_over else check_room_availability(new_room_id, new_ci, new_co, exclude_res_id=rid)
    if not available:
        return {"ok": False, "error": "Room not available.", "policy": policy}
    new_tax = calculate_charge_tax("accommodation", new_rate * nights, nights)
    new_tax_total = round(new_tax["service"] + new_tax["vat"] + new_tax["city_tax"], 2)
    old_tax_total = round(float(row.get("tax_amount") or 0), 2)
    from ..domain.dates import stay_nights_inclusive as _domain_stay_nights_inclusive

    try:
        old_nights = _nights(str(row.get("check_in_date") or ""), str(row.get("check_out_date") or ""))
    except Exception:
        old_nights = 0
    old_rate = float(row.get("agreed_nightly_rate") or 0)
    old_accom = round((old_rate * old_nights) + old_tax_total, 2)
    new_accom = round((new_rate * nights) + new_tax_total, 2)
    changes = []
    if int(row.get("room_id") or 0) != int(new_room_id):
        changes.append("room")
    if str(row.get("check_in_date") or "") != str(new_ci) or str(row.get("check_out_date") or "") != str(new_co):
        changes.append("dates")
    if abs(old_rate - float(new_rate)) > 1e-9:
        changes.append("rate")
    if source is not None and str(row.get("source") or "") != str(source):
        changes.append("source")
    if source_detail is not None and str(row.get("source_detail") or "") != str(source_detail):
        changes.append("source_detail")
    if market_segment is not None and str(row.get("market_segment") or "") != str(market_segment):
        changes.append("market_segment")
    if booking_notes is not None and str(row.get("booking_notes") or row.get("notes") or "") != str(booking_notes):
        changes.append("booking_notes")
    return {
        "ok": True,
        "reservation_id": rid,
        "status": row.get("status"),
        "policy": policy,
        "changes": changes,
        "nights": {"before": old_nights, "after": nights},
        "span_days_inclusive": {
            "before": _domain_stay_nights_inclusive(row.get("check_in_date"), row.get("check_out_date")),
            "after": _domain_stay_nights_inclusive(new_ci, new_co),
        },
        "accommodation_total": {"before": old_accom, "after": new_accom, "delta": round(new_accom - old_accom, 2)},
        "tax_breakdown_after": new_tax,
        "room_available": available,
        "note": "Preview only; modify revalidates and reposts accommodation charges in a transaction.",
    }


def modify_reservation(
    rid,
    new_rate,
    new_ci,
    new_co,
    new_room_id,
    password=None,
    source=None,
    source_detail=None,
    market_segment=None,
    booking_notes=None,
):
    try:
        d1 = datetime.strptime(new_ci, DATE_FMT)
        d2 = datetime.strptime(new_co, DATE_FMT)
    except ValueError:
        raise ValueError("Dates must be YYYY-MM-DD.")
    if d2 <= d1:
        raise ValueError("Check-out must be after check-in.")
    if new_rate < 0:
        raise ValueError("Rate cannot be negative.")
    nights = _nights(new_ci, new_co)
    if nights < int(get_setting("min_nights", "1")):
        raise ValueError("Below min nights.")
    if nights > int(get_setting("max_nights", "365")):
        raise ValueError("Above max nights.")
    allow_over = get_setting("allow_overbooking", "false") == "true"
    if not allow_over and not check_room_availability(new_room_id, new_ci, new_co, exclude_res_id=rid):
        raise ValueError("Room not available.")
    row = (
        db.connect()
        .execute(
            "SELECT status, room_id, agreed_nightly_rate, tax_amount, source, source_detail, market_segment, notes, booking_notes FROM reservations WHERE id=?",
            (rid,),
        )
        .fetchone()
    )
    if not row:
        raise ValueError("Reservation not found.")
    if row["status"] not in ("Reserved", "Checked In"):
        raise ValueError(f"Cannot modify a '{row['status']}' reservation.")
    # Preserve existing meta fields when not provided (backward compatible)
    new_source = source if source is not None else row["source"]
    new_source_detail = source_detail if source_detail is not None else (row["source_detail"] or "")
    new_market_segment = market_segment if market_segment is not None else (row["market_segment"] or "")
    if booking_notes is None:
        new_booking_notes = row["booking_notes"] or row["notes"] or ""
    else:
        new_booking_notes = booking_notes or ""
    new_notes = new_booking_notes
    tax = calculate_charge_tax("accommodation", new_rate * nights, nights)
    try:
        pricing_snapshot = resolve_reservation_pricing(
            new_room_id, None, new_ci, new_co, new_rate, source=new_source, market_segment=new_market_segment
        )
        try:
            gm = get_reservation_group_membership(rid)
            if gm and isinstance(pricing_snapshot, dict):
                inp = pricing_snapshot.setdefault("inputs", {})
                inp["group_id"] = gm.get("id")
                inp["group_name"] = gm.get("name")
                inp["group_type"] = gm.get("group_type")
                inp["group_role"] = gm.get("role")
        except Exception:
            pass
        pricing_snapshot_json = json.dumps(pricing_snapshot, ensure_ascii=False)
    except Exception:
        pricing_snapshot_json = "{}"
    old_room_id = row["room_id"]
    old_status = row["status"]
    with db.transaction() as conn:
        # In-transaction revalidation (groundwork): prevent stale-state edits/races
        cur_row = conn.execute(
            "SELECT status, room_id, agreed_nightly_rate, tax_amount, check_in_date, check_out_date FROM reservations WHERE id=?",
            (rid,),
        ).fetchone()
        if not cur_row:
            raise ValueError("Reservation not found.")
        if cur_row["status"] != old_status or cur_row["status"] not in ("Reserved", "Checked In"):
            raise ValueError(f"Cannot modify a '{cur_row['status']}' reservation.")
        cur = conn.cursor()
        _reverse(cur, "RES", rid, entry_type_filter=("CHARGE",))
        _post(
            cur,
            "RES",
            rid,
            "CHARGE",
            "Accommodation",
            tax["net"],
            tax["service"],
            tax["vat"],
            tax["city_tax"],
            "",
            f"Modified accommodation Res #{rid}",
        )
        try:
            conn.execute(
                """UPDATE reservations SET agreed_nightly_rate=?, tax_amount=?,
                            check_in_date=?, check_out_date=?, room_id=?,
                            source=?, source_detail=?, market_segment=?, notes=?, booking_notes=?, pricing_snapshot_json=?
                            WHERE id=?""",
                (
                    new_rate,
                    tax["service"] + tax["vat"] + tax["city_tax"],
                    new_ci,
                    new_co,
                    new_room_id,
                    new_source,
                    (new_source_detail or "").strip(),
                    (new_market_segment or "").strip(),
                    (new_notes or "").strip(),
                    (new_booking_notes or "").strip(),
                    pricing_snapshot_json,
                    rid,
                ),
            )
        except sqlite3.IntegrityError as exc:
            # P2-1: the DB overlap guard is authoritative for updates too.
            if db.ROOM_OVERLAP_MESSAGE in str(exc):
                raise ValueError("Room is already booked for these dates.") from exc
            raise
        if old_room_id != new_room_id:
            conn.execute("UPDATE rooms SET housekeeping_status='Dirty' WHERE id=?", (old_room_id,))
            if old_status == "Checked In":
                conn.execute("UPDATE rooms SET housekeeping_status='Occupied' WHERE id=?", (new_room_id,))
    _audit(
        "reservation_modify",
        "reservation",
        rid,
        f"rate={new_rate} room={new_room_id} dates={new_ci}->{new_co} source={new_source} segment={new_market_segment}",
    )


def delete_reservation(rid, password=None):
    """Only allowed for Reserved with no payments/POS."""
    with db.transaction() as conn:
        row = conn.execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ValueError("Reservation not found.")
        if row["status"] != "Reserved":
            raise ValueError("Only 'Reserved' reservations can be deleted; cancel others instead.")
        if conn.execute("SELECT 1 FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchone():
            raise ValueError("Cannot delete a reservation with payments. Cancel instead.")
        if conn.execute("SELECT 1 FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchone():
            raise ValueError("Cannot delete a reservation with POS items. Cancel instead.")
        if conn.execute(
            "SELECT 1 FROM reservation_services WHERE reservation_id=? AND voided_at IS NULL AND status='posted'",
            (rid,),
        ).fetchone():
            raise ValueError("Cannot delete a reservation with extra services. Cancel/void instead.")
        if conn.execute(
            "SELECT 1 FROM reservation_discounts WHERE reservation_id=? AND voided_at IS NULL AND status='applied'",
            (rid,),
        ).fetchone():
            raise ValueError("Cannot delete a reservation with discounts/adjustments. Cancel/void instead.")
        cur = conn.cursor()
        _reverse(cur, "RES", rid)
        _reverse_reservation_services(cur, rid)
        _reverse_reservation_discounts(cur, rid)
        conn.execute("UPDATE reservations SET status='Deleted' WHERE id=?", (rid,))
    _audit("reservation_delete", "reservation", rid, "")


def get_reservation(rid):
    return db.connect().execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()


# ═══════════════════════════════════════════════════════════════════════════
# SERVICE CATALOG & RESERVATION EXTRA SERVICES (P2, additive)
# ═══════════════════════════════════════════════════════════════════════════


def _calc_service_line_tax(net, taxable=True):
    return calculate_charge_tax("service", net, nights=0, taxable=taxable)


def calculate_charge_tax(charge_type, net, nights=0, taxable=True):
    """Unified per-charge-type tax breakdown (additive, deterministic).
    - accommodation/stay: service + VAT (+ city tax per night) via existing policy.
    - pos/fnb/activity: service + VAT (no city tax) to preserve current POS/folio behavior.
    - service/add-on/other: VAT only when taxable (current extra-service behavior).

    All amounts are Decimal-quantized (ROUND_HALF_UP, 2dp) and gross is the sum
    of the returned components; floats are returned for caller compatibility.
    """
    from ..domain.money import ZERO, quantize_money, to_decimal

    net = float(quantize_money(net))
    charge_type = (charge_type or "").strip().lower()
    if not taxable:
        return {"net": net, "service": 0.0, "vat": 0.0, "city_tax": 0.0, "gross": net, "charge_type": charge_type}
    if charge_type in ("accommodation", "room", "stay"):
        t = calculate_tax(net, nights or 0)
        return {**t, "charge_type": charge_type}
    if charge_type in ("pos", "fnb", "food", "beverage", "activity", "pos_item"):
        t = calculate_tax(net, 0)
        # no per-night city tax for POS/F&B lines
        t["city_tax"] = 0.0
        t["gross"] = float(quantize_money(t["net"] + t["service"] + t["vat"]))
        return {**t, "charge_type": charge_type}
    # services/add-ons/packages/custom taxable charges: VAT-only by current policy
    cfg = get_tax_config()
    vat = quantize_money((to_decimal(net, ZERO) or ZERO) * (to_decimal(cfg["vat_rate"], ZERO) or ZERO))
    return {
        "net": net,
        "service": 0.0,
        "vat": float(vat),
        "city_tax": 0.0,
        "gross": float(quantize_money((to_decimal(net, ZERO) or ZERO) + vat)),
        "charge_type": charge_type or "service",
    }


def list_service_catalog(active_only=False):
    q = "SELECT * FROM service_catalog"
    if active_only:
        q += " WHERE active=1"
    q += " ORDER BY active DESC, category, name, id"
    return [dict(r) for r in db.connect().execute(q).fetchall()]


def get_service_catalog_item(service_id):
    r = db.connect().execute("SELECT * FROM service_catalog WHERE id=?", (int(service_id),)).fetchone()
    return dict(r) if r else None


def create_service_catalog_item(name, category="Service", unit_price=0.0, description="", taxable=True, active=True):
    name = (name or "").strip()
    if not name:
        raise ValueError("Service name is required.")
    try:
        unit_price = round(float(unit_price or 0), 2)
    except Exception:
        raise ValueError("Invalid unit price.")
    if unit_price < 0:
        raise ValueError("Unit price cannot be negative.")
    with db.transaction() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO service_catalog (name, description, category, unit_price, taxable, active)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    name,
                    (description or "").strip(),
                    (category or "Service").strip() or "Service",
                    unit_price,
                    1 if taxable else 0,
                    1 if active else 0,
                ),
            )
            sid = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A service with this name already exists.")
            raise
    _audit("service_catalog_create", "service_catalog", sid, name)
    return sid


def update_service_catalog_item(
    service_id, name=None, category=None, unit_price=None, description=None, taxable=None, active=None
):
    sid = int(service_id)
    row = db.connect().execute("SELECT * FROM service_catalog WHERE id=?", (sid,)).fetchone()
    if not row:
        raise ValueError("Service not found.")
    vals = {
        "name": (name if name is not None else row["name"]),
        "description": (description if description is not None else row["description"]),
        "category": (category if category is not None else row["category"]),
        "unit_price": (unit_price if unit_price is not None else row["unit_price"]),
        "taxable": (taxable if taxable is not None else row["taxable"]),
        "active": (active if active is not None else row["active"]),
    }
    vals["name"] = (vals["name"] or "").strip()
    if not vals["name"]:
        raise ValueError("Service name is required.")
    try:
        vals["unit_price"] = round(float(vals["unit_price"] or 0), 2)
    except Exception:
        raise ValueError("Invalid unit price.")
    if vals["unit_price"] < 0:
        raise ValueError("Unit price cannot be negative.")
    with db.transaction() as conn:
        try:
            conn.execute(
                """UPDATE service_catalog SET name=?, description=?, category=?, unit_price=?, taxable=?, active=?, updated_at=datetime('now','localtime')
                   WHERE id=?""",
                (
                    vals["name"],
                    (vals["description"] or "").strip(),
                    (vals["category"] or "Service").strip() or "Service",
                    vals["unit_price"],
                    1 if vals["taxable"] else 0,
                    1 if vals["active"] else 0,
                    sid,
                ),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A service with this name already exists.")
            raise
    _audit("service_catalog_update", "service_catalog", sid, vals["name"])
    return sid


def list_reservation_services(reservation_id):
    rid = int(reservation_id)
    rows = (
        db.connect()
        .execute(
            """SELECT rs.*, sc.name AS catalog_name, sc.category AS catalog_category
           FROM reservation_services rs
           LEFT JOIN service_catalog sc ON sc.id = rs.service_id
           WHERE rs.reservation_id=?
           ORDER BY rs.id DESC""",
            (rid,),
        )
        .fetchall()
    )
    return [dict(r) for r in rows]


def add_reservation_service(
    reservation_id,
    service_id=None,
    description=None,
    quantity=1,
    unit_price=None,
    taxable=True,
    notes="",
    password=None,
):
    rid = int(reservation_id)
    try:
        qty = float(quantity or 1)
    except Exception:
        raise ValueError("Invalid quantity.")
    if qty <= 0:
        raise ValueError("Quantity must be greater than 0.")
    res = db.connect().execute("SELECT id, status, guest_name FROM reservations WHERE id=?", (rid,)).fetchone()
    if not res:
        raise ValueError("Reservation not found.")
    if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):
        raise ValueError(f"Cannot add services to a '{res['status']}' reservation.")
    svc = None
    if service_id not in (None, "", 0, "0"):
        svc = db.connect().execute("SELECT * FROM service_catalog WHERE id=?", (int(service_id),)).fetchone()
        if not svc:
            raise ValueError("Service not found.")
        if not svc["active"]:
            raise ValueError("Selected service is inactive.")
    desc = (description or (svc["name"] if svc else "") or "").strip()
    if not desc:
        raise ValueError("Service description is required.")
    if unit_price is None:
        if not svc:
            raise ValueError("Unit price is required.")
        unit_price = float(svc["unit_price"] or 0)
    from ..domain.money import ZERO, to_decimal, quantize_money

    unit_price_dec = to_decimal(unit_price, None) if unit_price is not None else ZERO
    if unit_price_dec is None:
        raise ValueError("Invalid unit price.")
    if unit_price_dec < 0:
        raise ValueError("Unit price cannot be negative.")
    unit_price = float(quantize_money(unit_price_dec))
    if svc is not None:
        taxable = bool(svc["taxable"])
    line_net = float(unit_price_dec * (to_decimal(qty, ZERO) or ZERO))
    tax = _calc_service_line_tax(line_net, taxable=bool(taxable))
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO reservation_services
               (reservation_id, service_id, description, quantity, unit_price, tax_amount, gross_amount, status, notes, posted_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'posted', ?, datetime('now','localtime'))""",
            (
                rid,
                int(svc["id"]) if svc else None,
                desc,
                qty,
                unit_price,
                tax["vat"],
                tax["gross"],
                (notes or "").strip(),
            ),
        )
        rsid = cur.lastrowid
        _post(
            cur,
            "RSVC",
            rsid,
            "CHARGE",
            "Service",
            tax["net"],
            tax["service"],
            tax["vat"],
            tax["city_tax"],
            "",
            f"Extra service Res #{rid}: {desc} x{qty:g}",
        )
    _audit("reservation_service_add", "reservation_service", rsid, f"res={rid} amount={tax['gross']}")
    return rsid


def void_reservation_service(service_line_id, password=None):
    _require_super_password(password)
    rsid = int(service_line_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM reservation_services WHERE id=?", (rsid,)).fetchone()
        if not row:
            raise ValueError("Service line not found.")
        if row["voided_at"] or row["status"] == "voided":
            return rsid
        # package-line consistency: prevent partial void that would desync applied package state
        try:
            pkg_link = conn.execute(
                """SELECT rpl.reservation_package_id, rp.status, rp.voided_at
                   FROM reservation_package_lines rpl
                   JOIN reservation_packages rp ON rp.id = rpl.reservation_package_id
                   WHERE rpl.reservation_service_id=?
                   ORDER BY rpl.id DESC LIMIT 1""",
                (rsid,),
            ).fetchone()
        except Exception:
            pkg_link = None
        if pkg_link and not pkg_link["voided_at"] and (pkg_link["status"] or "").lower() != "voided":
            raise ValueError(
                f"Service line #{rsid} is part of applied package #{pkg_link['reservation_package_id']}. "
                "Void the package to keep folio/ledger state consistent."
            )
        cur = conn.cursor()
        _reverse(cur, "RSVC", rsid, entry_type_filter=("CHARGE",))
        conn.execute(
            "UPDATE reservation_services SET status='voided', voided_at=datetime('now','localtime') WHERE id=?", (rsid,)
        )
    _audit("reservation_service_void", "reservation_service", rsid, f"res={row['reservation_id']}")
    return rsid


def _reverse_reservation_services(cur, reservation_id):
    rows = cur.execute(
        "SELECT id FROM reservation_services WHERE reservation_id=? AND voided_at IS NULL AND status='posted'",
        (int(reservation_id),),
    ).fetchall()
    for r in rows:
        _reverse(cur, "RSVC", r["id"], entry_type_filter=("CHARGE",))
        cur.execute(
            "UPDATE reservation_services SET status='voided', voided_at=datetime('now','localtime') WHERE id=?",
            (r["id"],),
        )
    return len(rows)


def _reverse_reservation_discounts(cur, reservation_id):
    rows = cur.execute(
        "SELECT id FROM reservation_discounts WHERE reservation_id=? AND voided_at IS NULL AND status='applied'",
        (int(reservation_id),),
    ).fetchall()
    for r in rows:
        _reverse(cur, "DISC", r["id"], entry_type_filter=("CHARGE",))
        cur.execute(
            "UPDATE reservation_discounts SET status='voided', voided_at=datetime('now','localtime') WHERE id=?",
            (r["id"],),
        )
        vid = cur.execute("SELECT voucher_id FROM reservation_discounts WHERE id=?", (r["id"],)).fetchone()
        if vid and vid["voucher_id"]:
            cur.execute(
                "UPDATE discount_vouchers SET used_count = MAX(0, used_count - 1) WHERE id=?", (vid["voucher_id"],)
            )
    return len(rows)


# ═══════════════════════════════════════════════════════════════════════════
# DISCOUNTS / VOUCHERS (P2, additive)
# ═══════════════════════════════════════════════════════════════════════════


def list_discount_vouchers(active_only=False):
    q = "SELECT * FROM discount_vouchers"
    if active_only:
        q += " WHERE active=1"
    q += " ORDER BY active DESC, id DESC"
    return [dict(r) for r in db.connect().execute(q).fetchall()]


def create_discount_voucher(
    code,
    discount_type="amount",
    value=0.0,
    name="",
    description="",
    max_uses=None,
    valid_from="",
    valid_to="",
    active=True,
):
    code = (code or "").strip().upper()
    if not code:
        raise ValueError("Voucher code is required.")
    discount_type = (discount_type or "amount").strip().lower()
    if discount_type not in ("amount", "percent"):
        discount_type = "amount"
    try:
        value = float(value or 0)
    except Exception:
        raise ValueError("Invalid discount value.")
    if value <= 0:
        raise ValueError("Discount value must be greater than 0.")
    if discount_type == "percent" and value > 100:
        raise ValueError("Percent discount cannot exceed 100.")
    with db.transaction() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO discount_vouchers (code, name, description, discount_type, value, max_uses, valid_from, valid_to, active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    code,
                    (name or "").strip(),
                    (description or "").strip(),
                    discount_type,
                    value,
                    int(max_uses) if max_uses not in (None, "") else None,
                    (valid_from or "").strip(),
                    (valid_to or "").strip(),
                    1 if active else 0,
                ),
            )
            vid = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A voucher with this code already exists.")
            raise
    _audit("discount_voucher_create", "discount_voucher", vid, code)
    return vid


def update_discount_voucher(
    voucher_id,
    code=None,
    discount_type=None,
    value=None,
    name=None,
    description=None,
    max_uses=None,
    valid_from=None,
    valid_to=None,
    active=None,
):
    vid = int(voucher_id)
    row = db.connect().execute("SELECT * FROM discount_vouchers WHERE id=?", (vid,)).fetchone()
    if not row:
        raise ValueError("Voucher not found.")
    vals = {
        "code": (code if code is not None else row["code"]),
        "discount_type": (discount_type if discount_type is not None else row["discount_type"]),
        "value": (value if value is not None else row["value"]),
        "name": (name if name is not None else row["name"]),
        "description": (description if description is not None else row["description"]),
        "max_uses": (max_uses if max_uses is not None else row["max_uses"]),
        "valid_from": (valid_from if valid_from is not None else row["valid_from"]),
        "valid_to": (valid_to if valid_to is not None else row["valid_to"]),
        "active": (active if active is not None else row["active"]),
    }
    vals["code"] = (vals["code"] or "").strip().upper()
    if not vals["code"]:
        raise ValueError("Voucher code is required.")
    vals["discount_type"] = (vals["discount_type"] or "amount").strip().lower()
    if vals["discount_type"] not in ("amount", "percent"):
        vals["discount_type"] = "amount"
    try:
        vals["value"] = float(vals["value"] or 0)
    except Exception:
        raise ValueError("Invalid discount value.")
    if vals["value"] <= 0:
        raise ValueError("Discount value must be greater than 0.")
    if vals["discount_type"] == "percent" and vals["value"] > 100:
        raise ValueError("Percent discount cannot exceed 100.")
    if vals["max_uses"] in ("", None):
        vals["max_uses"] = None
    else:
        try:
            vals["max_uses"] = int(vals["max_uses"])
            if vals["max_uses"] < 0:
                raise ValueError()
        except Exception:
            raise ValueError("max_uses must be a non-negative integer or blank.")
    with db.transaction() as conn:
        try:
            conn.execute(
                """UPDATE discount_vouchers
                   SET code=?, name=?, description=?, discount_type=?, value=?, max_uses=?, valid_from=?, valid_to=?, active=?
                   WHERE id=?""",
                (
                    vals["code"],
                    (vals["name"] or "").strip(),
                    (vals["description"] or "").strip(),
                    vals["discount_type"],
                    vals["value"],
                    vals["max_uses"],
                    (vals["valid_from"] or "").strip(),
                    (vals["valid_to"] or "").strip(),
                    1 if vals["active"] else 0,
                    vid,
                ),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A voucher with this code already exists.")
            raise
    _audit("discount_voucher_update", "discount_voucher", vid, vals["code"])
    return vid


def list_reservation_discounts(reservation_id):
    rid = int(reservation_id)
    rows = (
        db.connect()
        .execute(
            """SELECT rd.*, dv.code AS voucher_code
           FROM reservation_discounts rd
           LEFT JOIN discount_vouchers dv ON dv.id = rd.voucher_id
           WHERE rd.reservation_id=?
           ORDER BY rd.id DESC""",
            (rid,),
        )
        .fetchall()
    )
    return [dict(r) for r in rows]


def apply_reservation_discount(
    reservation_id,
    amount=None,
    discount_type="amount",
    value=None,
    voucher_code=None,
    description="",
    notes="",
    password=None,
):
    rid = int(reservation_id)
    res = db.connect().execute("SELECT id, status FROM reservations WHERE id=?", (rid,)).fetchone()
    if not res:
        raise ValueError("Reservation not found.")
    if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):
        raise ValueError(f"Cannot apply discount to a '{res['status']}' reservation.")
    voucher = None
    code = (voucher_code or "").strip().upper()
    if code:
        voucher = db.connect().execute("SELECT * FROM discount_vouchers WHERE UPPER(code)=?", (code,)).fetchone()
        if not voucher:
            raise ValueError("Voucher not found.")
        if not voucher["active"]:
            raise ValueError("Voucher is inactive.")
        mu = voucher["max_uses"]
        if mu not in (None, "") and int(voucher["used_count"] or 0) >= int(mu):
            raise ValueError("Voucher usage limit reached.")
        vf = (voucher["valid_from"] or "").strip()
        vt = (voucher["valid_to"] or "").strip()
        today = datetime.now().strftime(DATE_FMT)
        if vf and today < vf:
            raise ValueError("Voucher is not valid yet.")
        if vt and today > vt:
            raise ValueError("Voucher has expired.")
        discount_type = voucher["discount_type"]
        value = voucher["value"]
        if not description:
            description = f"Voucher {voucher['code']}"
    discount_type = (discount_type or "amount").strip().lower()
    if discount_type not in ("amount", "percent"):
        discount_type = "amount"
    try:
        value = float(value if value is not None else amount or 0)
    except Exception:
        raise ValueError("Invalid discount value.")
    if value <= 0:
        raise ValueError("Discount value must be greater than 0.")
    conn0 = db.connect()
    comp = _reservation_charge_components(conn0, rid)
    base = round(
        float(comp.get("accommodation_gross", 0) or 0)
        + float(comp.get("pos_gross", 0) or 0)
        + float(comp.get("services_gross", 0) or 0),
        2,
    )
    if discount_type == "percent":
        if value > 100:
            raise ValueError("Percent discount cannot exceed 100.")
        disc_amt = round(base * value / 100.0, 2)
    else:
        disc_amt = round(value, 2)
    if disc_amt <= 0:
        raise ValueError("Discount amount resolves to 0.")
    max_disc = round(max(0.0, base + float(comp.get("discounts_gross") or 0)), 2)
    if disc_amt > max_disc:
        disc_amt = max_disc
    if disc_amt <= 0:
        raise ValueError("No charge amount available to discount.")
    desc = (description or "Discount").strip() or "Discount"
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO reservation_discounts (reservation_id, voucher_id, description, discount_type, value, amount, status, notes, applied_at)
               VALUES (?, ?, ?, ?, ?, ?, 'applied', ?, datetime('now','localtime'))""",
            (rid, int(voucher["id"]) if voucher else None, desc, discount_type, value, disc_amt, (notes or "").strip()),
        )
        did = cur.lastrowid
        _post(cur, "DISC", did, "CHARGE", "Discount", -disc_amt, 0, 0, 0, "", f"Discount Res #{rid}: {desc}")
        if voucher:
            conn.execute("UPDATE discount_vouchers SET used_count = used_count + 1 WHERE id=?", (voucher["id"],))
    _audit("reservation_discount_apply", "reservation_discount", did, f"res={rid} amount={disc_amt}")
    return did


def void_reservation_discount(discount_id, password=None):
    _require_super_password(password)
    did = int(discount_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM reservation_discounts WHERE id=?", (did,)).fetchone()
        if not row:
            raise ValueError("Discount not found.")
        if row["voided_at"] or row["status"] == "voided":
            return did
        cur = conn.cursor()
        _reverse(cur, "DISC", did, entry_type_filter=("CHARGE",))
        conn.execute(
            "UPDATE reservation_discounts SET status='voided', voided_at=datetime('now','localtime') WHERE id=?", (did,)
        )
        _voucher_id = row["voucher_id"] if "voucher_id" in row.keys() else None
        if _voucher_id:
            conn.execute(
                "UPDATE discount_vouchers SET used_count = MAX(0, used_count - 1) WHERE id=?", (_voucher_id,)
            )
    _audit("reservation_discount_void", "reservation_discount", did, f"res={row['reservation_id']}")
    return did


# ═══════════════════════════════════════════════════════════════════════════
# BARCODES / BATCHES / TRACEABILITY
# ═══════════════════════════════════════════════════════════════════════════


def _row_to_dict(row):
    if row is None:
        return None
    try:
        return dict(row)
    except Exception:
        return row


def resolve_barcode(code):
    """Resolve a scanned/entered code to item, batch, or embedded payload."""
    raw = barcodes.normalize_code(code)
    if not raw:
        return {"type": "unknown", "code": "", "item": None, "batch": None, "payload": None}
    payload = barcodes.try_decode_payload(raw)
    lot = raw
    if payload:
        lot = payload.get("lot") or raw
    conn = db.connect()
    batch = conn.execute(
        "SELECT * FROM inventory_batches WHERE lot_code=? OR barcode_value=? ORDER BY id DESC LIMIT 1", (lot, raw)
    ).fetchone()
    item = None
    if batch:
        item = conn.execute("SELECT * FROM inventory WHERE id=?", (batch["item_id"],)).fetchone()
        warn = int(get_setting("expiry_warn_days", "7") or 7)
        status, days = barcodes.expiry_status(batch["expiry_date"], warn)
        b = cast(dict[str, object], _row_to_dict(batch))
        b["expiry_state"] = status
        b["days_to_expiry"] = days
        return {"type": "batch", "code": raw, "item": _row_to_dict(item), "batch": b, "payload": payload}
    item = conn.execute(
        """SELECT * FROM inventory WHERE active=1 AND
        (barcode = ? OR sku = ? OR lower(item_name)=lower(?)) LIMIT 1""",
        (raw, raw, raw),
    ).fetchone()
    if item:
        return {"type": "item", "code": raw, "item": _row_to_dict(item), "batch": None, "payload": payload}
    # try inactive explicit barcode/sku
    item = conn.execute("""SELECT * FROM inventory WHERE barcode = ? OR sku = ? LIMIT 1""", (raw, raw)).fetchone()
    if item:
        return {"type": "item", "code": raw, "item": _row_to_dict(item), "batch": None, "payload": payload}
    return {"type": "unknown", "code": raw, "item": None, "batch": None, "payload": payload}


def get_inventory_item(item_id):
    return db.connect().execute("SELECT * FROM inventory WHERE id=?", (item_id,)).fetchone()


def get_inventory_items(query="", category="", stock_filter="", include_inactive=False):
    """Web-friendly inventory listing with barcode/SKU search."""
    q = (query or "").strip() if isinstance(query, str) else ""
    cat = "" if not isinstance(category, str) or category == "All" else category
    sf = "" if not isinstance(stock_filter, str) or stock_filter == "All" else stock_filter
    sql = """SELECT i.*,
        (SELECT COUNT(1) FROM inventory_batches b WHERE b.item_id=i.id AND b.status='active' AND b.quantity_remaining>0) AS active_batches,
        (SELECT MIN(b.expiry_date) FROM inventory_batches b WHERE b.item_id=i.id AND b.status='active' AND b.quantity_remaining>0 AND b.expiry_date IS NOT NULL AND b.expiry_date <> '') AS next_expiry,
        (SELECT COUNT(1) FROM recipe_components rc WHERE rc.menu_item_id=i.id) AS recipe_components
        FROM inventory i WHERE 1=1"""
    params = []
    if not include_inactive:
        sql += " AND i.active=1"
    if q:
        like = f"%{q}%"
        sql += (
            " AND (i.item_name LIKE ? OR i.category LIKE ? OR IFNULL(i.sku,'') LIKE ? OR IFNULL(i.barcode,'') LIKE ?)"
        )
        params += [like, like, like, like]
    if cat:
        sql += " AND i.category=?"
        params.append(cat)
    low = float(get_setting("low_stock_threshold", "5"))
    over = float(get_setting("overstock_threshold", "100"))
    if sf == "Low":
        sql += " AND i.stock_qty < ? AND i.stock_qty >= 0"
        params.append(low)
    elif sf == "Over":
        sql += " AND i.stock_qty > ?"
        params.append(over)
    elif sf == "Negative":
        sql += " AND i.stock_qty < 0"
    elif sf == "Expiring":
        warn = int(get_setting("expiry_warn_days", "7") or 7)
        sql += " AND EXISTS (SELECT 1 FROM inventory_batches b WHERE b.item_id=i.id AND b.status='active' AND b.quantity_remaining>0 AND b.expiry_date IS NOT NULL AND date(b.expiry_date) <= date('now','localtime', ?))"
        params.append(f"+{warn} days")
    sql += " ORDER BY i.item_name, i.id"
    return db.connect().execute(sql, params).fetchall()


def list_inventory_batches(item_id=None, status=None, expiring_within_days=None, include_depleted=False):
    sql = """SELECT b.*, i.item_name, i.sku, i.unit
             FROM inventory_batches b JOIN inventory i ON i.id=b.item_id WHERE 1=1"""
    params = []
    if item_id is not None:
        sql += " AND b.item_id=?"
        params.append(item_id)
    if status:
        sql += " AND b.status=?"
        params.append(status)
    elif not include_depleted:
        sql += " AND b.status IN ('active','expired')"
    if expiring_within_days is not None:
        sql += " AND b.expiry_date IS NOT NULL AND b.expiry_date <> '' AND date(b.expiry_date) <= date('now','localtime', ?)"
        params.append(f"+{int(expiring_within_days)} days")
    sql += " ORDER BY CASE WHEN b.expiry_date IS NULL OR b.expiry_date='' THEN 1 ELSE 0 END, b.expiry_date, b.received_at, b.id"
    rows = db.connect().execute(sql, params).fetchall()
    warn = int(get_setting("expiry_warn_days", "7") or 7)
    out = []
    for r in rows:
        d = dict(r)
        st, days = barcodes.expiry_status(d.get("expiry_date"), warn)
        d["expiry_state"] = st
        d["days_to_expiry"] = days
        out.append(d)
    return out


def get_inventory_batch(batch_id):
    row = (
        db.connect()
        .execute(
            """SELECT b.*, i.item_name, i.sku, i.unit, i.barcode AS item_barcode
        FROM inventory_batches b JOIN inventory i ON i.id=b.item_id WHERE b.id=?""",
            (batch_id,),
        )
        .fetchone()
    )
    if not row:
        return None
    d = dict(row)
    warn = int(get_setting("expiry_warn_days", "7") or 7)
    st, days = barcodes.expiry_status(d.get("expiry_date"), warn)
    d["expiry_state"] = st
    d["days_to_expiry"] = days
    return d


def get_expiring_batches(within_days=None, include_expired=True):
    warn = int(within_days if within_days is not None else get_setting("expiry_warn_days", "7") or 7)
    batches = list_inventory_batches(status=None, expiring_within_days=warn, include_depleted=False)
    if include_expired:
        # also include already expired active
        rows = (
            db.connect()
            .execute("""SELECT b.*, i.item_name, i.sku, i.unit
            FROM inventory_batches b JOIN inventory i ON i.id=b.item_id
            WHERE b.status='active' AND b.quantity_remaining>0 AND b.expiry_date IS NOT NULL AND b.expiry_date<>'' AND date(b.expiry_date) < date('now','localtime')
            ORDER BY b.expiry_date""")
            .fetchall()
        )
        have = {b["id"] for b in batches}
        for r in rows:
            if r["id"] in have:
                continue
            d = dict(r)
            st, days = barcodes.expiry_status(d.get("expiry_date"), warn)
            d["expiry_state"] = st
            d["days_to_expiry"] = days
            batches.append(d)
    # keep only with remaining
    return [b for b in batches if float(b.get("quantity_remaining") or 0) > 0]


def _unique_lot_code(conn, base):
    code = base
    n = 1
    while conn.execute("SELECT 1 FROM inventory_batches WHERE lot_code=?", (code,)).fetchone():
        n += 1
        code = f"{base}-{n}"
    return code


def _opening_batch_lot(reference, item_id):
    if reference == "initial":
        return f"OPEN-{item_id}"
    return f"SEED-{item_id}"


def _create_opening_stock_batch(
    conn,
    item_id,
    item_name,
    quantity,
    unit_cost,
    barcode_type="code128",
    shelf_life_days=None,
    supplier="",
    reference="seed",
    notes="Initial seed stock",
    log_reference="seed opening batch",
    lot_code=None,
    payload_name=None,
):
    """Create an opening/seed batch + OPENING log entry. Assumes caller manages transaction/stock semantics."""
    qty = float(quantity or 0)
    if abs(qty) <= 1e-9:
        return None
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    exp = None
    try:
        sld = int(shelf_life_days) if shelf_life_days not in (None, "", "None") else None
    except Exception:
        sld = None
    if sld and sld > 0:
        exp = (datetime.now() + timedelta(days=sld)).strftime(DATE_FMT)
    lot = lot_code or _opening_batch_lot(reference, item_id)
    conn.execute(
        """INSERT INTO inventory_batches
        (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining,
         unit_cost, received_at, expiry_date, supplier, reference, notes, status, payload_json)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            item_id,
            lot,
            lot,
            (barcode_type or "code128"),
            qty,
            qty,
            float(unit_cost or 0),
            now_s,
            exp,
            (supplier or "").strip(),
            reference,
            notes,
            "active",
            "{}",
        ),
    )
    bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    try:
        payload = json.dumps(
            {
                "v": 1,
                "t": "lot",
                "item": item_id,
                "name": payload_name or item_name,
                "lot": lot,
                "recv": now_s,
                "exp": exp or "",
                "qty": qty,
                "rem": qty,
                "cost": float(unit_cost or 0),
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        conn.execute("UPDATE inventory_batches SET payload_json=? WHERE id=?", (payload, bid))
    except Exception:
        pass
    conn.execute(
        """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost, balance_after)
                   VALUES (?, 'OPENING', ?, ?, ?, ?, ?)""",
        (item_id, qty, log_reference, bid, float(unit_cost or 0), qty),
    )
    return bid


def create_inventory_batch(
    item_id,
    quantity,
    unit_cost=0.0,
    received_at=None,
    expiry_date=None,
    supplier="",
    reference="",
    notes="",
    lot_code=None,
    password=None,
    actor="system",
):
    """Receive stock into a traceable batch. Updates aggregate stock and logs movement."""
    if password == "__session__":
        if not is_session_unlocked():
            raise PermissionError("Session is locked. Unlock settings first.")
    elif not password:
        raise PermissionError("Super password required to receive inventory.")
    elif not verify_password(password):
        raise PermissionError("Invalid super password.")
    try:
        qty = float(quantity)
    except Exception:
        raise ValueError("Quantity must be a number.")
    if qty <= 0:
        raise ValueError("Quantity must be positive.")
    try:
        ucost = float(unit_cost or 0)
    except Exception:
        ucost = 0.0
    if ucost < 0:
        raise ValueError("Unit cost cannot be negative.")
    with db.transaction() as conn:
        item = conn.execute("SELECT * FROM inventory WHERE id=?", (item_id,)).fetchone()
        if not item:
            raise ValueError("Item not found.")
        if not item["active"]:
            raise ValueError("Item is inactive.")
        # received_at
        recv = received_at
        if not recv:
            recv = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # expiry auto-suggest
        exp = (expiry_date or "").strip() or None
        if not exp:
            exp = barcodes.suggest_expiry(recv, item["shelf_life_days"]) if "shelf_life_days" in item.keys() else None
        base_lot = barcodes.normalize_code(lot_code) if lot_code else barcodes.make_lot_code(item_id, recv)
        lot = _unique_lot_code(conn, base_lot)
        barcode_value = lot
        btype = item["barcode_type"] if "barcode_type" in item.keys() and item["barcode_type"] else "code128"
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO inventory_batches
            (item_id, lot_code, barcode_value, barcode_type, quantity_received, quantity_remaining,
             unit_cost, received_at, expiry_date, supplier, reference, notes, status, payload_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item_id,
                lot,
                barcode_value,
                btype,
                qty,
                qty,
                ucost,
                recv,
                exp,
                (supplier or "").strip(),
                (reference or "").strip(),
                (notes or "").strip(),
                "active",
                "{}",
            ),
        )
        bid = cur.lastrowid
        # payload
        try:
            batch_row = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (bid,)).fetchone()
            payload = barcodes.encode_payload(barcodes.make_lot_payload(item, batch_row))
            conn.execute("UPDATE inventory_batches SET payload_json=? WHERE id=?", (payload, bid))
        except Exception:
            pass
        # aggregate stock & moving average cost
        old_qty = float(item["stock_qty"] or 0)
        old_cost = float(item["unit_cost"] or 0)
        new_qty = old_qty + qty
        new_cost = round((old_qty * old_cost + qty * ucost) / new_qty, 4) if ucost > 0 and new_qty > 0 else old_cost
        conn.execute("UPDATE inventory SET stock_qty=?, unit_cost=? WHERE id=?", (new_qty, new_cost, item_id))
        conn.execute(
            """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost, balance_after)
                       VALUES (?, 'IN_RECEIVE', ?, ?, ?, ?, ?)""",
            (item_id, qty, reference or f"receive lot {lot}", bid, ucost, new_qty),
        )
        if ucost > 0 and qty > 0:
            total = round(qty * ucost, 2)
            _post(
                cur,
                "INV",
                bid,
                "ASSET_IN",
                "Inventory Purchase",
                total,
                0,
                0,
                0,
                "Cash",
                f"Receive {item['item_name']} lot {lot}",
                gross_override=-total,
            )
        _audit("inventory_batch_receive", "inventory_batch", bid, f"item={item_id} qty={qty} lot={lot}")
        batch = conn.execute(
            "SELECT b.*, i.item_name, i.sku, i.unit FROM inventory_batches b JOIN inventory i ON i.id=b.item_id WHERE b.id=?",
            (bid,),
        ).fetchone()
        return dict(batch) if batch else {"id": bid, "lot_code": lot}


def receive_inventory_batch(
    item_id,
    quantity,
    unit_cost=0.0,
    received_at=None,
    expiry_date=None,
    supplier="",
    reference="",
    notes="",
    password="",
    print_label_after=False,
    printer=None,
):
    batch = create_inventory_batch(
        item_id, quantity, unit_cost, received_at, expiry_date, supplier, reference, notes, password=password
    )
    label = None
    if print_label_after:
        label = print_batch_label(batch.get("id"), printer=printer)
    batch["label_print"] = label
    return batch


def get_label_printer():
    p = (get_setting("label_printer", "") or "").strip()
    if p:
        return p
    return (get_setting("default_printer", "") or "").strip() or None


def _safe_export_filename(base: str, suffix: str = ".txt") -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(base or "label")).strip("._")
    if not safe:
        safe = "label"
    suffix = suffix if str(suffix).startswith(".") else f".{suffix}"
    # keep room for suffix
    name = safe[: max(1, 120 - len(suffix))] + suffix
    # final hardening: basename only
    return Path(name).name


def _print_text_label(text, filename_base, printer=None, fmt="code128"):
    _exports_dir().mkdir(parents=True, exist_ok=True)
    filename = _safe_export_filename(filename_base, ".txt")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", str(filename)):
        raise ValueError("Invalid label filename.")
    import os as _os

    base = _exports_dir().resolve()
    # Write using dir_fd + validated basename to confine operation to export directory.
    dir_fd = None
    try:
        dir_fd = _os.open(str(base), _os.O_RDONLY)
        flags = _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC
        nofollow = getattr(_os, "O_NOFOLLOW", 0)
        fd = _os.open(filename, flags | nofollow, 0o600, dir_fd=dir_fd)
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(text or ""))
        except Exception:
            try:
                _os.close(fd)
            except Exception:
                pass
            raise
    except Exception:
        raise ValueError("Refusing to write label outside export directory.")
    finally:
        if dir_fd is not None:
            try:
                _os.close(dir_fd)
            except Exception:
                pass
    out_path = (base / filename).resolve()
    target = printer if printer is not None else get_label_printer()
    ok, msg = print_to_printer(str(out_path), target)
    return ok, msg, str(out_path)


def print_item_label(item_id, printer=None):
    item = db.connect().execute("SELECT * FROM inventory WHERE id=?", (item_id,)).fetchone()
    if not item:
        raise ValueError("Item not found.")
    fmt = (get_setting("label_format", "code128") or "code128").lower()
    text, _ = barcodes.render_label_for_print(fmt, item, None, True)
    return _print_text_label(text, f"item_label_{item_id}", printer=printer, fmt=fmt)


def print_batch_label(batch_id, printer=None):
    row = (
        db.connect()
        .execute(
            """SELECT b.*, i.item_name, i.sku, i.unit, i.barcode AS item_barcode, i.barcode_type AS item_barcode_type
        FROM inventory_batches b JOIN inventory i ON i.id=b.item_id WHERE b.id=?""",
            (batch_id,),
        )
        .fetchone()
    )
    if not row:
        raise ValueError("Batch not found.")
    fmt = (get_setting("label_format", "code128") or "code128").lower()
    include_payload = get_setting("label_include_qr_payload", "true") == "true"
    item = db.connect().execute("SELECT * FROM inventory WHERE id=?", (row["item_id"],)).fetchone()
    text, _ = barcodes.render_label_for_print(fmt, item, row, include_payload=include_payload)
    return _print_text_label(text, f"batch_label_{batch_id}_{row['lot_code']}", printer=printer, fmt=fmt)


def test_label_print(printer=None):
    sample_item = {
        "id": 0,
        "item_name": "Sample Item",
        "sku": "SKU-SAMPLE",
        "barcode": "SAMPLE123",
        "barcode_type": "code128",
        "category": "Sample",
        "selling_price": 0,
    }
    sample_batch = {
        "id": 0,
        "lot_code": "LOT-SAMPLE-0001",
        "barcode_value": "LOT-SAMPLE-0001",
        "barcode_type": "code128",
        "quantity_received": 1,
        "quantity_remaining": 1,
        "unit_cost": 0,
        "received_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "expiry_date": None,
        "supplier": "",
        "reference": "test",
    }
    fmt = (get_setting("label_format", "code128") or "code128").lower()
    text, _ = barcodes.render_label_for_print(fmt, sample_item, sample_batch, True)
    return _print_text_label(text, "label_test", printer=printer, fmt=fmt)


def _select_batches_for_sale(conn, item_id, qty_needed, specific_batch_id=None, allow_negative=False):
    """Return (allocs, overflow_qty) for FEFO sale allocation.

    allocs: list of (batch_row, take_qty) for available batch stock.
    overflow_qty: positive remainder when allow_negative permits selling beyond batch availability.
    """
    warn_days = int(get_setting("expiry_warn_days", "7") or 7)
    block_expired = get_setting("block_sell_expired", "false") == "true"
    qty_needed_f = float(qty_needed)
    if specific_batch_id is not None:
        b = conn.execute(
            "SELECT * FROM inventory_batches WHERE id=? AND item_id=?", (specific_batch_id, item_id)
        ).fetchone()
        if not b:
            raise ValueError("Selected batch not found for item.")
        state, _ = barcodes.expiry_status(b["expiry_date"], warn_days)
        if state == "expired" and block_expired:
            raise ValueError(f"Batch {b['lot_code']} is expired and cannot be sold.")
        avail = float(b["quantity_remaining"] or 0)
        if avail + 1e-9 < qty_needed_f and not allow_negative:
            raise ValueError(f"Insufficient quantity in batch {b['lot_code']}.")
        take = min(avail, qty_needed_f) if avail > 0 else 0.0
        allocs = [(b, take)] if take > 1e-9 else []
        overflow = max(0.0, qty_needed_f - take)
        return allocs, overflow
    rows = conn.execute(
        """SELECT * FROM inventory_batches
        WHERE item_id=? AND status='active' AND quantity_remaining > 0
        ORDER BY CASE WHEN expiry_date IS NULL OR expiry_date='' THEN 1 ELSE 0 END,
                 date(expiry_date) ASC, datetime(received_at) ASC, id ASC""",
        (item_id,),
    ).fetchall()
    allocs = []
    remaining = qty_needed_f
    for b in rows:
        state, _ = barcodes.expiry_status(b["expiry_date"], warn_days)
        if state == "expired" and block_expired:
            continue
        avail = float(b["quantity_remaining"] or 0)
        if avail <= 1e-9:
            continue
        take = min(avail, remaining)
        allocs.append((b, take))
        remaining -= take
        if remaining <= 1e-9:
            break
    overflow = max(0.0, remaining)
    if overflow > 1e-9:
        # include blocked expired info in message if relevant
        if block_expired:
            # Expiry block is a safety policy: do not satisfy shortfall via aggregate/negative overflow.
            raise ValueError("Insufficient non-expired batch stock available for the requested quantity.")
        if not allow_negative:
            raise ValueError("Insufficient batch stock available for the requested quantity.")
    return allocs, overflow


# ═══════════════════════════════════════════════════════════════════════════
# POS
# ═══════════════════════════════════════════════════════════════════════════


def _recipe_components(conn, menu_item_id):
    try:
        return conn.execute(
            """
            SELECT rc.ingredient_item_id, rc.qty_per_sale,
                   i.item_name, i.unit, i.stock_qty, i.unit_cost, i.active
            FROM recipe_components rc
            JOIN inventory i ON i.id = rc.ingredient_item_id
            WHERE rc.menu_item_id = ?
            ORDER BY i.item_name, rc.ingredient_item_id
        """,
            (menu_item_id,),
        ).fetchall()
    except Exception:
        return []


def _add_pos_item_tx(
    conn, reservation_id, desc, qty, price, inv_id=None, activity_id=None, batch_id=None, lot_code=None
):
    """Insert a POS item and related ledger/stock inside an existing transaction.

    Batch-aware: for tracked/batched inventory items (or when batch_id provided) deduct via FEFO batches
    and record batch_id/lot_code on pos_tabs. When a sale spans multiple batches, it is split into one
    POS line/allocation per batch for exact traceability and correct void restore.

    Money: price is parsed via Decimal (domain/money) to avoid float artifacts;
    the stored unit_price is quantized to cents.
    """
    from ..domain.money import ZERO, to_decimal, quantize_money

    if not isinstance(qty, int) or qty <= 0:
        raise ValueError("Quantity must be a positive integer.")
    price_dec = to_decimal(price, ZERO) or ZERO
    if price_dec < 0:
        raise ValueError("Price cannot be negative.")
    price = float(quantize_money(price_dec))
    if not desc or not desc.strip():
        raise ValueError("Description is required.")
    if inv_id is not None:
        try:
            inv_id = int(inv_id)
        except Exception:
            inv_id = None

    is_walkin = reservation_id is None or reservation_id == 0
    if not is_walkin:
        if not isinstance(reservation_id, int):
            raise ValueError("Invalid reservation ID.")
        r = conn.execute("SELECT status FROM reservations WHERE id=?", (reservation_id,)).fetchone()
        if not r:
            raise ValueError(f"Reservation #{reservation_id} not found.")
        if r["status"] not in ("Reserved", "Checked In"):
            raise ValueError(f"Cannot add POS to a '{r['status']}' reservation.")

    rid = None if is_walkin else reservation_id
    act_id = None
    if activity_id is not None:
        try:
            act_id = int(activity_id)
        except Exception:
            act_id = None

    cur = conn.cursor()

    # Resolve by batch/lot if provided without inv_id
    if batch_id is not None and not inv_id:
        b = conn.execute("SELECT * FROM inventory_batches WHERE id=?", (batch_id,)).fetchone()
        if b:
            inv_id = b["item_id"]
    if lot_code and not batch_id and not inv_id:
        b = conn.execute(
            "SELECT * FROM inventory_batches WHERE lot_code=? OR barcode_value=?", (lot_code, lot_code)
        ).fetchone()
        if b:
            inv_id = b["item_id"]
            batch_id = b["id"]

    if inv_id:
        inv = conn.execute("SELECT * FROM inventory WHERE id=?", (inv_id,)).fetchone()
        if not inv or not inv["active"]:
            raise ValueError("Inventory item not found or inactive.")
        allow_neg = str(get_setting("allow_negative_stock", "false")).lower() == "true"
        recipe = _recipe_components(conn, inv_id)
        # Determine batch tracking: explicit batch, tracked item, or existing active batches
        has_batches = bool(batch_id or lot_code)
        try:
            tracked = int(inv["track_batches"] or 0) == 1
        except Exception:
            tracked = False
        if not has_batches and tracked:
            has_batches = True
        if not has_batches and not recipe:
            has_batches = (
                conn.execute(
                    "SELECT 1 FROM inventory_batches WHERE item_id=? AND status='active' AND quantity_remaining>0 LIMIT 1",
                    (inv_id,),
                ).fetchone()
                is not None
            )

        if recipe:
            # Meal/menu with recipe: deduct ingredients. Allocate FEFO per ingredient when batches exist.
            missing = []
            ing_plans = []
            total_cost_per_unit = 0.0
            for c in recipe:
                need = _round_qty(float(c["qty_per_sale"] or 0) * float(qty))
                if need <= 0:
                    raise ValueError(f"Invalid recipe quantity for ingredient '{c['item_name']}'.")
                if not c["active"]:
                    raise ValueError(f"Recipe ingredient '{c['item_name']}' is inactive.")
                ing_has_batches = (
                    conn.execute(
                        "SELECT 1 FROM inventory_batches WHERE item_id=? AND status='active' AND quantity_remaining>0 LIMIT 1",
                        (c["ingredient_item_id"],),
                    ).fetchone()
                    is not None
                )
                if ing_has_batches:
                    try:
                        allocs, overflow = _select_batches_for_sale(
                            conn, c["ingredient_item_id"], need, specific_batch_id=None, allow_negative=allow_neg
                        )
                    except Exception as e:
                        raise ValueError(f"Insufficient batch stock for ingredient '{c['item_name']}': {e}")
                    if not _qty_eq(overflow, 0):
                        # For recipe ingredients, avoid unsafe negative batch state; require sufficient tracked stock.
                        raise ValueError(
                            f"Insufficient batch stock for ingredient '{c['item_name']}': need {need:g}, overflow {overflow:g}"
                        )
                    if allocs is None:
                        missing.append(f"{c['item_name']} (need {need:g})")
                    else:
                        ing_plans.append((c, need, allocs))
                        bcost = sum(float(a[0]["unit_cost"] or 0) * float(a[1]) for a in allocs)
                        total_cost_per_unit += bcost / max(float(qty), 1)
                else:
                    if (not allow_neg) and float(c["stock_qty"] or 0) < need and not _qty_eq(c["stock_qty"], need):
                        missing.append(f"{c['item_name']} (need {need:g}, have {float(c['stock_qty'] or 0):g})")
                    ing_plans.append((c, need, None))
                    total_cost_per_unit += float(c["unit_cost"] or 0) * float(c["qty_per_sale"] or 0)
            if missing:
                raise ValueError("Insufficient ingredient stock: " + "; ".join(missing))
            cost_at_sale = round(total_cost_per_unit, 6)
            net = float(price_dec * qty)
            tax = calculate_charge_tax("pos", net, nights=0, taxable=True)
            cur.execute(
                """INSERT INTO pos_tabs
                (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rid,
                    inv_id,
                    desc.strip(),
                    qty,
                    price,
                    tax["service"] + tax["vat"] + tax["city_tax"],
                    cost_at_sale,
                    act_id,
                    None,
                    None,
                ),
            )
            pid = cur.lastrowid
            _post(
                cur,
                "POS",
                pid,
                "CHARGE",
                "F&B",
                tax["net"],
                tax["service"],
                tax["vat"],
                tax["city_tax"],
                "",
                f"POS: {desc.strip()} x{qty}",
            )
            cogs = round(cost_at_sale * qty, 2)
            if cogs > 0:
                _post(
                    cur,
                    "POS",
                    pid,
                    "COGS",
                    "COGS",
                    cogs,
                    0,
                    0,
                    0,
                    "",
                    f"COGS POS #{pid} (recipe): {desc.strip()} x{qty}",
                )
            for c, need, allocs in ing_plans:
                if allocs:
                    for b, take in allocs:
                        take_f = float(take)
                        conn.execute(
                            "UPDATE inventory_batches SET quantity_remaining = quantity_remaining - ?, status = CASE WHEN quantity_remaining - ? <= 0 THEN 'depleted' ELSE status END WHERE id=?",
                            (take_f, take_f, b["id"]),
                        )
                        conn.execute(
                            "UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?",
                            (take_f, c["ingredient_item_id"]),
                        )
                        conn.execute(
                            """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
                                       VALUES (?, 'OUT_RECIPE', ?, ?, ?, ?)""",
                            (
                                c["ingredient_item_id"],
                                take_f,
                                f"POS #{pid} recipe: {desc.strip()} x{qty} lot {b['lot_code']}",
                                b["id"],
                                float(b["unit_cost"] or 0),
                            ),
                        )
                else:
                    need_f = float(need)
                    conn.execute(
                        "UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (need_f, c["ingredient_item_id"])
                    )
                    conn.execute(
                        """INSERT INTO inventory_logs (item_id, change_type, quantity, reference)
                                   VALUES (?, 'OUT_RECIPE', ?, ?)""",
                        (c["ingredient_item_id"], need_f, f"POS #{pid} recipe: {desc.strip()} x{qty}"),
                    )
            return {
                "pos_id": pid,
                "pos_ids": [pid],
                "gross": round(tax["gross"], 2),
                "tax": round(tax["service"] + tax["vat"] + tax["city_tax"], 2),
                "recipe_deducted": True,
                "batch_tracked": bool(any(a[2] for a in ing_plans)),
            }

        allocs = None
        overflow = 0.0
        if has_batches:
            # FEFO batch allocation (or specific batch). Split into per-batch lines for traceability.
            spec = None
            if batch_id:
                try:
                    spec = int(batch_id)
                except Exception:
                    spec = None
            try:
                allocs, overflow = _select_batches_for_sale(
                    conn, inv_id, qty, specific_batch_id=spec, allow_negative=allow_neg
                )
            except Exception as e:
                # Preserve stock-vs-batch consistency when negative not allowed.
                raise ValueError(str(e))
            # If overflow remains, allow negative by handling remainder as aggregate (unbatched trace) when permitted.
            if overflow > 1e-9 and not allow_neg:
                raise ValueError("Insufficient batch stock available for the requested quantity.")
        else:
            allocs = None
            overflow = 0.0

        if allocs:
            # one line per allocation (POS quantity schema is integer)
            pos_ids = []
            total_gross = 0.0
            total_tax = 0.0
            remaining_qty = int(qty)
            for b, take in allocs:
                if remaining_qty <= 0:
                    break
                # Batch quantities may be fractional (kg/L) while POS lines are
                # whole units: take only whole units, never more than the batch
                # actually holds, so quantity_remaining can never go negative.
                avail = max(0.0, float(b["quantity_remaining"] or 0))
                take_int_i = min(int(avail + 1e-9), int(float(take) + 1e-9), remaining_qty)
                if take_int_i <= 0:
                    continue
                net_l = float(price_dec * take_int_i)
                tax_l = calculate_charge_tax("pos", net_l, nights=0, taxable=True)
                bcost = float(b["unit_cost"] or inv["unit_cost"] or 0)
                lot_code_val = b["lot_code"] if "lot_code" in b.keys() else None
                desc_l = desc.strip()
                if len(allocs) > 1 or lot_code_val or overflow > 1e-9:
                    desc_l = (
                        f"{desc.strip()} [lot {lot_code_val}]" if lot_code_val else f"{desc.strip()} [batch {b['id']}]"
                    )
                cur.execute(
                    """INSERT INTO pos_tabs
                    (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rid,
                        inv_id,
                        desc_l,
                        take_int_i,
                        price,
                        tax_l["service"] + tax_l["vat"] + tax_l["city_tax"],
                        bcost,
                        act_id,
                        b["id"],
                        lot_code_val,
                    ),
                )
                pid = cur.lastrowid
                pos_ids.append(pid)
                total_gross += tax_l["gross"]
                total_tax += tax_l["service"] + tax_l["vat"] + tax_l["city_tax"]
                _post(
                    cur,
                    "POS",
                    pid,
                    "CHARGE",
                    "F&B",
                    tax_l["net"],
                    tax_l["service"],
                    tax_l["vat"],
                    tax_l["city_tax"],
                    "",
                    f"POS: {desc_l} x{take_int_i}",
                )
                cogs = round(bcost * take_int_i, 2)
                if cogs > 0:
                    _post(
                        cur, "POS", pid, "COGS", "COGS", cogs, 0, 0, 0, "", f"COGS POS #{pid}: {desc_l} x{take_int_i}"
                    )
                conn.execute(
                    "UPDATE inventory_batches SET quantity_remaining = quantity_remaining - ?, status = CASE WHEN quantity_remaining - ? <= 0 THEN 'depleted' ELSE status END WHERE id=?",
                    (take_int_i, take_int_i, b["id"]),
                )
                conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (take_int_i, inv_id))
                conn.execute(
                    """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
                               VALUES (?, 'OUT_SALE', ?, ?, ?, ?)""",
                    (inv_id, take_int_i, f"POS #{pid} lot {lot_code_val}", b["id"], bcost),
                )
                remaining_qty -= take_int_i
            if remaining_qty > 0:
                if not allow_neg:
                    # Whole-unit POS lines cannot cover the request from fractional
                    # batches without over-deducting one. Reject instead of going negative.
                    raise ValueError(
                        "Cannot sell the requested quantity from fractional batch stock; "
                        "reduce the quantity or adjust the batch."
                    )
                # Negative stock is explicitly allowed: park the remainder on an
                # aggregate (unbatched) line instead of over-deducting a batch.
                unbatched_qty = remaining_qty
                if unbatched_qty > 0:
                    take_int_i = unbatched_qty
                    net_l = price * take_int_i
                    tax_l = calculate_charge_tax("pos", net_l, nights=0, taxable=True)
                    bcost = float(inv["unit_cost"] or 0)
                    desc_l = f"{desc.strip()} [unbatched]"
                    cur.execute(
                        """INSERT INTO pos_tabs
                        (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            rid,
                            inv_id,
                            desc_l,
                            take_int_i,
                            price,
                            tax_l["service"] + tax_l["vat"] + tax_l["city_tax"],
                            bcost,
                            act_id,
                            None,
                            None,
                        ),
                    )
                    pid = cur.lastrowid
                    pos_ids.append(pid)
                    total_gross += tax_l["gross"]
                    total_tax += tax_l["service"] + tax_l["vat"] + tax_l["city_tax"]
                    _post(
                        cur,
                        "POS",
                        pid,
                        "CHARGE",
                        "F&B",
                        tax_l["net"],
                        tax_l["service"],
                        tax_l["vat"],
                        tax_l["city_tax"],
                        "",
                        f"POS: {desc_l} x{take_int_i}",
                    )
                    cogs = round(bcost * take_int_i, 2)
                    if cogs > 0:
                        _post(
                            cur,
                            "POS",
                            pid,
                            "COGS",
                            "COGS",
                            cogs,
                            0,
                            0,
                            0,
                            "",
                            f"COGS POS #{pid}: {desc_l} x{take_int_i}",
                        )
                    conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (take_int_i, inv_id))
                    conn.execute(
                        """INSERT INTO inventory_logs (item_id, change_type, quantity, reference, batch_id, unit_cost)
                                   VALUES (?, 'OUT_SALE', ?, ?, ?, ?)""",
                        (inv_id, take_int_i, f"POS #{pid} unbatched", None, bcost),
                    )
                    remaining_qty -= take_int_i
                if remaining_qty != 0:
                    raise ValueError("Batch allocation mismatch for requested quantity.")
            return {
                "pos_id": pos_ids[0] if pos_ids else None,
                "pos_ids": pos_ids,
                "gross": round(total_gross, 2),
                "tax": round(total_tax, 2),
                "recipe_deducted": False,
                "batch_tracked": True,
            }
        elif overflow > 1e-9 and allow_neg:
            # No batch rows available, but negative stock allowed: aggregate fallback
            cost_at_sale = float(inv["unit_cost"] or 0)
            net = float(price_dec * qty)
            tax = calculate_charge_tax("pos", net, nights=0, taxable=True)
            cur.execute(
                """INSERT INTO pos_tabs
                (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rid,
                    inv_id,
                    desc.strip(),
                    qty,
                    price,
                    tax["service"] + tax["vat"] + tax["city_tax"],
                    cost_at_sale,
                    act_id,
                    None,
                    None,
                ),
            )
            pid = cur.lastrowid
            _post(
                cur,
                "POS",
                pid,
                "CHARGE",
                "F&B",
                tax["net"],
                tax["service"],
                tax["vat"],
                tax["city_tax"],
                "",
                f"POS: {desc.strip()} x{qty}",
            )
            if cost_at_sale > 0:
                cogs = round(cost_at_sale * qty, 2)
                _post(cur, "POS", pid, "COGS", "COGS", cogs, 0, 0, 0, "", f"COGS POS #{pid}: {desc.strip()} x{qty}")
            conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (qty, inv_id))
            conn.execute(
                """INSERT INTO inventory_logs (item_id, change_type, quantity, reference)
                           VALUES (?, 'OUT', ?, ?)""",
                (inv_id, qty, f"POS #{pid}"),
            )
            return {
                "pos_id": pid,
                "pos_ids": [pid],
                "gross": round(tax["gross"], 2),
                "tax": round(tax["service"] + tax["vat"] + tax["city_tax"], 2),
                "recipe_deducted": False,
                "batch_tracked": False,
            }
        else:
            # non-batched (or allowed negative with no batches): aggregate behavior
            if not allow_neg and float(inv["stock_qty"] or 0) < qty:
                raise ValueError(f"Insufficient stock: {inv['stock_qty']} available, {qty} requested.")
            cost_at_sale = float(inv["unit_cost"] or 0)
            net = float(price_dec * qty)
            tax = calculate_charge_tax("pos", net, nights=0, taxable=True)
            cur.execute(
                """INSERT INTO pos_tabs
                (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rid,
                    inv_id,
                    desc.strip(),
                    qty,
                    price,
                    tax["service"] + tax["vat"] + tax["city_tax"],
                    cost_at_sale,
                    act_id,
                    None,
                    None,
                ),
            )
            pid = cur.lastrowid
            _post(
                cur,
                "POS",
                pid,
                "CHARGE",
                "F&B",
                tax["net"],
                tax["service"],
                tax["vat"],
                tax["city_tax"],
                "",
                f"POS: {desc.strip()} x{qty}",
            )
            if cost_at_sale > 0:
                cogs = round(cost_at_sale * qty, 2)
                _post(cur, "POS", pid, "COGS", "COGS", cogs, 0, 0, 0, "", f"COGS POS #{pid}: {desc.strip()} x{qty}")
            conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (qty, inv_id))
            conn.execute(
                """INSERT INTO inventory_logs (item_id, change_type, quantity, reference)
                           VALUES (?, 'OUT', ?, ?)""",
                (inv_id, qty, f"POS #{pid}"),
            )
            return {
                "pos_id": pid,
                "pos_ids": [pid],
                "gross": round(tax["gross"], 2),
                "tax": round(tax["service"] + tax["vat"] + tax["city_tax"], 2),
                "recipe_deducted": False,
                "batch_tracked": False,
            }

    # non-inventory POS (service/activity without inv_id linkage handled elsewhere)
    net = price * qty
    tax = calculate_charge_tax("pos", net, nights=0, taxable=True)
    cur.execute(
        """INSERT INTO pos_tabs
        (reservation_id, inventory_item_id, item_description, quantity, unit_price, tax_amount, cost_at_sale, activity_id, batch_id, lot_code)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (rid, inv_id, desc.strip(), qty, price, tax["service"] + tax["vat"] + tax["city_tax"], 0.0, act_id, None, None),
    )
    pid = cur.lastrowid
    _post(
        cur,
        "POS",
        pid,
        "CHARGE",
        "F&B",
        tax["net"],
        tax["service"],
        tax["vat"],
        tax["city_tax"],
        "",
        f"POS: {desc.strip()} x{qty}",
    )
    return {
        "pos_id": pid,
        "pos_ids": [pid],
        "gross": round(tax["gross"], 2),
        "tax": round(tax["service"] + tax["vat"] + tax["city_tax"], 2),
        "recipe_deducted": False,
        "batch_tracked": False,
    }


def add_pos_item(reservation_id, desc, qty, price, inv_id=None, activity_id=None, batch_id=None, lot_code=None):
    with db.transaction() as conn:
        return _add_pos_item_tx(
            conn,
            reservation_id,
            desc,
            qty,
            price,
            inv_id,
            activity_id=activity_id,
            batch_id=batch_id,
            lot_code=lot_code,
        )


def complete_walkin_sale(items, method, notes="", payment_type="Payment"):
    """Atomically commit walk-in POS items and a single payment.

    Money: totals accumulated in Decimal (domain/money) to avoid float drift.
    """
    if not items:
        raise ValueError("Cart is empty.")
    if not isinstance(method, str) or not method.strip():
        raise ValueError("Select a payment method.")
    from ..domain.money import ZERO, money_add, quantize_money, to_decimal

    with db.transaction() as conn:
        pos_ids = []
        total_gross_dec = ZERO
        for it in items:
            desc = (it.get("desc") or "").strip()
            qty = int(it.get("qty") or 0)
            price_dec = to_decimal(it.get("price"), ZERO) or ZERO
            price = float(quantize_money(price_dec))
            inv_id = it.get("inv_id")
            batch_id = it.get("batch_id")
            lot_code = it.get("lot_code")
            res = _svc_attr("_add_pos_item_tx", _add_pos_item_tx)(
                conn, None, desc, qty, price, inv_id, batch_id=batch_id, lot_code=lot_code
            )
            ids = res.get("pos_ids") or ([res.get("pos_id")] if res.get("pos_id") else [])
            for pid0 in ids:
                if pid0:
                    pos_ids.append(int(pid0))
            total_gross_dec = money_add(total_gross_dec, res.get("gross", 0))
        total_gross = float(quantize_money(total_gross_dec))
        if total_gross <= 0:
            raise ValueError("Sale total must be positive.")
        pid, _created = _record_payment_tx(
            conn,
            None,
            total_gross,
            method,
            notes=notes or "Walk-in sale",
            payment_type=payment_type or "Payment",
            reference=f"WALKIN-POS:{','.join(str(i) for i in pos_ids)}" if pos_ids else "",
            auto_link_cash_shift=False,
            check_reservation=False,
        )
        _audit("walkin_sale", "payment", pid, f"{total_gross} via {method} items={len(pos_ids)}")

        # Build receipt items from committed POS rows for accurate batch/lot/expiry/received traceability.
        receipt_items = []
        if pos_ids:
            ph = ",".join("?" * len(pos_ids))
            _pos_items_sql = (  # nosec B608
                f"SELECT p.id, p.item_description, p.quantity, p.unit_price, p.tax_amount, p.batch_id, p.lot_code, "
                f"b.expiry_date AS batch_expiry_date, b.received_at AS batch_received_at, "
                f"(SELECT COALESCE(SUM(gross),0) FROM general_ledger WHERE ref_type='POS' AND ref_id=p.id AND entry_type IN ('CHARGE','VOID_CHARGE')) AS gross "
                f"FROM pos_tabs p LEFT JOIN inventory_batches b ON b.id = p.batch_id "
                f"WHERE p.id IN ({ph}) ORDER BY p.id"
            )
            rows = conn.execute(_pos_items_sql, pos_ids).fetchall()
            for r in rows:
                receipt_items.append(
                    {
                        "pos_id": r["id"],
                        "desc": r["item_description"],
                        "qty": r["quantity"],
                        "price": _round_money(r["unit_price"] or 0),
                        "gross": _round_money(
                            r["gross"]
                            or (float(r["quantity"] or 0) * float(r["unit_price"] or 0) + float(r["tax_amount"] or 0))
                        ),
                        "lot_code": r["lot_code"],
                        "batch_id": r["batch_id"],
                        "expiry_date": r["batch_expiry_date"],
                        "received_at": r["batch_received_at"],
                    }
                )
    receipt_text = _svc_attr("generate_walkin_receipt_text", generate_walkin_receipt_text)(
        receipt_items, total_gross, method, payment_id=pid
    )
    try:
        receipt_path = _svc_attr("save_walkin_receipt_file", save_walkin_receipt_file)(receipt_text, pid)
    except Exception:
        receipt_path = ""
    return {
        "total_gross": total_gross,
        "pos_ids": pos_ids,
        "payment_id": pid,
        "receipt_items": receipt_items,
        "method": method,
        "receipt_text": receipt_text,
        "receipt_path": receipt_path,
        "receipt_name": Path(receipt_path).name if receipt_path else "",
    }


def get_pos_items(reservation_id):
    return (
        db.connect()
        .execute(
            """
        SELECT id, item_description, quantity, unit_price, tax_amount, voided_at,
               batch_id, lot_code, inventory_item_id, cost_at_sale, created_at, activity_id
        FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL ORDER BY id
    """,
            (reservation_id,),
        )
        .fetchall()
    )


def void_pos_item(pos_id, password):
    _require_super_password(password)
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM pos_tabs WHERE id=? AND voided_at IS NULL", (pos_id,)).fetchone()
        if not row:
            raise ValueError("POS item not found or already voided.")
        cur = conn.cursor()
        _void_pos_item_inner(cur, row)
        desc = row["item_description"]
        pid = row["id"]
    _audit("pos_void", "pos", pid, desc)


# ═══════════════════════════════════════════════════════════════════════════
# INVENTORY
# ═══════════════════════════════════════════════════════════════════════════


def search_inventory(query="", category="", stock_filter="", limit=None):
    # Enhanced to include SKU/barcode search and extra fields (keeps compat)
    from app_core import services

    rows = services.get_inventory_items(
        query=query, category=category, stock_filter=stock_filter, include_inactive=False
    )
    if limit is not None:
        rows = rows[: max(1, int(limit))]
    return rows


def get_inventory_categories():
    return [
        r["category"]
        for r in db.connect()
        .execute("SELECT DISTINCT category FROM inventory WHERE active=1 ORDER BY category")
        .fetchall()
    ]


def get_inventory_warnings():
    low = float(get_setting("low_stock_threshold", "5"))
    over = float(get_setting("overstock_threshold", "100"))
    items = (
        db.connect()
        .execute(
            "SELECT id, item_name, stock_qty, low_stock_threshold, overstock_threshold FROM inventory WHERE active=1"
        )
        .fetchall()
    )
    neg, lo, ov = [], [], []
    for i in items:
        el = i["low_stock_threshold"] if i["low_stock_threshold"] is not None else low
        eo = i["overstock_threshold"] if i["overstock_threshold"] is not None else over
        if i["stock_qty"] < 0:
            neg.append((i["id"], i["item_name"], i["stock_qty"]))
        elif i["stock_qty"] < el:
            lo.append((i["id"], i["item_name"], i["stock_qty"], el))
        elif i["stock_qty"] > eo:
            ov.append((i["id"], i["item_name"], i["stock_qty"], eo))
    return {"negative": neg, "low": lo, "over": ov}


def get_recent_inventory_logs(limit=20):
    return (
        db.connect()
        .execute(
            """
        SELECT l.at, i.item_name, l.change_type, l.quantity, l.reference
        FROM inventory_logs l JOIN inventory i ON l.item_id = i.id
        ORDER BY l.id DESC LIMIT ?
    """,
            (limit,),
        )
        .fetchall()
    )


def _require_non_negative_number(value, label):
    """Coerce to float, rejecting non-numeric or negative values."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number.")
    if v < 0:
        raise ValueError(f"{label} cannot be negative.")
    return v


def add_inventory_item(
    name,
    category,
    unit,
    stock,
    unit_cost,
    selling_price,
    low,
    over,
    password,
    sku="",
    barcode="",
    barcode_type="code128",
    track_batches=0,
    shelf_life_days=None,
    default_supplier="",
):
    _require_super_password(password)
    if not name or not name.strip():
        raise ValueError("Name is required.")
    stock = _require_non_negative_number(stock, "Stock")
    unit_cost = _require_non_negative_number(unit_cost, "Unit cost")
    selling_price = _require_non_negative_number(selling_price, "Selling price")
    # Entitlement check (additive; local mode allows)
    try:
        from app_core.entitlements import check_limit
    except Exception:
        check_limit = None
    if check_limit is not None:
        try:
            _ent = check_limit("inventory_items", requested=1)
        except Exception:
            _ent = {"allowed": True}
        if not _ent.get("allowed"):
            raise ValueError(
                f"Inventory item limit reached (plan={_ent.get('plan')}, current={_ent.get('current')}, limit={_ent.get('limit')})."
            )
    sku = (sku or "").strip() or None
    barcode = (barcode or "").strip() or None
    try:
        track_batches = int(track_batches or 0)
    except Exception:
        track_batches = 0
    try:
        shelf_life_days = int(shelf_life_days) if shelf_life_days not in (None, "", "None") else None
    except Exception:
        shelf_life_days = None
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        pass
    with db.transaction() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO inventory
                (item_name, category, unit, stock_qty, unit_cost, selling_price,
                 low_stock_threshold, overstock_threshold, sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier, tenant_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name.strip(),
                    category.strip(),
                    unit.strip(),
                    float(stock),
                    float(unit_cost),
                    float(selling_price),
                    float(low),
                    float(over),
                    sku,
                    barcode,
                    (barcode_type or "code128"),
                    track_batches,
                    shelf_life_days,
                    (default_supplier or "").strip(),
                    tenant_id,
                ),
            )
        except Exception:
            cur.execute(
                """INSERT INTO inventory
                (item_name, category, unit, stock_qty, unit_cost, selling_price,
                 low_stock_threshold, overstock_threshold, sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name.strip(),
                    category.strip(),
                    unit.strip(),
                    float(stock),
                    float(unit_cost),
                    float(selling_price),
                    float(low),
                    float(over),
                    sku,
                    barcode,
                    (barcode_type or "code128"),
                    track_batches,
                    shelf_life_days,
                    (default_supplier or "").strip(),
                ),
            )
        item_id = cur.lastrowid
        # if initial stock provided, create an opening batch for traceability (idempotent guard)
        try:
            if abs(float(stock)) > 1e-9:
                lot = f"OPEN-{item_id}"
                exists = conn.execute(
                    "SELECT id FROM inventory_batches WHERE item_id=? AND lot_code=? AND reference='initial'",
                    (item_id, lot),
                ).fetchone()
                if not exists:
                    _create_opening_stock_batch(
                        conn,
                        item_id,
                        name.strip(),
                        float(stock),
                        float(unit_cost),
                        barcode_type=(barcode_type or "code128"),
                        shelf_life_days=shelf_life_days,
                        supplier=(default_supplier or "").strip(),
                        reference="initial",
                        notes="Initial stock",
                        log_reference="initial stock",
                        lot_code=lot,
                    )
        except Exception:
            pass
    _audit("inventory_add", "inventory", "", name)
    return item_id


def update_inventory_item(
    item_id,
    name,
    category,
    unit,
    selling_price,
    low,
    over,
    password,
    sku=None,
    barcode=None,
    barcode_type=None,
    track_batches=None,
    shelf_life_days=None,
    default_supplier=None,
):
    _require_super_password(password)
    if not name or not name.strip():
        raise ValueError("Name is required.")
    selling_price = _require_non_negative_number(selling_price, "Selling price")
    with db.transaction() as conn:
        # Constant per-field UPDATEs (no dynamically built SQL statements).
        conn.execute(
            "UPDATE inventory SET item_name=?, category=?, unit=?, selling_price=?, "
            "low_stock_threshold=?, overstock_threshold=? WHERE id=?",
            (name.strip(), category.strip(), unit.strip(), float(selling_price), float(low), float(over), item_id),
        )
        if sku is not None:
            conn.execute("UPDATE inventory SET sku=? WHERE id=?", ((sku or "").strip() or None, item_id))
        if barcode is not None:
            conn.execute("UPDATE inventory SET barcode=? WHERE id=?", ((barcode or "").strip() or None, item_id))
        if barcode_type is not None:
            conn.execute(
                "UPDATE inventory SET barcode_type=? WHERE id=?", ((barcode_type or "code128"), item_id)
            )
        if track_batches is not None:
            try:
                tb = int(track_batches or 0)
            except Exception:
                tb = 0
            conn.execute("UPDATE inventory SET track_batches=? WHERE id=?", (tb, item_id))
        if shelf_life_days is not None:
            try:
                sld = int(shelf_life_days) if shelf_life_days not in ("", "None") else None
            except Exception:
                sld = None
            conn.execute("UPDATE inventory SET shelf_life_days=? WHERE id=?", (sld, item_id))
        if default_supplier is not None:
            conn.execute(
                "UPDATE inventory SET default_supplier=? WHERE id=?", ((default_supplier or "").strip(), item_id)
            )
    _audit("inventory_update", "inventory", item_id, name)


def delete_inventory_item(item_id, password):
    _require_super_password(password)
    row = db.connect().execute("SELECT stock_qty FROM inventory WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise ValueError("Item not found.")
    if row["stock_qty"] != 0:
        raise ValueError("Cannot delete item with non-zero stock.")
    with db.transaction() as conn:
        conn.execute("DELETE FROM recipe_components WHERE menu_item_id=? OR ingredient_item_id=?", (item_id, item_id))
        conn.execute("UPDATE inventory SET active=0 WHERE id=?", (item_id,))
    _audit("inventory_delete", "inventory", item_id, "")


def get_recipe_components(menu_item_id):
    """Return recipe/BOM components for a sellable menu inventory item."""
    rows = (
        db.connect()
        .execute(
            """
        SELECT rc.menu_item_id, rc.ingredient_item_id, rc.qty_per_sale,
               i.item_name AS ingredient_name, i.unit, i.stock_qty, i.unit_cost, i.active
        FROM recipe_components rc
        JOIN inventory i ON i.id = rc.ingredient_item_id
        WHERE rc.menu_item_id = ?
        ORDER BY i.item_name, rc.ingredient_item_id
    """,
            (menu_item_id,),
        )
        .fetchall()
    )
    return [dict(r) for r in rows]


def set_recipe_components(menu_item_id, components, password):
    """Replace recipe components for a menu item. components=[{ingredient_item_id, qty_per_sale}]."""
    _require_super_password(password)
    conn = db.connect()
    menu = conn.execute("SELECT id, item_name, active FROM inventory WHERE id=?", (menu_item_id,)).fetchone()
    if not menu:
        raise ValueError("Menu item not found.")
    norm = []
    seen = set()
    for c in components or []:
        iid = c.get("ingredient_item_id", c.get("inv_id", c.get("id")))
        q = c.get("qty_per_sale", c.get("qty", c.get("quantity")))
        try:
            iid = int(iid)
            q = float(q)
        except Exception:
            raise ValueError("Each component needs numeric ingredient_item_id and qty_per_sale.")
        if iid == int(menu_item_id):
            raise ValueError("A menu item cannot include itself as an ingredient.")
        if iid in seen:
            raise ValueError("Duplicate ingredient in recipe.")
        if q <= 0:
            raise ValueError("qty_per_sale must be greater than 0.")
        ing = conn.execute("SELECT id, item_name, active FROM inventory WHERE id=?", (iid,)).fetchone()
        if not ing:
            raise ValueError(f"Ingredient #{iid} not found.")
        norm.append((iid, q))
        seen.add(iid)
    with db.transaction() as c2:
        c2.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (menu_item_id,))
        for iid, q in norm:
            c2.execute(
                """INSERT INTO recipe_components (menu_item_id, ingredient_item_id, qty_per_sale)
                          VALUES (?, ?, ?)""",
                (menu_item_id, iid, q),
            )
    _audit("recipe_set", "inventory", menu_item_id, f"{menu['item_name']}: {len(norm)} components")
    return get_recipe_components(menu_item_id)


def clear_recipe_components(menu_item_id, password):
    _require_super_password(password)
    with db.transaction() as conn:
        conn.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (menu_item_id,))
    _audit("recipe_clear", "inventory", menu_item_id)
    return True


def inventory_has_recipe(inv_id):
    try:
        row = db.connect().execute("SELECT 1 FROM recipe_components WHERE menu_item_id=? LIMIT 1", (inv_id,)).fetchone()
        return bool(row)
    except Exception:
        return False


def _normalize_meal_ingredients(conn, ingredients, exclude_inventory_id=None):
    norm = []
    seen = set()
    for c in ingredients or []:
        iid = c.get("inventory_item_id", c.get("ingredient_item_id", c.get("inv_id", c.get("id"))))
        q = c.get("qty_per_sale", c.get("qty", c.get("quantity")))
        note = (c.get("note") or c.get("notes") or "").strip()
        try:
            iid = int(iid)
            q = float(q)
        except Exception:
            raise ValueError("Each ingredient needs numeric inventory_item_id and qty_per_sale.")
        if exclude_inventory_id is not None and iid == int(exclude_inventory_id):
            raise ValueError("Meal cannot include its own linked item as an ingredient.")
        if iid in seen:
            raise ValueError("Duplicate ingredient in meal.")
        if q <= 0:
            raise ValueError("Ingredient qty_per_sale must be greater than 0.")
        ing = conn.execute("SELECT id, item_name, active FROM inventory WHERE id=?", (iid,)).fetchone()
        if not ing:
            raise ValueError(f"Ingredient inventory item #{iid} not found.")
        norm.append({"inventory_item_id": iid, "qty_per_sale": q, "note": note, "ingredient_name": ing["item_name"]})
        seen.add(iid)
    return norm


def _sync_meal_to_inventory(conn, meal_id, name, category, selling_price, ingredients):
    """Ensure meal has a linked sellable inventory item and recipe_components for auto deduction."""
    meal = conn.execute("SELECT linked_inventory_id FROM meals WHERE id=?", (meal_id,)).fetchone()
    linked_id = meal["linked_inventory_id"] if meal else None
    if linked_id:
        exists = conn.execute("SELECT id FROM inventory WHERE id=?", (linked_id,)).fetchone()
        if not exists:
            linked_id = None
    if not linked_id:
        conflict = conn.execute("SELECT id FROM inventory WHERE item_name=? COLLATE NOCASE", (name.strip(),)).fetchone()
        if conflict:
            # reuse if it looks like an unlinked meal slot? safer to error
            used = conn.execute("SELECT id FROM meals WHERE linked_inventory_id=?", (conflict["id"],)).fetchone()
            if used and int(used["id"]) != int(meal_id):
                raise ValueError(f"Inventory item name '{name}' is already used by another meal.")
            linked_id = conflict["id"]
            conn.execute(
                "UPDATE inventory SET category=?, selling_price=?, active=1 WHERE id=?",
                (category or "Meals", float(selling_price or 0), linked_id),
            )
        else:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO inventory
                (item_name, category, unit, stock_qty, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active)
                VALUES (?, ?, 'portion', 0, 0, ?, 0, 0, 1)""",
                (name.strip(), category or "Meals", float(selling_price or 0)),
            )
            linked_id = cur.lastrowid
    else:
        conn.execute(
            "UPDATE inventory SET item_name=?, category=?, selling_price=?, active=1 WHERE id=?",
            (name.strip(), category or "Meals", float(selling_price or 0), linked_id),
        )
    conn.execute(
        "UPDATE meals SET linked_inventory_id=?, updated_at=datetime('now','localtime') WHERE id=?",
        (linked_id, meal_id),
    )
    # sync recipe_components for deduction engine
    conn.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (linked_id,))
    for ing in ingredients:
        conn.execute(
            """INSERT INTO recipe_components (menu_item_id, ingredient_item_id, qty_per_sale)
                        VALUES (?, ?, ?)""",
            (linked_id, ing["inventory_item_id"], ing["qty_per_sale"]),
        )
    return linked_id


def create_meal(name, description, preparation, selling_price, ingredients, password, category="Meals"):
    _require_super_password(password)
    if not name or not str(name).strip():
        raise ValueError("Meal name is required.")
    try:
        price = float(selling_price or 0)
    except Exception:
        raise ValueError("Selling price must be a number.")
    if price < 0:
        raise ValueError("Selling price cannot be negative.")
    conn = db.connect()
    norm = _normalize_meal_ingredients(conn, ingredients)
    with db.transaction() as c2:
        try:
            cur = c2.cursor()
            cur.execute(
                """INSERT INTO meals (name, description, preparation, selling_price, category, active)
                           VALUES (?, ?, ?, ?, ?, 1)""",
                (
                    str(name).strip(),
                    (description or "").strip(),
                    (preparation or "").strip(),
                    price,
                    (category or "Meals").strip() or "Meals",
                ),
            )
            meal_id = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A meal with this name already exists.")
            raise
        for ing in norm:
            c2.execute(
                """INSERT INTO meal_ingredients (meal_id, inventory_item_id, qty_per_sale, note)
                          VALUES (?, ?, ?, ?)""",
                (meal_id, ing["inventory_item_id"], ing["qty_per_sale"], ing["note"]),
            )
        linked_id = _sync_meal_to_inventory(c2, meal_id, name, category, price, norm)
    _audit("meal_create", "meal", meal_id, name)
    return {"id": meal_id, "linked_inventory_id": linked_id}


def update_meal(
    meal_id, name, description, preparation, selling_price, ingredients, password, category="Meals", active=1
):
    _require_super_password(password)
    if not name or not str(name).strip():
        raise ValueError("Meal name is required.")
    try:
        price = float(selling_price or 0)
    except Exception:
        raise ValueError("Selling price must be a number.")
    conn = db.connect()
    row = conn.execute("SELECT * FROM meals WHERE id=?", (meal_id,)).fetchone()
    if not row:
        raise ValueError("Meal not found.")
    norm = _normalize_meal_ingredients(conn, ingredients, exclude_inventory_id=row["linked_inventory_id"])
    with db.transaction() as c2:
        try:
            c2.execute(
                """UPDATE meals SET name=?, description=?, preparation=?, selling_price=?, category=?, active=?, updated_at=datetime('now','localtime')
                          WHERE id=?""",
                (
                    str(name).strip(),
                    (description or "").strip(),
                    (preparation or "").strip(),
                    price,
                    (category or "Meals").strip() or "Meals",
                    1 if active else 0,
                    meal_id,
                ),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A meal with this name already exists.")
            raise
        c2.execute("DELETE FROM meal_ingredients WHERE meal_id=?", (meal_id,))
        for ing in norm:
            c2.execute(
                """INSERT INTO meal_ingredients (meal_id, inventory_item_id, qty_per_sale, note)
                          VALUES (?, ?, ?, ?)""",
                (meal_id, ing["inventory_item_id"], ing["qty_per_sale"], ing["note"]),
            )
        linked_id = _sync_meal_to_inventory(c2, meal_id, name, category, price, norm)
        if not active and linked_id:
            c2.execute("UPDATE inventory SET active=0 WHERE id=?", (linked_id,))
            c2.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (linked_id,))
    _audit("meal_update", "meal", meal_id, name)
    return {"id": meal_id, "linked_inventory_id": linked_id}


def list_meals(active_only=False):
    q = """SELECT m.*, (SELECT COUNT(*) FROM meal_ingredients mi WHERE mi.meal_id=m.id) AS ingredient_count
           FROM meals m"""
    params = []
    if active_only:
        q += " WHERE m.active=1"
    q += " ORDER BY m.name COLLATE NOCASE, m.id"
    conn = db.connect()
    meals = [dict(r) for r in conn.execute(q, params).fetchall()]
    if meals:
        by_meal: dict[int, list[dict[str, object]]] = {}
        for r in conn.execute(
            """
            SELECT mi.meal_id, mi.inventory_item_id, mi.qty_per_sale, mi.note, i.item_name, i.unit, i.stock_qty, i.active
            FROM meal_ingredients mi JOIN inventory i ON i.id=mi.inventory_item_id
            ORDER BY i.item_name, mi.inventory_item_id
            """
        ).fetchall():
            d = dict(r)
            by_meal.setdefault(int(d.pop("meal_id")), []).append(d)
        for m in meals:
            m["ingredients"] = by_meal.get(int(m["id"]), [])
    return meals


def get_meal(meal_id):
    m = db.connect().execute("SELECT * FROM meals WHERE id=?", (meal_id,)).fetchone()
    if not m:
        return None
    ings = (
        db.connect()
        .execute(
            """
        SELECT mi.inventory_item_id, mi.qty_per_sale, mi.note, i.item_name, i.unit, i.stock_qty, i.active
        FROM meal_ingredients mi JOIN inventory i ON i.id=mi.inventory_item_id
        WHERE mi.meal_id=? ORDER BY i.item_name, mi.inventory_item_id
    """,
            (meal_id,),
        )
        .fetchall()
    )
    d = dict(m)
    d["ingredients"] = [dict(r) for r in ings]
    return d


def delete_meal(meal_id, password):
    _require_super_password(password)
    m = db.connect().execute("SELECT name, linked_inventory_id FROM meals WHERE id=?", (meal_id,)).fetchone()
    if not m:
        raise ValueError("Meal not found.")
    with db.transaction() as c2:
        if m["linked_inventory_id"]:
            c2.execute("DELETE FROM recipe_components WHERE menu_item_id=?", (m["linked_inventory_id"],))
            c2.execute("UPDATE inventory SET active=0 WHERE id=?", (m["linked_inventory_id"],))
        c2.execute("DELETE FROM meal_ingredients WHERE meal_id=?", (meal_id,))
        c2.execute("DELETE FROM meals WHERE id=?", (meal_id,))
    _audit("meal_delete", "meal", meal_id, m["name"])
    return True


def restock_inventory(item_id, qty, unit_cost=0.0, password=""):
    """Restock by creating a received batch (traceable: received_at now). For full control (expiry/supplier) use create/receive_inventory_batch."""
    if password == "__session__":
        if not is_session_unlocked():
            raise PermissionError("Session is locked. Unlock settings first.")
    elif not verify_password(password):
        raise PermissionError("Invalid super password.")
    if not isinstance(item_id, int) or item_id <= 0:
        raise ValueError("Invalid item ID.")
    try:
        qty = float(qty)
    except Exception:
        raise ValueError("Quantity must be positive.")
    if qty <= 0:
        raise ValueError("Quantity must be positive.")
    try:
        unit_cost = float(unit_cost or 0)
    except Exception:
        unit_cost = 0.0
    # prefer batch-tracked receive (password already verified above; forward it so
    # create_inventory_batch's own verification sees the same credential)
    batch = create_inventory_batch(
        item_id,
        qty,
        unit_cost,
        received_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        expiry_date=None,
        supplier="",
        reference="restock",
        notes="Restock",
        password=password,
    )
    _audit(
        "inventory_restock",
        "inventory",
        item_id,
        f"+{qty} @ {unit_cost} lot={batch.get('lot_code') if isinstance(batch, dict) else ''}",
    )
    return batch


def _normalize_payment_allocation(allocation_json, amount, *, allow_empty=True):
    """Validate/normalize payment allocation metadata (additive, backward-compatible).
    Accepts dict or JSON string. Empty/omitted allocations remain allowed.
    If provided, allocation is normalized to {"mode": ..., "lines": {...}, "unallocated": ...}
    with non-negative numeric values and total <= abs(amount) (small float tolerance).
    """
    if allocation_json in (None, "", {}):
        raw = {}
    elif isinstance(allocation_json, str):
        s = allocation_json.strip()
        if not s:
            raw = {}
        else:
            try:
                raw = json.loads(s)
            except Exception:
                raise ValueError("allocation_json must be valid JSON.")
    elif isinstance(allocation_json, dict):
        raw = dict(allocation_json)
    else:
        raise ValueError("allocation_json must be a JSON object/string.")

    if not raw:
        if allow_empty:
            return "{}"
        raise ValueError("Payment allocation is required.")

    # support simple category map: {"accommodation": 100, "pos": 50, ...}
    lines = {}
    mode = str(raw.get("mode") or raw.get("type") or "categories").strip() or "categories"
    source = (
        raw.get("lines")
        if isinstance(raw.get("lines"), dict)
        else {k: v for k, v in raw.items() if k not in ("mode", "type", "unallocated", "notes")}
    )
    for k, v in (source or {}).items():
        key = str(k or "").strip().lower().replace(" ", "_")
        if not key:
            continue
        try:
            val = round(float(v or 0), 2)
        except Exception:
            raise ValueError(f"Invalid allocation amount for '{k}'.")
        if val < 0:
            raise ValueError("Allocation amounts cannot be negative.")
        if val > 0:
            lines[key] = val
    total = round(sum(lines.values()), 2)
    try:
        amt = round(abs(float(amount or 0)), 2)
    except Exception:
        amt = 0.0
    if total - amt > 0.01:
        raise ValueError(f"Allocated total ({total:.2f}) exceeds payment amount ({amt:.2f}).")
    unallocated = round(max(0.0, amt - total), 2)
    # preserve explicit unallocated if provided and consistent
    if raw.get("unallocated") not in (None, ""):
        try:
            ua = round(float(raw.get("unallocated") or 0), 2)
            if ua >= 0 and abs((ua + total) - amt) <= 0.01:
                unallocated = ua
        except Exception:
            pass
    out = {"mode": mode, "lines": lines, "unallocated": unallocated}
    if raw.get("notes"):
        out["notes"] = str(raw.get("notes"))[:500]
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


# ═══════════════════════════════════════════════════════════════════════════
# PAYMENTS
# ═══════════════════════════════════════════════════════════════════════════


def _insert_payment_ledger_tx(
    conn,
    reservation_id,
    *,
    payment_amount,
    ledger_gross,
    method,
    payment_type="Payment",
    notes="",
    idempotency_key="",
    allocation_json="{}",
    reference="",
    shift_id=None,
    ledger_ref_type=None,
    ledger_entry_type="PAYMENT",
    ledger_description="",
    currency="EGP",
    staff_id="",
    staff_name="",
    amount_cents=0,
    refund_of_payment_id=None,
):
    """Insert one payment row and its ledger posting inside an existing transaction."""
    conn.execute(
        """INSERT INTO payments
        (reservation_id, amount, method, payment_type, notes, idempotency_key, allocation_json, reference, shift_id,
         currency, staff_id, staff_name, amount_cents, refund_of_payment_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            reservation_id,
            payment_amount,
            method,
            payment_type,
            notes,
            idempotency_key,
            allocation_json,
            reference,
            shift_id,
            currency,
            staff_id,
            staff_name,
            amount_cents,
            refund_of_payment_id,
        ),
    )
    pid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    ref_type = ledger_ref_type or ("PAY" if reservation_id else "WALKIN_PAY")
    _svc_attr("_post", _post)(
        conn.cursor(),
        ref_type,
        pid,
        ledger_entry_type,
        "",
        0,
        0,
        0,
        0,
        method,
        ledger_description,
        gross_override=ledger_gross,
    )
    return pid


def _payment_idempotency_replay(conn, reservation_id, idempotency_key):
    if not idempotency_key:
        return None
    existing = conn.execute(
        "SELECT id FROM payments WHERE idempotency_key=? AND COALESCE(reservation_id,0)=COALESCE(?,0) AND voided_at IS NULL LIMIT 1",
        (idempotency_key, reservation_id),
    ).fetchone()
    if existing:
        return int(existing["id"])
    return None


def _payment_shift_id(method, shift_id, auto_link_cash_shift=True):
    if shift_id in ("", 0):
        shift_id = None
    if shift_id is None and auto_link_cash_shift:
        try:
            if str(method or "").strip().lower() == "cash":
                shift = get_open_cash_shift()
                if shift:
                    shift_id = int(shift["id"])
        except Exception:
            shift_id = None
    return shift_id


def _record_payment_tx(
    conn,
    reservation_id,
    amount,
    method,
    notes="",
    payment_type="Payment",
    idempotency_key="",
    reference="",
    allocation_json: str | dict[str, object] = "{}",
    shift_id=None,
    auto_link_cash_shift=True,
    check_reservation=True,
    ledger_description=None,
    currency="EGP",
    staff_id="",
    staff_name="",
):
    """Insert payment + ledger inside an existing transaction.

    Stores amount (display), currency, staff attribution, and integer minor
    units (amount_cents) in one transaction. Enforces reservation lifecycle
    (no payment on Cancelled/No-Show/Deleted). Checked-out stays stay
    collectable: a balance left after checkout can still be settled (P2-7).

    Returns ``(payment_id, created)``.  ``created=False`` is durable payment
    idempotency replay; callers must not post side effects or audit a second time.
    """
    from ..domain.money import ZERO, to_decimal, quantize_money, to_minor_units

    amount_dec = to_decimal(amount, ZERO) or ZERO
    if amount_dec <= 0:
        raise ValueError("Payment amount must be positive.")
    amount = float(quantize_money(amount_dec))
    amount_cents = to_minor_units(amount_dec, currency)
    if reservation_id is not None and not isinstance(reservation_id, int):
        raise ValueError("Invalid reservation ID.")
    idempotency_key = (idempotency_key or "").strip()
    reference = (reference or "").strip()
    normalized_allocation = _normalize_payment_allocation(allocation_json, amount, allow_empty=True)
    shift_id = _payment_shift_id(method, shift_id, auto_link_cash_shift)
    replay_id = _payment_idempotency_replay(conn, reservation_id, idempotency_key)
    if replay_id is not None:
        return replay_id, False
    if check_reservation and reservation_id is not None:
        row = conn.execute("SELECT status FROM reservations WHERE id=?", (reservation_id,)).fetchone()
        if not row:
            raise ValueError("Reservation not found.")
        # P2-7: 'Checked Out' is intentionally allowed. Checkout may leave a
        # balance (when checkout_requires_payment is off or overridden), and
        # rejecting post-checkout payments made that balance uncollectable.
        if row["status"] in ("Cancelled", "No-Show", "Deleted"):
            raise ValueError(f"Cannot record payment on a '{row['status']}' reservation.")
    pid = _insert_payment_ledger_tx(
        conn,
        reservation_id,
        payment_amount=amount,
        ledger_gross=amount,
        method=method,
        payment_type=payment_type,
        notes=notes,
        idempotency_key=idempotency_key,
        allocation_json=normalized_allocation,
        reference=reference,
        shift_id=shift_id,
        ledger_entry_type="PAYMENT",
        currency=currency,
        staff_id=staff_id,
        staff_name=staff_name,
        amount_cents=amount_cents,
        ledger_description=ledger_description
        or (f"{payment_type} via {method}" + (f" Res #{reservation_id}" if reservation_id else " (walk-in)")),
    )
    return pid, True


def _remaining_refundable(conn, payment_id):
    """Remaining amount of a payment that active (non-voided) refunds have not consumed."""
    row = conn.execute("SELECT amount, voided_at FROM payments WHERE id=?", (int(payment_id),)).fetchone()
    if not row or row["voided_at"]:
        return 0.0
    original = float(row["amount"] or 0)
    if original <= 0:
        return 0.0
    refunded = (
        conn.execute(
            "SELECT COALESCE(SUM(-amount), 0) FROM payments WHERE refund_of_payment_id=? AND voided_at IS NULL",
            (int(payment_id),),
        ).fetchone()[0]
        or 0
    )
    return max(0.0, round(original - float(refunded), 2))


def _find_refundable_payment(conn, reservation_id, amount):
    """Newest active payment that can still cover ``amount`` (or None).

    Used to auto-link a refund to its original when the caller did not name one.
    Returns None when no single payment covers the amount; the global paid check
    in ``_record_refund_tx`` still applies then.
    """
    if reservation_id is None:
        return None
    try:
        target = float(amount or 0)
    except (TypeError, ValueError):
        return None
    rows = conn.execute(
        """SELECT id FROM payments
           WHERE reservation_id=? AND voided_at IS NULL AND amount > 0 AND payment_type <> 'Refund'
           ORDER BY id DESC""",
        (int(reservation_id),),
    ).fetchall()
    for r in rows:
        if _remaining_refundable(conn, r["id"]) + 1e-9 >= target:
            return int(r["id"])
    return None


def _refund_reservation_payments_tx(conn, reservation_id, amount, *, notes="", keep_deposits=False):
    """Refund ``amount`` across a reservation's active payments, preserving method/shift.

    Each refund is a negative payment linked to its original via
    ``refund_of_payment_id``; cash refunds attach the currently open cash shift
    (via ``_payment_shift_id``) so drawer reconciliation sees them. With
    ``keep_deposits`` deposit rows are refunded last, leaving the kept deposit
    matched to the cancellation-fee charge. Returns the created refund ids.
    """
    remaining = round(float(amount or 0), 2)
    if remaining <= 0:
        return []
    # Internal constant ordering only; values stay parameterized.
    order_sql = "CASE WHEN payment_type='Deposit' THEN 1 ELSE 0 END, id DESC" if keep_deposits else "id DESC"
    rows = conn.execute(
        "SELECT id, method, shift_id FROM payments"
        " WHERE reservation_id=? AND voided_at IS NULL AND amount > 0 AND payment_type <> 'Refund'"
        f" ORDER BY {order_sql}",  # nosec B608 - constant ORDER BY, no user input
        (reservation_id,),
    ).fetchall()
    created_ids = []
    for p in rows:
        if remaining <= 0:
            break
        take = round(min(remaining, _remaining_refundable(conn, p["id"])), 2)
        if take <= 0:
            continue
        shift_id = _payment_shift_id(p["method"], p["shift_id"], auto_link_cash_shift=True)
        refund_id, _created = _record_refund_tx(
            conn,
            reservation_id,
            take,
            p["method"],
            notes=f"{notes} (payment #{p['id']})",
            refund_of_payment_id=p["id"],
            shift_id=shift_id,
            check_paid=False,
            ledger_description=f"Refund Res #{reservation_id}",
            ledger_ref_type="PAY",
            normalize_allocation=False,
            allocation_json="{}",
        )
        created_ids.append(refund_id)
        remaining = round(remaining - take, 2)
    if remaining > 0:
        # Legacy/unlinked remainder: still make the guest whole, unlinked.
        shift_id = _payment_shift_id("Cash", None, auto_link_cash_shift=True)
        refund_id, _created = _record_refund_tx(
            conn,
            reservation_id,
            remaining,
            "Cash",
            notes=notes,
            shift_id=shift_id,
            check_paid=False,
            ledger_description=f"Refund Res #{reservation_id}",
            ledger_ref_type="PAY",
            normalize_allocation=False,
            allocation_json="{}",
        )
        created_ids.append(refund_id)
    return created_ids


def _record_refund_tx(
    conn,
    reservation_id,
    amount,
    method,
    notes="",
    idempotency_key="",
    reference="",
    allocation_json="{}",
    shift_id=None,
    check_paid=True,
    ledger_description=None,
    ledger_ref_type="PAY",
    normalize_allocation=True,
    refund_of_payment_id=None,
):
    """Insert a negative refund + REFUND ledger posting inside an existing transaction.

    ``refund_of_payment_id`` links the refund to its original payment and caps
    the refund at that payment's remaining refundable amount. Returns
    ``(payment_id, created)``; replayed idempotency keys return the original
    active payment id and ``created=False``.
    """
    amount = float(amount)
    if amount <= 0:
        raise ValueError("Refund amount must be positive.")
    idempotency_key = (idempotency_key or "").strip()
    reference = (reference or "").strip()
    if normalize_allocation:
        normalized_allocation = _normalize_payment_allocation(allocation_json, amount, allow_empty=True)
    else:
        normalized_allocation = allocation_json or "{}"
    if shift_id in ("", 0):
        shift_id = None
    if refund_of_payment_id in ("", 0):
        refund_of_payment_id = None
    replay_id = _payment_idempotency_replay(conn, reservation_id, idempotency_key)
    if replay_id is not None:
        return replay_id, False
    if refund_of_payment_id is None:
        # Link to the original when a single active payment covers the refund.
        refund_of_payment_id = _find_refundable_payment(conn, reservation_id, amount)
    if refund_of_payment_id is not None:
        refund_of_payment_id = int(refund_of_payment_id)
        orig = conn.execute(
            "SELECT id, reservation_id, amount, voided_at FROM payments WHERE id=?", (refund_of_payment_id,)
        ).fetchone()
        if not orig:
            raise ValueError("Original payment not found.")
        if orig["voided_at"]:
            raise ValueError("Cannot refund a voided payment.")
        if float(orig["amount"] or 0) <= 0:
            raise ValueError("Cannot refund a refund.")
        if (
            reservation_id is not None
            and orig["reservation_id"] is not None
            and int(orig["reservation_id"]) != int(reservation_id)
        ):
            raise ValueError("Refund does not belong to this reservation.")
        remaining = _remaining_refundable(conn, refund_of_payment_id)
        if round(amount, 2) > round(remaining + 1e-9, 2):
            raise ValueError(f"Refund exceeds remaining refundable amount ({remaining:.2f}).")
    if check_paid:
        paid = (
            conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE reservation_id=? AND voided_at IS NULL",
                (reservation_id,),
            ).fetchone()[0]
            or 0
        )
        if amount > paid:
            raise ValueError(f"Refund exceeds paid amount ({paid:.2f}).")
    pid = _insert_payment_ledger_tx(
        conn,
        reservation_id,
        payment_amount=-amount,
        ledger_gross=-amount,
        method=method,
        payment_type="Refund",
        notes=notes,
        idempotency_key=idempotency_key,
        allocation_json=normalized_allocation,
        reference=reference,
        shift_id=shift_id,
        ledger_ref_type=ledger_ref_type,
        ledger_entry_type="REFUND",
        ledger_description=ledger_description or f"Refund via {method} Res #{reservation_id}: {notes}",
        refund_of_payment_id=refund_of_payment_id,
    )
    return pid, True


def record_payment(
    reservation_id,
    amount,
    method,
    notes="",
    payment_type="Payment",
    idempotency_key="",
    reference="",
    allocation_json="{}",
    shift_id=None,
    currency="EGP",
    staff_id="",
    staff_name="",
):
    with db.transaction() as conn:
        pid, created = _record_payment_tx(
            conn,
            reservation_id,
            amount,
            method,
            notes=notes,
            payment_type=payment_type,
            idempotency_key=idempotency_key,
            reference=reference,
            allocation_json=allocation_json,
            shift_id=shift_id,
            currency=currency,
            staff_id=staff_id,
            staff_name=staff_name,
        )
    if created:
        _audit("payment_record", "payment", pid, f"{amount} via {method}")
        try:
            from .. import tenant as _tenant_mod

            _tid = _tenant_mod.get_current_tenant_id()
        except Exception:
            _tid = "local-default"
        try:
            from ..domain.money import parse_money

            cents = int(parse_money(amount or 0) * 100)
        except Exception:
            cents = 0
        try:
            from . import commission as _commission

            _commission.record_revenue_entry(_tid, "payment", pid, cents, method)
        except Exception:
            pass
    return pid


def get_payment(payment_id):
    """Return one committed payment/refund row by id, including voided rows, or ``None``.

    Read-only helper for canonical read-back verification.  ``payments`` holds both
    payments and refunds; callers inspect ``payment_type``, ``amount`` and
    ``voided_at`` on the returned row.
    """
    if payment_id is None or payment_id == "":
        return None
    try:
        pid = int(payment_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid payment ID.") from exc
    row = db.connect().execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def get_payments_for_reservation(reservation_id):
    """Return all committed payment/refund rows for one reservation, ordered by id.

    Voided rows are included; verification can distinguish active committed state
    with ``voided_at``.  Walk-in payments are not returned because they have no
    reservation id.
    """
    if reservation_id is None or reservation_id == "":
        return []
    try:
        rid = int(reservation_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid reservation ID.") from exc
    rows = db.connect().execute("SELECT * FROM payments WHERE reservation_id=? ORDER BY id", (rid,)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


def get_recent_payments(limit=50):
    """Return recent committed payments/refunds, newest first, including voided rows."""
    if limit is None or limit == "":
        limit = 50
    try:
        n = int(limit)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("limit must be an integer.") from exc
    if n <= 0:
        return []
    rows = db.connect().execute("SELECT * FROM payments ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


def _summarize_payment_allocations(reservation_id):
    """Best-effort aggregate of explicit allocation metadata for active payments/refunds."""
    out = {"by_category": {}, "allocated_total": 0.0, "unallocated_total": 0.0, "payments_with_allocation": 0}
    try:
        rows = (
            db.connect()
            .execute(
                "SELECT amount, allocation_json, voided_at FROM payments WHERE reservation_id=? AND voided_at IS NULL",
                (int(reservation_id),),
            )
            .fetchall()
        )
        for r in rows:
            raw = (r["allocation_json"] or "").strip() if "allocation_json" in r.keys() else ""
            if not raw or raw in ("{}", "null", "None"):
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            lines = obj.get("lines") if isinstance(obj.get("lines"), dict) else {}
            if not lines and not obj.get("unallocated"):
                # legacy/simple map?
                lines = {k: v for k, v in obj.items() if k not in ("mode", "type", "unallocated", "notes")}
            if not lines and not obj.get("unallocated"):
                continue
            out["payments_with_allocation"] += 1
            for k, v in (lines or {}).items():
                try:
                    val = round(float(v or 0), 2)
                except Exception:
                    continue
                if val <= 0:
                    continue
                out["by_category"][k] = round(float(out["by_category"].get(k, 0.0)) + val, 2)
                out["allocated_total"] = round(out["allocated_total"] + val, 2)
            try:
                ua = round(float(obj.get("unallocated") or 0), 2)
                if ua > 0:
                    out["unallocated_total"] = round(out["unallocated_total"] + ua, 2)
            except Exception:
                pass
    except Exception:
        return out
    return out


def get_reservation_payment_summary(reservation_id):
    rid = int(reservation_id)
    conn = db.connect()
    rows = conn.execute(
        """SELECT id, reservation_id, amount, method, payment_type, notes, reference, idempotency_key, allocation_json, voided_at, at, refund_of_payment_id
           FROM payments WHERE reservation_id=? ORDER BY id DESC""",
        (rid,),
    ).fetchall()
    pays = [dict(r) for r in rows]
    bd = get_balance_breakdown(rid) or {}
    total_paid = sum(float(p.get("amount") or 0) for p in pays if not p.get("voided_at"))
    try:
        alloc_summary = _summarize_payment_allocations(rid)
    except Exception:
        alloc_summary = {
            "by_category": {},
            "allocated_total": 0.0,
            "unallocated_total": 0.0,
            "payments_with_allocation": 0,
        }
    return {
        "reservation_id": rid,
        "payments": pays,
        "count": len(pays),
        "total_paid_active": round(total_paid, 2),
        "allocation_summary": alloc_summary,
        "balance": bd,
    }


def record_refund(
    reservation_id,
    amount,
    method,
    notes,
    password,
    idempotency_key="",
    reference="",
    allocation_json="{}",
    shift_id=None,
    refund_of_payment_id=None,
):
    _require_super_password(password)
    if amount <= 0:
        raise ValueError("Refund amount must be positive.")
    shift_id = _payment_shift_id(method, shift_id, auto_link_cash_shift=True)
    with db.transaction() as conn:
        pid, created = _record_refund_tx(
            conn,
            reservation_id,
            amount,
            method,
            notes=notes,
            idempotency_key=idempotency_key,
            reference=reference,
            allocation_json=allocation_json,
            shift_id=shift_id,
            check_paid=True,
            ledger_ref_type="PAY",
            refund_of_payment_id=refund_of_payment_id,
        )
    if created:
        _audit("refund", "payment", pid, f"{amount} via {method}" + (f" shift={shift_id}" if shift_id else ""))
    return pid


def _void_payment_tx(conn, payment_id):
    """Reverse and mark a payment/refund void inside an existing transaction.

    Returns ``(payment_id, row, changed)``.  Replaying an already-voided
    payment is a no-op and does not emit duplicate reversal postings.
    """
    pid = int(payment_id)
    row = conn.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
    if not row:
        raise ValueError("Payment not found.")
    if row["voided_at"]:
        return pid, row, False
    cur = conn.cursor()
    is_refund = (str(row["payment_type"] or "").strip().lower() == "refund") or (float(row["amount"] or 0) < 0)
    if is_refund:
        _reverse(cur, "PAY", pid, entry_type_filter=("REFUND",))
    else:
        ref_type = "WALKIN_PAY" if row["reservation_id"] is None else "PAY"
        _reverse(cur, ref_type, pid, entry_type_filter=("PAYMENT",))
    conn.execute("UPDATE payments SET voided_at=datetime('now','localtime') WHERE id=?", (pid,))
    return pid, row, True


def void_payment(payment_id, password=None):
    """Void/correct a payment or refund record (reverses ledger impact)."""
    _require_super_password(password)
    pid = int(payment_id)
    with db.transaction() as conn:
        pid, row, changed = _void_payment_tx(conn, pid)
    if not changed:
        return pid
    _audit(
        "payment_void", "payment", pid, f"type={row['payment_type']} amount={row['amount']} res={row['reservation_id']}"
    )
    return pid


# ═══════════════════════════════════════════════════════════════════════════
# EXPENSES
# ═══════════════════════════════════════════════════════════════════════════


def get_expense_categories():
    return db.connect().execute("SELECT id, category_name FROM expense_categories ORDER BY category_name").fetchall()


def _record_operational_expense_tx(conn, cat_id, param, amount, tax_amount=0.0, notes="", method="Cash"):
    """Insert an operational expense + EXPENSE ledger posting in an existing transaction."""
    cur = conn.cursor()
    conn.execute(
        """INSERT INTO operational_expenses
        (category_id, parameter_name, net_amount, vat_amount, method, notes)
        VALUES (?, ?, ?, ?, ?, ?)""",
        (cat_id, param, amount, tax_amount, method, notes),
    )
    eid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    _svc_attr("_post", _post)(
        cur,
        "EXP",
        eid,
        "EXPENSE",
        "Operating",
        amount,
        0,
        tax_amount,
        0,
        method,
        f"Expense: {param} - {notes}",
        gross_override=-(amount + tax_amount),
    )
    return eid


def record_operational_expense(cat_id, param, amount, tax_amount=0.0, notes="", method="Cash"):
    if amount <= 0:
        raise ValueError("Amount must be positive.")
    if tax_amount < 0:
        raise ValueError("VAT cannot be negative.")
    if not isinstance(cat_id, int):
        raise ValueError("Invalid category.")
    with db.transaction() as conn:
        eid = _record_operational_expense_tx(conn, cat_id, param, amount, tax_amount, notes, method)
    _audit("expense_add", "expense", eid, f"{param} {amount}")


def _void_expense_tx(conn, expense_id):
    """Reverse and mark an operational expense void inside an existing transaction."""
    eid = int(expense_id)
    row = conn.execute("SELECT * FROM operational_expenses WHERE id=? AND voided_at IS NULL", (eid,)).fetchone()
    if not row:
        raise ValueError("Expense not found or already voided.")
    cur = conn.cursor()
    _reverse(cur, "EXP", eid, entry_type_filter=("EXPENSE",))
    conn.execute("UPDATE operational_expenses SET voided_at=datetime('now','localtime') WHERE id=?", (eid,))
    return eid, row


def void_expense(expense_id, password):
    _require_super_password(password)
    eid = int(expense_id)
    with db.transaction() as conn:
        eid, _row = _void_expense_tx(conn, eid)
    _audit("expense_void", "expense", eid, "")


def get_recent_expenses(limit=50):
    return (
        db.connect()
        .execute(
            """
        SELECT e.id, e.at, c.category_name, e.parameter_name, e.net_amount, e.vat_amount, e.method, e.notes
        FROM operational_expenses e JOIN expense_categories c ON e.category_id = c.id
        WHERE e.voided_at IS NULL ORDER BY e.id DESC LIMIT ?
    """,
            (limit,),
        )
        .fetchall()
    )


# ═══════════════════════════════════════════════════════════════════════════
# ACTIVITIES / TRIPS (bookable guest experiences) — ordered like POS, posted to reservation folio/invoice
# ═══════════════════════════════════════════════════════════════════════════


def list_activities(active_only=False):
    q = "SELECT * FROM activities"
    params = ()
    if active_only:
        q += " WHERE active=1"
    q += " ORDER BY name COLLATE NOCASE, id"
    return [dict(r) for r in db.connect().execute(q, params).fetchall()]


def get_activity(activity_id):
    r = db.connect().execute("SELECT * FROM activities WHERE id=?", (int(activity_id),)).fetchone()
    return dict(r) if r else None


def create_activity(name, description="", category="Trip", unit_price=0.0, active=1):
    if not name or not str(name).strip():
        raise ValueError("Activity name is required.")
    try:
        price = float(unit_price or 0)
    except Exception:
        raise ValueError("Price must be a number.")
    if price < 0:
        raise ValueError("Price cannot be negative.")
    with db.transaction() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO activities (name, description, category, unit_price, active)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    str(name).strip(),
                    (description or "").strip(),
                    (category or "Trip").strip() or "Trip",
                    price,
                    1 if active else 0,
                ),
            )
            aid = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("An activity with this name already exists.")
            raise
    _audit("activity_create", "activity", aid, name)
    return aid


def update_activity(activity_id, name, description="", category="Trip", unit_price=0.0, active=1, password=None):
    if password is not None and password != "" and not verify_password(password):
        raise PermissionError("Invalid super password.")
    if not name or not str(name).strip():
        raise ValueError("Activity name is required.")
    try:
        price = _round_money(float(unit_price or 0))
    except Exception:
        raise ValueError("Price must be a number.")
    if price < 0:
        raise ValueError("Price cannot be negative.")
    aid = int(activity_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT id FROM activities WHERE id=?", (aid,)).fetchone()
        if not row:
            raise ValueError("Activity not found.")
        try:
            conn.execute(
                """UPDATE activities SET name=?, description=?, category=?, unit_price=?, active=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (
                    str(name).strip(),
                    (description or "").strip(),
                    (category or "Trip").strip() or "Trip",
                    price,
                    1 if active else 0,
                    aid,
                ),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("An activity with this name already exists.")
            raise
    _audit("activity_update", "activity", aid, name)
    return True


def set_activity_active(activity_id, active):
    aid = int(activity_id)
    with db.transaction() as conn:
        row = conn.execute("SELECT id FROM activities WHERE id=?", (aid,)).fetchone()
        if not row:
            raise ValueError("Activity not found.")
        conn.execute(
            "UPDATE activities SET active=?, updated_at=datetime('now','localtime') WHERE id=?",
            (1 if active else 0, aid),
        )
    _audit("activity_toggle", "activity", aid, f"active={1 if active else 0}")
    return True


def book_activity(reservation_id, activity_id, quantity=1, scheduled_at=None, notes: object = ""):
    """Book/order a registered activity/trip for a reservation.
    Creates a POS charge (like POS) linked to the activity so it is added to the reservation folio, balance, and invoice."""
    act = db.connect().execute("SELECT * FROM activities WHERE id=? AND active=1", (int(activity_id),)).fetchone()
    if not act:
        raise ValueError("Activity/trip not found or inactive.")
    try:
        qty = int(quantity or 1)
    except Exception:
        qty = 1
    if qty <= 0:
        raise ValueError("Quantity must be a positive integer.")
    desc = act["name"]
    if scheduled_at:
        desc = f"{desc} ({scheduled_at})"
    if notes:
        n = str(notes).strip()
        if n:
            desc = f"{desc} - {n[:80]}"
    res = add_pos_item(
        int(reservation_id),
        desc,
        qty,
        _round_money(float(act["unit_price"] or 0)),
        inv_id=None,
        activity_id=int(activity_id),
    )
    pos_id = res.get("pos_id") if isinstance(res, dict) else res
    pos_ids = res.get("pos_ids") if isinstance(res, dict) else [pos_id]
    _audit("activity_book", "activity_booking", pos_id, f"res={reservation_id} activity={activity_id} qty={qty}")
    return {
        "pos_id": pos_id,
        "pos_ids": pos_ids or [],
        "reservation_id": int(reservation_id),
        "activity_id": int(activity_id),
        "quantity": qty,
        "unit_price": _round_money(float(act["unit_price"] or 0)),
    }


def list_activity_bookings(activity_id=None, reservation_id=None, guest_id=None, limit=500):
    """List booked activities/trips (POS lines linked to activities) with reservation/guest context."""
    where = ["p.voided_at IS NULL", "p.activity_id IS NOT NULL"]
    params = []
    if activity_id is not None:
        where.append("p.activity_id=?")
        params.append(int(activity_id))
    if reservation_id is not None:
        where.append("p.reservation_id=?")
        params.append(int(reservation_id))
    if guest_id is not None:
        where.append("r.guest_id=?")
        params.append(int(guest_id))
    q = f"""
        SELECT p.id AS pos_id, p.reservation_id, p.activity_id, p.item_description, p.quantity, p.unit_price, p.tax_amount, p.created_at,
               a.name AS activity_name, a.category AS activity_category,
               r.guest_id, r.guest_name, r.check_in_date, r.check_out_date, r.status AS reservation_status,
               rm.room_number
        FROM pos_tabs p
        JOIN activities a ON a.id = p.activity_id
        LEFT JOIN reservations r ON r.id = p.reservation_id
        LEFT JOIN rooms rm ON rm.id = r.room_id
        WHERE {" AND ".join(where)}
        ORDER BY p.created_at DESC, p.id DESC
        LIMIT ?
    """
    params.append(int(limit or 500))
    return [dict(r) for r in db.connect().execute(q, params).fetchall()]


def get_activity_stats(activity_id=None):
    """Per-activity (or overall) booking/order statistics grounded in real POS/activity bookings."""
    params = []
    filt = "WHERE p.voided_at IS NULL AND p.activity_id IS NOT NULL"
    if activity_id is not None:
        filt += " AND p.activity_id=?"
        params.append(int(activity_id))
    _activity_stats_sql = (  # nosec B608
        "SELECT p.activity_id, a.name AS activity_name, a.category, a.unit_price, a.active, "
        "COUNT(*) AS bookings, COALESCE(SUM(p.quantity),0) AS total_qty, "
        "COALESCE(SUM(p.quantity*p.unit_price + p.tax_amount),0) AS gross_revenue, "
        "MIN(p.created_at) AS first_booked, MAX(p.created_at) AS last_booked "
        "FROM pos_tabs p JOIN activities a ON a.id=p.activity_id "
        f"{filt} GROUP BY p.activity_id ORDER BY gross_revenue DESC, total_qty DESC"
    )
    rows = db.connect().execute(_activity_stats_sql, params).fetchall()
    stats = [dict(r) for r in rows]
    # include registered activities with zero bookings when listing all
    if activity_id is None:
        seen = {s["activity_id"] for s in stats}
        for a in (
            db.connect()
            .execute("SELECT id, name, category, unit_price, active FROM activities ORDER BY name")
            .fetchall()
        ):
            if a["id"] not in seen:
                stats.append(
                    {
                        "activity_id": a["id"],
                        "activity_name": a["name"],
                        "category": a["category"],
                        "unit_price": a["unit_price"],
                        "active": a["active"],
                        "bookings": 0,
                        "total_qty": 0,
                        "gross_revenue": 0.0,
                        "first_booked": None,
                        "last_booked": None,
                    }
                )
    return stats


# ═══════════════════════════════════════════════════════════════════════════
# BALANCE & FOLIO
# ═══════════════════════════════════════════════════════════════════════════


def _reservation_balance_query(conn, rid):
    """One shared query result for reservation charges and paid totals."""
    components = _reservation_charge_components(conn, rid)
    pay_row = conn.execute(
        """SELECT COALESCE(SUM(amount), 0) AS total_paid,
                  COALESCE(SUM(CASE WHEN payment_type='Deposit' THEN amount ELSE 0 END), 0) AS deposits,
                  COALESCE(SUM(CASE WHEN payment_type='Refund' THEN amount ELSE 0 END), 0) AS refunds
           FROM payments WHERE reservation_id=? AND voided_at IS NULL""",
        (rid,),
    ).fetchone()
    paid = (pay_row["total_paid"] if pay_row else 0) or 0
    deposits = (pay_row["deposits"] if pay_row else 0) or 0
    refunds = (pay_row["refunds"] if pay_row else 0) or 0
    total_charges = _reservation_charge_net(conn, rid)
    return {
        "components": components,
        "total_charges": total_charges,
        "total_paid": paid,
        "deposits": deposits,
        "refunds": refunds,
    }


def calculate_guest_balance(rid):
    conn = db.connect()
    r = conn.execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
    if not r or r["status"] in ("Cancelled", "No-Show", "Deleted"):
        return 0.0
    balance = _reservation_balance_query(conn, rid)
    from ..domain.money import money_sub

    return float(money_sub(balance["total_charges"], balance["total_paid"]))


def get_balance_breakdown(rid):
    from ..domain.money import money_sub as _money_sub

    conn = db.connect()
    r = conn.execute("SELECT status FROM reservations WHERE id=?", (rid,)).fetchone()
    if not r:
        return None
    if r["status"] in ("Cancelled", "No-Show", "Deleted"):
        return {
            "total_charges": 0,
            "total_paid": 0,
            "balance_due": 0,
            "nights": 0,
            "accommodation_net": 0,
            "accommodation_tax": 0,
            "accommodation_gross": 0,
            "pos_net": 0,
            "pos_tax": 0,
            "pos_gross": 0,
            "services_net": 0,
            "services_tax": 0,
            "services_gross": 0,
            "discounts_net": 0,
            "discounts_tax": 0,
            "discounts_gross": 0,
        }
    balance = _reservation_balance_query(conn, rid)
    comp = balance["components"]
    paid = balance["total_paid"]
    total_charges = balance["total_charges"]
    alloc_summary = {}
    try:
        alloc_summary = _summarize_payment_allocations(rid)
    except Exception:
        alloc_summary = {
            "by_category": {},
            "allocated_total": 0.0,
            "unallocated_total": 0.0,
            "payments_with_allocation": 0,
        }
    return {
        "total_charges": round(total_charges, 2),
        "total_paid": round(paid, 2),
        "deposits": round(balance["deposits"], 2),
        "refunds": round(balance["refunds"], 2),
        "net_paid": round(paid, 2),
        "balance_due": float(_money_sub(total_charges, paid)),
        "accommodation_net": comp["accommodation_net"],
        "accommodation_tax": comp["accommodation_tax"],
        "accommodation_gross": comp["accommodation_gross"],
        "pos_net": comp["pos_net"],
        "pos_tax": comp["pos_tax"],
        "pos_gross": comp["pos_gross"],
        "services_net": comp.get("services_net", 0),
        "services_tax": comp.get("services_tax", 0),
        "services_gross": comp.get("services_gross", 0),
        "discounts_net": comp.get("discounts_net", 0),
        "discounts_tax": comp.get("discounts_tax", 0),
        "discounts_gross": comp.get("discounts_gross", 0),
        "allocation_summary": alloc_summary,
    }


# ═══════════════════════════════════════════════════════════════════════════
# LEDGER SUMMARY
# ═══════════════════════════════════════════════════════════════════════════


def get_general_ledger_summary(start=None, end=None):
    """Ledger totals, optionally limited to ``[start, end]`` (inclusive dates).

    Without a range this is the all-time summary (unchanged). With a range every
    ledger aggregate is date-filtered, and the A/R balance only counts
    reservations whose stay overlaps the range, so a period-labelled summary
    never mixes in all-time figures (P2-17).
    """
    conn = db.connect()
    charge_types = _net_types(("CHARGE",))
    exp_types = _net_types(("EXPENSE",))
    cogs_types = _net_types(("COGS",))
    cph = ",".join("?" * len(charge_types))
    eph = ",".join("?" * len(exp_types))
    gph = ",".join("?" * len(cogs_types))
    date_sql = ""
    date_params: tuple = ()
    if start and end:
        date_sql = " AND date(at) BETWEEN date(?) AND date(?)"
        date_params = (start, end)

    revenue = (
        conn.execute(
            f"SELECT COALESCE(SUM(net + service), 0) FROM general_ledger WHERE entry_type IN ({cph}){date_sql}",  # nosec B608
            (*charge_types, *date_params),
        ).fetchone()[0]
        or 0
    )
    expenses = (
        conn.execute(
            f"SELECT COALESCE(SUM(net), 0) FROM general_ledger WHERE entry_type IN ({eph}){date_sql}",  # nosec B608
            (*exp_types, *date_params),
        ).fetchone()[0]
        or 0
    )
    cogs = (
        conn.execute(
            f"SELECT COALESCE(SUM(net), 0) FROM general_ledger WHERE entry_type IN ({gph}){date_sql}",  # nosec B608
            (*cogs_types, *date_params),
        ).fetchone()[0]
        or 0
    )

    cash_types = _net_types(("PAYMENT", "REFUND", "EXPENSE", "ASSET_IN"))
    csh = ",".join("?" * len(cash_types))
    _cash_in_sql = f"SELECT COALESCE(SUM(CASE WHEN gross > 0 THEN gross ELSE 0 END), 0) FROM general_ledger WHERE entry_type IN ({csh}){date_sql}"  # nosec B608
    cash_in = conn.execute(_cash_in_sql, (*cash_types, *date_params)).fetchone()[0] or 0
    _cash_out_sql = f"SELECT COALESCE(SUM(CASE WHEN gross < 0 THEN -gross ELSE 0 END), 0) FROM general_ledger WHERE entry_type IN ({csh}){date_sql}"  # nosec B608
    cash_out = conn.execute(_cash_out_sql, (*cash_types, *date_params)).fetchone()[0] or 0

    ar = 0.0
    _ar_sql = "SELECT id FROM reservations WHERE status IN ('Reserved','Checked In','Checked Out')"
    _ar_params: tuple = ()
    if start and end:
        _ar_sql += " AND check_in_date <= ? AND check_out_date >= ?"
        _ar_params = (end, start)
    for row in conn.execute(_ar_sql, _ar_params).fetchall():
        bal = calculate_guest_balance(row["id"])
        if bal > 0:
            ar += bal

    return {
        "billed_revenue": round(revenue, 2),
        "expenses": round(expenses + cogs, 2),
        "net_profit": round(revenue - expenses - cogs, 2),
        "cash_in": round(cash_in, 2),
        "cash_out": round(cash_out, 2),
        "net_cash": round(cash_in - cash_out, 2),
        "ar_balance": round(ar, 2),
    }


def get_recent_ledger(limit=100):
    return (
        db.connect()
        .execute(
            """
        SELECT id, at, ref_type, ref_id, entry_type, category, gross, vat, description
        FROM general_ledger ORDER BY id DESC LIMIT ?
    """,
            (limit,),
        )
        .fetchall()
    )


def verify_app_attribution():
    row = db.connect().execute("SELECT value, hash_signature FROM app_metadata WHERE key='gift_attribution'").fetchone()
    if not row:
        return False, "Attribution record missing."
    stored_value = row["value"] or ""
    stored_hash = row["hash_signature"] or ""
    expected_hash = gift_hash_for(stored_value)
    if stored_hash != expected_hash:
        return False, "Attribution tampered."
    # Accept legacy signature for existing installs, or any correctly signed attribution
    # (display name is user-configurable; integrity is guaranteed by hash/signature).
    return True, stored_value


# ═══════════════════════════════════════════════════════════════════════════
# INVOICES
# ═══════════════════════════════════════════════════════════════════════════


def generate_invoice_text(reservation_id, currency=CURRENCY):
    from . import billing_docs

    conn = db.connect()
    r = conn.execute(
        """
        SELECT r.*, rm.room_number, rm.room_type FROM reservations r
        JOIN rooms rm ON r.room_id = rm.id WHERE r.id=?
    """,
        (reservation_id,),
    ).fetchone()
    if not r:
        raise ValueError("Reservation not found.")
    try:
        nights = _nights(r["check_in_date"], r["check_out_date"])
    except ValueError:
        # Legacy/corrupt stored dates: keep the invoice renderable, as before.
        nights = 1
    types = _net_types(("CHARGE",))
    ph = ",".join("?" * len(types))  # nosec B608
    _accom_sql = f"SELECT COALESCE(SUM(net),0) AS net, COALESCE(SUM(service),0) AS service, COALESCE(SUM(vat),0) AS vat, COALESCE(SUM(city_tax),0) AS city_tax, COALESCE(SUM(gross),0) AS gross FROM general_ledger WHERE ref_type='RES' AND ref_id=? AND entry_type IN ({ph})"  # nosec B608
    accom_row = conn.execute(_accom_sql, (reservation_id, *types)).fetchone()
    _folio_pos_sql = (  # nosec B608
        f"SELECT p.id, p.item_description, p.quantity, p.unit_price, p.tax_amount, p.lot_code, p.batch_id, "
        f"b.expiry_date AS batch_expiry_date, b.received_at AS batch_received_at, "
        f"(SELECT COALESCE(SUM(gross),0) FROM general_ledger WHERE ref_type='POS' AND ref_id=p.id AND entry_type IN ({ph})) AS gross "
        f"FROM pos_tabs p LEFT JOIN inventory_batches b ON b.id = p.batch_id "
        f"WHERE p.reservation_id=? AND p.voided_at IS NULL ORDER BY p.id"
    )
    pos_items = [dict(x) for x in conn.execute(_folio_pos_sql, (*types, reservation_id)).fetchall()]
    services = [
        dict(x)
        for x in conn.execute(
            """
        SELECT id, service_id, description, quantity, unit_price, tax_amount, gross_amount, status, notes, posted_at
        FROM reservation_services
        WHERE reservation_id=? AND voided_at IS NULL AND status='posted'
        ORDER BY id
    """,
            (reservation_id,),
        ).fetchall()
    ]
    discounts = [
        dict(x)
        for x in conn.execute(
            """
        SELECT id, voucher_id, description, discount_type, value, amount, status, notes, applied_at
        FROM reservation_discounts
        WHERE reservation_id=? AND voided_at IS NULL AND status='applied'
        ORDER BY id
    """,
            (reservation_id,),
        ).fetchall()
    ]
    payments = [
        dict(x)
        for x in conn.execute(
            """
        SELECT amount, method, payment_type, notes, at FROM payments
        WHERE reservation_id=? AND voided_at IS NULL ORDER BY id
    """,
            (reservation_id,),
        ).fetchall()
    ]
    accom = {
        "net": _round_money(accom_row["net"] or 0),
        "service": _round_money(accom_row["service"] or 0),
        "vat": _round_money(accom_row["vat"] or 0),
        "city_tax": _round_money(accom_row["city_tax"] or 0),
        "gross": _round_money(accom_row["gross"] or 0),
    }
    cfg = get_tax_config()
    display_name = get_setting("property_name", "") or get_app_display_name()
    return billing_docs.build_invoice_text(
        dict(r),
        nights,
        accom,
        pos_items,
        payments,
        currency=currency,
        usd_to_egp=float(cfg.get("usd_to_egp") or 1.0),
        display_name=display_name,
        address=get_setting("property_address", ""),
        phone=get_setting("property_phone", ""),
        footer_text=get_setting("invoice_footer_text", "Thank you for staying with us!"),
        traceability_text_fn=_traceability_text,
        services=services,
        discounts=discounts,
    )


def save_invoice_file(text, reservation_id, currency):
    from . import billing_docs

    return billing_docs.save_invoice_file(text, reservation_id, currency)


def generate_walkin_receipt_text(receipt_items, total_gross, method, payment_id=None, when=None):
    """Receipt text for an atomic walk-in sale (many items on same receipt). Includes batch traceability when available."""
    from . import billing_docs

    return billing_docs.build_walkin_receipt_text(
        receipt_items,
        total_gross,
        method,
        payment_id=payment_id,
        when=when,
        display_name=get_app_display_name() or "SPMS",
        traceability_text_fn=_traceability_text,
    )


def save_walkin_receipt_file(text, payment_id):
    """Save walk-in receipt with distinct naming (avoids reservation invoice_Res00000 ambiguity)."""
    from . import billing_docs

    return billing_docs.save_walkin_receipt_file(text, payment_id)


# ═══════════════════════════════════════════════════════════════════════════
# PRINTING
# ═══════════════════════════════════════════════════════════════════════════


def list_printers():
    r = {"queues": [], "default": "", "source": "none"}
    try:
        if platform.system() == "Windows":
            ps = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Printer | Select-Object -ExpandProperty Name"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if ps.returncode == 0:
                r["queues"] = [l.strip() for l in ps.stdout.splitlines() if l.strip()]
                r["source"] = "winspool"
            return r
        res = subprocess.run(["lpstat", "-v"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if "device for" in line and ":" in line:
                    q = line.split("device for", 1)[1].split(":", 1)[0].strip()
                    if q:
                        r["queues"].append(q)
            r["source"] = "cups"
            rd = subprocess.run(["lpstat", "-d"], capture_output=True, text=True, timeout=5)
            if rd.returncode == 0 and "system default destination:" in rd.stdout:
                r["default"] = rd.stdout.split(":", 1)[1].strip()
    except Exception:
        pass
    return r


def _print_raw_socket(host, port, filepath):
    p = _validate_print_filepath(filepath)
    size = p.stat().st_size
    # defense-in-depth (validate_print_filepath already caps, but keep local guard)
    if size > 5 * 1024 * 1024:
        raise ValueError("Refusing to send oversized print payload (>5MB).")
    with open(p, "rb") as f:
        data = f.read()
    if not data:
        return
    # normalize line endings for raw text printers; keep payload as-is otherwise
    if b"\x1b" not in data and b"\x1d" not in data and b"^XA" not in data:
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect((str(host), int(port)))
        s.sendall(data)


_PrintTarget = tuple[Literal[""], None] | tuple[Literal["cups", "win"], str] | tuple[Literal["raw"], tuple[str, int]]


def _validate_print_target(target: str) -> _PrintTarget:
    t = (target or "").strip()
    if not t:
        return "", None
    if len(t) > 200:
        raise ValueError("Printer target is too long.")
    _sanitize_command_arg(t, "printer target")
    if t.startswith("cups:"):
        name = t[5:].strip()
        if not name or len(name) > 128 or not re.fullmatch(r"[A-Za-z0-9._@\-]+", name):
            raise ValueError("Invalid CUPS printer name.")
        return "cups", name
    if t.startswith("win:"):
        name = t[4:].strip()
        if not name or len(name) > 128 or not re.fullmatch(r"[A-Za-z0-9 ._()#\-]+", name):
            raise ValueError("Invalid Windows printer name.")
        return "win", name
    if t.startswith("raw:"):
        spec = t[4:].strip()
        if ":" not in spec:
            raise ValueError("Raw printer target must be raw:host:port")
        host, port_s = spec.rsplit(":", 1)
        host = host.strip().strip("[]")
        # conservative hostname/IP charset; block whitespace/control and obvious injection chars
        if not host or len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9.\-:]+", host):
            raise ValueError("Invalid raw printer host.")
        try:
            port = int(port_s)
        except Exception:
            raise ValueError("Invalid raw printer port.")
        if port < 1 or port > 65535:
            raise ValueError("Invalid raw printer port.")
        return "raw", (host, port)
    raise ValueError(f"Unsupported printer target: {t}")


def _validate_print_filepath(filepath):
    raw = str(filepath or "")
    if "\x00" in raw or not raw.strip() or raw.startswith("~"):
        raise ValueError("Invalid file path.")
    try:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        candidate = candidate.resolve(strict=True)
    except Exception:
        raise FileNotFoundError("File not found.")
    # Confine to approved roots and reconstruct path from trusted root.
    safe_candidate = None
    for root in _allowed_print_roots():
        try:
            rel = candidate.relative_to(root)
            rp = (root / rel).resolve()
            if rp == candidate and rp.is_file():
                safe_candidate = rp
                break
        except Exception:
            continue
    if safe_candidate is None:
        raise ValueError("Refusing to print files outside approved data/export/invoice directories.")
    try:
        size = safe_candidate.stat().st_size
    except Exception:
        size = 0
    if size > 5 * 1024 * 1024:
        raise ValueError("Refusing to print oversized file (>5MB).")
    return safe_candidate


class _StartFile(Protocol):
    def __call__(self, file: str, operation: str, arguments: str = ..., /) -> None: ...


def print_to_printer(filepath, printer=None):
    target = printer if printer is not None else get_setting("default_printer", "")
    try:
        p = _validate_print_filepath(filepath)
        print_target = _validate_print_target(str(target or ""))
        path_s = _sanitize_command_arg(str(p), "print file path")
        if print_target[0] == "":
            if platform.system() == "Windows":
                # Uses OS-registered handler; path is confined and sanitized above.
                cast(_StartFile, getattr(os, "startfile"))(
                    path_s, "print"
                )  # codeql[py/path-injection] confined and sanitized print path
            else:
                r = subprocess.run(["lp", path_s], capture_output=True, text=True, timeout=15, check=False)
                if r.returncode != 0:
                    err = ((r.stderr or r.stdout or "").strip()) or "unknown printer error"
                    return False, f"Print failed: {paths.redact_sensitive(err, 300)}"
            return True, f"Sent to default printer: {p.name}"
        if print_target[0] == "cups":
            r = subprocess.run(
                ["lp", "-d", print_target[1], path_s], capture_output=True, text=True, timeout=15, check=False
            )
            if r.returncode == 0:
                return True, f"Sent to CUPS printer {print_target[1]}"
            err = ((r.stderr or r.stdout or "").strip()) or "CUPS error"
            return False, f"CUPS error: {paths.redact_sensitive(err, 300)}"
        if print_target[0] == "win":
            cast(_StartFile, getattr(os, "startfile"))(
                path_s, "printto", print_target[1]
            )  # codeql[py/path-injection] confined and sanitized print path
            return True, f"Sent to Windows printer {print_target[1]}"
        if print_target[0] == "raw":
            host, port = print_target[1]
            _svc_attr("_print_raw_socket", _print_raw_socket)(host, port, str(p))
            return True, f"Sent to raw printer {host}:{port}"
        return False, f"Unsupported target: {paths.redact_sensitive(target, 120)}"
    except subprocess.TimeoutExpired:
        return False, "Print timed out. File was saved to approved exports/invoices directory."
    except FileNotFoundError as e:
        return False, paths.redact_sensitive(str(e), 300)
    except ValueError as e:
        return False, paths.redact_sensitive(str(e), 300)
    except Exception as e:
        return False, f"Print error: {paths.redact_sensitive(e, 300)}"


def test_print(printer=None):
    _exports_dir().mkdir(exist_ok=True)
    path = _exports_dir() / "printer_test.txt"
    display_name = get_app_display_name().upper()
    path.write_text(f"{display_name} PRINTER TEST\n{datetime.now()}\n", encoding="utf-8")
    return _svc_attr("print_to_printer", print_to_printer)(str(path), printer)


# ═══════════════════════════════════════════════════════════════════════════
# FRONT DESK / OCCUPANCY
# ═══════════════════════════════════════════════════════════════════════════


def get_front_desk_summary():
    today = datetime.now().strftime(DATE_FMT)
    conn = db.connect()
    total = conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
    occ = conn.execute(
        """SELECT COUNT(*) FROM reservations WHERE status IN ('Reserved','Checked In')
                          AND check_in_date <= ? AND check_out_date > ?""",
        (today, today),
    ).fetchone()[0]
    clean = conn.execute("SELECT COUNT(*) FROM rooms WHERE housekeeping_status='Clean'").fetchone()[0]
    dirty = conn.execute("SELECT COUNT(*) FROM rooms WHERE housekeeping_status='Dirty'").fetchone()[0]
    maint = conn.execute("SELECT COUNT(*) FROM rooms WHERE housekeeping_status='Maintenance'").fetchone()[0]
    arr = conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE check_in_date=? AND status IN ('Reserved','Checked In')", (today,)
    ).fetchone()[0]
    dep = conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE check_out_date=? AND status IN ('Reserved','Checked In')", (today,)
    ).fetchone()[0]
    in_house = conn.execute(
        """SELECT COUNT(*) FROM reservations WHERE status='Checked In'
                               AND check_in_date <= ? AND check_out_date >= ?""",
        (today, today),
    ).fetchone()[0]
    return {
        "occupancy_pct": round((occ / total * 100) if total else 0, 1),
        "occupied": occ,
        "total": total,
        "clean": clean,
        "dirty": dirty,
        "maint": maint,
        "arrivals_today": arr,
        "departures_today": dep,
        "in_house": in_house,
    }


def get_dashboard_day_snapshot(today=None):
    """Return dashboard day lists (arrivals, departures, in-house) using app DATE_FMT/today semantics.

    Single implementation: delegates to ``reports_metrics.arrivals_in_house_departures``
    (which preserves this function's legacy ordering and in-house semantics).
    """
    from .reports_metrics import arrivals_in_house_departures

    day = str(today or datetime.now().strftime(DATE_FMT))
    snap = arrivals_in_house_departures(day)
    return {
        "date": snap["date"],
        "arrivals": snap["arrivals"],
        "departures": snap["departures"],
        "in_house": snap["in_house"],
    }


def _front_desk_row(res_row, day, bucket):
    """Build an additive front-desk ops row with room/HK/balance/exception flags."""
    d = dict(res_row) if not isinstance(res_row, dict) else dict(res_row)
    rid = d.get("id")
    room_id = d.get("room_id")
    try:
        room = get_room(room_id) if room_id else None
    except Exception:
        room = None
    if room:
        d["room_number"] = room.get("room_number")
        d["room_type"] = room.get("room_type")
        d["housekeeping_status"] = room.get("housekeeping_status")
    else:
        d.setdefault("room_number", d.get("room_number"))
        d.setdefault("housekeeping_status", None)
    try:
        bal = calculate_guest_balance(rid) if rid else 0.0
    except Exception:
        bal = 0.0
    try:
        bal = round(float(bal or 0), 2)
    except Exception:
        bal = 0.0
    d["balance_due"] = bal
    status = (d.get("status") or "").strip()
    hk = (d.get("housekeeping_status") or "").strip()
    exceptions = []
    if bal > 0.005:
        d["unpaid"] = True
        exceptions.append(f"Unpaid balance {bal:.2f}")
    else:
        d["unpaid"] = False
    if hk == "Dirty":
        d["room_dirty"] = True
        exceptions.append("Room dirty")
    elif hk == "Maintenance":
        d["room_maintenance"] = True
        exceptions.append("Room maintenance")
    if bucket == "arrivals" and status == "Reserved":
        d["not_checked_in"] = True
        exceptions.append("Not checked in")
    if bucket == "departures" and status == "Checked In":
        d["not_checked_out"] = True
        exceptions.append("Not checked out")
    d["exceptions"] = exceptions
    # compatibility aliases for existing templates/UI consumers
    if d.get("check_in_date") and not d.get("check_in"):
        d["check_in"] = d.get("check_in_date")
    if d.get("check_out_date") and not d.get("check_out"):
        d["check_out"] = d.get("check_out_date")
    return d


def get_front_desk_arrivals(day=None, limit=200):
    """Arrivals for a business day with room/HK/balance/exception fields (read-only)."""
    day = str(day or datetime.now().strftime(DATE_FMT))
    rows = (
        db.connect()
        .execute(
            """SELECT r.id, r.guest_id, r.guest_name, r.room_id, r.check_in_date, r.check_out_date, r.status,
                  rm.room_number, rm.room_type, rm.housekeeping_status
           FROM reservations r
           LEFT JOIN rooms rm ON rm.id = r.room_id
           WHERE r.check_in_date=? AND r.status IN ('Reserved','Checked In')
           ORDER BY rm.room_number, r.id""",
            (day,),
        )
        .fetchall()
    )
    return [_front_desk_row(r, day, "arrivals") for r in rows[: max(1, int(limit or 200))]]


def get_front_desk_in_house(day=None, limit=200):
    """In-house/stayover reservations for a business day with room/HK/balance/exception fields."""
    day = str(day or datetime.now().strftime(DATE_FMT))
    rows = (
        db.connect()
        .execute(
            """SELECT r.id, r.guest_id, r.guest_name, r.room_id, r.check_in_date, r.check_out_date, r.status,
                  rm.room_number, rm.room_type, rm.housekeeping_status
           FROM reservations r
           LEFT JOIN rooms rm ON rm.id = r.room_id
           WHERE r.status='Checked In' AND r.check_in_date <= ? AND r.check_out_date > ?
           ORDER BY rm.room_number, r.id""",
            (day, day),
        )
        .fetchall()
    )
    out = []
    for r in rows[: max(1, int(limit or 200))]:
        row = _front_desk_row(r, day, "in_house")
        row["stayover"] = (row.get("check_out_date") or row.get("check_out")) != day
        out.append(row)
    return out


def get_front_desk_departures(day=None, limit=200):
    """Departures for a business day with room/HK/balance/exception fields (read-only)."""
    day = str(day or datetime.now().strftime(DATE_FMT))
    rows = (
        db.connect()
        .execute(
            """SELECT r.id, r.guest_id, r.guest_name, r.room_id, r.check_in_date, r.check_out_date, r.status,
                  rm.room_number, rm.room_type, rm.housekeeping_status
           FROM reservations r
           LEFT JOIN rooms rm ON rm.id = r.room_id
           WHERE r.check_out_date=? AND r.status IN ('Reserved','Checked In','Checked Out')
           ORDER BY rm.room_number, r.id""",
            (day,),
        )
        .fetchall()
    )
    return [_front_desk_row(r, day, "departures") for r in rows[: max(1, int(limit or 200))]]


def get_front_desk_ops(day=None):
    """Canonical front-desk operations snapshot for a day (arrivals/in-house/departures + exceptions)."""
    day = str(day or datetime.now().strftime(DATE_FMT))
    arrivals = get_front_desk_arrivals(day)
    in_house = get_front_desk_in_house(day)
    departures = get_front_desk_departures(day)
    summary = get_front_desk_summary() if day == datetime.now().strftime(DATE_FMT) else None
    exceptions = [r for r in (arrivals + in_house + departures) if r.get("exceptions")]
    seen = set()
    uniq_ex = []
    for r in exceptions:
        rid = r.get("id")
        if rid in seen:
            continue
        seen.add(rid)
        uniq_ex.append(r)
    return {
        "date": day,
        "arrivals": arrivals,
        "in_house": in_house,
        "departures": departures,
        "summary": summary,
        "counts": {
            "arrivals": len(arrivals),
            "in_house": len(in_house),
            "departures": len(departures),
            "exceptions": len(uniq_ex),
            "unpaid": sum(1 for r in uniq_ex if r.get("unpaid")),
            "dirty_rooms": sum(1 for r in uniq_ex if r.get("room_dirty") or r.get("room_maintenance")),
            "not_checked_in": sum(1 for r in arrivals if r.get("not_checked_in")),
            "not_checked_out": sum(1 for r in departures if r.get("not_checked_out")),
        },
        "exceptions": uniq_ex,
    }


def get_rooms_available_between(ci, co):
    """Rooms free for [ci,co) considering reservations, active room blocks (OOO/OOS) and housekeeping OOO."""
    _hk_filter = (
        "AND lower(trim(COALESCE(r.housekeeping_status, ''))) NOT IN ('out of order', 'out of service')"
    )
    try:
        return (
            db.connect()
            .execute(
                f"""SELECT r.id, r.room_number, r.room_type, r.base_price, r.housekeeping_status
               FROM rooms r
               WHERE r.id NOT IN (
                   SELECT room_id FROM reservations
                   WHERE status IN ('Reserved','Checked In')
                     AND NOT (check_out_date <= ? OR check_in_date >= ?)
               )
               AND r.id NOT IN (
                   SELECT room_id FROM room_blocks
                   WHERE status='active'
                     AND NOT (end_date <= ? OR start_date >= ?)
               )
               {_hk_filter}
               ORDER BY r.room_number""",  # nosec B608 - constant filter, values parameterized
                (ci, co, ci, co),
            )
            .fetchall()
        )
    except Exception:
        # fallback: preserve reservation-based availability if blocks query unavailable
        return (
            db.connect()
            .execute(
                f"""SELECT r.id, r.room_number, r.room_type, r.base_price, r.housekeeping_status
               FROM rooms r WHERE r.id NOT IN (
                   SELECT room_id FROM reservations WHERE status IN ('Reserved','Checked In')
                   AND NOT (check_out_date <= ? OR check_in_date >= ?)
               ) {_hk_filter} ORDER BY r.room_number""",  # nosec B608 - constant filter, values parameterized
                (ci, co),
            )
            .fetchall()
        )


def get_upcoming_reservations_for_room(room_id):
    today = datetime.now().strftime(DATE_FMT)
    return (
        db.connect()
        .execute(
            """SELECT id, guest_name, check_in_date, check_out_date, status, agreed_nightly_rate
        FROM reservations WHERE room_id=? AND check_in_date >= ?
        AND status IN ('Reserved','Checked In') ORDER BY check_in_date""",
            (room_id, today),
        )
        .fetchall()
    )


def get_occupancy_for_window(start, end):
    """Occupancy/ADR/RevPAR for [start, end].

    Single implementation: delegates to ``reports_metrics.occupancy_adr_revpar``
    and maps its result back to this function's legacy key names/rounding so
    callers (report_occupancy, datasets, assistant tools) keep identical output.

    Only difference: an inverted range (start > end) now yields an all-zero
    result (the canonical helper's contract) instead of a nonsensical
    one-room-night denominator.
    """
    from .reports_metrics import occupancy_adr_revpar

    m = occupancy_adr_revpar(start, end)
    trn = int(m.get("available_room_nights") or 0)
    occupied = int(m.get("occupied_room_nights") or 0)
    rev = float(m.get("room_revenue") or 0.0)
    return {
        "pct": round((occupied / trn * 100) if trn else 0, 1),
        "occupied": occupied,
        "total_room_nights": trn,
        "adr": round((rev / occupied) if occupied else 0, 2),
        "revpar": round((rev / trn) if trn else 0, 2),
    }


# ═══════════════════════════════════════════════════════════════════════════
# CHART DATA
# ═══════════════════════════════════════════════════════════════════════════


def get_daily_revenue_expense_series(start, end):
    conn = db.connect()
    charge_types = _net_types(("CHARGE",))
    cost_types = _net_types(("EXPENSE", "COGS"))
    cph = ",".join("?" * len(charge_types))
    xph = ",".join("?" * len(cost_types))
    _rev_sql = f"SELECT date(at), SUM(net + service) FROM general_ledger WHERE entry_type IN ({cph}) AND date(at) BETWEEN date(?) AND date(?) GROUP BY date(at)"  # nosec B608
    rev = {r[0]: r[1] for r in conn.execute(_rev_sql, (*charge_types, start, end)).fetchall()}
    _exp_sql = f"SELECT date(at), SUM(net) FROM general_ledger WHERE entry_type IN ({xph}) AND date(at) BETWEEN date(?) AND date(?) GROUP BY date(at)"  # nosec B608
    exp = {r[0]: r[1] for r in conn.execute(_exp_sql, (*cost_types, start, end)).fetchall()}
    d1 = datetime.strptime(start, DATE_FMT)
    d2 = datetime.strptime(end, DATE_FMT)
    out = []
    cur = d1
    while cur <= d2:
        k = cur.strftime(DATE_FMT)
        out.append((k, round(rev.get(k, 0) or 0, 2), round(exp.get(k, 0) or 0, 2)))
        cur += timedelta(days=1)
    return out


def get_daily_profit_series(start, end):
    return [(d, r - e) for d, r, e in get_daily_revenue_expense_series(start, end)]


def get_payment_method_dict(start, end):
    types = _net_types(("PAYMENT", "REFUND"))
    ph = ",".join("?" * len(types))
    _pay_method_sql = f"SELECT method, SUM(gross) FROM general_ledger WHERE entry_type IN ({ph}) AND date(at) BETWEEN date(?) AND date(?) AND method IS NOT NULL AND method <> '' GROUP BY method"  # nosec B608
    return {
        r[0]: round(r[1] or 0, 2)
        for r in db.connect().execute(_pay_method_sql, (*types, start, end)).fetchall()
        if r[0]
    }


def get_daily_occupancy_series(start, end):
    d1 = datetime.strptime(start, DATE_FMT)
    d2 = datetime.strptime(end, DATE_FMT)
    total_rooms = db.connect().execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
    out = []
    cur = d1
    while cur <= d2:
        day = cur.strftime(DATE_FMT)
        occ = (
            db.connect()
            .execute(
                """SELECT COUNT(*) FROM reservations
            WHERE status IN ('Reserved','Checked In','Checked Out')
            AND check_in_date <= ? AND check_out_date > ?""",
                (day, day),
            )
            .fetchone()[0]
        )
        out.append((day, round((occ / total_rooms * 100) if total_rooms else 0, 1)))
        cur += timedelta(days=1)
    return out


def get_occupancy_heatmap_data(start, end):
    d1 = datetime.strptime(start, DATE_FMT)
    d2 = datetime.strptime(end, DATE_FMT)
    dates = []
    cur = d1
    while cur <= d2:
        dates.append(cur.strftime(DATE_FMT))
        cur += timedelta(days=1)
    rooms = db.connect().execute("SELECT id, room_number FROM rooms ORDER BY room_number").fetchall()
    res = (
        db.connect()
        .execute(
            """SELECT room_id, check_in_date, check_out_date FROM reservations
        WHERE status IN ('Reserved','Checked In','Checked Out')
        AND NOT (check_out_date <= ? OR check_in_date >= ?)""",
            (start, end),
        )
        .fetchall()
    )
    matrix = []
    for room in rooms:
        row = []
        for day in dates:
            occ = any(room["id"] == r["room_id"] and r["check_in_date"] <= day < r["check_out_date"] for r in res)
            row.append(1 if occ else 0)
        matrix.append(row)
    return {"rooms": [r["room_number"] for r in rooms], "dates": dates, "matrix": matrix}


# ═══════════════════════════════════════════════════════════════════════════
# REPORTS
# ═══════════════════════════════════════════════════════════════════════════


def _range_where(start, end, col="at"):
    return f"date({col}) BETWEEN date(?) AND date(?)", [start, end]


def report_pl_statement(start, end):
    conn = db.connect()
    where, params = _range_where(start, end)
    charge_types = _net_types(("CHARGE",))
    cogs_types = _net_types(("COGS",))
    exp_types = _net_types(("EXPENSE",))
    cph = ",".join("?" * len(charge_types))
    gph = ",".join("?" * len(cogs_types))
    eph = ",".join("?" * len(exp_types))

    _rev_cat_sql = f"SELECT category, SUM(net) AS net, SUM(service) AS svc FROM general_ledger WHERE {where} AND entry_type IN ({cph}) GROUP BY category"  # nosec B608
    rev = conn.execute(_rev_cat_sql, (*params, *charge_types)).fetchall()
    cogs = (
        conn.execute(
            f"SELECT COALESCE(SUM(net), 0) FROM general_ledger WHERE {where} AND entry_type IN ({gph})",  # nosec B608
            (*params, *cogs_types),
        ).fetchone()[0]
        or 0
    )
    _exp_cat_sql = f"SELECT category, SUM(net) AS net FROM general_ledger WHERE {where} AND entry_type IN ({eph}) GROUP BY category"  # nosec B608
    exp = conn.execute(_exp_cat_sql, (*params, *exp_types)).fetchall()

    total_rev = sum((r["net"] or 0) + (r["svc"] or 0) for r in rev)
    total_exp = sum((r["net"] or 0) for r in exp)
    gross_profit = total_rev - cogs
    net = gross_profit - total_exp
    lines = [f"P&L   {start} to {end}", "All amounts in EGP", "=" * 60, "REVENUE"]
    for r in rev:
        lines.append(f"  {(r['category'] or 'Other'):<32} {(r['net'] or 0) + (r['svc'] or 0):>15,.2f}")
    lines += [
        f"  {'TOTAL REVENUE':<32} {total_rev:>15,.2f}",
        "",
        "COGS",
        f"  {'COGS':<32} {cogs:>15,.2f}",
        "",
        f"  {'GROSS PROFIT':<32} {gross_profit:>15,.2f}",
        "",
        "EXPENSES",
    ]
    for r in exp:
        lines.append(f"  {(r['category'] or 'Other'):<32} {(r['net'] or 0):>15,.2f}")
    lines += [f"  {'TOTAL EXPENSES':<32} {total_exp:>15,.2f}", "=" * 60, f"  {'NET PROFIT':<32} {net:>15,.2f}"]
    return "\n".join(lines)


def report_cash_flow(start, end):
    conn = db.connect()
    where, params = _range_where(start, end)
    cash_types = _net_types(("PAYMENT", "REFUND", "EXPENSE", "ASSET_IN"))
    csh = ",".join("?" * len(cash_types))
    _cin_sql = f"SELECT COALESCE(SUM(CASE WHEN gross > 0 THEN gross ELSE 0 END), 0) FROM general_ledger WHERE {where} AND entry_type IN ({csh})"  # nosec B608
    cin = conn.execute(_cin_sql, (*params, *cash_types)).fetchone()[0] or 0
    _cout_sql = f"SELECT COALESCE(SUM(CASE WHEN gross < 0 THEN -gross ELSE 0 END), 0) FROM general_ledger WHERE {where} AND entry_type IN ({csh})"  # nosec B608
    cout = conn.execute(_cout_sql, (*params, *cash_types)).fetchone()[0] or 0
    return "\n".join(
        [
            f"CASH FLOW   {start} to {end}",
            "=" * 60,
            f"  Cash In:   {cin:>15,.2f}",
            f"  Cash Out:  {cout:>15,.2f}",
            f"  NET CASH:  {cin - cout:>15,.2f}",
        ]
    )


def report_payment_methods(start, end):
    d = get_payment_method_dict(start, end)
    lines = [f"PAYMENT METHODS   {start} to {end}", "=" * 60]
    total = 0
    for k, v in d.items():
        lines.append(f"  {k:<32} {v:>15,.2f}")
        total += v
    lines += ["-" * 60, f"  {'TOTAL':<32} {total:>15,.2f}"]
    return "\n".join(lines)


def report_vat(start, end):
    conn = db.connect()
    where, params = _range_where(start, end)
    out_types = _net_types(("CHARGE",))
    in_types = _net_types(("EXPENSE", "ASSET_IN"))
    oph = ",".join("?" * len(out_types))
    iph = ",".join("?" * len(in_types))
    out_vat = (
        conn.execute(
            f"SELECT COALESCE(SUM(vat), 0) FROM general_ledger WHERE {where} AND entry_type IN ({oph})",  # nosec B608
            (*params, *out_types),
        ).fetchone()[0]
        or 0
    )
    in_vat = (
        conn.execute(
            f"SELECT COALESCE(SUM(vat), 0) FROM general_ledger WHERE {where} AND entry_type IN ({iph})",  # nosec B608
            (*params, *in_types),
        ).fetchone()[0]
        or 0
    )
    return "\n".join(
        [
            f"VAT REPORT   {start} to {end}",
            "=" * 60,
            f"  Output VAT (collected):   {out_vat:>15,.2f}",
            f"  Input VAT (paid):         {in_vat:>15,.2f}",
            f"  NET VAT PAYABLE:          {out_vat - in_vat:>15,.2f}",
        ]
    )


def report_occupancy(start, end):
    r = get_occupancy_for_window(start, end)
    return "\n".join(
        [
            f"OCCUPANCY   {start} to {end}",
            "=" * 60,
            f"  Total room-nights:      {r['total_room_nights']}",
            f"  Occupied room-nights:   {r['occupied']}",
            f"  Occupancy %:            {r['pct']}%",
            f"  ADR:                    {r['adr']:,.2f} EGP",
            f"  RevPAR:                 {r['revpar']:,.2f} EGP",
        ]
    )


def report_daily_ops(date):
    try:
        ops = get_front_desk_ops(date)
        arr = ops.get("arrivals", [])
        dep = ops.get("departures", [])
        inh = ops.get("in_house", [])
        counts = ops.get("counts", {})
        lines = [f"DAILY OPS   {date}", "=" * 60, f"ARRIVALS ({len(arr)}):"]
        for r in arr:
            room = f"  Room {r.get('room_number')}" if r.get("room_number") else ""
            ex = f"  [{' | '.join(r.get('exceptions') or [])}]" if r.get("exceptions") else ""
            lines.append(f"  #{r.get('id')}  {r.get('guest_name', '')}{room}{ex}")
        lines += ["", f"DEPARTURES ({len(dep)}):"]
        for r in dep:
            room = f"  Room {r.get('room_number')}" if r.get("room_number") else ""
            ex = f"  [{' | '.join(r.get('exceptions') or [])}]" if r.get("exceptions") else ""
            lines.append(f"  #{r.get('id')}  {r.get('guest_name', '')}{room}{ex}")
        lines += ["", f"IN HOUSE ({len(inh)}):"]
        for r in inh:
            room = f"  Room {r.get('room_number')}" if r.get("room_number") else ""
            ex = f"  [{' | '.join(r.get('exceptions') or [])}]" if r.get("exceptions") else ""
            lines.append(
                f"  #{r.get('id')}  {r.get('guest_name', '')}  ({r.get('check_in_date')} -> {r.get('check_out_date')}){room}{ex}"
            )
        lines += ["", "EXCEPTIONS SUMMARY"]
        lines.append(
            f"  Exceptions: {counts.get('exceptions', 0)}  Unpaid: {counts.get('unpaid', 0)}  Dirty/Maint: {counts.get('dirty_rooms', 0)}  Not checked in: {counts.get('not_checked_in', 0)}  Not checked out: {counts.get('not_checked_out', 0)}"
        )
        return "\n".join(lines)
    except Exception:
        arr = (
            db.connect()
            .execute(
                "SELECT id, guest_name FROM reservations WHERE check_in_date=? AND status IN ('Reserved','Checked In')",
                (date,),
            )
            .fetchall()
        )
        dep = (
            db.connect()
            .execute(
                "SELECT id, guest_name FROM reservations WHERE check_out_date=? AND status IN ('Reserved','Checked In')",
                (date,),
            )
            .fetchall()
        )
        inh = (
            db.connect()
            .execute(
                """SELECT id, guest_name, check_in_date, check_out_date FROM reservations
            WHERE status='Checked In' AND check_in_date <= ? AND check_out_date >= ?""",
                (date, date),
            )
            .fetchall()
        )
        lines = [f"DAILY OPS   {date}", "=" * 60, f"ARRIVALS ({len(arr)}):"]
        for r in arr:
            lines.append(f"  #{r['id']}  {r['guest_name']}")
        lines += ["", f"DEPARTURES ({len(dep)}):"]
        for r in dep:
            lines.append(f"  #{r['id']}  {r['guest_name']}")
        lines += ["", f"IN HOUSE ({len(inh)}):"]
        for r in inh:
            lines.append(f"  #{r['id']}  {r['guest_name']}  ({r['check_in_date']} -> {r['check_out_date']})")
        return "\n".join(lines)


def report_housekeeping_ops():
    conn = db.connect()
    lines = ["HOUSEKEEPING OPS SUMMARY", f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", "=" * 40]
    try:
        rows = conn.execute(
            "SELECT housekeeping_status, COUNT(*) AS n FROM rooms GROUP BY housekeeping_status"
        ).fetchall()
        lines.append("Rooms by status:")
        for r in rows:
            lines.append(f"  - {r['housekeeping_status']}: {r['n']}")
    except Exception:
        lines.append("Rooms by status: unavailable")
    try:
        trows = conn.execute("SELECT status, COUNT(*) AS n FROM housekeeping_tasks GROUP BY status").fetchall()
        lines.append("\nTasks by status:")
        for r in trows:
            lines.append(f"  - {r['status']}: {r['n']}")
        try:
            overdue = conn.execute(
                """SELECT COUNT(*) FROM housekeeping_tasks
                   WHERE status IN ('pending','in_progress') AND due_at IS NOT NULL AND due_at != '' AND datetime(due_at) < datetime('now','localtime')"""
            ).fetchone()[0]
            lines.append(f"Overdue open tasks (by due_at): {int(overdue or 0)}")
        except Exception:
            pass
        open_tasks = conn.execute(
            """SELECT ht.id, ht.status, ht.task_type, ht.priority, ht.assignee, ht.due_at, rm.room_number, ht.reservation_id
               FROM housekeeping_tasks ht LEFT JOIN rooms rm ON rm.id=ht.room_id
               WHERE ht.status IN ('pending','in_progress')
               ORDER BY CASE ht.priority WHEN 'urgent' THEN 1 WHEN 'high' THEN 2 WHEN 'normal' THEN 3 ELSE 4 END,
                        CASE WHEN ht.due_at IS NULL OR ht.due_at='' THEN 1 ELSE 0 END, ht.due_at, ht.id DESC
               LIMIT 30"""
        ).fetchall()
        lines.append(f"\nOpen tasks (up to 30): {len(open_tasks)}")
        for t in open_tasks:
            extra = []
            if t["assignee"]:
                extra.append(f"assignee={t['assignee']}")
            if t["reservation_id"]:
                extra.append(f"res=#{t['reservation_id']}")
            suffix = ("  " + ", ".join(extra)) if extra else ""
            lines.append(
                f"  - #{t['id']} Rm {t['room_number'] or '-'} [{t['status']}] {t['task_type']} pri={t['priority']} due={t['due_at'] or '-'}{suffix}"
            )
    except Exception:
        lines.append("\nTasks: unavailable")
    try:
        try:
            blocks = list_room_blocks(status="active")
        except Exception:
            rows = conn.execute(
                "SELECT rb.*, rm.room_number FROM room_blocks rb LEFT JOIN rooms rm ON rm.id=rb.room_id WHERE rb.status='active' ORDER BY rb.start_date, rb.id"
            ).fetchall()
            blocks = [dict(r) for r in rows]
        lines.append(f"\nActive room blocks (OOO/OOS): {len(blocks)}")
        for b in blocks[:30]:
            lines.append(
                f"  - #{b.get('id')} Rm {b.get('room_number') or b.get('room_id')} [{b.get('block_type')}] {b.get('start_date')}->{b.get('end_date')} {b.get('reason') or ''}"
            )
    except Exception:
        lines.append("\nRoom blocks: unavailable")
    return "\n".join(lines)


def report_reservation_groups():
    groups = list_reservation_groups(status="") or []
    lines = ["RESERVATION GROUPS SUMMARY", f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", "=" * 40]
    if not groups:
        lines.append("No reservation groups found.")
        return "\n".join(lines)
    total_charges = sum(float((g.get("totals") or {}).get("total_charges") or 0) for g in groups)
    total_paid = sum(float((g.get("totals") or {}).get("total_paid") or 0) for g in groups)
    total_due = sum(float((g.get("totals") or {}).get("balance_due") or 0) for g in groups)
    lines.append(
        f"Groups: {len(groups)} | Charges: {total_charges:.2f} | Paid: {total_paid:.2f} | Balance: {total_due:.2f}"
    )
    lines.append("")
    for g in groups:
        t = g.get("totals") or {}
        contact = " / ".join([x for x in [g.get("contact_name"), g.get("contact_phone"), g.get("contact_email")] if x])
        lines.append(
            f"#{g.get('id')} {g.get('name')} [{g.get('status')}] ({g.get('group_type')}) members={g.get('member_count', 0)}"
        )
        if contact:
            lines.append(f"  Contact: {contact}")
        lines.append(
            f"  Charges: {float(t.get('total_charges') or 0):.2f} | Paid: {float(t.get('total_paid') or 0):.2f} | Balance: {float(t.get('balance_due') or 0):.2f}"
        )
        for m in g.get("members") or []:
            lines.append(
                f"  - Res #{m.get('reservation_id')} {m.get('guest_name', '')} Rm {m.get('room_number') or '-'} [{m.get('reservation_status')}] {m.get('check_in_date')}->{m.get('check_out_date')} Bal {float(m.get('balance_due') or 0):.2f}"
            )
        lines.append("")
    return "\n".join(lines).rstrip()


def report_packages_summary():
    pkgs = list_packages(active_only=False) or []
    lines = ["PACKAGES / BUNDLES SUMMARY", f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", "=" * 40]
    if not pkgs:
        lines.append("No packages found.")
        return "\n".join(lines)
    # usage/allocation stats (best-effort)
    usage = {}
    try:
        conn = db.connect()
        rows = conn.execute(
            """SELECT package_id, status,
                      COUNT(*) AS n,
                      COALESCE(SUM(total_gross),0) AS gross,
                      COALESCE(SUM(total_net),0) AS net,
                      COALESCE(SUM(total_tax),0) AS tax
               FROM reservation_packages GROUP BY package_id, status"""
        ).fetchall()
        for r in rows:
            u = usage.setdefault(
                int(r["package_id"]),
                {
                    "applied_n": 0,
                    "voided_n": 0,
                    "applied_gross": 0.0,
                    "applied_net": 0.0,
                    "applied_tax": 0.0,
                    "voided_gross": 0.0,
                },
            )
            st = (r["status"] or "").lower()
            n = int(r["n"] or 0)
            gross = float(r["gross"] or 0)
            net = float(r["net"] or 0)
            tax = float(r["tax"] or 0)
            if st == "voided":
                u["voided_n"] += n
                u["voided_gross"] += gross
            else:
                u["applied_n"] += n
                u["applied_gross"] += gross
                u["applied_net"] += net
                u["applied_tax"] += tax
    except Exception:
        usage = {}
    lines.append(f"Defined packages: {len(pkgs)}")
    lines.append("")
    for p in pkgs:
        u = usage.get(int(p.get("id") or 0), {})
        lines.append(
            f"#{p.get('id')} {p.get('name')} [{'active' if p.get('active') else 'inactive'}] items={len(p.get('items') or [])} est={float(p.get('estimated_total') or 0):.2f}"
        )
        if u:
            lines.append(
                f"  Applied: {u.get('applied_n', 0)} (gross {u.get('applied_gross', 0.0):.2f}, net {u.get('applied_net', 0.0):.2f}, tax {u.get('applied_tax', 0.0):.2f}) | Voided: {u.get('voided_n', 0)}"
            )
        if p.get("description"):
            lines.append(f"  {p.get('description')}")
        for it in p.get("items") or []:
            price = it.get("unit_price") if it.get("unit_price") is not None else it.get("service_unit_price")
            lines.append(f"  - {it.get('description')} x{it.get('quantity')} @ {float(price or 0):.2f}")
        lines.append("")
    return "\n".join(lines).rstrip()


def report_cash_shifts_summary(limit=50):
    shifts = list_cash_shifts(limit=limit) or []
    lines = ["CASH SHIFTS SUMMARY", f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", "=" * 40]
    if not shifts:
        lines.append("No cash shifts found.")
        return "\n".join(lines)
    for s in shifts:
        try:
            rec = get_cash_shift_reconciliation(s["id"])
        except Exception:
            rec = dict(s)
            rec["linked_net"] = 0.0
            rec["reconciled_expected_cash"] = rec.get("expected_cash") or 0.0
        lines.append(
            f"#{s.get('id')} {s.get('name') or ''} [{s.get('status')}] opened={s.get('opened_at')} closed={s.get('closed_at') or '-'}"
        )
        lines.append(
            f"  Float: {float(s.get('opening_float') or 0):.2f} | Movements+linked expected: {float(rec.get('reconciled_expected_cash') or 0):.2f} | Counted: {('%.2f' % s.get('counted_cash')) if s.get('counted_cash') is not None else '-'} | Variance: {('%.2f' % s.get('variance')) if s.get('variance') is not None else '-'}"
        )
        lines.append(
            f"  Linked cash payments net: {float(rec.get('linked_net') or 0):.2f} (in {float(rec.get('linked_cash_in') or 0):.2f}, out {float(rec.get('linked_cash_out') or 0):.2f})"
        )
        lines.append("")
    return "\n".join(lines).rstrip()


def report_night_audit_summary(limit=30):
    runs = list_night_audit_runs(limit=limit) or []
    lines = ["NIGHT AUDIT RUNS (ADVISORY)", f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", "=" * 40]
    if not runs:
        lines.append("No night audit runs found.")
        return "\n".join(lines)
    for r in runs:
        lines.append(
            f"#{r.get('id')} {r.get('business_date')} [{r.get('status')}] completed={r.get('completed_at') or r.get('started_at')}"
        )
        summ = r.get("summary_json") or "{}"
        exc = r.get("exceptions_json") or "[]"
        try:
            summ_obj = json.loads(summ) if isinstance(summ, str) else (summ or {})
        except Exception:
            summ_obj = {}
        try:
            exc_obj = json.loads(exc) if isinstance(exc, str) else (exc or [])
        except Exception:
            exc_obj = []
        checks = summ_obj.get("checks") or {}
        fdc = summ_obj.get("front_desk_counts") or {}
        lines.append(
            f"  Exceptions: {len(exc_obj) if isinstance(exc_obj, list) else (summ_obj.get('exception_count') or 0)} | Arrivals {fdc.get('arrivals', 0)} In-house {fdc.get('in_house', 0)} Departures {fdc.get('departures', 0)} Unpaid {fdc.get('unpaid', 0)}"
        )
        if checks:
            hk = checks.get("housekeeping_status") or {}
            if hk:
                lines.append(f"  HK rooms: {', '.join([f'{k}={v}' for k, v in hk.items()])}")
            if checks.get("open_cash_shift"):
                lines.append(f"  Open cash shift: #{(checks.get('open_cash_shift') or {}).get('id')} (warning)")
            if checks.get("active_room_blocks"):
                lines.append(f"  Active room blocks: {checks.get('active_room_blocks')}")
            if checks.get("housekeeping_tasks"):
                ht = checks.get("housekeeping_tasks") or {}
                lines.append(f"  HK tasks: {', '.join([f'{k}={v}' for k, v in ht.items()])}")
        if isinstance(exc_obj, list) and exc_obj:
            for e in exc_obj[:8]:
                if isinstance(e, dict):
                    detail = (
                        e.get("detail")
                        or e.get("guest_name")
                        or str({k: v for k, v in e.items() if k in ("reservation_id", "room_number", "balance_due")})
                    )
                    lines.append(f"   - [{e.get('type', '')}] {detail}")
            if len(exc_obj) > 8:
                lines.append(f"   - ... and {len(exc_obj) - 8} more")
        if r.get("notes"):
            lines.append(f"  Notes: {r.get('notes')}")
        lines.append("")
    return "\n".join(lines).rstrip()


def report_front_desk_summary(date=None):
    """Canonical front-desk summary for a business day (additive, read-only)."""
    ops = get_front_desk_ops(date or datetime.now().strftime(DATE_FMT))
    day = ops.get("date")
    counts = ops.get("counts", {})
    lines = [
        f"FRONT DESK SUMMARY   {day}",
        "=" * 60,
        f"Arrivals: {counts.get('arrivals', 0)}",
        f"In-house: {counts.get('in_house', 0)}",
        f"Departures: {counts.get('departures', 0)}",
        f"Exceptions: {counts.get('exceptions', 0)}",
        f"  Unpaid balances: {counts.get('unpaid', 0)}",
        f"  Dirty/Maintenance rooms: {counts.get('dirty_rooms', 0)}",
        f"  Due to arrive (not checked in): {counts.get('not_checked_in', 0)}",
        f"  Due to depart (not checked out): {counts.get('not_checked_out', 0)}",
    ]
    ex = ops.get("exceptions") or []
    if ex:
        lines += ["", "EXCEPTIONS:"]
        for r in ex[:50]:
            room = f" room {r.get('room_number')}" if r.get("room_number") else ""
            lines.append(f"  #{r.get('id')} {r.get('guest_name', '')}{room} - {', '.join(r.get('exceptions') or [])}")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════
# BACKUP
# ═══════════════════════════════════════════════════════════════════════════


def backup_now():
    """Create a safety backup of the current tenant's database.

    In strict mode (SPMS_TENANT_STRICT=1), requires a resolved non-default
    tenant; refuses to back up the default property's DB for a hosted tenant.
    """
    from .. import tenant as _tenant
    from ..db import TenantResolutionError

    tenant_id = _tenant.get_current_tenant_id()
    # Raises TenantResolutionError in strict mode when no tenant resolves.
    db.effective_db_path()
    if _tenant._truthy_env("SPMS_TENANT_STRICT") and tenant_id == _tenant.DEFAULT_TENANT_ID:
        raise TenantResolutionError(
            "Refusing to back up the default database for a hosted tenant; "
            "resolve a specific tenant first."
        )
    _exports_dir().mkdir(exist_ok=True)
    src = db.connect()
    dst_path = _exports_dir() / f"backup_{tenant_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    import sqlite3 as _s

    dst = _s.connect(str(dst_path))
    with dst:
        src.backup(dst)
    dst.close()
    try:
        from app_core import storage as _storage

        _storage.mirror_local_file_to_storage(dst_path, tenant_prefix=True)
    except Exception:
        pass
    _audit("backup", "db", tenant_id, str(dst_path))
    return str(dst_path)


# ═══════════════════════════════════════════════════════════════════════════
# INTEGRITY / HEALTH (Phase 0.4, read-only)
# ═══════════════════════════════════════════════════════════════════════════


def list_walkin_pos(limit=200):
    """Non-voided walk-in POS lines (reservation_id IS NULL), for management/void flows."""
    return (
        db.connect()
        .execute(
            """
        SELECT p.id, p.created_at, p.item_description, p.quantity, p.unit_price, p.tax_amount,
               p.inventory_item_id, p.voided_at, p.batch_id, p.lot_code, p.cost_at_sale
        FROM pos_tabs p
        WHERE p.reservation_id IS NULL
        ORDER BY p.id DESC LIMIT ?
    """,
            (int(limit or 200),),
        )
        .fetchall()
    )


def list_walkin_payments(limit=100):
    """Walk-in payments (reservation_id IS NULL)."""
    return (
        db.connect()
        .execute(
            """
        SELECT id, at, amount, method, payment_type, notes, voided_at
        FROM payments
        WHERE reservation_id IS NULL
        ORDER BY id DESC LIMIT ?
    """,
            (int(limit or 100),),
        )
        .fetchall()
    )


def _integrity_append_issue(issues, typ, detail):
    issues.append({"type": typ, "detail": detail})


def _integrity_check_ledger_refs(conn, issues, warnings):
    try:
        rows = conn.execute(
            "SELECT DISTINCT l.ref_id FROM general_ledger l WHERE l.ref_type='POS' AND l.ref_id NOT IN (SELECT id FROM pos_tabs) LIMIT 20"
        ).fetchall()
        if rows:
            _integrity_append_issue(
                issues,
                "orphan_ledger_pos_ref",
                f"ledger POS refs missing pos_tabs ids (sample): {[r[0] for r in rows]}",
            )
    except Exception as e:
        warnings.append(f"pos ref check: {e}")
    try:
        rows = conn.execute(
            "SELECT DISTINCT l.ref_id FROM general_ledger l WHERE l.ref_type='RES' AND l.ref_id NOT IN (SELECT id FROM reservations) LIMIT 20"
        ).fetchall()
        if rows:
            _integrity_append_issue(
                issues,
                "orphan_ledger_res_ref",
                f"ledger RES refs missing reservation ids (sample): {[r[0] for r in rows]}",
            )
    except Exception as e:
        warnings.append(f"res ref check: {e}")
    try:
        rows = conn.execute("""
            SELECT DISTINCT l.ref_type, l.ref_id FROM general_ledger l
            WHERE l.ref_type IN ('PAY','WALKIN_PAY') AND l.ref_id NOT IN (SELECT id FROM payments)
            LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(
                issues,
                "orphan_ledger_payment_ref",
                f"ledger payment refs missing payments (sample): {[(r[0], r[1]) for r in rows]}",
            )
    except Exception as e:
        warnings.append(f"payment ref check: {e}")
    try:
        rows = conn.execute("""
            SELECT p.id, p.reservation_id FROM pos_tabs p
            WHERE p.reservation_id IS NOT NULL AND p.reservation_id NOT IN (SELECT id FROM reservations)
            LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(
                issues,
                "orphan_pos_reservation",
                f"pos_tabs with missing reservation_id (sample): {[(r[0], r[1]) for r in rows]}",
            )
    except Exception as e:
        warnings.append(f"pos reservation check: {e}")


def _integrity_check_inventory_batches(conn, issues, warnings):
    try:
        rows = conn.execute("""
            SELECT b.id, b.item_id, b.lot_code FROM inventory_batches b
            WHERE b.item_id NOT IN (SELECT id FROM inventory) LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(issues, "orphan_batch_item", [(r[0], r[1], r[2]) for r in rows])
    except Exception as e:
        warnings.append(f"batch item check: {e}")
    try:
        rows = conn.execute("""
            SELECT id, item_id, lot_code, quantity_remaining FROM inventory_batches
            WHERE quantity_remaining < -1e-9 LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(issues, "negative_batch_remaining", [(r[0], r[1], r[2], r[3]) for r in rows])
    except Exception as e:
        warnings.append(f"batch remaining check: {e}")
    try:
        rows = conn.execute("""
            SELECT p.id, p.batch_id, p.inventory_item_id FROM pos_tabs p
            WHERE p.batch_id IS NOT NULL AND p.batch_id NOT IN (SELECT id FROM inventory_batches)
            LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(issues, "orphan_pos_batch", [(r[0], r[1], r[2]) for r in rows])
        rows = conn.execute("""
            SELECT p.id, p.batch_id, p.inventory_item_id, b.item_id
            FROM pos_tabs p JOIN inventory_batches b ON b.id = p.batch_id
            WHERE p.inventory_item_id IS NOT NULL AND p.inventory_item_id != b.item_id
            LIMIT 20
        """).fetchall()
        if rows:
            _integrity_append_issue(issues, "pos_batch_item_mismatch", [(r[0], r[1], r[2], r[3]) for r in rows])
    except Exception as e:
        warnings.append(f"pos batch ref check: {e}")
    try:
        rows = conn.execute("""
            SELECT i.id, i.item_name, i.stock_qty,
                   COALESCE(SUM(b.quantity_remaining), 0) AS batch_remaining,
                   COUNT(b.id) AS batch_count
            FROM inventory i
            LEFT JOIN inventory_batches b ON b.item_id = i.id
            GROUP BY i.id
            HAVING batch_count > 0 AND ABS(i.stock_qty - COALESCE(SUM(b.quantity_remaining), 0)) > 0.0001
            LIMIT 30
        """).fetchall()
        if rows:
            detail = [
                {"item_id": r[0], "item": r[1], "stock_qty": r[2], "batch_remaining": r[3], "batches": r[4]}
                for r in rows
            ]
            _integrity_append_issue(issues, "stock_batch_drift", detail)
        rows = conn.execute("""
            SELECT i.id, i.item_name, i.stock_qty
            FROM inventory i
            WHERE ABS(COALESCE(i.stock_qty,0)) > 0.0001
              AND NOT EXISTS (SELECT 1 FROM inventory_batches b WHERE b.item_id = i.id)
            LIMIT 20
        """).fetchall()
        if rows:
            warnings.append({"type": "stock_without_batches", "detail": [(r[0], r[1], r[2]) for r in rows]})
    except Exception as e:
        warnings.append(f"stock/batch drift check: {e}")


def verify_ledger_integrity():
    """Read-only health check: ledger/ref consistency and basic money sanity."""
    conn = db.connect()
    issues = []
    warnings = []
    stats = {}

    try:
        stats["ledger_rows"] = conn.execute("SELECT COUNT(*) FROM general_ledger").fetchone()[0]
        stats["reservations"] = conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
        stats["pos_rows"] = conn.execute("SELECT COUNT(*) FROM pos_tabs").fetchone()[0]
        stats["payments"] = conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
        stats["void_reversals"] = conn.execute(
            "SELECT COUNT(*) FROM general_ledger WHERE reverses_id IS NOT NULL"
        ).fetchone()[0]
    except Exception as e:
        warnings.append(f"stat ledger_rows: {e}")

    _integrity_check_ledger_refs(conn, issues, warnings)

    try:
        bad = []
        for r in conn.execute(
            "SELECT id FROM reservations WHERE status IN ('Reserved','Checked In','Checked Out') ORDER BY id DESC LIMIT 100"
        ).fetchall():
            bal = _svc_attr("calculate_guest_balance", calculate_guest_balance)(r["id"])
            if bal < -100000 or bal > 10000000:
                bad.append({"reservation_id": r["id"], "balance": bal})
        if bad:
            warnings.append({"type": "balance_outlier_sample", "detail": bad[:10]})
        stats["balances_sampled"] = min(100, stats.get("reservations", 0))
    except Exception as e:
        warnings.append(f"balance sample: {e}")

    try:
        stats["inventory_items"] = conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
        stats["inventory_batches"] = conn.execute("SELECT COUNT(*) FROM inventory_batches").fetchone()[0]
    except Exception as e:
        warnings.append(f"inventory stats: {e}")

    _integrity_check_inventory_batches(conn, issues, warnings)

    # sampled reservation financial invariant checks (B1)
    try:
        sample_ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM reservations WHERE status IN ('Reserved','Checked In','Checked Out') ORDER BY id DESC LIMIT 50"
            ).fetchall()
        ]
        res_issues = []
        for sid in sample_ids:
            try:
                chk = verify_reservation_financials(sid)
                if not chk.get("ok"):
                    res_issues.append(
                        {
                            "reservation_id": sid,
                            "issues": (chk.get("issues") or [])[:5],
                            "warnings": (chk.get("warnings") or [])[:3],
                        }
                    )
            except Exception:
                pass
        stats["reservation_financials_sampled"] = len(sample_ids)
        if res_issues:
            _integrity_append_issue(issues, "reservation_financial_invariant_sample", res_issues[:20])
    except Exception as e:
        warnings.append(f"reservation financial sample: {e}")

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "stats": stats,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "note": "Read-only checks. Investigate issues before manual data edits; ledger is append-only.",
    }


def verify_reservation_financials(reservation_id):
    """Read-only reservation-level financial invariant/reconciliation checks (B1)."""
    rid = int(reservation_id)
    conn = db.connect()
    issues = []
    warnings = []
    try:
        res = conn.execute("SELECT id, status FROM reservations WHERE id=?", (rid,)).fetchone()
        if not res:
            return {
                "ok": False,
                "reservation_id": rid,
                "issues": ["reservation_not_found"],
                "warnings": [],
                "details": {},
            }
        bd = get_balance_breakdown(rid) or {}
        bal = calculate_guest_balance(rid)
        details = {
            "status": res["status"],
            "balance_breakdown": bd,
            "calculated_balance": round(float(bal or 0), 2),
        }
        # canonical balance consistency
        try:
            if abs(float(bd.get("balance_due") or 0) - float(bal or 0)) > 0.01:
                issues.append("balance_due_mismatch")
        except Exception:
            warnings.append("balance_due_compare_failed")
        try:
            comp_total = round(
                float(bd.get("accommodation_gross") or 0)
                + float(bd.get("pos_gross") or 0)
                + float(bd.get("services_gross") or 0)
                + float(bd.get("discounts_gross") or 0),
                2,
            )
            if abs(comp_total - float(bd.get("total_charges") or 0)) > 0.01:
                issues.append("component_total_mismatch")
        except Exception:
            warnings.append("component_total_compare_failed")
        # payment totals vs ledger (active payments/refunds)
        try:
            pay_sum = (
                conn.execute(
                    "SELECT COALESCE(SUM(amount),0) FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)
                ).fetchone()[0]
                or 0
            )
            if abs(round(float(pay_sum), 2) - float(bd.get("total_paid") or 0)) > 0.01:
                issues.append("payments_total_mismatch")
            details["payments_sum_active"] = round(float(pay_sum), 2)
        except Exception as e:
            warnings.append(f"payments_check:{e}")
        # allocation sanity (active payments)
        try:
            rows = conn.execute(
                "SELECT id, amount, allocation_json, voided_at FROM payments WHERE reservation_id=?", (rid,)
            ).fetchall()
            bad_alloc = []
            for r in rows:
                if r["voided_at"]:
                    continue
                raw = (r["allocation_json"] or "").strip()
                if not raw or raw in ("{}", "null", "None"):
                    continue
                try:
                    obj = json.loads(raw)
                    lines = obj.get("lines") if isinstance(obj, dict) and isinstance(obj.get("lines"), dict) else {}
                    total = sum(float(v or 0) for v in (lines or {}).values())
                    if total - abs(float(r["amount"] or 0)) > 0.01:
                        bad_alloc.append(r["id"])
                except Exception:
                    bad_alloc.append(r["id"])
            if bad_alloc:
                issues.append({"type": "allocation_invalid_or_exceeds_amount", "payment_ids": bad_alloc[:20]})
        except Exception as e:
            warnings.append(f"allocation_check:{e}")
        # voided package/service linkage consistency (best-effort)
        try:
            rows = conn.execute(
                """SELECT rs.id, rs.status, rs.voided_at, rp.status AS pkg_status, rp.voided_at AS pkg_voided_at
                   FROM reservation_services rs
                   JOIN reservation_package_lines rpl ON rpl.reservation_service_id = rs.id
                   JOIN reservation_packages rp ON rp.id = rpl.reservation_package_id
                   WHERE rs.reservation_id=?""",
                (rid,),
            ).fetchall()
            bad_links = []
            for r in rows:
                pkg_active = (not r["pkg_voided_at"]) and str(r["pkg_status"] or "").lower() != "voided"
                svc_voided = bool(r["voided_at"]) or str(r["status"] or "").lower() == "voided"
                if pkg_active and svc_voided:
                    bad_links.append(r["id"])
            if bad_links:
                issues.append({"type": "package_linked_service_void_mismatch", "service_ids": bad_links[:20]})
        except Exception as e:
            warnings.append(f"package_link_check:{e}")
        # cancelled/no-show/deleted reservations should have zero balance by policy
        try:
            if res["status"] in ("Cancelled", "No-Show", "Deleted") and abs(float(bal or 0)) > 0.01:
                warnings.append("non_active_reservation_nonzero_balance")
        except Exception:
            pass
        return {
            "ok": len([i for i in issues if isinstance(i, str) or isinstance(i, dict)]) == 0,
            "reservation_id": rid,
            "issues": issues,
            "warnings": warnings,
            "details": details,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }
    except Exception as e:
        return {"ok": False, "reservation_id": rid, "issues": [f"check_error:{e}"], "warnings": warnings, "details": {}}


# ═══════════════════════════════════════════════════════════════════════════
# ANALYTICS, UNIFIED REPORTS, EXPORT PRESETS (read-only / guarded)
# ═══════════════════════════════════════════════════════════════════════════

ANALYTICS_EXPORT_DIR = EXPORT_DIR / "analytics"
EXPORT_SCHEMA_VERSION = "1.0"

ANALYTICS_PRESETS = {
    "ops_daily": {
        "version": "1",
        "label": "Daily Operations",
        "description": "Arrivals, departures, in-house, occupancy and cash snapshot.",
        "datasets": ["daily_ops", "occupancy_daily", "financial_summary"],
        "formats": ["txt", "json"],
    },
    "finance_monthly": {
        "version": "1",
        "label": "Finance Monthly Pack",
        "description": "P&L, cash flow, VAT, payment methods, AR and daily finance series.",
        "datasets": ["financial_summary", "pl", "cash_flow", "vat", "payment_methods", "financial_daily"],
        "formats": ["txt", "json", "csv"],
    },
    "management_pack": {
        "version": "1",
        "label": "Unified Management Pack",
        "description": "Operations + finance + occupancy + decision-support snapshot.",
        "datasets": [
            "financial_summary",
            "pl",
            "cash_flow",
            "vat",
            "payment_methods",
            "occupancy",
            "occupancy_daily",
            "financial_daily",
            "decision_support_v1",
        ],
        "formats": ["txt", "json", "csv"],
    },
    "ml_features_v1": {
        "version": "1",
        "label": "ML/Decision Features v1",
        "description": "Stable feature-ready daily aggregates for future small models/analysis.",
        "datasets": ["ml_features_v1"],
        "formats": ["json", "csv"],
    },
}


def list_analytics_presets():
    return [{"key": k, **v} for k, v in ANALYTICS_PRESETS.items()]


def _export_metadata(preset, start, end, extra=None):
    md = {
        "export_schema_version": EXPORT_SCHEMA_VERSION,
        "preset": preset,
        "preset_version": (ANALYTICS_PRESETS.get(preset) or {}).get("version", "1"),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "date_start": start,
        "date_end": end,
        "currency": CURRENCY,
        "db_schema_version": db.SCHEMA_VERSION,
        "db_user_version": db.user_version(),
        "source": "local_sqlite",
    }
    if extra:
        md.update(extra)
    return md


def dataset_financial_summary(start, end):
    summary = _svc_attr("get_general_ledger_summary", get_general_ledger_summary)(start=start, end=end)
    return {
        "period": {"start": start, "end": end},
        "summary": summary,
        "pl": {
            "revenue_net_plus_service": summary["billed_revenue"],
            "expenses_plus_cogs": summary["expenses"],
            "net_profit": summary["net_profit"],
        },
        "cash": {
            "cash_in": summary["cash_in"],
            "cash_out": summary["cash_out"],
            "net_cash": summary["net_cash"],
        },
        "ar_balance": summary["ar_balance"],
    }


def dataset_financial_daily(start, end):
    profit_by_date = dict(get_daily_profit_series(start, end))
    rows = []
    for d, rev, exp in get_daily_revenue_expense_series(start, end):
        rows.append(
            {
                "date": d,
                "revenue_net_plus_service": round(rev, 2),
                "expenses_plus_cogs": round(exp, 2),
                "profit": round(float(profit_by_date.get(d, rev - exp)), 2),
            }
        )
    return rows


def dataset_occupancy_daily(start, end):
    return [{"date": d, "occupancy_pct": pct} for d, pct in get_daily_occupancy_series(start, end)]


def dataset_payment_methods(start, end):
    d = get_payment_method_dict(start, end)
    return [{"method": k, "net_amount": v} for k, v in d.items()]


def dataset_decision_support_v1(start, end):
    fin = _svc_attr("dataset_financial_daily", dataset_financial_daily)(start, end)
    occ_rows = _svc_attr("dataset_occupancy_daily", dataset_occupancy_daily)(start, end)
    occ = {r["date"]: r["occupancy_pct"] for r in occ_rows}
    total_rev = sum(r["revenue_net_plus_service"] for r in fin)
    total_exp = sum(r["expenses_plus_cogs"] for r in fin)
    total_profit = sum(r["profit"] for r in fin)
    avg_occ = round(sum(occ.values()) / len(occ), 2) if occ else 0.0
    best_day = max(fin, key=lambda r: r["profit"], default=None)
    worst_day = min(fin, key=lambda r: r["profit"], default=None)
    neg_days = [r["date"] for r in fin if r["profit"] < 0]
    summary = _svc_attr("get_general_ledger_summary", get_general_ledger_summary)()
    signals = []
    if summary["ar_balance"] > 0:
        signals.append(
            {"type": "cash", "level": "info", "message": f"Outstanding A/R balance: {summary['ar_balance']:.2f} EGP"}
        )
    if neg_days:
        signals.append(
            {"type": "profit", "level": "warning", "message": f"{len(neg_days)} day(s) with negative profit in range"}
        )
    if avg_occ < 35 and occ:
        signals.append({"type": "occupancy", "level": "info", "message": f"Average occupancy is low ({avg_occ}%)"})
    return {
        "kpis": {
            "total_revenue_net_plus_service": round(total_rev, 2),
            "total_expenses_plus_cogs": round(total_exp, 2),
            "total_profit": round(total_profit, 2),
            "average_occupancy_pct": avg_occ,
            "ar_balance": summary["ar_balance"],
            "net_cash_all_time_ledger": summary["net_cash"],
            "negative_profit_days": len(neg_days),
            "best_profit_day": best_day,
            "worst_profit_day": worst_day,
        },
        "signals": signals,
    }


def dataset_ml_features_v1(start, end):
    fin = dataset_financial_daily(start, end)
    occ = {r["date"]: r["occupancy_pct"] for r in dataset_occupancy_daily(start, end)}
    rows = []
    for r in fin:
        rev = r["revenue_net_plus_service"]
        exp = r["expenses_plus_cogs"]
        profit = r["profit"]
        rows.append(
            {
                "date": r["date"],
                "revenue_net_plus_service_egp": rev,
                "expenses_plus_cogs_egp": exp,
                "profit_egp": profit,
                "is_profitable": 1 if profit > 0 else 0,
                "occupancy_pct": occ.get(r["date"], 0.0),
                "expense_ratio": round((exp / rev) if rev else 0.0, 6),
                "profit_margin": round((profit / rev) if rev else 0.0, 6),
            }
        )
    return rows


def _dataset_by_name(name, start, end):
    if name == "financial_summary":
        return dataset_financial_summary(start, end)
    if name == "financial_daily":
        return dataset_financial_daily(start, end)
    if name == "occupancy":
        return get_occupancy_for_window(start, end)
    if name == "occupancy_daily":
        return dataset_occupancy_daily(start, end)
    if name == "payment_methods":
        return dataset_payment_methods(start, end)
    if name == "decision_support_v1":
        return dataset_decision_support_v1(start, end)
    if name == "ml_features_v1":
        return dataset_ml_features_v1(start, end)
    if name == "pl":
        return report_pl_statement(start, end)
    if name == "cash_flow":
        return report_cash_flow(start, end)
    if name == "vat":
        return report_vat(start, end)
    if name == "daily_ops":
        # use end date as "as of" for ops; callers can generate per day if needed
        return report_daily_ops(end)
    return None


def _confined_export_path(path, root=None):
    root = Path(root or _analytics_dir()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    p = Path(path).resolve()
    if root != p and root not in p.parents:
        raise ValueError("Refusing to write export outside approved analytics export directory.")
    return p


def _write_json(path, payload, root=None):
    p = _confined_export_path(path, root=root or _analytics_dir())
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def _write_csv(path, rows, root=None):
    rows = list(rows or [])
    p = _confined_export_path(path, root=root or _analytics_dir())
    if not rows:
        p.write_text("", encoding="utf-8")
        return
    if isinstance(rows[0], dict):
        fieldnames = []
        for r in rows:
            for k in r.keys():
                if k not in fieldnames:
                    fieldnames.append(k)
        with p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in fieldnames})
    else:
        p.write_text(str(rows), encoding="utf-8")


def export_analytics_preset(preset, start, end, formats=None):
    spec = ANALYTICS_PRESETS.get(preset)
    if not spec:
        raise ValueError(f"Unknown analytics preset: {preset}")
    try:
        datetime.strptime(start, DATE_FMT)
        datetime.strptime(end, DATE_FMT)
    except ValueError:
        raise ValueError("Dates must be YYYY-MM-DD.")
    formats = list(formats or spec.get("formats") or ["json"])
    _analytics_dir().mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = _analytics_dir() / f"{preset}_{start}_{end}_{stamp}"
    metadata = _export_metadata(preset, start, end)
    datasets = {}
    text_sections = []
    for name in spec.get("datasets", []):
        data = _dataset_by_name(name, start, end)
        datasets[name] = data
        if isinstance(data, str):
            text_sections.append(f"## {name}\n{data}\n")
        else:
            text_sections.append(f"## {name}\n{json.dumps(data, indent=2, ensure_ascii=False, default=str)}\n")
    outputs = {}
    payload = {"metadata": metadata, "datasets": datasets}
    if "json" in formats:
        jp = str(base) + ".json"
        _write_json(jp, payload)
        outputs["json"] = jp
    if "txt" in formats:
        tp = str(base) + ".txt"
        header = [f"UNIFIED ANALYTICS REPORT — {preset}", json.dumps(metadata, ensure_ascii=False), "=" * 72, ""]
        _confined_export_path(tp).write_text("\n".join(header + text_sections), encoding="utf-8")
        outputs["txt"] = tp
    if "csv" in formats:
        # write primary tabular dataset(s)
        csv_paths = []
        for name, data in datasets.items():
            if isinstance(data, list) and data and isinstance(data[0], dict):
                cp = str(base) + f"_{name}.csv"
                _write_csv(cp, data)
                csv_paths.append(cp)
            elif isinstance(data, dict):
                # flatten simple dicts where possible
                rows = []
                for k, v in data.items():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        cp = str(base) + f"_{name}_{k}.csv"
                        _write_csv(cp, v)
                        csv_paths.append(cp)
                    elif not isinstance(v, (list, dict)):
                        rows.append({"key": k, "value": v})
                if rows:
                    cp = str(base) + f"_{name}.csv"
                    _write_csv(cp, rows)
                    csv_paths.append(cp)
        if csv_paths:
            outputs["csv"] = csv_paths
    # Best-effort mirror to configured storage backend (e.g. R2 in cloud mode)
    try:
        from app_core import storage as _storage

        for _k, _v in (outputs or {}).items():
            if isinstance(_v, list):
                for _p in _v:
                    _storage.mirror_local_file_to_storage(_p, tenant_prefix=True)
            elif isinstance(_v, str):
                _storage.mirror_local_file_to_storage(_v, tenant_prefix=True)
    except Exception:
        pass
    _audit("analytics_export", "report", "", f"{preset} {start}->{end} {','.join(outputs.keys())}")
    return {"metadata": metadata, "outputs": outputs, "datasets": list(datasets.keys())}


def generate_unified_report(preset="management_pack", start=None, end=None, formats=None):
    now = datetime.now()
    start = start or now.replace(day=1).strftime(DATE_FMT)
    end = end or now.strftime(DATE_FMT)
    return export_analytics_preset(preset, start, end, formats=formats)


def has_operational_data():
    c = db.connect()
    checks = [
        ("reservations", "SELECT 1 FROM reservations LIMIT 1"),
        ("payments", "SELECT 1 FROM payments LIMIT 1"),
        ("pos_tabs", "SELECT 1 FROM pos_tabs LIMIT 1"),
        ("operational_expenses", "SELECT 1 FROM operational_expenses LIMIT 1"),
        # v33 web storefront orders and public booking requests are operational
        # too: replacing master data under them would break references.
        ("orders", "SELECT 1 FROM orders LIMIT 1"),
        ("order_items", "SELECT 1 FROM order_items LIMIT 1"),
        ("booking_requests", "SELECT 1 FROM booking_requests LIMIT 1"),
        # Inventory movement is operational too, but opening balances are not:
        # every fresh DB gets OPENING batches/logs from seeding (and the v9
        # legacy backfill), so counting those would make first-time seed import
        # impossible. Only real stock movements (sales, adjustments, receives,
        # transfers, waste, ...) count here.
        ("inventory_logs", "SELECT 1 FROM inventory_logs WHERE change_type <> 'OPENING' LIMIT 1"),
    ]
    for _name, q in checks:
        try:
            if c.execute(q).fetchone():
                return True
        except Exception:
            continue
    return False


DEMO_DATA_PRESETS = {
    "analysis_small": {
        "label": "Analysis Small (light synthetic)",
        "description": "Small synthetic dataset: ~10 reservations with POS, payments, expenses for quick analysis.",
        "reservations": 10,
        "days_back": 25,
        "days_forward": 10,
        "max_stay": 3,
        "pos_per_res": 2,
        "book_activities": True,
        "expenses": 6,
    },
    "business_starter": {
        "label": "Business Starter (recommended)",
        "description": "Richer realistic demo: guests, past/current/future reservations (mixed statuses), POS items & booked activities, deposits/payments, and expenses across categories — ideal for seeding/loading business demo data.",
        "reservations": 24,
        "days_back": 45,
        "days_forward": 20,
        "max_stay": 4,
        "pos_per_res": 3,
        "book_activities": True,
        "expenses": 12,
    },
    "hospitality_full": {
        "label": "Hospitality Full (comprehensive)",
        "description": "Comprehensive demo dataset with higher volume across reservations, POS, activities, payments and expenses for demos, training, and reporting.",
        "reservations": 40,
        "days_back": 60,
        "days_forward": 30,
        "max_stay": 5,
        "pos_per_res": 4,
        "book_activities": True,
        "expenses": 20,
    },
}


def list_demo_data_presets():
    return [{"key": k, **v} for k, v in DEMO_DATA_PRESETS.items()]


def apply_demo_data_preset(name, password, confirm_text, allow_existing=False):
    """Guarded demo data loader for analysis/prototyping and easier business-data seeding. Never silent."""
    _require_super_password(password)
    if name not in DEMO_DATA_PRESETS:
        raise ValueError(f"Unknown demo preset: {name}")
    if str(confirm_text).strip().upper() != "APPLY DEMO DATA":
        raise ValueError("Confirmation text must be exactly: APPLY DEMO DATA")
    if has_operational_data() and not allow_existing:
        raise ValueError(
            "Database already has operational data. Refusing to apply demo preset. (Use on a fresh DB or after exporting/backing up.)"
        )

    preset = DEMO_DATA_PRESETS[name]
    conn = db.connect()
    rooms = conn.execute("SELECT id, base_price, room_type FROM rooms ORDER BY id").fetchall()
    inv = conn.execute(
        "SELECT id, item_name, selling_price, unit_cost FROM inventory WHERE active=1 ORDER BY id"
    ).fetchall()
    cats = conn.execute("SELECT id, category_name FROM expense_categories ORDER BY id").fetchall()
    plans = conn.execute("SELECT id, name FROM rate_plans ORDER BY id").fetchall()
    if not rooms:
        raise ValueError("No rooms available for demo preset. Add rooms (or import a seed config) first.")
    activities = []
    try:
        activities = conn.execute("SELECT id, name, unit_price FROM activities WHERE active=1 ORDER BY id").fetchall()
    except Exception:
        activities = []

    def _get(row, k, d=None):
        try:
            return row[k]
        except Exception:
            return d

    n_res = int(preset.get("reservations", 12))
    days_back = int(preset.get("days_back", 30))
    days_forward = int(preset.get("days_forward", 14))
    max_stay = max(1, int(preset.get("max_stay", 3)))
    pos_per = max(0, int(preset.get("pos_per_res", 2)))
    n_exp = int(preset.get("expenses", 8))
    do_acts = bool(preset.get("book_activities", True)) and len(activities) > 0

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    created = {"guests": 0, "reservations": 0, "pos_items": 0, "activities_booked": 0, "payments": 0, "expenses": 0}
    first_names = [
        "Ahmed",
        "Sara",
        "Mohamed",
        "Nour",
        "Omar",
        "Laila",
        "Youssef",
        "Mona",
        "Hassan",
        "Dina",
        "Karim",
        "Rana",
        "Ali",
        "Fatma",
        "Tamer",
        "Salma",
    ]
    last_names = [
        "Hassan",
        "Ali",
        "Ibrahim",
        "Mahmoud",
        "Sayed",
        "Fahmy",
        "Mostafa",
        "Khaled",
        "Adel",
        "Nabil",
        "Samir",
        "Farouk",
    ]
    sources = ["Direct", "Booking.com", "Expedia", "Walk-in", "Corporate", "Phone", "Website"]

    res_ids = []
    for i in range(n_res):
        guest = f"{first_names[i % len(first_names)]} {last_names[(i // 2) % len(last_names)]}"
        # spread stays across past/current/future
        offset = -days_back + (i * max(1, (days_back + days_forward) // max(n_res, 1)))
        ci_dt = today + timedelta(days=offset)
        stay = 1 + (i % max_stay)
        co_dt = ci_dt + timedelta(days=stay)
        ci = ci_dt.strftime(DATE_FMT)
        co = co_dt.strftime(DATE_FMT)
        room = rooms[i % len(rooms)]
        plan = plans[i % len(plans)]["id"] if plans else None
        base_price = float(_get(room, "base_price", 100) or 100)
        # small price variation
        rate = round(base_price + (i % 3) * 10, 2)
        source = sources[i % len(sources)]
        try:
            rid = create_reservation(guest, source, _get(room, "id"), plan, rate, ci, co, 0.0)
        except Exception:
            # fallback: try a different room if unavailable
            placed = False
            for r2 in rooms:
                try:
                    rid = create_reservation(guest, source, _get(r2, "id"), plan, rate, ci, co, 0.0)
                    placed = True
                    break
                except Exception:
                    continue
            if not placed:
                continue
        created["reservations"] += 1
        res_ids.append((rid, ci_dt, co_dt, stay, rate))

        # POS items
        if inv and pos_per > 0:
            for j in range((i % pos_per) + 1):
                item = inv[(i + j) % len(inv)]
                qty = 1 + ((i + j) % 3)
                try:
                    add_pos_item(
                        rid,
                        str(_get(item, "item_name", "Item")),
                        qty,
                        float(_get(item, "selling_price", 10) or 10),
                        _get(item, "id"),
                    )
                    created["pos_items"] += 1
                except Exception:
                    pass

        # book activities for some reservations
        if do_acts and (i % 3 != 2):
            act = activities[i % len(activities)]
            try:
                book_activity(rid, _get(act, "id"), 1, _get(act, "name"), _get(act, "unit_price"))
                created["activities_booked"] += 1
            except Exception:
                pass

        # payments: deposit/full/partial depending on timing
        try:
            total_est = round(rate * stay * 1.24, 2)  # rough
            if co_dt < today - timedelta(days=1):
                # past stay: likely fully paid
                amt = max(10.0, round(total_est * (0.9 if i % 4 == 0 else 1.0), 2))
                record_payment(rid, amt, "Card" if i % 2 == 0 else "Cash", "Demo settlement")
                created["payments"] += 1
            elif ci_dt <= today <= co_dt:
                # in-house: deposit/partial
                amt = round(max(20.0, total_est * 0.5), 2)
                record_payment(rid, amt, "Cash", "Demo deposit/partial")
                created["payments"] += 1
            elif i % 2 == 0:
                # future with deposit
                amt = round(max(20.0, total_est * 0.25), 2)
                record_payment(rid, amt, "Bank Transfer", "Demo advance deposit")
                created["payments"] += 1
        except Exception:
            pass

    # set statuses: past -> checked out (if possible), current -> checked in, future -> reserved
    for rid, ci_dt, co_dt, _stay, _rate in res_ids:
        if co_dt < today - timedelta(days=1):
            try:
                update_reservation_status(rid, "Checked In")
            except Exception:
                pass
            try:
                update_reservation_status(rid, "Checked Out")
            except Exception:
                pass
        elif ci_dt <= today <= co_dt:
            try:
                update_reservation_status(rid, "Checked In")
            except Exception:
                pass

    # expenses spread across categories and recent days
    if cats and n_exp > 0:
        expense_names = [
            "Electricity bill",
            "Water supply",
            "Maintenance materials",
            "Cleaning supplies",
            "Staff meal supplies",
            "Fuel",
            "Laundry chemicals",
            "Marketing flyers",
            "License renewal",
            "Misc purchase",
            "Beverage restock",
            "Repairs",
        ]
        methods = ["Cash", "Card", "Bank Transfer"]
        for i in range(n_exp):
            cat = cats[i % len(cats)]
            amt = round(50 + (i * 37) % 400 + (i * 13), 2)
            try:
                record_operational_expense(
                    _get(cat, "id"),
                    expense_names[i % len(expense_names)],
                    amt,
                    0.0,
                    f"Demo expense {i + 1}",
                    methods[i % len(methods)],
                )
                created["expenses"] += 1
            except Exception:
                pass

    # approximate guests count (unique names created via reservations)
    try:
        created["guests"] = db.connect().execute("SELECT COUNT(*) AS c FROM guests").fetchone()["c"]
    except Exception:
        pass

    _audit("demo_preset_apply", "db", "", f"{name} {json.dumps(created, ensure_ascii=False)}")
    # Demo presets create POS/payment activity against legacy rows; refresh
    # the catalog projection so prices/stock stay in step.
    try:
        from app_core.services.products import sync_catalog_from_legacy

        with db.transaction() as sync_conn:
            sync_catalog_from_legacy(sync_conn)
    except Exception:
        pass  # best-effort projection; legacy tables stay authoritative
    return {"preset": name, "label": preset.get("label", name), "created": created}

# ═══════════════════════════════════════════════════════════════════════════
# SEED / MASTER DATA CONFIG (export-edit-upload for first-time setup)
# ═══════════════════════════════════════════════════════════════════════════

SEED_CONFIG_FORMAT = "pm_seed_config"
SEED_CONFIG_VERSION = 3  # v3 adds room public/pricing fields, rate rules, service catalog/packages, business settings

# Settings exported in the seed config: business/property configuration only.
# Instance-specific and secret settings (assistant API keys, printers, sync
# URLs, schema version, ...) are intentionally excluded.
_SEED_SETTINGS_SECTIONS = {"property", "financial", "reservations", "inventory"}
_SEED_SETTINGS_EXTRA_KEYS = {
    "loading_animation",
    "branding_configured",
    "language",
    "barcode_enabled",
    "barcode_scanner_mode",
    "barcode_scanner_port",
    "barcode_suffix_enter",
    "label_format",
    "label_include_qr_payload",
}


def _seed_settings_allowlist() -> set:
    return {
        key
        for key, spec in SETTINGS_CATALOG.items()
        if (len(spec) > 3 and spec[3] in _SEED_SETTINGS_SECTIONS) or key in _SEED_SETTINGS_EXTRA_KEYS
    }


def _seed_truthy(value, default=0) -> int:
    if value is None:
        return int(default)
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value else 0
    return 1 if str(value).strip().lower() in ("1", "true", "yes", "on") else 0

INVENTORY_SEED_CSV_FIELDS = [
    "item_name",
    "category",
    "stock_qty",
    "unit",
    "unit_cost",
    "selling_price",
    "low_stock_threshold",
    "overstock_threshold",
    "active",
    "sku",
    "barcode",
    "barcode_type",
    "track_batches",
    "shelf_life_days",
    "default_supplier",
]


def _collect_seed_config_data():
    """Collect current master/seed data as a dict (same shape as JSON seed config)."""
    conn = db.connect()

    def _q(detail_sql, basic_sql=None):
        try:
            return [dict(r) for r in conn.execute(detail_sql).fetchall()]
        except Exception:
            if basic_sql is None:
                return []
            try:
                return [dict(r) for r in conn.execute(basic_sql).fetchall()]
            except Exception:
                return []

    rooms = _q(
        """SELECT room_number, room_type, base_price, housekeeping_status,
                  description, capacity_guests, amenities, size_sqm, image_path,
                  gallery_json, sort_order, is_public, included_guests, extra_guest_price
           FROM rooms ORDER BY room_number""",
        "SELECT room_number, room_type, base_price, housekeeping_status FROM rooms ORDER BY room_number",
    )
    for room in rooms:
        raw_gallery = room.pop("gallery_json", None)
        try:
            gallery = json.loads(raw_gallery or "[]")
        except Exception:
            gallery = []
        room["gallery_keys"] = [str(g) for g in gallery if str(g).strip()] if isinstance(gallery, list) else []
    plans = [dict(r) for r in conn.execute("SELECT name, price_modifier FROM rate_plans ORDER BY name").fetchall()]
    inv = _q(
        """SELECT item_name, category, stock_qty, unit, unit_cost, selling_price,
                  low_stock_threshold, overstock_threshold, active,
                  sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier,
                  description, image_path, is_public
           FROM inventory ORDER BY category, item_name""",
        """SELECT item_name, category, stock_qty, unit, unit_cost, selling_price,
                  low_stock_threshold, overstock_threshold, active,
                  sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier
           FROM inventory ORDER BY category, item_name""",
    )
    cats = [
        r[0] for r in conn.execute("SELECT category_name FROM expense_categories ORDER BY category_name").fetchall()
    ]
    meals = []
    try:
        meal_rows = conn.execute(
            """SELECT id, name, description, preparation, selling_price, category, active, image_path, is_public
               FROM meals ORDER BY name"""
        ).fetchall()
    except Exception:
        meal_rows = conn.execute(
            """SELECT id, name, description, preparation, selling_price, category, active
               FROM meals ORDER BY name"""
        ).fetchall()
    for m in meal_rows:
        ings = [
            dict(r)
            for r in conn.execute(
                """SELECT i.item_name AS inventory_item_name, mi.qty_per_sale, mi.note
               FROM meal_ingredients mi JOIN inventory i ON i.id = mi.inventory_item_id
               WHERE mi.meal_id = ? ORDER BY i.item_name""",
                (m["id"],),
            ).fetchall()
        ]
        meals.append(
            {
                "name": m["name"],
                "description": m["description"] or "",
                "preparation": m["preparation"] or "",
                "selling_price": float(m["selling_price"] or 0),
                "category": m["category"] or "Meals",
                "active": int(m["active"] or 0),
                "image_path": _room_get(m, "image_path", "") or "",
                "is_public": _seed_truthy(_room_get(m, "is_public", 1), 1),
                "ingredients": ings,
            }
        )
    activities = _q(
        "SELECT name, description, category, unit_price, active, image_path, is_public FROM activities ORDER BY name",
        "SELECT name, description, category, unit_price, active FROM activities ORDER BY name",
    )
    rate_rules = _q(
        """SELECT rr.name, rp.name AS rate_plan_name, rr.room_type, rr.source, rr.market_segment,
                  rr.start_date, rr.end_date, rr.min_nights, rr.max_nights,
                  rr.adjustment_type, rr.adjustment_value, rr.priority, rr.active
           FROM rate_rules rr LEFT JOIN rate_plans rp ON rp.id = rr.rate_plan_id
           ORDER BY rr.priority ASC, rr.id ASC""",
        """SELECT name, NULL AS rate_plan_name, room_type, source, market_segment,
                  start_date, end_date, min_nights, max_nights,
                  adjustment_type, adjustment_value, priority, active
           FROM rate_rules ORDER BY priority ASC, id ASC""",
    )
    service_catalog = _q(
        """SELECT name, description, category, unit_price, taxable, active, image_path, is_public
           FROM service_catalog ORDER BY name""",
        """SELECT name, description, category, unit_price, taxable, active
           FROM service_catalog ORDER BY name""",
    )
    packages = []
    for pkg in _q(
        "SELECT id, name, description, active, image_path, is_public FROM packages ORDER BY name",
        "SELECT id, name, description, active FROM packages ORDER BY name",
    ):
        items = []
        try:
            for it in conn.execute(
                """SELECT pi.description, pi.quantity, pi.unit_price, pi.taxable, pi.sort_order,
                          sc.name AS service_name
                   FROM package_items pi LEFT JOIN service_catalog sc ON sc.id = pi.service_id
                   WHERE pi.package_id=? ORDER BY pi.sort_order ASC, pi.id ASC""",
                (pkg["id"],),
            ).fetchall():
                items.append(
                    {
                        "service_name": it["service_name"] or "",
                        "description": it["description"] or "",
                        "quantity": float(it["quantity"] or 0),
                        "unit_price": it["unit_price"],
                        "taxable": it["taxable"],
                        "sort_order": int(it["sort_order"] or 0),
                    }
                )
        except Exception:
            items = []
        packages.append(
            {
                "name": pkg.get("name") or "",
                "description": pkg.get("description") or "",
                "active": int(pkg.get("active") or 0),
                "image_path": pkg.get("image_path") or "",
                "is_public": _seed_truthy(pkg.get("is_public"), 0),
                "items": items,
            }
        )
    try:
        _allow = _seed_settings_allowlist()
        seed_settings = {
            r["key"]: r["value"]
            for r in conn.execute("SELECT key, value FROM settings").fetchall()
            if r["key"] in _allow
        }
    except Exception:
        seed_settings = {}
    return {
        "format": SEED_CONFIG_FORMAT,
        "version": SEED_CONFIG_VERSION,
        "exported_at": datetime.now().strftime(DATETIME_FMT),
        "rooms": rooms,
        "rate_plans": plans,
        "inventory": inv,
        "expense_categories": cats,
        "inventory_categories": sorted({str(i.get("category") or "").strip() for i in inv if str(i.get("category") or "").strip()}),
        "meals": meals,
        "activities": activities,
        "rate_rules": rate_rules,
        "service_catalog": service_catalog,
        "packages": packages,
        "settings": seed_settings,
    }


def export_seed_config():
    """Export editable master/seed data (rooms incl. public/pricing fields, rate plans/rules, inventory, expense categories, meals, activities, service catalog, packages, business settings) to JSON."""
    paths.ensure_data_dirs()
    exp_dir = _exports_dir()
    exp_dir.mkdir(parents=True, exist_ok=True)
    data = _collect_seed_config_data()
    path = (exp_dir / f"seed_config_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json").resolve()
    if exp_dir.resolve() not in path.parents:
        raise ValueError("Refusing to write seed config outside export directory.")
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        from app_core import storage as _storage

        _storage.mirror_local_file_to_storage(path, tenant_prefix=True)
    except Exception:
        pass
    _audit("seed_config_export", "db", "", str(path))
    return str(path)


def export_inventory_seed_csv(template=False):
    """Export inventory master data (or a template with examples) as CSV for easy spreadsheet/barcode seeding."""
    paths.ensure_data_dirs()
    exp_dir = _exports_dir()
    exp_dir.mkdir(parents=True, exist_ok=True)
    if template:
        rows = [
            {
                "item_name": "Bottled Water (0.5L)",
                "category": "F&B",
                "stock_qty": 100,
                "unit": "pcs",
                "unit_cost": 3.0,
                "selling_price": 20.0,
                "low_stock_threshold": 10,
                "overstock_threshold": 300,
                "active": 1,
                "sku": "FB-WATER-05",
                "barcode": "8901001",
                "barcode_type": "code128",
                "track_batches": 1,
                "shelf_life_days": 365,
                "default_supplier": "Main Supplier",
            },
            {
                "item_name": "Bath Towel",
                "category": "Housekeeping",
                "stock_qty": 50,
                "unit": "pcs",
                "unit_cost": 35.0,
                "selling_price": 70.0,
                "low_stock_threshold": 5,
                "overstock_threshold": 120,
                "active": 1,
                "sku": "HK-TOWEL",
                "barcode": "8902002",
                "barcode_type": "code128",
                "track_batches": 0,
                "shelf_life_days": "",
                "default_supplier": "",
            },
        ]
        fname = f"inventory_seed_template_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        audit = "inventory_seed_template_export"
    else:
        conn = db.connect()
        rows = [
            dict(r)
            for r in conn.execute(
                """SELECT item_name, category, stock_qty, unit, unit_cost, selling_price,
                      low_stock_threshold, overstock_threshold, active,
                      sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier
               FROM inventory ORDER BY category, item_name"""
            ).fetchall()
        ]
        fname = f"inventory_seed_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        audit = "inventory_seed_export"
    path = (exp_dir / fname).resolve()
    if exp_dir.resolve() not in path.parents:
        raise ValueError("Refusing to write inventory CSV outside export directory.")
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=INVENTORY_SEED_CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            out = {k: ("" if row.get(k) is None else row.get(k)) for k in INVENTORY_SEED_CSV_FIELDS}
            w.writerow(out)
    _audit(audit, "inventory", "", str(path))
    return str(path)


def _parse_inventory_seed_csv(filepath):
    """Parse inventory seed CSV rows into normalized inventory item dicts."""
    p = Path(filepath)
    if not p.exists():
        raise ValueError(f"File not found: {filepath}")
    norm_inv = []
    seen_items = set()
    # utf-8-sig handles Excel BOM
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("Inventory CSV is empty or missing a header row.")
        # normalize header aliases
        aliases = {
            "name": "item_name",
            "inventory_item_name": "item_name",
            "qty": "stock_qty",
            "stock": "stock_qty",
            "quantity": "stock_qty",
            "cost": "unit_cost",
            "price": "selling_price",
            "low": "low_stock_threshold",
            "low_stock": "low_stock_threshold",
            "over": "overstock_threshold",
            "overstock": "overstock_threshold",
            "supplier": "default_supplier",
            "shelf_life": "shelf_life_days",
            "track_batch": "track_batches",
            "batch_tracking": "track_batches",
        }
        for idx, raw in enumerate(reader, start=2):
            if raw is None:
                continue
            row = {}
            for k, v in raw.items():
                if k is None:
                    continue
                key = str(k).strip().lstrip("\ufeff").lower().replace(" ", "_")
                key = aliases.get(key, key)
                row[key] = v
            # skip fully empty rows
            if not any(str(v or "").strip() for v in row.values()):
                continue
            name = str((row.get("item_name") or "")).strip()
            if not name:
                raise ValueError(f"Row {idx}: item_name is required.")
            keyname = name.lower()
            if keyname in seen_items:
                raise ValueError(f"Row {idx}: duplicate inventory item_name '{name}'.")
            seen_items.add(keyname)

            def _f(val, default=None):
                s = str(val if val is not None else "").strip()
                if s == "":
                    return default
                return float(s)

            def _i(val, default=None):
                s = str(val if val is not None else "").strip()
                if s == "":
                    return default
                return int(float(s))

            sld = _i(row.get("shelf_life_days"), None)
            norm_inv.append(
                {
                    "item_name": name,
                    "category": str((row.get("category") or "General")).strip() or "General",
                    "stock_qty": float(_f(row.get("stock_qty"), 0) or 0),
                    "unit": str((row.get("unit") or "pcs")).strip() or "pcs",
                    "unit_cost": float(_f(row.get("unit_cost"), 0) or 0),
                    "selling_price": float(_f(row.get("selling_price"), 0) or 0),
                    "low_stock_threshold": _f(row.get("low_stock_threshold"), None),
                    "overstock_threshold": _f(row.get("overstock_threshold"), None),
                    "active": 1 if _i(row.get("active"), 1) else 0,
                    "sku": (str((row.get("sku") or "")).strip() or None),
                    "barcode": (str((row.get("barcode") or "")).strip() or None),
                    "barcode_type": str((row.get("barcode_type") or "code128")).strip() or "code128",
                    "track_batches": 1 if _i(row.get("track_batches"), 0) else 0,
                    "shelf_life_days": sld,
                    "default_supplier": str((row.get("default_supplier") or "")).strip(),
                }
            )
    if not norm_inv:
        raise ValueError("Inventory CSV has no valid item rows.")
    return norm_inv


# Opening-balance references written by seeding, initial item creation and the
# v9 legacy backfill. Any other inventory batch/log reference is real movement.
_SEED_OPENING_BATCH_REFS = ("seed", "seed_import", "initial", "legacy")
_SEED_OPENING_LOG_REFS = ("seed opening batch", "seed import opening batch", "initial stock")


def _inventory_movement_item_ids(conn):
    """Inventory item ids whose batch/log history was not created by seeding.

    A fresh install always has opening batches/logs for its default stock, so
    "has any batch/log" cannot decide what is operational; only history that
    cannot be attributed to seeding/legacy backfill counts as real movement.
    """
    _batch_ph = ",".join("?" for _ in _SEED_OPENING_BATCH_REFS)
    _log_ph = ",".join("?" for _ in _SEED_OPENING_LOG_REFS)
    # Only ? placeholder markers are interpolated; all values are bound below.
    _movement_query = f"""
        SELECT item_id FROM inventory_logs
        WHERE change_type <> 'OPENING'
           OR (COALESCE(reference, '') NOT IN ({_log_ph})
               AND COALESCE(reference, '') NOT LIKE 'legacy opening batch%')
        UNION
        SELECT item_id FROM inventory_batches
        WHERE COALESCE(reference, '') NOT IN ({_batch_ph})
        """
    rows = conn.execute(
        _movement_query,
        (*_SEED_OPENING_LOG_REFS, *_SEED_OPENING_BATCH_REFS),
    ).fetchall()
    return {int(r[0]) for r in rows}


def _ensure_seed_room_type(conn, room_type, tenant_id):
    """Return an active room_type id for a seed/import room label."""
    name = str(room_type or "").strip() or "Standard Room"
    row = conn.execute(
        "SELECT id, active FROM room_types WHERE name=? AND tenant_id=? LIMIT 1", (name, tenant_id)
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id, active FROM room_types WHERE name=? LIMIT 1", (name,)
        ).fetchone()
    if row is not None:
        if int(row[1] or 0) == 0:
            raise ValueError("Room type is inactive.")
        return int(row[0])
    cur = conn.execute(
        "INSERT INTO room_types (name, active, tenant_id) VALUES (?, 1, ?)", (name, tenant_id)
    )
    return int(cur.lastrowid)


def _merge_seed_config_into_db(
    *,
    rooms,
    rate_plans,
    inventory,
    expense_categories,
    meals,
    activities,
    services,
    packages,
    settings,
    rate_rules_skipped,
):
    """Merge an uploaded seed config into a DB that already has operational data.

    Never deletes master rows: rooms/rate plans/inventory are upserted by their
    natural key (inventory stock and batch/log history stay authoritative) and
    catalog-like rows (meals, activities, service catalog, packages) are only
    inserted when missing because POS/booking rows may reference the existing
    ones. Returns per-section counters and the ids of newly inserted meals.
    """
    stats = {
        "rooms_added": 0,
        "rooms_updated": 0,
        "rate_plans_added": 0,
        "rate_plans_updated": 0,
        "inventory_added": 0,
        "inventory_updated": 0,
        "expense_categories_added": 0,
        "meals_added": 0,
        "meals_skipped": 0,
        "activities_added": 0,
        "activities_skipped": 0,
        "service_catalog_added": 0,
        "service_catalog_skipped": 0,
        "packages_added": 0,
        "packages_skipped": 0,
        "rate_rules_skipped": int(rate_rules_skipped or 0),
    }
    added_meal_ids = []
    seed_tenant_id = _current_tenant_id_safe()
    with db.transaction() as conn:
        # ── rooms: upsert by (tenant_id, room_number) (never delete) ─────
        for r in rooms:
            room_type_id = _ensure_seed_room_type(conn, r["room_type"], seed_tenant_id)
            existing = conn.execute(
                "SELECT id FROM rooms WHERE room_number=? AND tenant_id=?",
                (r["room_number"], seed_tenant_id),
            ).fetchone()
            if existing is not None:
                try:
                    conn.execute(
                        """UPDATE rooms SET room_type=?, base_price=?, housekeeping_status=?,
                                 description=?, capacity_guests=?, amenities=?, size_sqm=?, image_path=?,
                                 gallery_json=?, sort_order=?, is_public=?, included_guests=?, extra_guest_price=?,
                                 room_type_id=?
                           WHERE id=?""",
                        (
                            r["room_type"],
                            r["base_price"],
                            r["housekeeping_status"],
                            r["description"],
                            r["capacity_guests"],
                            r["amenities"],
                            r["size_sqm"],
                            r["image_path"],
                            json.dumps(r["gallery_keys"], ensure_ascii=False),
                            r["sort_order"],
                            r["is_public"],
                            r["included_guests"],
                            r["extra_guest_price"],
                            room_type_id,
                            existing["id"],
                        ),
                    )
                except Exception:
                    conn.execute(
                        "UPDATE rooms SET room_type=?, base_price=?, housekeeping_status=?, room_type_id=? WHERE id=?",
                        (r["room_type"], r["base_price"], r["housekeeping_status"], room_type_id, existing["id"]),
                    )
                stats["rooms_updated"] += 1
                continue
            try:
                conn.execute(
                    """INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status,
                                          description, capacity_guests, amenities, size_sqm, image_path,
                                          gallery_json, sort_order, is_public, included_guests, extra_guest_price,
                                          tenant_id, room_type_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r["room_number"],
                        r["room_type"],
                        r["base_price"],
                        r["housekeeping_status"],
                        r["description"],
                        r["capacity_guests"],
                        r["amenities"],
                        r["size_sqm"],
                        r["image_path"],
                        json.dumps(r["gallery_keys"], ensure_ascii=False),
                        r["sort_order"],
                        r["is_public"],
                        r["included_guests"],
                        r["extra_guest_price"],
                        seed_tenant_id,
                        room_type_id,
                    ),
                )
            except Exception:
                conn.execute(
                    "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status, tenant_id, room_type_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (r["room_number"], r["room_type"], r["base_price"], r["housekeeping_status"], seed_tenant_id, room_type_id),
                )
            stats["rooms_added"] += 1

        # ── rate plans: upsert by name ───────────────────────────────────
        for pl in rate_plans:
            existing = conn.execute(
                "SELECT id FROM rate_plans WHERE name=? COLLATE NOCASE", (pl["name"],)
            ).fetchone()
            if existing is not None:
                conn.execute(
                    "UPDATE rate_plans SET price_modifier=? WHERE id=?",
                    (pl["price_modifier"], existing["id"]),
                )
                stats["rate_plans_updated"] += 1
            else:
                conn.execute(
                    "INSERT INTO rate_plans (name, price_modifier) VALUES (?, ?)",
                    (pl["name"], pl["price_modifier"]),
                )
                stats["rate_plans_added"] += 1

        # ── inventory: upsert by item_name, keep stock/batches/logs ─────
        for it in inventory:
            existing = conn.execute(
                "SELECT id FROM inventory WHERE item_name=? COLLATE NOCASE", (it["item_name"],)
            ).fetchone()
            if existing is not None:
                # Kept: refresh master fields only. Stock is owned by the
                # batch ledger, and a new opening batch would double-count it.
                try:
                    conn.execute(
                        """UPDATE inventory SET category=?, unit=?, unit_cost=?, selling_price=?,
                                 low_stock_threshold=?, overstock_threshold=?, active=?, sku=?, barcode=?,
                                 barcode_type=?, track_batches=?, shelf_life_days=?, default_supplier=?,
                                 description=?, image_path=?, is_public=?
                           WHERE id=?""",
                        (
                            it["category"],
                            it["unit"],
                            it["unit_cost"],
                            it["selling_price"],
                            it["low_stock_threshold"],
                            it["overstock_threshold"],
                            it["active"],
                            it.get("sku"),
                            it.get("barcode"),
                            it.get("barcode_type", "code128"),
                            int(it.get("track_batches", 0) or 0),
                            it.get("shelf_life_days"),
                            it.get("default_supplier", ""),
                            it.get("description", ""),
                            it.get("image_path", ""),
                            it.get("is_public", 0),
                            existing["id"],
                        ),
                    )
                except Exception:
                    conn.execute(
                        """UPDATE inventory SET category=?, unit=?, unit_cost=?, selling_price=?,
                                 low_stock_threshold=?, overstock_threshold=?, active=?
                           WHERE id=?""",
                        (
                            it["category"],
                            it["unit"],
                            it["unit_cost"],
                            it["selling_price"],
                            it["low_stock_threshold"],
                            it["overstock_threshold"],
                            it["active"],
                            existing["id"],
                        ),
                    )
                stats["inventory_updated"] += 1
                continue
            _inv_params = (
                it["item_name"],
                it["category"],
                it["stock_qty"],
                it["unit"],
                it["unit_cost"],
                it["selling_price"],
                it["low_stock_threshold"],
                it["overstock_threshold"],
                it["active"],
                it.get("sku"),
                it.get("barcode"),
                it.get("barcode_type", "code128"),
                int(it.get("track_batches", 0) or 0),
                it.get("shelf_life_days"),
                it.get("default_supplier", ""),
            )
            try:
                conn.execute(
                    """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active,
                                             sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier,
                                             description, image_path, is_public)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*_inv_params, it.get("description", ""), it.get("image_path", ""), it.get("is_public", 0)),
                )
            except Exception:
                conn.execute(
                    """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active,
                                             sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    _inv_params,
                )
            item_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            qty = float(it.get("stock_qty") or 0)
            _create_opening_stock_batch(
                conn,
                item_id,
                it["item_name"],
                qty,
                float(it.get("unit_cost") or 0),
                barcode_type=it.get("barcode_type", "code128"),
                shelf_life_days=it.get("shelf_life_days"),
                supplier=it.get("default_supplier", ""),
                reference="seed_import",
                notes="Seed/import opening stock",
                log_reference="seed import opening batch",
                lot_code=f"SEED-{item_id}",
            )
            stats["inventory_added"] += 1

        # ── expense categories: insert missing only ─────────────────────
        for c in expense_categories:
            if conn.execute(
                "SELECT 1 FROM expense_categories WHERE category_name=? COLLATE NOCASE", (c,)
            ).fetchone() is None:
                conn.execute("INSERT INTO expense_categories (category_name) VALUES (?)", (c,))
                stats["expense_categories_added"] += 1

        # ── activities: insert missing only ─────────────────────────────
        for a in activities:
            if conn.execute(
                "SELECT 1 FROM activities WHERE name=? COLLATE NOCASE", (a["name"],)
            ).fetchone():
                stats["activities_skipped"] += 1
                continue
            inserted = False
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO activities (name, description, category, unit_price, active, image_path, is_public, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        a["name"],
                        a["description"],
                        a["category"],
                        float(a["unit_price"] or 0),
                        int(a["active"] or 0),
                        a.get("image_path", ""),
                        a.get("is_public", 0),
                    ),
                )
                inserted = True
            except Exception:
                try:
                    conn.execute(
                        """INSERT OR IGNORE INTO activities (name, description, category, unit_price, active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (
                            a["name"],
                            a["description"],
                            a["category"],
                            float(a["unit_price"] or 0),
                            int(a["active"] or 0),
                        ),
                    )
                    inserted = True
                except Exception:
                    pass
            if inserted:
                stats["activities_added"] += 1

        # ── service catalog: insert missing only ────────────────────────
        for sv in services:
            if conn.execute(
                "SELECT 1 FROM service_catalog WHERE name=? COLLATE NOCASE", (sv["name"],)
            ).fetchone():
                stats["service_catalog_skipped"] += 1
                continue
            try:
                conn.execute(
                    """INSERT INTO service_catalog (name, description, category, unit_price, taxable, active, image_path, is_public, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        sv["name"],
                        sv["description"],
                        sv["category"],
                        sv["unit_price"],
                        sv["taxable"],
                        sv["active"],
                        sv.get("image_path", ""),
                        sv.get("is_public", 0),
                    ),
                )
            except Exception:
                conn.execute(
                    """INSERT INTO service_catalog (name, description, category, unit_price, taxable, active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        sv["name"],
                        sv["description"],
                        sv["category"],
                        sv["unit_price"],
                        sv["taxable"],
                        sv["active"],
                    ),
                )
            stats["service_catalog_added"] += 1

        # Existing services are skipped above, so resolve package items against
        # everything currently in the catalog.
        svc_id_by_name = {
            str(row["name"]).strip().lower(): row["id"]
            for row in conn.execute("SELECT id, name FROM service_catalog").fetchall()
        }

        # ── packages: insert missing only (items included) ──────────────
        for pk in packages:
            if conn.execute(
                "SELECT 1 FROM packages WHERE name=? COLLATE NOCASE", (pk["name"],)
            ).fetchone():
                stats["packages_skipped"] += 1
                continue
            try:
                _pkg_cur = conn.execute(
                    """INSERT INTO packages (name, description, active, image_path, is_public, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (pk["name"], pk["description"], pk["active"], pk.get("image_path", ""), pk.get("is_public", 0)),
                )
            except Exception:
                _pkg_cur = conn.execute(
                    """INSERT INTO packages (name, description, active, created_at, updated_at)
                       VALUES (?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (pk["name"], pk["description"], pk["active"]),
                )
            _pkg_id = _pkg_cur.lastrowid
            for _it in pk["items"]:
                try:
                    conn.execute(
                        """INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            _pkg_id,
                            svc_id_by_name.get(_it["service_name"].lower()) if _it["service_name"] else None,
                            _it["description"],
                            _it["quantity"],
                            _it["unit_price"],
                            _it["taxable"],
                            _it["sort_order"],
                        ),
                    )
                except Exception:
                    pass
            stats["packages_added"] += 1

        # ── settings: applied exactly as in replace mode ────────────────
        for _sk, _sv in settings.items():
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_sk, _sv)
            )

        # ── meals: insert missing only (ingredients included) ───────────
        inv_name_to_id = {
            r["item_name"].strip().lower(): r["id"]
            for r in conn.execute("SELECT id, item_name FROM inventory").fetchall()
        }
        for m in meals:
            if conn.execute(
                "SELECT 1 FROM meals WHERE name=? COLLATE NOCASE", (m["name"],)
            ).fetchone():
                stats["meals_skipped"] += 1
                continue
            try:
                cur = conn.execute(
                    """INSERT INTO meals (name, description, preparation, selling_price, category, active, image_path, is_public, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (
                        m["name"],
                        m["description"],
                        m["preparation"],
                        m["selling_price"],
                        m["category"],
                        m["active"],
                        m.get("image_path", ""),
                        m.get("is_public", 1),
                    ),
                )
            except Exception:
                cur = conn.execute(
                    """INSERT INTO meals (name, description, preparation, selling_price, category, active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                    (m["name"], m["description"], m["preparation"], m["selling_price"], m["category"], m["active"]),
                )
            meal_id = cur.lastrowid
            for ing in m["ingredients"]:
                iid = inv_name_to_id.get(ing["inventory_item_name"].strip().lower())
                if iid is None:
                    raise ValueError(
                        f"Meal '{m['name']}' ingredient not found in inventory: {ing['inventory_item_name']}"
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO meal_ingredients (meal_id, inventory_item_id, qty_per_sale, note) VALUES (?, ?, ?, ?)",
                    (meal_id, iid, float(ing["qty_per_sale"] or 0), ing["note"] or ""),
                )
            added_meal_ids.append(meal_id)
            stats["meals_added"] += 1
    return stats, added_meal_ids


def import_seed_config(filepath, password, confirm_text):
    """Apply uploaded seed/master config (JSON) or inventory seed CSV.

    Guarded: requires super password + confirmation text 'APPLY SEED CONFIG'.
    On a fresh DB (no operational data) master data is fully replaced (rooms incl.
    public/pricing fields, rate plans/rules, inventory/categories/meals/activities,
    service catalog, packages, business settings). Inventory items that have real
    movement history are kept (master fields updated, stock and batches/logs
    preserved) instead of being replaced. Sections absent from the file are left
    empty/defaulted, so v2 files still import.

    When operational data exists (reservations/payments/POS/expenses/orders) the
    import MERGES instead of replacing and never deletes master rows: rooms, rate
    plans and inventory are upserted by their natural key (inventory stock and
    batch/log history stay authoritative), catalog-like rows (meals, activities,
    service catalog, packages) are only inserted when missing, and rate rules are
    skipped (reported in the summary). Settings are applied in both modes; invalid
    ones are reported in ``settings_rejected`` and do not abort the import.
    The summary's ``mode`` is ``"replace"`` or ``"merge"``.

    For inventory CSV uploads, current non-inventory master data
    is preserved and only inventory is replaced from the CSV (pre-operational DBs only;
    on an operational DB the CSV rows are merged into inventory instead).
    """
    _require_super_password(password)
    if str(confirm_text).strip().upper() != "APPLY SEED CONFIG":
        raise ValueError("Confirmation text must be exactly: APPLY SEED CONFIG")
    _merge_mode = has_operational_data()
    p = Path(filepath)
    if not p.exists():
        raise ValueError(f"File not found: {filepath}")
    suffix = p.suffix.lower()
    data = None
    csv_inventory_mode = False
    # detect CSV by extension or simple header sniff
    if suffix == ".csv":
        csv_inventory_mode = True
    else:
        try:
            head = p.read_text(encoding="utf-8-sig", errors="ignore")[:4096].lstrip()
            if (
                head
                and not head.startswith("{")
                and not head.startswith("[")
                and "item_name" in head.splitlines()[0].lower()
            ):
                csv_inventory_mode = True
        except Exception:
            pass
    if csv_inventory_mode:
        inv_rows = _parse_inventory_seed_csv(p)
        if _merge_mode:
            # Merge never deletes: an inventory CSV only upserts inventory and
            # leaves every other master section (and its references) alone.
            data = {"inventory": inv_rows}
        else:
            data = _collect_seed_config_data()
            data["inventory"] = inv_rows
            # replacing inventory invalidates meal/recipe ingredient links; clear dependent master sections safely
            data["meals"] = []
            data["activities"] = data.get("activities") or []
    else:
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as e:
            raise ValueError(f"Invalid JSON: {e}")
    if not isinstance(data, dict):
        raise ValueError("Seed config must be a JSON object.")
    declared_format = str(data.get("format") or "").strip()
    if declared_format and declared_format != SEED_CONFIG_FORMAT:
        raise ValueError(
            f"Unsupported seed config format: {declared_format!r} (expected {SEED_CONFIG_FORMAT!r})."
        )
    if data.get("version") not in (None, ""):
        try:
            declared_version = int(str(data.get("version")))
        except Exception:
            raise ValueError("Seed config version must be an integer.")
        if declared_version < 1:
            raise ValueError("Seed config version must be >= 1.")
        if declared_version > SEED_CONFIG_VERSION:
            raise ValueError(
                f"Seed config version {declared_version} is newer than this app supports "
                f"({SEED_CONFIG_VERSION}). Update the app before importing."
            )
    _known_sections = {
        "rooms", "rate_plans", "inventory", "expense_categories", "meals", "activities",
        "rate_rules", "service_catalog", "packages", "settings", "inventory_categories",
    }
    if not (set(data) & _known_sections):
        raise ValueError("Seed config contains no recognized sections; refusing to import.")
    rooms = data.get("rooms") or []
    plans = data.get("rate_plans") or []
    inv = data.get("inventory") or []
    cats = data.get("expense_categories") or []
    meals = data.get("meals") or []
    activities = data.get("activities") or []
    rate_rules = data.get("rate_rules") or []
    service_catalog = data.get("service_catalog") or []
    packages = data.get("packages") or []
    seed_settings = data.get("settings") or {}
    if (
        not isinstance(rooms, list)
        or not isinstance(plans, list)
        or not isinstance(inv, list)
        or not isinstance(cats, list)
        or not isinstance(meals, list)
        or not isinstance(activities, list)
        or not isinstance(rate_rules, list)
        or not isinstance(service_catalog, list)
        or not isinstance(packages, list)
        or not isinstance(seed_settings, dict)
    ):
        raise ValueError(
            "rooms/rate_plans/inventory/expense_categories/meals/activities/rate_rules/service_catalog/packages must be lists; settings must be an object."
        )
    for _section, _rows, _types, _expected in (
        ("rooms", rooms, (dict,), "an object"),
        ("rate_plans", plans, (dict,), "an object"),
        ("inventory", inv, (dict,), "an object"),
        ("expense_categories", cats, (dict, str), "an object or string"),
        ("meals", meals, (dict,), "an object"),
        ("activities", activities, (dict,), "an object"),
        ("rate_rules", rate_rules, (dict,), "an object"),
        ("service_catalog", service_catalog, (dict,), "an object"),
        ("packages", packages, (dict,), "an object"),
    ):
        for _idx, _row in enumerate(_rows):
            if not isinstance(_row, _types):
                raise ValueError(
                    f"{_section}[{_idx}] must be {_expected}, got {type(_row).__name__}."
                )

    def _seed_float(value, field):
        try:
            return float(value or 0)
        except Exception:
            raise ValueError(f"{field} must be a number.")

    def _seed_int(value, field):
        try:
            return int(value)
        except Exception:
            raise ValueError(f"{field} must be an integer.")

    seen_rooms = set()
    norm_rooms = []
    for r in rooms:
        rn = str((r or {}).get("room_number", "")).strip()
        if not rn:
            raise ValueError("Each room requires room_number.")
        if rn in seen_rooms:
            raise ValueError(f"Duplicate room_number: {rn}")
        seen_rooms.add(rn)
        _r = r or {}
        _cap_raw = _r.get("capacity_guests", 2)
        cap_val = _seed_int(_cap_raw if _cap_raw not in (None, "") else 2, "capacity_guests")
        if cap_val < 1:
            raise ValueError("capacity_guests must be at least 1.")
        _inc_raw = _r.get("included_guests", None)
        inc_val = None
        if _inc_raw not in (None, ""):
            inc_val = _seed_int(_inc_raw, "included_guests")
            if inc_val < 0:
                raise ValueError("included_guests cannot be negative.")
            if inc_val == 0:
                inc_val = None  # 0/absent = default (included = capacity)
        extra_val = _seed_float(_r.get("extra_guest_price", 0), "extra_guest_price")
        if extra_val < 0:
            raise ValueError("extra_guest_price cannot be negative.")
        _gallery = _r.get("gallery_keys")
        if _gallery is None and _r.get("gallery_json") is not None:
            try:
                _gallery = json.loads(_r.get("gallery_json") or "[]")
            except Exception:
                _gallery = []
        gallery_keys = [str(g).strip()[:300] for g in (_gallery or []) if str(g).strip()][:12] if isinstance(_gallery, list) else []
        norm_rooms.append(
            {
                "room_number": rn,
                "room_type": str(_r.get("room_type", "Standard") or "Standard").strip(),
                "base_price": _seed_float(_r.get("base_price", 0), "base_price"),
                "housekeeping_status": str(_r.get("housekeeping_status", "Clean") or "Clean").strip() or "Clean",
                "description": str(_r.get("description", "") or ""),
                "capacity_guests": cap_val,
                "amenities": str(_r.get("amenities", "") or ""),
                "size_sqm": _seed_float(_r.get("size_sqm", 0), "size_sqm"),
                "image_path": str(_r.get("image_path", "") or ""),
                "gallery_keys": gallery_keys,
                "sort_order": _seed_int(_r.get("sort_order", 0) or 0, "sort_order"),
                "is_public": _seed_truthy(_r.get("is_public"), 0),
                "included_guests": inc_val,
                "extra_guest_price": round(extra_val, 2),
            }
        )

    seen_plans = set()
    norm_plans = []
    for pl in plans:
        name = str((pl or {}).get("name", "")).strip()
        if not name:
            raise ValueError("Each rate plan requires name.")
        if name in seen_plans:
            raise ValueError(f"Duplicate rate plan: {name}")
        seen_plans.add(name)
        norm_plans.append({"name": name, "price_modifier": float((pl or {}).get("price_modifier", 0) or 0)})

    seen_items = set()
    norm_inv = []
    for it in inv:
        name = str((it or {}).get("item_name", "")).strip()
        if not name:
            raise ValueError("Each inventory item requires item_name.")
        key = name.lower()
        if key in seen_items:
            raise ValueError(f"Duplicate inventory item_name: {name}")
        seen_items.add(key)
        sld = (it or {}).get("shelf_life_days", None)
        try:
            sld = int(sld) if sld not in (None, "") else None
        except Exception:
            sld = None
        norm_inv.append(
            {
                "item_name": name,
                "category": str((it or {}).get("category", "General") or "General").strip(),
                "stock_qty": float((it or {}).get("stock_qty", 0) or 0),
                "unit": str((it or {}).get("unit", "pcs") or "pcs").strip(),
                "unit_cost": float((it or {}).get("unit_cost", 0) or 0),
                "selling_price": float((it or {}).get("selling_price", 0) or 0),
                "low_stock_threshold": (it or {}).get("low_stock_threshold", None),
                "overstock_threshold": (it or {}).get("overstock_threshold", None),
                "active": 1 if int((it or {}).get("active", 1) or 0) else 0,
                "sku": (str((it or {}).get("sku") or "").strip() or None),
                "barcode": (str((it or {}).get("barcode") or "").strip() or None),
                "barcode_type": str((it or {}).get("barcode_type") or "code128").strip() or "code128",
                "track_batches": 1 if int((it or {}).get("track_batches", 0) or 0) else 0,
                "shelf_life_days": sld,
                "default_supplier": str((it or {}).get("default_supplier") or "").strip(),
                "description": str((it or {}).get("description", "") or ""),
                "image_path": str((it or {}).get("image_path", "") or ""),
                "is_public": _seed_truthy((it or {}).get("is_public"), 0),
            }
        )

    norm_cats = []
    seen_cats = set()
    for c in cats:
        name = str(c).strip()
        if not name:
            continue
        if name in seen_cats:
            continue
        seen_cats.add(name)
        norm_cats.append(name)

    norm_meals = []
    seen_meals = set()
    for m in meals:
        name = str((m or {}).get("name", "")).strip()
        if not name:
            continue
        if name.lower() in seen_meals:
            raise ValueError(f"Duplicate meal name: {name}")
        seen_meals.add(name.lower())
        ings = []
        for ing in (m or {}).get("ingredients") or []:
            iname = str((ing or {}).get("inventory_item_name") or (ing or {}).get("item_name") or "").strip()
            if not iname:
                continue
            ings.append(
                {
                    "inventory_item_name": iname,
                    "qty_per_sale": float((ing or {}).get("qty_per_sale", 0) or 0),
                    "note": str((ing or {}).get("note", "") or ""),
                }
            )
        norm_meals.append(
            {
                "name": name,
                "description": str((m or {}).get("description", "") or ""),
                "preparation": str((m or {}).get("preparation", "") or ""),
                "selling_price": float((m or {}).get("selling_price", 0) or 0),
                "category": str((m or {}).get("category", "Meals") or "Meals"),
                "active": 1 if int((m or {}).get("active", 1) or 0) else 0,
                "image_path": str((m or {}).get("image_path", "") or ""),
                "is_public": _seed_truthy((m or {}).get("is_public", 1), 1),
                "ingredients": ings,
            }
        )

    norm_activities = []
    seen_acts = set()
    for a in activities:
        name = str((a or {}).get("name", "")).strip()
        if not name:
            continue
        if name.lower() in seen_acts:
            raise ValueError(f"Duplicate activity name: {name}")
        seen_acts.add(name.lower())
        norm_activities.append(
            {
                "name": name,
                "description": str((a or {}).get("description", "") or ""),
                "category": str((a or {}).get("category", "Trip") or "Trip"),
                "unit_price": float((a or {}).get("unit_price", 0) or 0),
                "active": 1 if int((a or {}).get("active", 1) or 0) else 0,
                "image_path": str((a or {}).get("image_path", "") or ""),
                "is_public": _seed_truthy((a or {}).get("is_public"), 0),
            }
        )

    _rate_rules_declared = len(rate_rules)
    if _merge_mode:
        # Rate rules reference plans and are cheap to recreate by hand; merging
        # them could silently overwrite live pricing, so they are skipped.
        rate_rules = []
    _plan_names = {p["name"] for p in norm_plans}
    norm_rules = []
    for rr in rate_rules:
        _rr = rr or {}
        plan_name = str(_rr.get("rate_plan_name", "") or "").strip()
        if plan_name and plan_name not in _plan_names:
            raise ValueError(f"Rate rule references unknown rate plan: {plan_name}")
        _adj = str(_rr.get("adjustment_type", "amount") or "amount").strip().lower()
        if _adj not in ("amount", "percent", "fixed_night"):
            _adj = "amount"

        def _opt_int(v, field):
            return None if v in (None, "") else _seed_int(v, field)

        norm_rules.append(
            {
                "name": str(_rr.get("name", "") or "").strip() or "Rate rule",
                "rate_plan_name": plan_name,
                "room_type": str(_rr.get("room_type", "") or "").strip(),
                "source": str(_rr.get("source", "") or "").strip(),
                "market_segment": str(_rr.get("market_segment", "") or "").strip(),
                "start_date": str(_rr.get("start_date", "") or "").strip(),
                "end_date": str(_rr.get("end_date", "") or "").strip(),
                "min_nights": _opt_int(_rr.get("min_nights"), "min_nights"),
                "max_nights": _opt_int(_rr.get("max_nights"), "max_nights"),
                "adjustment_type": _adj,
                "adjustment_value": _seed_float(_rr.get("adjustment_value", 0), "adjustment_value"),
                "priority": _seed_int(_rr.get("priority", 100) if _rr.get("priority") not in (None, "") else 100, "priority"),
                "active": _seed_truthy(_rr.get("active", 1), 1),
            }
        )

    norm_services = []
    seen_svc = set()
    for s in service_catalog:
        _s = s or {}
        nm = str(_s.get("name", "") or "").strip()
        if not nm:
            continue
        if nm.lower() in seen_svc:
            raise ValueError(f"Duplicate service name: {nm}")
        seen_svc.add(nm.lower())
        norm_services.append(
            {
                "name": nm,
                "description": str(_s.get("description", "") or ""),
                "category": str(_s.get("category", "Service") or "Service"),
                "unit_price": _seed_float(_s.get("unit_price", 0), "unit_price"),
                "taxable": _seed_truthy(_s.get("taxable", 1), 1),
                "active": _seed_truthy(_s.get("active", 1), 1),
                "image_path": str(_s.get("image_path", "") or ""),
                "is_public": _seed_truthy(_s.get("is_public"), 0),
            }
        )

    norm_packages = []
    seen_pkgs = set()
    for pk in packages:
        _pk = pk or {}
        nm = str(_pk.get("name", "") or "").strip()
        if not nm:
            continue
        if nm.lower() in seen_pkgs:
            raise ValueError(f"Duplicate package name: {nm}")
        seen_pkgs.add(nm.lower())
        _items = []
        for _it in _pk.get("items") or []:
            _itd = _it or {}
            _svc_name = str(_itd.get("service_name", "") or "").strip()
            # In merge mode the referenced service may already live in the DB
            # without being part of the uploaded file.
            if _svc_name and _svc_name.lower() not in seen_svc and not _merge_mode:
                raise ValueError(f"Package '{nm}' references unknown service: {_svc_name}")
            _up = _itd.get("unit_price")
            _items.append(
                {
                    "service_name": _svc_name,
                    "description": str(_itd.get("description", "") or ""),
                    "quantity": _seed_float(_itd.get("quantity", 1) if _itd.get("quantity") not in (None, "") else 1, "quantity"),
                    "unit_price": None if _up in (None, "") else _seed_float(_up, "unit_price"),
                    "taxable": None if _itd.get("taxable") is None else _seed_truthy(_itd.get("taxable"), 1),
                    "sort_order": _seed_int(_itd.get("sort_order", 0) or 0, "sort_order"),
                }
            )
        norm_packages.append(
            {
                "name": nm,
                "description": str(_pk.get("description", "") or ""),
                "active": _seed_truthy(_pk.get("active", 1), 1),
                "image_path": str(_pk.get("image_path", "") or ""),
                "is_public": _seed_truthy(_pk.get("is_public"), 0),
                "items": _items,
            }
        )

    _allow_settings = _seed_settings_allowlist()
    norm_settings = {}
    rejected_settings = []
    for _k, _v in (seed_settings or {}).items():
        if _k not in _allow_settings:
            continue
        if isinstance(_v, bool):
            _raw = "true" if _v else "false"
        elif _v is None:
            _raw = ""
        else:
            _raw = str(_v)[:4000]
        _val, _err = _validate_setting(str(_k), _raw)
        if _err:
            rejected_settings.append({"key": str(_k), "error": _err})
            continue
        norm_settings[str(_k)] = _val

    if _merge_mode:
        _merge_stats, _added_meal_ids = _merge_seed_config_into_db(
            rooms=norm_rooms,
            rate_plans=norm_plans,
            inventory=norm_inv,
            expense_categories=norm_cats,
            meals=norm_meals,
            activities=norm_activities,
            services=norm_services,
            packages=norm_packages,
            settings=norm_settings,
            rate_rules_skipped=_rate_rules_declared,
        )
        # Only newly inserted meals need the sellable-item/recipe projection:
        # existing meals may be referenced by POS/booking rows and stay untouched.
        try:
            if _added_meal_ids:
                conn2 = db.connect()
                for _meal_id in _added_meal_ids:
                    row = conn2.execute(
                        "SELECT id, name, category, selling_price FROM meals WHERE id=?", (_meal_id,)
                    ).fetchone()
                    if row is None:
                        continue
                    ings = [
                        dict(r)
                        for r in conn2.execute(
                            "SELECT inventory_item_id, qty_per_sale, note FROM meal_ingredients WHERE meal_id=?",
                            (_meal_id,),
                        ).fetchall()
                    ]
                    with db.transaction() as c2:
                        _sync_meal_to_inventory(
                            c2,
                            row["id"],
                            row["name"],
                            row["category"] or "Meals",
                            float(row["selling_price"] or 0),
                            ings,
                        )
        except Exception:
            pass

        # Project merged legacy master data into the unified catalog (idempotent:
        # existing product rows are kept, only missing ones are added).
        try:
            from app_core.services.products import sync_catalog_from_legacy

            with db.transaction() as conn:
                sync_catalog_from_legacy(conn)
        except Exception:
            pass  # best-effort projection; legacy tables stay authoritative

        summary = {
            "mode": "merge",
            "rooms": len(norm_rooms),
            "rooms_added": _merge_stats["rooms_added"],
            "rooms_updated": _merge_stats["rooms_updated"],
            "rate_plans": len(norm_plans),
            "rate_plans_added": _merge_stats["rate_plans_added"],
            "rate_plans_updated": _merge_stats["rate_plans_updated"],
            "inventory": len(norm_inv),
            "inventory_added": _merge_stats["inventory_added"],
            "inventory_updated": _merge_stats["inventory_updated"],
            "inventory_preserved": _merge_stats["inventory_updated"],
            "expense_categories": len(norm_cats),
            "expense_categories_added": _merge_stats["expense_categories_added"],
            "meals": len(norm_meals),
            "meals_added": _merge_stats["meals_added"],
            "meals_skipped": _merge_stats["meals_skipped"],
            "activities": len(norm_activities),
            "activities_added": _merge_stats["activities_added"],
            "activities_skipped": _merge_stats["activities_skipped"],
            "rate_rules": 0,
            "rate_rules_skipped": _merge_stats["rate_rules_skipped"],
            "service_catalog": len(norm_services),
            "service_catalog_added": _merge_stats["service_catalog_added"],
            "service_catalog_skipped": _merge_stats["service_catalog_skipped"],
            "packages": len(norm_packages),
            "packages_added": _merge_stats["packages_added"],
            "packages_skipped": _merge_stats["packages_skipped"],
            "settings": len(norm_settings),
            "settings_rejected": len(rejected_settings),
        }
        _audit("seed_config_import", "db", "", json.dumps(summary, ensure_ascii=False))
        result = {"ok": True, "summary": summary}
        if rejected_settings:
            result["settings_rejected"] = rejected_settings
        return result

    _preserved_inventory = 0
    try:
        with db.transaction() as conn:
            conn.execute("DELETE FROM meal_ingredients")
            conn.execute("DELETE FROM meals")
            conn.execute("DELETE FROM recipe_components")
            # Batches/logs are movement history, not master data. Keep every
            # item that has real movement (it is upserted below with its stock
            # untouched) and only clear the seed-generated opening balances of
            # untouched items so the imported inventory can replace them.
            _movement_item_ids = _inventory_movement_item_ids(conn)
            if _movement_item_ids:
                _ph = ",".join("?" for _ in _movement_item_ids)
                _ids = tuple(sorted(_movement_item_ids))
                conn.execute(f"DELETE FROM inventory_logs WHERE item_id NOT IN ({_ph})", _ids)  # nosec B608 - placeholders only; values bound
                conn.execute(f"DELETE FROM inventory_batches WHERE item_id NOT IN ({_ph})", _ids)  # nosec B608 - placeholders only; values bound
                conn.execute(f"DELETE FROM inventory WHERE id NOT IN ({_ph})", _ids)  # nosec B608 - placeholders only; values bound
            else:
                conn.execute("DELETE FROM inventory_logs")
                conn.execute("DELETE FROM inventory_batches")
                conn.execute("DELETE FROM inventory")
            conn.execute("DELETE FROM expense_categories")
            try:
                conn.execute("DELETE FROM rate_rules")
            except Exception:
                pass
            conn.execute("DELETE FROM rate_plans")
            conn.execute("DELETE FROM rooms")
            try:
                conn.execute("DELETE FROM activities")
            except Exception:
                pass
            try:
                conn.execute("DELETE FROM package_items")
                conn.execute("DELETE FROM packages")
            except Exception:
                pass
            try:
                conn.execute("DELETE FROM service_catalog")
            except Exception:
                pass

            seed_tenant_id = _current_tenant_id_safe()
            for r in norm_rooms:
                room_type_id = _ensure_seed_room_type(conn, r["room_type"], seed_tenant_id)
                try:
                    conn.execute(
                        """INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status,
                                              description, capacity_guests, amenities, size_sqm, image_path,
                                              gallery_json, sort_order, is_public, included_guests, extra_guest_price,
                                              tenant_id, room_type_id)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            r["room_number"],
                            r["room_type"],
                            r["base_price"],
                            r["housekeeping_status"],
                            r["description"],
                            r["capacity_guests"],
                            r["amenities"],
                            r["size_sqm"],
                            r["image_path"],
                            json.dumps(r["gallery_keys"], ensure_ascii=False),
                            r["sort_order"],
                            r["is_public"],
                            r["included_guests"],
                            r["extra_guest_price"],
                            seed_tenant_id,
                            room_type_id,
                        ),
                    )
                except Exception:
                    conn.execute(
                        "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status, tenant_id, room_type_id) VALUES (?, ?, ?, ?, ?, ?)",
                        (r["room_number"], r["room_type"], r["base_price"], r["housekeeping_status"], seed_tenant_id, room_type_id),
                    )
            plan_id_by_name = {}
            for pl in norm_plans:
                _cur = conn.execute(
                    "INSERT INTO rate_plans (name, price_modifier) VALUES (?, ?)", (pl["name"], pl["price_modifier"])
                )
                plan_id_by_name[pl["name"]] = _cur.lastrowid
            for rr in norm_rules:
                try:
                    conn.execute(
                        """INSERT INTO rate_rules (name, rate_plan_id, room_type, source, market_segment,
                                                   start_date, end_date, min_nights, max_nights,
                                                   adjustment_type, adjustment_value, priority, active)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            rr["name"],
                            plan_id_by_name.get(rr["rate_plan_name"]),
                            rr["room_type"],
                            rr["source"],
                            rr["market_segment"],
                            rr["start_date"],
                            rr["end_date"],
                            rr["min_nights"],
                            rr["max_nights"],
                            rr["adjustment_type"],
                            rr["adjustment_value"],
                            rr["priority"],
                            rr["active"],
                        ),
                    )
                except Exception:
                    pass
            for it in norm_inv:
                _existing_inv = conn.execute(
                    "SELECT id FROM inventory WHERE item_name=?", (it["item_name"],)
                ).fetchone()
                if _existing_inv is not None:
                    # Kept because it has movement history: refresh master
                    # fields only. Stock is owned by the batch ledger, and a new
                    # opening batch would double-count it.
                    _preserved_inventory += 1
                    try:
                        conn.execute(
                            """UPDATE inventory SET category=?, unit=?, unit_cost=?, selling_price=?,
                                     low_stock_threshold=?, overstock_threshold=?, active=?, sku=?, barcode=?,
                                     barcode_type=?, track_batches=?, shelf_life_days=?, default_supplier=?,
                                     description=?, image_path=?, is_public=?
                               WHERE id=?""",
                            (
                                it["category"],
                                it["unit"],
                                it["unit_cost"],
                                it["selling_price"],
                                it["low_stock_threshold"],
                                it["overstock_threshold"],
                                it["active"],
                                it.get("sku"),
                                it.get("barcode"),
                                it.get("barcode_type", "code128"),
                                int(it.get("track_batches", 0) or 0),
                                it.get("shelf_life_days"),
                                it.get("default_supplier", ""),
                                it.get("description", ""),
                                it.get("image_path", ""),
                                it.get("is_public", 0),
                                _existing_inv["id"],
                            ),
                        )
                    except Exception:
                        conn.execute(
                            """UPDATE inventory SET category=?, unit=?, unit_cost=?, selling_price=?,
                                     low_stock_threshold=?, overstock_threshold=?, active=?
                               WHERE id=?""",
                            (
                                it["category"],
                                it["unit"],
                                it["unit_cost"],
                                it["selling_price"],
                                it["low_stock_threshold"],
                                it["overstock_threshold"],
                                it["active"],
                                _existing_inv["id"],
                            ),
                        )
                    continue
                _inv_params = (
                    it["item_name"],
                    it["category"],
                    it["stock_qty"],
                    it["unit"],
                    it["unit_cost"],
                    it["selling_price"],
                    it["low_stock_threshold"],
                    it["overstock_threshold"],
                    it["active"],
                    it.get("sku"),
                    it.get("barcode"),
                    it.get("barcode_type", "code128"),
                    int(it.get("track_batches", 0) or 0),
                    it.get("shelf_life_days"),
                    it.get("default_supplier", ""),
                )
                try:
                    conn.execute(
                        """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active,
                                                 sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier,
                                                 description, image_path, is_public)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (*_inv_params, it.get("description", ""), it.get("image_path", ""), it.get("is_public", 0)),
                    )
                except Exception:
                    conn.execute(
                        """INSERT INTO inventory (item_name, category, stock_qty, unit, unit_cost, selling_price, low_stock_threshold, overstock_threshold, active,
                                                 sku, barcode, barcode_type, track_batches, shelf_life_days, default_supplier)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        _inv_params,
                    )
                item_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                qty = float(it.get("stock_qty") or 0)
                _create_opening_stock_batch(
                    conn,
                    item_id,
                    it["item_name"],
                    qty,
                    float(it.get("unit_cost") or 0),
                    barcode_type=it.get("barcode_type", "code128"),
                    shelf_life_days=it.get("shelf_life_days"),
                    supplier=it.get("default_supplier", ""),
                    reference="seed_import",
                    notes="Seed/import opening stock",
                    log_reference="seed import opening batch",
                    lot_code=f"SEED-{item_id}",
                )

            for c in norm_cats:
                conn.execute("INSERT OR IGNORE INTO expense_categories (category_name) VALUES (?)", (c,))
            for a in norm_activities:
                try:
                    conn.execute(
                        """INSERT OR IGNORE INTO activities (name, description, category, unit_price, active, image_path, is_public, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (
                            a["name"],
                            a["description"],
                            a["category"],
                            float(a["unit_price"] or 0),
                            int(a["active"] or 0),
                            a.get("image_path", ""),
                            a.get("is_public", 0),
                        ),
                    )
                except Exception:
                    try:
                        conn.execute(
                            """INSERT OR IGNORE INTO activities (name, description, category, unit_price, active, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                            (
                                a["name"],
                                a["description"],
                                a["category"],
                                float(a["unit_price"] or 0),
                                int(a["active"] or 0),
                            ),
                        )
                    except Exception:
                        pass

            inv_name_to_id = {
                r["item_name"].strip().lower(): r["id"]
                for r in conn.execute("SELECT id, item_name FROM inventory").fetchall()
            }
            svc_id_by_name = {}
            for sv in norm_services:
                _svc_cur = None
                try:
                    _svc_cur = conn.execute(
                        """INSERT INTO service_catalog (name, description, category, unit_price, taxable, active, image_path, is_public, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (
                            sv["name"],
                            sv["description"],
                            sv["category"],
                            sv["unit_price"],
                            sv["taxable"],
                            sv["active"],
                            sv.get("image_path", ""),
                            sv.get("is_public", 0),
                        ),
                    )
                except Exception:
                    _svc_cur = conn.execute(
                        """INSERT INTO service_catalog (name, description, category, unit_price, taxable, active, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (
                            sv["name"],
                            sv["description"],
                            sv["category"],
                            sv["unit_price"],
                            sv["taxable"],
                            sv["active"],
                        ),
                    )
                svc_id_by_name[sv["name"].lower()] = _svc_cur.lastrowid
            for pk in norm_packages:
                _pkg_cur = None
                try:
                    _pkg_cur = conn.execute(
                        """INSERT INTO packages (name, description, active, image_path, is_public, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (pk["name"], pk["description"], pk["active"], pk.get("image_path", ""), pk.get("is_public", 0)),
                    )
                except Exception:
                    _pkg_cur = conn.execute(
                        """INSERT INTO packages (name, description, active, created_at, updated_at)
                           VALUES (?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (pk["name"], pk["description"], pk["active"]),
                    )
                _pkg_id = _pkg_cur.lastrowid
                for _it in pk["items"]:
                    try:
                        conn.execute(
                            """INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order)
                               VALUES (?, ?, ?, ?, ?, ?, ?)""",
                            (
                                _pkg_id,
                                svc_id_by_name.get(_it["service_name"].lower()) if _it["service_name"] else None,
                                _it["description"],
                                _it["quantity"],
                                _it["unit_price"],
                                _it["taxable"],
                                _it["sort_order"],
                            ),
                        )
                    except Exception:
                        pass
            for _sk, _sv in norm_settings.items():
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_sk, _sv)
                )

            for m in norm_meals:
                try:
                    cur = conn.execute(
                        """INSERT INTO meals (name, description, preparation, selling_price, category, active, image_path, is_public, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (
                            m["name"],
                            m["description"],
                            m["preparation"],
                            m["selling_price"],
                            m["category"],
                            m["active"],
                            m.get("image_path", ""),
                            m.get("is_public", 1),
                        ),
                    )
                except Exception:
                    cur = conn.execute(
                        """INSERT INTO meals (name, description, preparation, selling_price, category, active, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))""",
                        (m["name"], m["description"], m["preparation"], m["selling_price"], m["category"], m["active"]),
                    )
                meal_id = cur.lastrowid
                for ing in m["ingredients"]:
                    iid = inv_name_to_id.get(ing["inventory_item_name"].strip().lower())
                    if iid is None:
                        raise ValueError(
                            f"Meal '{m['name']}' ingredient not found in inventory: {ing['inventory_item_name']}"
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO meal_ingredients (meal_id, inventory_item_id, qty_per_sale, note) VALUES (?, ?, ?, ?)",
                        (meal_id, iid, float(ing["qty_per_sale"] or 0), ing["note"] or ""),
                    )
    except Exception:
        raise

    try:
        conn2 = db.connect()
        for row in conn2.execute("SELECT id, name, category, selling_price FROM meals").fetchall():
            ings = [
                dict(r)
                for r in conn2.execute(
                    "SELECT inventory_item_id, qty_per_sale, note FROM meal_ingredients WHERE meal_id=?", (row["id"],)
                ).fetchall()
            ]
            with db.transaction() as c2:
                _sync_meal_to_inventory(
                    c2, row["id"], row["name"], row["category"] or "Meals", float(row["selling_price"] or 0), ings
                )
    except Exception:
        pass

    # Re-project the replaced legacy master data into the unified catalog
    # (seed import deletes/reinserts legacy rows with new ids).
    try:
        from app_core.services.products import sync_catalog_from_legacy

        with db.transaction() as conn:
            sync_catalog_from_legacy(conn)
    except Exception:
        pass  # best-effort projection; legacy tables stay authoritative

    summary = {
        "mode": "replace",
        "rooms": len(norm_rooms),
        "rate_plans": len(norm_plans),
        "inventory": len(norm_inv),
        "inventory_preserved": _preserved_inventory,
        "expense_categories": len(norm_cats),
        "meals": len(norm_meals),
        "activities": len(norm_activities),
        "rate_rules": len(norm_rules),
        "service_catalog": len(norm_services),
        "packages": len(norm_packages),
        "settings": len(norm_settings),
        "settings_rejected": len(rejected_settings),
    }
    _audit("seed_config_import", "db", "", json.dumps(summary, ensure_ascii=False))
    result = {"ok": True, "summary": summary}
    if rejected_settings:
        result["settings_rejected"] = rejected_settings
    return result


# ═══════════════════════════════════════════════════════════════════════════
# ROOMS (master data management)
# ═══════════════════════════════════════════════════════════════════════════


def add_room(room_number, room_type="", base_price=0.0, housekeeping_status="Clean", *, capacity_guests=None, included_guests=None, extra_guest_price=None, type_id=None, room_type_id=None):
    rn = str(room_number or "").strip()
    tid = type_id if type_id is not None else room_type_id
    rt = str(room_type or "").strip()
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        pass

    def _row_value(row, key, index, default=None):
        try:
            if hasattr(row, "keys") and key in row.keys():
                return row[key]
        except Exception:
            pass
        try:
            return row[index]
        except Exception:
            return default

    # Resolve room type from type_id when provided (preferred; the settings
    # form always sends it). The type must exist, belong to this tenant (or
    # the legacy default tenant), and be active.
    if tid not in (None, ""):
        try:
            tid_int = int(tid)
        except (TypeError, ValueError):
            raise ValueError("Room type is required.")
        rtype_row = db.connect().execute(
            "SELECT id, name, active, tenant_id FROM room_types WHERE id=?", (tid_int,)
        ).fetchone()
        if rtype_row is None:
            raise ValueError("Room type is required.")
        row_tenant = str(_row_value(rtype_row, "tenant_id", 3, "") or "").strip()
        if row_tenant and row_tenant not in (str(tenant_id), "local-default"):
            raise ValueError("Room type is required.")
        if int(_row_value(rtype_row, "active", 2, 1) or 0) == 0:
            raise ValueError("Room type is inactive.")
        rt = str(_row_value(rtype_row, "name", 1, "") or "").strip()
        if not rt:
            raise ValueError("Room type is required.")
        tid = tid_int
    else:
        # Compatibility for programmatic/legacy callers that pass only the
        # label: resolve the label to a real, active room_type row (creating
        # it when absent) so the inserted room always carries a valid
        # room_type_id. The web form no longer sends free text.
        if not rt:
            raise ValueError("Room type is required.")
        existing_rt = db.connect().execute(
            "SELECT id, name, active, tenant_id FROM room_types WHERE name=? AND tenant_id=? LIMIT 1",
            (rt, tenant_id),
        ).fetchone()
        if existing_rt is None:
            existing_rt = db.connect().execute(
                "SELECT id, name, active, tenant_id FROM room_types WHERE name=? LIMIT 1", (rt,)
            ).fetchone()
        if existing_rt is not None:
            if int(_row_value(existing_rt, "active", 2, 1) or 0) == 0:
                raise ValueError("Room type is inactive.")
            tid = int(_row_value(existing_rt, "id", 0) or 0)
            rt = str(_row_value(existing_rt, "name", 1, rt) or rt).strip()
        else:
            with db.transaction() as _c:
                _c.execute(
                    "INSERT OR IGNORE INTO room_types (name, active, tenant_id) VALUES (?, 1, ?)",
                    (rt, tenant_id),
                )
            created_rt = db.connect().execute(
                "SELECT id FROM room_types WHERE name=? LIMIT 1", (rt,)
            ).fetchone()
            if created_rt is None:
                raise ValueError("Room type is required.")
            tid = int(_row_value(created_rt, "id", 0) or 0)
    if tid in (None, ""):
        raise ValueError("Room type is required.")
    if not rn:
        raise ValueError("Room number is required.")
    if not rt:
        raise ValueError("Room type is required.")
    try:
        price = float(base_price)
    except Exception:
        raise ValueError("Base price must be a number.")
    if price < 0:
        raise ValueError("Base price cannot be negative.")
    cap_val = None
    if capacity_guests not in (None, ""):
        try:
            cap_val = int(capacity_guests)
        except Exception:
            raise ValueError("Capacity must be a number.")
        if cap_val < 1:
            raise ValueError("Capacity must be at least 1 guest.")
    # Included guests default to the room capacity (NULL sentinel); 0 also
    # means "use capacity".
    inc_val = None
    if included_guests not in (None, ""):
        try:
            inc_val = int(included_guests)
        except Exception:
            raise ValueError("Included guests must be a number.")
        if inc_val < 0:
            raise ValueError("Included guests cannot be negative.")
        if inc_val == 0:
            inc_val = None
    extra_val = 0.0
    if extra_guest_price not in (None, ""):
        try:
            extra_val = float(extra_guest_price)
        except Exception:
            raise ValueError("Extra guest price must be a number.")
        if extra_val < 0:
            raise ValueError("Extra guest price cannot be negative.")
        extra_val = round(extra_val, 2)
    # Entitlement check (additive; local mode allows)
    try:
        from app_core.entitlements import check_limit
    except Exception:
        check_limit = None
    if check_limit is not None:
        try:
            _ent = check_limit("rooms", requested=1)
        except Exception:
            _ent = {"allowed": True}
        if not _ent.get("allowed"):
            raise ValueError(
                f"Room limit reached (plan={_ent.get('plan')}, current={_ent.get('current')}, limit={_ent.get('limit')})."
            )
    status = str(housekeeping_status or "Clean").strip() or "Clean"
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        pass
    try:
        with db.transaction() as conn:
            # Single canonical insert on the migrated schema. There are no
            # weaker fallback INSERTs: a room is never created without its
            # tenant, pricing columns, and room_type_id.
            cur = conn.execute(
                "INSERT INTO rooms (room_number, room_type, base_price, housekeeping_status, tenant_id, capacity_guests, included_guests, extra_guest_price, room_type_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rn, rt, price, status, tenant_id, cap_val if cap_val is not None else 2, inc_val, extra_val, tid),
            )
            rid = cur.lastrowid
    except sqlite3.IntegrityError as exc:
        message = str(exc).lower()
        if "rooms.room_number" in message or "unique" in message:
            raise ValueError(f"Room number already exists in this tenant: {rn}") from exc
        if "room_type_id" in message:
            raise ValueError("Room type is required.") from exc
        raise
    _audit("room_add", "room", str(rid), rn)
    return rid


def delete_room(room_id):
    rid = int(room_id)
    row = db.connect().execute("SELECT id, room_number FROM rooms WHERE id=?", (rid,)).fetchone()
    if not row:
        raise ValueError("Room not found.")
    ref = db.connect().execute("SELECT 1 FROM reservations WHERE room_id=? LIMIT 1", (rid,)).fetchone()
    if ref:
        raise ValueError("Cannot delete room: it is referenced by reservations.")
    try:
        with db.transaction() as conn:
            conn.execute("DELETE FROM rooms WHERE id=?", (rid,))
    except sqlite3.IntegrityError:
        raise ValueError("Cannot delete room: it is referenced by other records.")
    _audit("room_delete", "room", str(rid), row["room_number"])
    return True


# ═══════════════════════════════════════════════════════════════════════════
# ROOM TYPES
# ═══════════════════════════════════════════════════════════════════════════


def get_room_types(active_only=False):
    conn = db.connect()
    sql = "SELECT id, name, description, active, tenant_id, created_at, updated_at FROM room_types"
    params = ()
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY name"
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) if hasattr(r, "keys") else {
        "id": r[0], "name": r[1], "description": r[2], "active": r[3],
        "tenant_id": r[4], "created_at": r[5], "updated_at": r[6],
    } for r in rows]


def get_room_type(type_id):
    try:
        tid = int(type_id)
    except (TypeError, ValueError):
        return None
    row = db.connect().execute(
        "SELECT id, name, description, active, tenant_id, created_at, updated_at FROM room_types WHERE id=?",
        (tid,),
    ).fetchone()
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return {"id": row[0], "name": row[1], "description": row[2], "active": row[3],
            "tenant_id": row[4], "created_at": row[5], "updated_at": row[6]}


def add_room_type(name, description="", active=1, password=None):
    nm = str(name or "").strip()
    if not nm:
        raise ValueError("Room type name is required.")
    # password gate (reuse service password convention) is enforced at route level;
    # here we keep a light check for consistency with other add_* helpers.
    try:
        conn = db.connect()
        existing = conn.execute("SELECT 1 FROM room_types WHERE name=?", (nm,)).fetchone()
        if existing:
            raise ValueError("Room type already exists.")
        with db.transaction() as c:
            c.execute(
                "INSERT INTO room_types (name, description, active) VALUES (?, ?, ?)",
                (nm, str(description or "").strip(), 1 if active else 0),
            )
            rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        _audit("room_type_add", "room_type", str(rid), nm)
        return rid
    except sqlite3.IntegrityError:
        raise ValueError("Room type already exists.")


def update_room_type_entity(type_id, name=None, description=None, active=None):
    tid = int(type_id)
    row = get_room_type(tid)
    if row is None:
        raise ValueError("Room type not found.")
    nm = row["name"] if name is None else str(name or "").strip()
    if not nm:
        raise ValueError("Room type name is required.")
    desc = row["description"] if description is None else str(description or "").strip()
    act = row["active"] if active is None else (1 if active else 0)
    # uniqueness check
    dup = db.connect().execute(
        "SELECT 1 FROM room_types WHERE name=? AND id<>?", (nm, tid)
    ).fetchone()
    if dup:
        raise ValueError("Room type already exists.")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE room_types SET name=?, description=?, active=?, updated_at=datetime('now','localtime') WHERE id=?",
            (nm, desc, act, tid),
        )
    _audit("room_type_update", "room_type", str(tid), nm)
    return True


def deactivate_room_type(type_id):
    return update_room_type_entity(type_id, active=0)


def delete_room_type(type_id):
    tid = int(type_id)
    # block if referenced by rooms
    ref = db.connect().execute("SELECT 1 FROM rooms WHERE room_type_id=? LIMIT 1", (tid,)).fetchone()
    if ref:
        raise ValueError("Cannot delete room type: it is referenced by rooms.")
    with db.transaction() as conn:
        conn.execute("DELETE FROM room_types WHERE id=?", (tid,))
    _audit("room_type_delete", "room_type", str(tid), "")
    return True


# ═══════════════════════════════════════════════════════════════════════════
# UI HELPERS
# ═══════════════════════════════════════════════════════════════════════════


def fmt(x, unit=CURRENCY):
    return f"{x:,.2f} {unit}"



def selected_id(table):
    if table.row_count == 0:
        return None
    try:
        return int(table.get_row_at(table.cursor_row)[0])
    except (ValueError, TypeError, IndexError):
        return None


def safe_action(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(self, event):
        try:
            fn(self, event)
        except PermissionError:
            self.app.notify(t("Wrong super password."), severity="error")
        except Exception as e:
            self.app.notify(str(e), severity="error")

    return wrapper


# ═══════════════════════════════════════════════════════════════════════════
# CASH SHIFTS / REGISTER & NIGHT AUDIT (P4 foundations, additive)
# ═══════════════════════════════════════════════════════════════════════════


def get_open_cash_shift():
    try:
        row = db.connect().execute("SELECT * FROM cash_shifts WHERE status='open' ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def list_cash_shifts(limit=100):
    try:
        rows = (
            db.connect().execute("SELECT * FROM cash_shifts ORDER BY id DESC LIMIT ?", (int(limit or 100),)).fetchall()
        )
        return [dict(r) for r in rows]
    except Exception:
        return []


def list_cash_movements(shift_id):
    try:
        rows = (
            db.connect()
            .execute("SELECT * FROM cash_movements WHERE shift_id=? ORDER BY id DESC", (int(shift_id),))
            .fetchall()
        )
        return [dict(r) for r in rows]
    except Exception:
        return []


def open_cash_shift(name="", opening_float=0.0, notes="", opened_by=""):
    if get_open_cash_shift():
        raise ValueError("A cash shift is already open. Close it before opening a new one.")
    try:
        opening_float = round(float(opening_float or 0), 2)
    except Exception:
        opening_float = 0.0
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO cash_shifts (name, status, opening_float, expected_cash, notes, opened_by)
               VALUES (?, 'open', ?, ?, ?, ?)""",
            (
                (name or "").strip() or f"Shift {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                opening_float,
                opening_float,
                (notes or "").strip(),
                (opened_by or "").strip(),
            ),
        )
        sid = cur.lastrowid
    _audit("cash_shift_open", "cash_shift", sid, f"float={opening_float}")
    return sid


def add_cash_movement(shift_id, movement_type, amount, method="Cash", reference="", notes=""):
    sid = int(shift_id)
    shift = db.connect().execute("SELECT * FROM cash_shifts WHERE id=?", (sid,)).fetchone()
    if not shift:
        raise ValueError("Cash shift not found.")
    if shift["status"] != "open":
        raise ValueError("Cash shift is not open.")
    movement_type = (movement_type or "").strip().lower() or "adjustment"
    try:
        amount = round(float(amount or 0), 2)
    except Exception:
        raise ValueError("Invalid amount.")
    if movement_type in ("cash_in", "float_in", "deposit") and amount < 0:
        amount = abs(amount)
    if movement_type in ("cash_out", "float_out", "drop", "expense") and amount > 0:
        amount = -abs(amount)
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO cash_movements (shift_id, movement_type, amount, method, reference, notes)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (sid, movement_type, amount, (method or "Cash"), (reference or "").strip(), (notes or "").strip()),
        )
        conn.execute(
            "UPDATE cash_shifts SET expected_cash = COALESCE(opening_float,0) + COALESCE((SELECT SUM(amount) FROM cash_movements WHERE shift_id=?),0) WHERE id=?",
            (sid, sid),
        )
    _audit("cash_movement_add", "cash_shift", sid, f"{movement_type} {amount}")
    return sid


def close_cash_shift(shift_id, counted_cash=None, notes="", closed_by=""):
    sid = int(shift_id)
    shift = db.connect().execute("SELECT * FROM cash_shifts WHERE id=?", (sid,)).fetchone()
    if not shift:
        raise ValueError("Cash shift not found.")
    if shift["status"] != "open":
        return sid
    expected = (
        db.connect()
        .execute(
            "SELECT COALESCE(opening_float,0) + COALESCE((SELECT SUM(amount) FROM cash_movements WHERE shift_id=?),0) AS expected FROM cash_shifts WHERE id=?",
            (sid, sid),
        )
        .fetchone()["expected"]
    )
    try:
        expected = round(float(expected or 0), 2)
    except Exception:
        expected = round(float(shift["expected_cash"] or 0), 2)
    counted = None
    variance = None
    if counted_cash not in (None, ""):
        try:
            counted = round(float(counted_cash), 2)
            variance = round(counted - expected, 2)
        except Exception:
            counted = None
            variance = None
    with db.transaction() as conn:
        conn.execute(
            """UPDATE cash_shifts SET status='closed', closed_at=datetime('now','localtime'), expected_cash=?, counted_cash=?, variance=?, notes=TRIM(COALESCE(notes,'') || CASE WHEN ?<>'' AND COALESCE(notes,'')<>'' THEN char(10) ELSE '' END || ?), closed_by=?
               WHERE id=?""",
            (expected, counted, variance, (notes or "").strip(), (notes or "").strip(), (closed_by or "").strip(), sid),
        )
    _audit("cash_shift_close", "cash_shift", sid, f"expected={expected} counted={counted} variance={variance}")
    return sid


def get_cash_shift_reconciliation(shift_id):
    sid = int(shift_id)
    shift = db.connect().execute("SELECT * FROM cash_shifts WHERE id=?", (sid,)).fetchone()
    if not shift:
        raise ValueError("Cash shift not found.")
    d = dict(shift)
    try:
        movs = (
            db.connect()
            .execute("SELECT COALESCE(SUM(amount),0) AS total FROM cash_movements WHERE shift_id=?", (sid,))
            .fetchone()
        )
        d["movements_total"] = round(float(movs["total"] or 0), 2)
    except Exception:
        d["movements_total"] = 0.0
    try:
        rows = (
            db.connect()
            .execute(
                """SELECT id, reservation_id, amount, method, payment_type, at, reference, notes
               FROM payments WHERE shift_id=? AND voided_at IS NULL ORDER BY id""",
                (sid,),
            )
            .fetchall()
        )
        pays = [dict(r) for r in rows]
        cash_in = round(sum(float(p.get("amount") or 0) for p in pays if float(p.get("amount") or 0) > 0), 2)
        cash_out = round(sum(float(p.get("amount") or 0) for p in pays if float(p.get("amount") or 0) < 0), 2)
        d["linked_payments"] = pays
        d["linked_cash_in"] = cash_in
        d["linked_cash_out"] = cash_out
        d["linked_net"] = round(cash_in + cash_out, 2)
    except Exception:
        d["linked_payments"] = []
        d["linked_cash_in"] = 0.0
        d["linked_cash_out"] = 0.0
        d["linked_net"] = 0.0
    d["reconciled_expected_cash"] = round(
        float(d.get("opening_float") or 0) + float(d.get("movements_total") or 0) + float(d.get("linked_net") or 0), 2
    )
    return d


def list_night_audit_runs(limit=100):
    try:
        rows = (
            db.connect()
            .execute("SELECT * FROM night_audit_runs ORDER BY id DESC LIMIT ?", (int(limit or 100),))
            .fetchall()
        )
        return [dict(r) for r in rows]
    except Exception:
        return []


def run_night_audit(business_date=None, notes="", run_by=""):
    """Advisory night-audit snapshot (no hard locks). Richer checks for ops/cash/housekeeping/blocks."""
    if not business_date:
        business_date = datetime.now().strftime(DATE_FMT)
    conn_ro = db.connect()
    try:
        ops = get_front_desk_ops(business_date)
    except Exception:
        ops = {}
    try:
        ledger = get_general_ledger_summary()
    except Exception:
        ledger = {}
    exceptions = []
    checks = {}
    # front desk exceptions (arrivals/departures/in-house unpaid/dirty/not checked in/out)
    try:
        for e in ops.get("exceptions") or []:
            exceptions.append({"type": "front_desk", **(e if isinstance(e, dict) else {"detail": str(e)})})
    except Exception:
        pass
    # open shifts / reconciliation
    try:
        open_shift = get_open_cash_shift()
        checks["open_cash_shift"] = open_shift
        if open_shift:
            try:
                rec = get_cash_shift_reconciliation(open_shift["id"])
                checks["open_cash_shift_reconciliation"] = {
                    "id": rec.get("id"),
                    "reconciled_expected_cash": rec.get("reconciled_expected_cash"),
                    "linked_net": rec.get("linked_net"),
                    "counted_cash": rec.get("counted_cash"),
                    "variance": rec.get("variance"),
                }
            except Exception:
                pass
            exceptions.append(
                {
                    "type": "cash_shift",
                    "severity": "warning",
                    "detail": f"Cash shift #{open_shift.get('id')} is still open.",
                }
            )
    except Exception:
        checks["open_cash_shift"] = None
    # dirty/maintenance rooms and readiness
    try:
        hk_rows = conn_ro.execute(
            "SELECT housekeeping_status, COUNT(*) AS n FROM rooms GROUP BY housekeeping_status"
        ).fetchall()
        checks["housekeeping_status"] = {r["housekeeping_status"]: r["n"] for r in hk_rows}
        dirty_maint = sum(r["n"] for r in hk_rows if r["housekeeping_status"] in ("Dirty", "Maintenance"))
        if dirty_maint:
            exceptions.append(
                {"type": "housekeeping", "severity": "info", "detail": f"{dirty_maint} room(s) are Dirty/Maintenance."}
            )
    except Exception:
        checks["housekeeping_status"] = {}
    # pending/in-progress housekeeping tasks
    try:
        task_rows = conn_ro.execute("SELECT status, COUNT(*) AS n FROM housekeeping_tasks GROUP BY status").fetchall()
        checks["housekeeping_tasks"] = {r["status"]: r["n"] for r in task_rows}
        open_tasks = sum(r["n"] for r in task_rows if r["status"] in ("pending", "in_progress"))
        if open_tasks:
            exceptions.append(
                {
                    "type": "housekeeping_task",
                    "severity": "info",
                    "detail": f"{open_tasks} housekeeping task(s) pending/in progress.",
                }
            )
    except Exception:
        checks["housekeeping_tasks"] = {}
    # active room blocks
    try:
        blocks = conn_ro.execute("SELECT COUNT(*) AS n FROM room_blocks WHERE status='active'").fetchone()["n"]
        checks["active_room_blocks"] = int(blocks or 0)
        if blocks:
            exceptions.append(
                {"type": "room_block", "severity": "info", "detail": f"{int(blocks)} active room block(s) (OOO/OOS)."}
            )
    except Exception:
        checks["active_room_blocks"] = 0
    # unpaid in-house/reservations around business date (grounded)
    try:
        unpaid_inhouse = []
        for r in ops.get("in_house") or []:
            if float(r.get("balance_due") or 0) > 0.005:
                unpaid_inhouse.append(
                    {
                        "reservation_id": r.get("id"),
                        "guest_name": r.get("guest_name"),
                        "room_number": r.get("room_number"),
                        "balance_due": round(float(r.get("balance_due") or 0), 2),
                    }
                )
        checks["unpaid_in_house_count"] = len(unpaid_inhouse)
        if unpaid_inhouse:
            exceptions.append(
                {
                    "type": "finance",
                    "severity": "warning",
                    "detail": f"{len(unpaid_inhouse)} in-house reservation(s) have unpaid balance.",
                }
            )
    except Exception:
        checks["unpaid_in_house_count"] = 0
    # checked-out today but unpaid (operational risk)
    try:
        co_unpaid = []
        for r in ops.get("departures") or []:
            if (r.get("status") == "Checked Out") and float(r.get("balance_due") or 0) > 0.005:
                co_unpaid.append(
                    {
                        "reservation_id": r.get("id"),
                        "guest_name": r.get("guest_name"),
                        "balance_due": round(float(r.get("balance_due") or 0), 2),
                    }
                )
        checks["checked_out_unpaid_today_count"] = len(co_unpaid)
        if co_unpaid:
            exceptions.append(
                {
                    "type": "finance",
                    "severity": "warning",
                    "detail": f"{len(co_unpaid)} checked-out departure(s) still have unpaid balance.",
                }
            )
    except Exception:
        checks["checked_out_unpaid_today_count"] = 0
    summary = {
        "business_date": business_date,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "front_desk_counts": (ops.get("counts") or {}),
        "checks": checks,
        "ledger_summary": ledger,
        "exception_count": len(exceptions),
    }
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO night_audit_runs (business_date, status, completed_at, summary_json, exceptions_json, notes, run_by)
               VALUES (?, 'completed', datetime('now','localtime'), ?, ?, ?, ?)""",
            (
                business_date,
                json.dumps(summary, ensure_ascii=False, default=str),
                json.dumps(exceptions, ensure_ascii=False, default=str),
                (notes or "").strip(),
                (run_by or "").strip(),
            ),
        )
        rid = cur.lastrowid
    _audit("night_audit_run", "night_audit", rid, f"{business_date} exceptions={len(exceptions)}")
    return rid


# ═══════════════════════════════════════════════════════════════════════════
# USERS / ROLES / RBAC (P4 groundwork, additive, non-enforcing by default)
# ═══════════════════════════════════════════════════════════════════════════


def list_roles():
    try:
        rows = (
            db.connect()
            .execute("SELECT name, description, permissions_json, created_at FROM roles ORDER BY name")
            .fetchall()
        )
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["permissions"] = json.loads(d.get("permissions_json") or "[]")
            except Exception:
                d["permissions"] = []
            out.append(d)
        return out
    except Exception:
        return []


def list_users(active_only=False):
    try:
        q = "SELECT id, username, display_name, role, active, created_at, updated_at FROM users"
        if active_only:
            q += " WHERE active=1"
        q += " ORDER BY id DESC"
        return [dict(r) for r in db.connect().execute(q).fetchall()]
    except Exception:
        return []


def create_user(username, display_name="", role="staff", password="", active=True):
    username = (username or "").strip()
    if not username:
        raise ValueError("Username is required.")
    # Entitlement check (additive; local mode allows)
    try:
        from app_core.entitlements import check_limit
    except Exception:
        check_limit = None
    if check_limit is not None:
        try:
            _ent = check_limit("users", requested=1)
        except Exception:
            _ent = {"allowed": True}
        if not _ent.get("allowed"):
            raise ValueError(
                f"User limit reached (plan={_ent.get('plan')}, current={_ent.get('current')}, limit={_ent.get('limit')})."
            )
    display_name = (display_name or "").strip() or username
    role = (role or "staff").strip() or "staff"
    salt = secrets.token_hex(16)
    pw_hash = _scrypt_hash(password, salt) if password else ""
    tenant_id = "local-default"
    try:
        from app_core.tenant import get_current_tenant_id

        tenant_id = get_current_tenant_id() or "local-default"
    except Exception:
        pass
    with db.transaction() as conn:
        try:
            try:
                cur = conn.execute(
                    """INSERT INTO users (username, display_name, role, active, password_salt, password_hash, tenant_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (username, display_name, role, 1 if active else 0, salt, pw_hash, tenant_id),
                )
            except Exception:
                cur = conn.execute(
                    """INSERT INTO users (username, display_name, role, active, password_salt, password_hash)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (username, display_name, role, 1 if active else 0, salt, pw_hash),
                )
            uid = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A user with this username already exists.")
            raise
    _audit("user_create", "user", uid, username, actor_role="admin")
    return uid


def update_user(user_id, display_name=None, role=None, active=None, password=None):
    uid = int(user_id)
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ValueError("User not found.")
    vals = {
        "display_name": (display_name if display_name is not None else row["display_name"]),
        "role": (role if role is not None else row["role"]),
        "active": (active if active is not None else row["active"]),
        "password_salt": row["password_salt"],
        "password_hash": row["password_hash"],
    }
    if password not in (None, ""):
        salt = secrets.token_hex(16)
        vals["password_salt"] = salt
        vals["password_hash"] = _scrypt_hash(password, salt)
    with db.transaction() as conn:
        conn.execute(
            """UPDATE users SET display_name=?, role=?, active=?, password_salt=?, password_hash=?, updated_at=datetime('now','localtime')
               WHERE id=?""",
            (
                (vals["display_name"] or "").strip(),
                (vals["role"] or "staff").strip() or "staff",
                1 if vals["active"] else 0,
                vals["password_salt"],
                vals["password_hash"],
                uid,
            ),
        )
    _audit("user_update", "user", uid, str(vals.get("display_name") or ""), actor_role="admin")
    return uid


def verify_user_password(username, password):
    row = (
        db.connect()
        .execute("SELECT * FROM users WHERE username=? AND active=1", ((username or "").strip(),))
        .fetchone()
    )
    if not row or not password:
        return None
    salt = row["password_salt"] or ""
    stored = row["password_hash"] or ""
    if not salt or not stored:
        return None
    try:
        actual = _scrypt_hash(password, salt)
        if secrets.compare_digest(actual, stored):
            return {
                "id": row["id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
            }
    except Exception:
        return None
    return None


def permission_matches(granted, permission):
    """True when ``permission`` is covered by one of the granted entries.

    Entries are case-insensitive. ``"*"`` grants everything and ``"ns.*"``
    grants the whole namespace (``"reservations.*"`` matches both
    ``"reservations.read"`` and ``"reservations"``).
    """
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


def _role_permission_entries(role):
    """Raw permission entries stored for a role ([] when unknown/absent)."""
    try:
        row = (
            db.connect()
            .execute("SELECT permissions_json FROM roles WHERE lower(name)=lower(?)", (str(role or "").strip(),))
            .fetchone()
        )
    except Exception:
        return []
    if not row:
        return []
    try:
        raw = json.loads(row["permissions_json"] or "[]")
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [str(p).strip() for p in raw if str(p).strip()]


def _permission_catalog(extra=None):
    """Concrete permission names known to the app (from every role + extras)."""
    names = set()
    try:
        rows = db.connect().execute("SELECT permissions_json FROM roles").fetchall()
    except Exception:
        rows = []
    for row in rows:
        try:
            entries = json.loads(row["permissions_json"] or "[]")
        except Exception:
            continue
        for entry in entries or []:
            text = str(entry).strip()
            if text and text != "*" and not text.endswith(".*"):
                names.add(text)
    for entry in extra or ():
        text = str(entry or "").strip()
        if text and text != "*" and not text.endswith(".*"):
            names.add(text)
    return frozenset(names)


def expand_permissions(entries, catalog=None):
    """Expand role wildcards against the catalog of concrete permission names.

    Wildcard entries are kept in the result (so namespaces added later remain
    granted) and every catalog entry they cover is added as well.
    """
    catalog = (
        _permission_catalog() if catalog is None else frozenset(str(p).strip() for p in catalog if str(p).strip())
    )
    expanded = set()
    for entry in entries or ():
        text = str(entry or "").strip()
        if not text:
            continue
        expanded.add(text)
        if text == "*":
            expanded.update(catalog)
        elif text.endswith(".*"):
            prefix = text[:-1]
            expanded.update(p for p in catalog if p.startswith(prefix))
    return frozenset(expanded)


def _resolve_user_role(user):
    """Role for a user mapping / user id / username (or a bare role name)."""
    if isinstance(user, dict):
        return str(user.get("role") or "").strip()
    role_attr = getattr(user, "role", None)
    if role_attr:
        return str(role_attr).strip()
    if isinstance(user, int):
        try:
            row = db.connect().execute("SELECT role FROM users WHERE id=?", (int(user),)).fetchone()
        except Exception:
            row = None
        return str(row["role"] or "").strip() if row else ""
    text = str(user or "").strip()
    if not text:
        return ""
    try:
        row = db.connect().execute("SELECT role FROM users WHERE username=?", (text,)).fetchone()
    except Exception:
        row = None
    return str(row["role"] or "").strip() if row else text


def user_permissions(user, catalog=None):
    """Effective permission patterns for a user, honoring role wildcards.

    ``user`` may be a user mapping (``{"role": ...}`` as returned by
    verify_user_password/list_users), a user id, a username, or a role name.
    Permissions come from the RBAC ``roles`` table; ``"ns.*"`` entries are
    expanded against the known permission catalog while staying in the set as
    patterns. ``admin``/``owner`` and ``"*"`` grant everything; unknown
    users/roles yield an empty set.
    """
    role = _resolve_user_role(user)
    if not role:
        return frozenset()
    if role.strip().lower() in ("admin", "owner"):
        return frozenset({"*"})
    entries = _role_permission_entries(role)
    if not entries:
        return frozenset()
    return expand_permissions(entries, catalog)


def set_user_role(user_id, role, password):
    """Change a user's RBAC role after verifying the acting credential.

    ``password`` is the super-password proof (or ``"__session__"`` while the web
    session is unlocked). The role must exist in the populated ``roles`` table.
    Audited; returns the user id.
    """
    _require_super_password(password)
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        raise ValueError("A valid user id is required.")
    requested = str(role or "").strip()
    if not requested:
        raise ValueError("Role is required.")
    row = db.connect().execute("SELECT id, username, role FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ValueError("User not found.")
    try:
        known = [str(r["name"]) for r in db.connect().execute("SELECT name FROM roles").fetchall()]
    except Exception:
        known = []
    canonical = requested
    if known:
        match = next((name for name in known if name.lower() == requested.lower()), None)
        if match is None:
            raise ValueError(f"Unknown role {requested!r}; expected one of: {', '.join(sorted(known))}")
        canonical = match
    with db.transaction() as conn:
        conn.execute(
            "UPDATE users SET role=?, updated_at=datetime('now','localtime') WHERE id=?",
            (canonical, uid),
        )
    _audit("user_role_change", "user", uid, f"{row['role'] or ''} -> {canonical}", actor_role="admin")
    return uid


# ═══════════════════════════════════════════════════════════════════════════
# RESERVATION GROUPS (P5 foundation, additive)
# ═══════════════════════════════════════════════════════════════════════════


def list_reservation_groups(status="active"):
    try:
        q = "SELECT * FROM reservation_groups WHERE 1=1"
        params = []
        if status:
            q += " AND status=?"
            params.append(status)
        q += " ORDER BY id DESC"
        groups = [dict(r) for r in db.connect().execute(q, params).fetchall()]
        for g in groups:
            try:
                rows = (
                    db.connect()
                    .execute(
                        """SELECT rgm.*, r.guest_name, r.check_in_date, r.check_out_date, r.status AS reservation_status, rm.room_number
                       FROM reservation_group_members rgm
                       JOIN reservations r ON r.id = rgm.reservation_id
                       LEFT JOIN rooms rm ON rm.id = r.room_id
                       WHERE rgm.group_id=? ORDER BY r.check_in_date, r.id""",
                        (g["id"],),
                    )
                    .fetchall()
                )
                members = []
                totals = {"total_charges": 0.0, "total_paid": 0.0, "balance_due": 0.0}
                for x in rows:
                    m = dict(x)
                    try:
                        bd = get_balance_breakdown(m["reservation_id"]) or {}
                    except Exception:
                        bd = {}
                    tc = float(bd.get("total_charges") or 0)
                    tp = float(bd.get("total_paid") or 0)
                    balance_due = bd.get("balance_due")
                    bal = float(balance_due if balance_due is not None else (tc - tp))
                    m["total_charges"] = round(tc, 2)
                    m["total_paid"] = round(tp, 2)
                    m["balance_due"] = round(bal, 2)
                    totals["total_charges"] += tc
                    totals["total_paid"] += tp
                    totals["balance_due"] += bal
                    members.append(m)
                g["members"] = members
                g["member_count"] = len(members)
                g["totals"] = {k: round(v, 2) for k, v in totals.items()}
            except Exception:
                g["members"] = []
                g["member_count"] = 0
                g["totals"] = {"total_charges": 0.0, "total_paid": 0.0, "balance_due": 0.0}
        return groups
    except Exception:
        return []


def create_reservation_group(name, group_type="group", contact_name="", contact_phone="", contact_email="", notes=""):
    name = (name or "").strip()
    if not name:
        raise ValueError("Group name is required.")
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO reservation_groups (name, group_type, contact_name, contact_phone, contact_email, notes)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                name,
                (group_type or "group").strip() or "group",
                (contact_name or "").strip(),
                (contact_phone or "").strip(),
                (contact_email or "").strip(),
                (notes or "").strip(),
            ),
        )
        gid = cur.lastrowid
    _audit("reservation_group_create", "reservation_group", gid, name)
    return gid


def add_reservation_to_group(group_id, reservation_id, role="member", notes=""):
    gid = int(group_id)
    rid = int(reservation_id)
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM reservation_groups WHERE id=?", (gid,)).fetchone():
        raise ValueError("Reservation group not found.")
    if not conn.execute("SELECT 1 FROM reservations WHERE id=?", (rid,)).fetchone():
        raise ValueError("Reservation not found.")
    with db.transaction() as c2:
        try:
            c2.execute(
                "INSERT INTO reservation_group_members (group_id, reservation_id, role, notes) VALUES (?, ?, ?, ?)",
                (gid, rid, (role or "member").strip() or "member", (notes or "").strip()),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("Reservation is already in a group.")
            raise
    _audit("reservation_group_add_member", "reservation_group", gid, f"res={rid}")
    return gid


def remove_reservation_from_group(group_id, reservation_id):
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM reservation_group_members WHERE group_id=? AND reservation_id=?",
            (int(group_id), int(reservation_id)),
        )
    _audit("reservation_group_remove_member", "reservation_group", group_id, f"res={reservation_id}")
    return group_id


def get_reservation_group(group_id):
    gid = int(group_id)
    groups = list_reservation_groups(status="")
    for g in groups:
        if int(g.get("id") or 0) == gid:
            return g
    try:
        row = db.connect().execute("SELECT * FROM reservation_groups WHERE id=?", (gid,)).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def update_reservation_group(
    group_id,
    name=None,
    group_type=None,
    contact_name=None,
    contact_phone=None,
    contact_email=None,
    notes=None,
    status=None,
):
    gid = int(group_id)
    row = db.connect().execute("SELECT * FROM reservation_groups WHERE id=?", (gid,)).fetchone()
    if not row:
        raise ValueError("Reservation group not found.")
    vals = {
        "name": (name if name is not None else row["name"]),
        "group_type": (group_type if group_type is not None else row["group_type"]),
        "contact_name": (contact_name if contact_name is not None else row["contact_name"]),
        "contact_phone": (contact_phone if contact_phone is not None else row["contact_phone"]),
        "contact_email": (contact_email if contact_email is not None else row["contact_email"]),
        "notes": (notes if notes is not None else row["notes"]),
        "status": (status if status is not None else row["status"]),
    }
    vals["name"] = (vals["name"] or "").strip()
    if not vals["name"]:
        raise ValueError("Group name is required.")
    vals["group_type"] = (vals["group_type"] or "group").strip() or "group"
    vals["status"] = (vals["status"] or "active").strip() or "active"
    with db.transaction() as conn:
        conn.execute(
            """UPDATE reservation_groups SET name=?, group_type=?, contact_name=?, contact_phone=?, contact_email=?, notes=?, status=?
               WHERE id=?""",
            (
                vals["name"],
                vals["group_type"],
                (vals["contact_name"] or "").strip(),
                (vals["contact_phone"] or "").strip(),
                (vals["contact_email"] or "").strip(),
                (vals["notes"] or "").strip(),
                vals["status"],
                gid,
            ),
        )
    _audit("reservation_group_update", "reservation_group", gid, vals["name"])
    return gid


def report_reservation_group_folio(group_id):
    g = get_reservation_group(group_id)
    if not g:
        raise ValueError("Reservation group not found.")
    lines = [f"GROUP FOLIO SUMMARY  #{g.get('id')} {g.get('name')}", "=" * 60]
    lines.append(f"Type: {g.get('group_type')}   Status: {g.get('status')}")
    contact = " / ".join([x for x in [g.get("contact_name"), g.get("contact_phone"), g.get("contact_email")] if x])
    if contact:
        lines.append(f"Contact: {contact}")
    if g.get("notes"):
        lines.append(f"Notes: {g.get('notes')}")
    t = g.get("totals") or {}
    lines.append("")
    lines.append(
        f"TOTALS  Charges: {float(t.get('total_charges') or 0):.2f}   Paid: {float(t.get('total_paid') or 0):.2f}   Balance: {float(t.get('balance_due') or 0):.2f}"
    )
    lines.append("")
    lines.append("MEMBERS")
    lines.append("-" * 60)
    for m in g.get("members") or []:
        rid = m.get("reservation_id")
        lines.append(
            f"Res #{rid}  {m.get('guest_name', '')}  Room {m.get('room_number') or '-'}  [{m.get('reservation_status')}]  {m.get('check_in_date')} -> {m.get('check_out_date')}  Role: {m.get('role')}"
        )
        try:
            bd = get_balance_breakdown(rid) or {}
            lines.append(
                f"  Accommodation: {float(bd.get('accommodation_gross') or 0):.2f}  POS: {float(bd.get('pos_gross') or 0):.2f}  Services: {float(bd.get('services_gross') or 0):.2f}  Discounts: {float(bd.get('discounts_gross') or 0):.2f}"
            )
            dep = float(bd.get("deposits") or 0)
            ref = float(bd.get("refunds") or 0)
            pay_bits = f"  Charges: {float(bd.get('total_charges') or 0):.2f}  Net paid: {float(bd.get('total_paid') or 0):.2f}"
            if dep or ref:
                pay_bits += f" (deposits {dep:.2f}, refunds {ref:.2f})"
            pay_bits += f"  Balance: {float(bd.get('balance_due') or 0):.2f}"
            lines.append(pay_bits)
        except Exception:
            lines.append(
                f"  Charges: {float(m.get('total_charges') or 0):.2f}  Paid: {float(m.get('total_paid') or 0):.2f}  Balance: {float(m.get('balance_due') or 0):.2f}"
            )
        # package summary (best-effort)
        try:
            pkgs = list_reservation_packages(rid) or []
            applied = [p for p in pkgs if (p.get("status") or "").lower() == "applied"]
            if applied:
                lines.append(
                    f"  Packages: {len(applied)} applied (gross {sum(float(p.get('total_gross') or 0) for p in applied):.2f})"
                )
        except Exception:
            pass
        lines.append("")
    if not (g.get("members") or []):
        lines.append("(No members)")
    return "\n".join(lines).rstrip()


def get_reservation_group_membership(reservation_id):
    try:
        row = (
            db.connect()
            .execute(
                """SELECT g.id, g.name, g.group_type, g.status, m.role
               FROM reservation_group_members m
               JOIN reservation_groups g ON g.id = m.group_id
               WHERE m.reservation_id=?""",
                (int(reservation_id),),
            )
            .fetchone()
        )
        return dict(row) if row else None
    except Exception:
        return None


# ═══════════════════════════════════════════════════════════════════════════
# PACKAGES / BUNDLES (P5 foundation, additive)
# ═══════════════════════════════════════════════════════════════════════════


def list_packages(active_only=False):
    try:
        q = "SELECT * FROM packages"
        if active_only:
            q += " WHERE active=1"
        q += " ORDER BY active DESC, name, id"
        pkgs = [dict(r) for r in db.connect().execute(q).fetchall()]
        for pkg in pkgs:
            try:
                items = (
                    db.connect()
                    .execute(
                        """SELECT pi.*, sc.name AS service_name, sc.category AS service_category, sc.unit_price AS service_unit_price, sc.taxable AS service_taxable
                       FROM package_items pi LEFT JOIN service_catalog sc ON sc.id = pi.service_id
                       WHERE pi.package_id=? ORDER BY pi.sort_order, pi.id""",
                        (pkg["id"],),
                    )
                    .fetchall()
                )
                pkg["items"] = [dict(i) for i in items]
                total = 0.0
                for i in pkg["items"]:
                    price = i.get("unit_price") if i.get("unit_price") is not None else i.get("service_unit_price")
                    try:
                        price = float(price or 0)
                    except Exception:
                        price = 0.0
                    try:
                        qty = float(i.get("quantity") or 1)
                    except Exception:
                        qty = 1.0
                    total += price * qty
                pkg["estimated_total"] = round(total, 2)
            except Exception:
                pkg["items"] = []
                pkg["estimated_total"] = 0.0
        return pkgs
    except Exception:
        return []


def get_package(package_id):
    try:
        row = db.connect().execute("SELECT * FROM packages WHERE id=?", (int(package_id),)).fetchone()
        if not row:
            return None
        pkg = dict(row)
        items = (
            db.connect()
            .execute(
                """SELECT pi.*, sc.name AS service_name, sc.category AS service_category, sc.unit_price AS service_unit_price, sc.taxable AS service_taxable
               FROM package_items pi LEFT JOIN service_catalog sc ON sc.id = pi.service_id
               WHERE pi.package_id=? ORDER BY pi.sort_order, pi.id""",
                (pkg["id"],),
            )
            .fetchall()
        )
        pkg["items"] = [dict(i) for i in items]
        return pkg
    except Exception:
        return None


def create_package(name, description="", active=True):
    name = (name or "").strip()
    if not name:
        raise ValueError("Package name is required.")
    with db.transaction() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO packages (name, description, active) VALUES (?, ?, ?)",
                (name, (description or "").strip(), 1 if active else 0),
            )
            pid = cur.lastrowid
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A package with this name already exists.")
            raise
    _audit("package_create", "package", pid, name)
    return pid


def update_package(package_id, name=None, description=None, active=None):
    pid = int(package_id)
    row = db.connect().execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
    if not row:
        raise ValueError("Package not found.")
    vals = {
        "name": (name if name is not None else row["name"]),
        "description": (description if description is not None else row["description"]),
        "active": (active if active is not None else row["active"]),
    }
    vals["name"] = (vals["name"] or "").strip()
    if not vals["name"]:
        raise ValueError("Package name is required.")
    with db.transaction() as conn:
        try:
            conn.execute(
                "UPDATE packages SET name=?, description=?, active=?, updated_at=datetime('now','localtime') WHERE id=?",
                (vals["name"], (vals["description"] or "").strip(), 1 if vals["active"] else 0, pid),
            )
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise ValueError("A package with this name already exists.")
            raise
    _audit("package_update", "package", pid, vals["name"])
    return pid


def add_package_item(
    package_id, service_id=None, description="", quantity=1, unit_price=None, taxable=None, sort_order=0
):
    pid = int(package_id)
    if not db.connect().execute("SELECT 1 FROM packages WHERE id=?", (pid,)).fetchone():
        raise ValueError("Package not found.")
    svc = None
    if service_id not in (None, "", 0, "0"):
        svc = db.connect().execute("SELECT * FROM service_catalog WHERE id=?", (int(service_id),)).fetchone()
        if not svc:
            raise ValueError("Service not found.")
    desc = (description or (svc["name"] if svc else "") or "").strip()
    if not desc:
        raise ValueError("Package item description is required.")
    try:
        qty = float(quantity or 1)
    except Exception:
        raise ValueError("Invalid quantity.")
    if qty <= 0:
        raise ValueError("Quantity must be greater than 0.")
    up = None
    if unit_price not in (None, ""):
        try:
            up = round(float(unit_price), 2)
        except Exception:
            raise ValueError("Invalid unit price.")
        if up < 0:
            raise ValueError("Unit price cannot be negative.")
    tax_val = None if taxable is None else (1 if taxable else 0)
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO package_items (package_id, service_id, description, quantity, unit_price, taxable, sort_order)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (pid, int(svc["id"]) if svc else None, desc, qty, up, tax_val, int(sort_order or 0)),
        )
        iid = cur.lastrowid
    _audit("package_item_add", "package", pid, f"item={iid}")
    return iid


def delete_package_item(item_id):
    iid = int(item_id)
    row = db.connect().execute("SELECT package_id FROM package_items WHERE id=?", (iid,)).fetchone()
    if not row:
        raise ValueError("Package item not found.")
    with db.transaction() as conn:
        conn.execute("DELETE FROM package_items WHERE id=?", (iid,))
    _audit("package_item_delete", "package", row["package_id"], f"item={iid}")
    return iid


def apply_package_to_reservation(reservation_id, package_id, notes=""):
    rid = int(reservation_id)
    pid = int(package_id)
    res = db.connect().execute("SELECT id, status, guest_name FROM reservations WHERE id=?", (rid,)).fetchone()
    if not res:
        raise ValueError("Reservation not found.")
    if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):
        raise ValueError(f"Cannot apply packages to a '{res['status']}' reservation.")
    pkg = get_package(pid)
    if not pkg:
        raise ValueError("Package not found.")
    if not pkg.get("active"):
        raise ValueError("Selected package is inactive.")
    items = pkg.get("items") or []
    if not items:
        raise ValueError("Package has no items to apply.")
    total_net = total_tax = total_gross = 0.0
    resolved = []
    for it in items:
        svc = None
        if it.get("service_id"):
            svc = db.connect().execute("SELECT * FROM service_catalog WHERE id=?", (int(it["service_id"]),)).fetchone()
        desc = (it.get("description") or (svc["name"] if svc else "") or (it.get("service_name") or "")).strip()
        if not desc:
            raise ValueError("Package item description is required.")
        try:
            qty = float(it.get("quantity") or 1)
        except Exception:
            qty = 1.0
        if qty <= 0:
            raise ValueError("Package item quantity must be greater than 0.")
        if it.get("unit_price") is not None:
            price = float(it.get("unit_price") or 0)
        elif svc is not None:
            price = float(svc["unit_price"] or 0)
        else:
            price = float(it.get("service_unit_price") or 0)
        price = round(price, 2)
        if price < 0:
            raise ValueError("Package item unit price cannot be negative.")
        if svc is not None:
            taxable = bool(svc["taxable"])
        elif it.get("taxable") is not None:
            taxable = bool(it.get("taxable"))
        else:
            taxable = bool(it.get("service_taxable", 1))
        line_net = round(price * qty, 2)
        tax = _calc_service_line_tax(line_net, taxable=taxable)
        total_net += tax["net"]
        total_tax += tax["vat"]
        total_gross += tax["gross"]
        resolved.append(
            {"item": it, "desc": desc, "qty": qty, "price": price, "taxable": taxable, "tax": tax, "svc": svc}
        )
    snapshot = {
        "package": {"id": pkg["id"], "name": pkg.get("name"), "description": pkg.get("description")},
        "items": resolved,
    }
    with db.transaction() as conn:
        cur = conn.cursor()
        pcur = conn.execute(
            """INSERT INTO reservation_packages (reservation_id, package_id, package_name, status, total_net, total_tax, total_gross, snapshot_json, notes)
               VALUES (?, ?, ?, 'applied', ?, ?, ?, ?, ?)""",
            (
                rid,
                pid,
                pkg.get("name") or "",
                round(total_net, 2),
                round(total_tax, 2),
                round(total_gross, 2),
                json.dumps(snapshot, ensure_ascii=False, default=str),
                (notes or "").strip(),
            ),
        )
        rpid = pcur.lastrowid
        for r in resolved:
            scur = conn.execute(
                """INSERT INTO reservation_services
                   (reservation_id, service_id, description, quantity, unit_price, tax_amount, gross_amount, status, notes, posted_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'posted', ?, datetime('now','localtime'))""",
                (
                    rid,
                    int(r["svc"]["id"])
                    if r["svc"]
                    else (int(r["item"]["service_id"]) if r["item"].get("service_id") else None),
                    f"[Pkg: {pkg.get('name')}] {r['desc']}",
                    r["qty"],
                    r["price"],
                    r["tax"]["vat"],
                    r["tax"]["gross"],
                    (notes or "").strip(),
                ),
            )
            rsid = scur.lastrowid
            _post(
                cur,
                "RSVC",
                rsid,
                "CHARGE",
                "Service",
                r["tax"]["net"],
                r["tax"]["service"],
                r["tax"]["vat"],
                r["tax"]["city_tax"],
                "",
                f"Package '{pkg.get('name')}' Res #{rid}: {r['desc']} x{r['qty']:g}",
            )
            conn.execute(
                "INSERT INTO reservation_package_lines (reservation_package_id, reservation_service_id, item_snapshot_json) VALUES (?, ?, ?)",
                (
                    rpid,
                    rsid,
                    json.dumps(
                        {"desc": r["desc"], "qty": r["qty"], "price": r["price"], "tax": r["tax"]},
                        ensure_ascii=False,
                        default=str,
                    ),
                ),
            )
    _audit(
        "reservation_package_apply", "reservation_package", rpid, f"res={rid} pkg={pid} gross={round(total_gross, 2)}"
    )
    return rpid


def list_reservation_packages(reservation_id):
    try:
        conn = db.connect()
        rows = conn.execute(
            "SELECT * FROM reservation_packages WHERE reservation_id=? ORDER BY id DESC", (int(reservation_id),)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                line_rows = conn.execute(
                    """SELECT rpl.id AS line_id, rpl.reservation_service_id, rpl.item_snapshot_json,
                              rs.description, rs.quantity, rs.unit_price, rs.tax_amount, rs.gross_amount,
                              rs.status AS service_status, rs.voided_at AS service_voided_at, rs.posted_at AS service_posted_at
                       FROM reservation_package_lines rpl
                       LEFT JOIN reservation_services rs ON rs.id = rpl.reservation_service_id
                       WHERE rpl.reservation_package_id=?
                       ORDER BY rpl.id""",
                    (int(r["id"]),),
                ).fetchall()
                d["lines"] = [dict(x) for x in line_rows]
            except Exception:
                d["lines"] = []
            # parse snapshots best-effort for consumers
            for k in ("snapshot_json",):
                try:
                    if isinstance(d.get(k), str):
                        d[k + "_obj"] = json.loads(d[k]) if d.get(k) else {}
                except Exception:
                    pass
            out.append(d)
        return out
    except Exception:
        return []


def void_reservation_package(reservation_package_id, password=None):
    _require_super_password(password)
    rpid = int(reservation_package_id)
    with db.transaction() as conn:
        rp = conn.execute("SELECT * FROM reservation_packages WHERE id=?", (rpid,)).fetchone()
        if not rp:
            raise ValueError("Applied package not found.")
        if rp["voided_at"] or rp["status"] == "voided":
            return rpid
        lines = conn.execute(
            "SELECT reservation_service_id FROM reservation_package_lines WHERE reservation_package_id=?", (rpid,)
        ).fetchall()
        cur = conn.cursor()
        for ln in lines:
            rsid = ln["reservation_service_id"]
            row = conn.execute("SELECT * FROM reservation_services WHERE id=?", (rsid,)).fetchone()
            if row and not row["voided_at"] and row["status"] == "posted":
                _reverse(cur, "RSVC", rsid, entry_type_filter=("CHARGE",))
                conn.execute(
                    "UPDATE reservation_services SET status='voided', voided_at=datetime('now','localtime') WHERE id=?",
                    (rsid,),
                )
        conn.execute(
            "UPDATE reservation_packages SET status='voided', voided_at=datetime('now','localtime') WHERE id=?", (rpid,)
        )
    _audit("reservation_package_void", "reservation_package", rpid, f"res={rp['reservation_id']}")
    return rpid


# ═══════════════════════════════════════════════════════════════════════════
# APPROVALS (P4 foundation, additive)
# ═══════════════════════════════════════════════════════════════════════════


def _actor_context_defaults():
    try:
        ctx = get_current_actor() or {}
    except Exception:
        ctx = {}
    return {
        "actor": (ctx.get("actor") or ""),
        "actor_user_id": ctx.get("actor_user_id"),
        "actor_role": (ctx.get("actor_role") or ""),
    }


def create_approval_request(
    action_type,
    entity_type="",
    entity_id="",
    payload=None,
    reason="",
    notes="",
    requested_by="",
    requested_by_user_id=None,
):
    action_type = (action_type or "").strip()
    if not action_type:
        raise ValueError("Approval action_type is required.")
    ctx = _actor_context_defaults()
    req_by = (requested_by or ctx.get("actor") or "").strip()
    if requested_by_user_id is None:
        requested_by_user_id = ctx.get("actor_user_id")
    try:
        payload_json = json.dumps(payload or {}, ensure_ascii=False, default=str)
    except Exception:
        payload_json = "{}"
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO approvals
               (action_type, entity_type, entity_id, payload_json, status, reason, requested_by, requested_by_user_id, notes)
               VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)""",
            (
                action_type,
                (entity_type or "").strip(),
                str(entity_id or "").strip(),
                payload_json,
                (reason or "").strip(),
                req_by,
                requested_by_user_id,
                (notes or "").strip(),
            ),
        )
        aid = cur.lastrowid
    _audit(
        "approval_request_create",
        "approval",
        aid,
        f"{action_type} {entity_type}:{entity_id}".strip(),
        actor=req_by or None,
        actor_user_id=requested_by_user_id,
        actor_role=ctx.get("actor_role") or "",
    )
    return aid


def get_approval(approval_id):
    row = db.connect().execute("SELECT * FROM approvals WHERE id=?", (int(approval_id),)).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("payload_json", "execution_result_json"):
        try:
            if isinstance(d.get(k), str):
                d[k] = json.loads(d[k]) if d.get(k) else {}
        except Exception:
            pass
    return d


def list_approvals(status="", limit=200):
    q = "SELECT * FROM approvals WHERE 1=1"
    params = []
    if status:
        q += " AND status=?"
        params.append(status)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit or 200))
    rows = db.connect().execute(q, params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for k in ("payload_json", "execution_result_json"):
            try:
                if isinstance(d.get(k), str):
                    d[k] = json.loads(d[k]) if d.get(k) else {}
            except Exception:
                pass
        out.append(d)
    return out


def decide_approval(approval_id, decision, decided_by="", decided_by_user_id=None, notes=""):
    aid = int(approval_id)
    decision = (decision or "").strip().lower()
    if decision not in ("approved", "rejected", "cancelled"):
        raise ValueError("Decision must be approved, rejected, or cancelled.")
    ctx = _actor_context_defaults()
    who = (decided_by or ctx.get("actor") or "").strip()
    if decided_by_user_id is None:
        decided_by_user_id = ctx.get("actor_user_id")
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        if not row:
            raise ValueError("Approval request not found.")
        if row["status"] != "pending":
            return aid
        conn.execute(
            """UPDATE approvals SET status=?, decided_by=?, decided_by_user_id=?, decided_at=datetime('now','localtime'),
                                  notes=TRIM(COALESCE(notes,'') || CASE WHEN ?<>'' AND COALESCE(notes,'')<>'' THEN char(10) ELSE '' END || ?)
               WHERE id=?""",
            (decision, who, decided_by_user_id, (notes or "").strip(), (notes or "").strip(), aid),
        )
    _audit(
        "approval_decision",
        "approval",
        aid,
        f"{decision}",
        actor=who or None,
        actor_user_id=decided_by_user_id,
        actor_role=ctx.get("actor_role") or "",
    )
    return aid


def mark_approval_executed(approval_id, result=None, notes=""):
    aid = int(approval_id)
    try:
        result_json = json.dumps(result or {}, ensure_ascii=False, default=str)
    except Exception:
        result_json = "{}"
    with db.transaction() as conn:
        row = conn.execute("SELECT id FROM approvals WHERE id=?", (aid,)).fetchone()
        if not row:
            raise ValueError("Approval request not found.")
        conn.execute(
            """UPDATE approvals SET status='executed', executed_at=datetime('now','localtime'), execution_result_json=?,
                                  notes=TRIM(COALESCE(notes,'') || CASE WHEN ?<>'' AND COALESCE(notes,'')<>'' THEN char(10) ELSE '' END || ?)
               WHERE id=?""",
            (result_json, (notes or "").strip(), (notes or "").strip(), aid),
        )
    _audit("approval_executed", "approval", aid, "executed")
    return aid
