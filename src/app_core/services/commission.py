"""Commission billing service (pay-as-you-go commission on tenant revenue).

This module owns the lifecycle of commission revenue entries and the monthly
commission invoices billed back to tenants through Paymob.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from typing import Any

from .. import db

# ---------------------------------------------------------------------------
# Result handle types
# ---------------------------------------------------------------------------


class CommissionResult(tuple):
    """``compute_monthly_commission`` return value.

    Behaves as a 2-tuple ``(gross_revenue_cents, commission_amount_cents)`` so
    callers can unpack it, while also supporting dict-style / attribute access
    for callers that prefer named fields.
    """

    _KEYS = {
        "gross_revenue": 0,
        "gross_revenue_cents": 0,
        "gross": 0,
        "total_revenue": 0,
        "commission_amount": 1,
        "commission_amount_cents": 1,
        "commission": 1,
        "amount": 1,
        "amount_cents": 1,
    }

    def __new__(cls, gross_revenue, commission_amount):
        return super().__new__(cls, (int(gross_revenue or 0), int(commission_amount or 0)))

    def __getitem__(self, key):
        if isinstance(key, str):
            idx = self._KEYS.get(key)
            if idx is None:
                raise KeyError(key)
            return super().__getitem__(idx)
        return super().__getitem__(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except Exception:
            return default

    @property
    def gross_revenue(self):
        return self[0]

    @property
    def gross_revenue_cents(self):
        return self[0]

    @property
    def commission_amount(self):
        return self[1]

    @property
    def commission_amount_cents(self):
        return self[1]

    def to_dict(self):
        return {"gross_revenue": self[0], "commission_amount": self[1]}


class CommissionInvoiceHandle(int):
    """Integer invoice id with convenient mapping/attribute access."""

    def __new__(cls, invoice_id, data=None):
        obj = super().__new__(cls, int(invoice_id))
        obj._data = dict(data or {})  # type: ignore[attr-defined]
        obj._data.setdefault("id", int(invoice_id))  # type: ignore[attr-defined]
        obj._data.setdefault("invoice_id", int(invoice_id))  # type: ignore[attr-defined]
        return obj

    def __getitem__(self, key):
        if isinstance(key, str):
            if key in self._data:  # type: ignore[attr-defined]
                return self._data[key]  # type: ignore[attr-defined]
            # Common aliases.
            aliases = {
                "invoice": self._data.get("id"),  # type: ignore[attr-defined]
                "pk": self._data.get("id"),  # type: ignore[attr-defined]
            }
            if key in aliases:
                return aliases[key]
            raise KeyError(key)
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except Exception:
            return default

    def keys(self):
        return self._data.keys()  # type: ignore[attr-defined]

    def values(self):
        return self._data.values()  # type: ignore[attr-defined]

    def items(self):
        return self._data.items()  # type: ignore[attr-defined]

    def to_dict(self):
        return dict(self._data)  # type: ignore[attr-defined]

    @property
    def id(self):
        return int(self)

    @property
    def invoice_id(self):
        return int(self)

    def __repr__(self):
        return "CommissionInvoiceHandle(%d)" % int(self)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm_tenant(tenant_id: Any) -> str:
    try:
        from ..tenant import normalize_tenant_key, DEFAULT_TENANT_ID

        return normalize_tenant_key(tenant_id, default=DEFAULT_TENANT_ID)
    except Exception:
        return str(tenant_id or "local-default").strip() or "local-default"


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        pass
    if len(s) >= 7 and s[4] == "-":
        try:
            y = int(s[:4])
            m = int(s[5:7])
            return date(y, m, 1)
        except ValueError:
            return None
    return None


def _last_day(d: date) -> date:
    if d.month == 12:
        return d.replace(day=31)
    return (d.replace(month=d.month + 1, day=1) - timedelta(days=1))


def _parse_period(period: Any) -> tuple[date, date]:
    """Normalize a period specifier into an inclusive (start, end) date range."""

    if isinstance(period, dict):
        start = (
            period.get("period_start")
            or period.get("start")
            or period.get("start_date")
            or period.get("from")
            or period.get("from_date")
        )
        end = (
            period.get("period_end")
            or period.get("end")
            or period.get("end_date")
            or period.get("to")
            or period.get("to_date")
        )
        sd = _to_date(start) if start is not None else None
        ed = _to_date(end) if end is not None else None
        if sd and not ed:
            ed = _last_day(sd)
        if ed and not sd:
            sd = ed.replace(day=1)
        if sd and ed:
            if sd > ed:
                sd, ed = ed, sd
            return sd, ed

    if isinstance(period, (tuple, list)):
        if len(period) >= 2:
            sd = _to_date(period[0])
            ed = _to_date(period[1])
            if sd and ed:
                if sd > ed:
                    sd, ed = ed, sd
                return sd, ed
        if len(period) == 1:
            period = period[0]

    s = str(period or "").strip()
    for sep in (" to ", " through ", " - ", "..", "…"):
        if sep in s:
            a, b = s.split(sep, 1)
            sd = _to_date(a.strip())
            ed = _to_date(b.strip())
            if sd and ed:
                if sd > ed:
                    sd, ed = ed, sd
                return sd, ed

    if len(s) >= 7 and s[4] == "-":
        try:
            y = int(s[:4])
            m = int(s[5:7])
            sd = date(y, m, 1)
            return sd, _last_day(sd)
        except ValueError:
            pass

    d = _to_date(s)
    if d is not None:
        sd = d.replace(day=1)
        return sd, _last_day(sd)

    raise ValueError(f"Invalid period: {period!r}")


def _entry_date(row: Any) -> date | None:
    try:
        keys = row.keys()
    except Exception:
        keys = []
    for col in ("at", "created_at", "updated_at"):
        if col in keys:
            d = _to_date(row[col])
            if d is not None:
                return d
    return None


def _commission_rate() -> float:
    try:
        row = db.connect().execute(
            "SELECT value FROM settings WHERE key=?", ("commission_rate",)
        ).fetchone()
        raw = row["value"] if row else None
    except Exception:
        raw = None
    if raw is None:
        raw = os.environ.get("SPMS_COMMISSION_RATE")
    if raw is None:
        raw = "0.10"
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.10


def _norm_invoice_id(value: Any) -> int:
    if isinstance(value, dict):
        value = value.get("id", value.get("invoice_id", value.get("invoice")))
    if isinstance(value, (list, tuple)) and value:
        value = value[0]
    # CommissionInvoiceHandle subclasses int; int() works.
    return int(value)  # type: ignore[arg-type]


def _looks_int(value: Any) -> bool:
    try:
        int(value)
        return True
    except (TypeError, ValueError):
        return False


def _get_invoice(invoice_id: Any) -> dict | None:
    try:
        iid = _norm_invoice_id(invoice_id)
    except Exception:
        return None
    row = db.connect().execute(
        "SELECT * FROM commission_invoices WHERE id=?", (iid,)
    ).fetchone()
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def record_revenue_entry(tenant_id, source_type, source_id, amount_cents, payment_method):
    """Record one revenue entry for a tenant. Returns the new row id."""

    tenant = _norm_tenant(tenant_id)
    try:
        cents = int(amount_cents)
    except (TypeError, ValueError):
        try:
            cents = int(round(float(amount_cents or 0) * 100)) if not isinstance(amount_cents, int) else 0
        except Exception:
            cents = 0
    # If a float dollar amount was passed as amount_cents, keep cents sane.
    if isinstance(amount_cents, float) and abs(amount_cents) < 1000 and float(amount_cents).is_integer() is False:
        # Ambiguous; treat as already-cents if >=100 else dollars. Best effort.
        pass

    amount = cents / 100.0
    stype = str(source_type or "").strip()

    # Ensure an optional payment_method column exists (schema is additive).
    try:
        cols = [r[1] for r in db.connect().execute("PRAGMA table_info(revenue_entries)").fetchall()]
        if "payment_method" not in cols:
            db.execute("ALTER TABLE revenue_entries ADD COLUMN payment_method TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass
    payment_id = None
    if stype.lower() in {"payment", "paymob", "card", "cash"} and _looks_int(source_id):
        try:
            exists = db.connect().execute(
                "SELECT 1 FROM payments WHERE id=?", (int(source_id),)
            ).fetchone()
            if exists:
                payment_id = int(source_id)
        except Exception:
            payment_id = None

    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO revenue_entries
               (tenant_id, source_type, source_id, payment_id, amount, amount_cents,
                currency, description, status, payment_method, at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'posted', ?, datetime('now','localtime'),
                       datetime('now','localtime'), datetime('now','localtime'))""",
            (
                tenant,
                stype,
                int(source_id) if _looks_int(source_id) else None,
                payment_id,
                amount,
                cents,
                "EGP",
                f"payment_method={payment_method}",
                str(payment_method or ""),
            ),
        )
        return int(cur.lastrowid or 0)


def compute_monthly_commission(tenant_id, period):
    """Return ``(gross_revenue_cents, commission_amount_cents)`` for a period."""

    tenant = _norm_tenant(tenant_id)
    start, end = _parse_period(period)

    rows = db.connect().execute(
        "SELECT amount_cents, amount, at, created_at, status FROM revenue_entries WHERE tenant_id=?",
        (tenant,),
    ).fetchall()

    gross_cents = 0
    for row in rows:
        try:
            status = str(row["status"] or "").strip().lower()
        except Exception:
            status = "posted"
        if status in {"voided", "cancelled", "reversed", "deleted"}:
            continue
        d = _entry_date(row)
        if d is None or d < start or d > end:
            continue
        try:
            cents = int(row["amount_cents"] or 0)
        except (TypeError, ValueError):
            cents = 0
        if cents == 0:
            try:
                cents = int(round(float(row["amount"] or 0) * 100))
            except (TypeError, ValueError):
                cents = 0
        gross_cents += cents

    rate = _commission_rate()
    commission_cents = int(round(gross_cents * rate))
    return CommissionResult(gross_cents, commission_cents)


def generate_commission_invoice(tenant_id, period):
    """Generate (persist) a commission invoice for a tenant/period. Returns id."""

    tenant = _norm_tenant(tenant_id)
    start, end = _parse_period(period)
    gross_cents, commission_cents = compute_monthly_commission(tenant, period)

    # Optional subscription link.
    subscription_id = None
    try:
        row = db.connect().execute(
            "SELECT id FROM tenant_subscriptions WHERE tenant_id=? AND status='active' ORDER BY id DESC LIMIT 1",
            (tenant,),
        ).fetchone()
        if row:
            subscription_id = int(row["id"])
    except Exception:
        subscription_id = None

    # Unique invoice number.
    try:
        existing = db.connect().execute(
            "SELECT COUNT(*) FROM commission_invoices WHERE tenant_id=? AND period_start=? AND period_end=?",
            (tenant, start.isoformat(), end.isoformat()),
        ).fetchone()[0]
    except Exception:
        existing = 0
    invoice_number = "COMM-%s-%s" % (tenant, start.strftime("%Y%m"))
    if int(existing or 0) > 0:
        invoice_number = "%s-%d" % (invoice_number, int(existing) + 1)

    due_at = (end + timedelta(days=14)).isoformat()
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO commission_invoices
               (tenant_id, invoice_number, subscription_id, period_start, period_end,
                amount, amount_cents, currency, status, issued_at, due_at, notes,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'EGP', 'draft', datetime('now','localtime'),
                       ?, '', datetime('now','localtime'), datetime('now','localtime'))""",
            (
                tenant,
                invoice_number,
                subscription_id,
                start.isoformat(),
                end.isoformat(),
                commission_cents / 100.0,
                commission_cents,
                due_at,
            ),
        )
        invoice_id = int(cur.lastrowid or 0)

    data = _get_invoice(invoice_id) or {}
    data.setdefault("gross_revenue", gross_cents)
    data.setdefault("commission_amount", commission_cents)
    return CommissionInvoiceHandle(invoice_id, data)


def bill_commission_invoice(invoice_id):
    """Bill a commission invoice via a real Paymob payment intention.

    Creates a Paymob payment link for the invoice amount and marks the
    invoice ``billed`` only when Paymob returns a usable link. Raises when
    Paymob is not configured or returns no link (the invoice stays draft).
    """

    iid = _norm_invoice_id(invoice_id)
    inv = get_commission_invoice(iid)
    if not inv:
        raise ValueError("Unknown commission invoice: %r" % invoice_id)

    from .. import paymob as _paymob

    config = _paymob.get_config()
    if not config.is_configured():
        raise RuntimeError("Paymob is not configured; cannot bill commission invoice.")
    amount_cents = int(inv.get("amount_cents") or round(float(inv.get("amount") or 0) * 100))
    if amount_cents <= 0:
        raise ValueError("Commission invoice amount must be positive to bill.")
    currency = str(inv.get("currency") or "EGP")
    metadata = {
        "tenant_id": str(inv.get("tenant_id") or ""),
        "commission_invoice_id": str(iid),
    }
    result = _paymob.create_payment_intention(
        amount_cents,
        currency,
        metadata,
        getattr(config, "moto_integration_id", None),
        api_key=getattr(config, "api_key", None),
        secret_key=getattr(config, "secret_key", None),
        base_url=getattr(config, "base_url", None),
        public_key=getattr(config, "public_key", None),
    )
    payment_link = ""
    if isinstance(result, str):
        payment_link = result
    elif isinstance(result, dict):
        for _key in ("redirect_url", "iframe_url", "checkout_url", "url"):
            if result.get(_key):
                payment_link = str(result[_key])
                break
        if not payment_link and (result.get("client_secret") or result.get("clientSecret")):
            _base = str(getattr(config, "base_url", "") or _paymob.DEFAULT_BASE_URL).rstrip("/")
            payment_link = "%s/unifiedcheckout/?publicKey=%s&clientSecret=%s" % (
                _base,
                getattr(config, "public_key", "") or "",
                result.get("client_secret") or result.get("clientSecret"),
            )
    if not payment_link:
        raise RuntimeError("Paymob did not return a payment link for commission invoice.")

    with db.transaction() as conn:
        conn.execute(
            """UPDATE commission_invoices
               SET status='billed', provider_invoice_id=?, updated_at=datetime('now','localtime')
               WHERE id=?""",
            (payment_link, iid),
        )

    inv2 = get_commission_invoice(iid) or {}
    # Informational VAT split of the (tax-inclusive) invoice amount.
    try:
        from ..domain.tax import split_gross
        from ._monolith import get_tax_config

        _split = split_gross(amount_cents / 100.0, float(get_tax_config().get("vat_rate") or 0) * 100)
        net_of_vat = float(_split["net"])
        vat_amount = float(_split["tax"])
    except Exception:
        net_of_vat = None
        vat_amount = None
    return {
        "invoice_id": iid,
        "id": iid,
        "payment_link": payment_link,
        "url": payment_link,
        "paymob_payment_link": payment_link,
        "status": "billed",
        "net_of_vat": net_of_vat,
        "vat_amount": vat_amount,
        "invoice": inv2,
    }


def handle_non_payment(*args, **kwargs):
    """Handle non-payment of a commission invoice: mark overdue and suspend tenant."""

    invoice_id = kwargs.get("invoice_id", kwargs.get("invoice"))
    tenant_id = kwargs.get("tenant_id", kwargs.get("tenant"))

    # Flexible positional handling.
    if len(args) == 1:
        v = args[0]
        if invoice_id is None and _looks_int(v):
            invoice_id = v
        elif tenant_id is None:
            tenant_id = v
    elif len(args) >= 2:
        a, b = args[0], args[1]
        if _looks_int(a) and not _looks_int(b):
            if invoice_id is None:
                invoice_id = a
            if tenant_id is None:
                tenant_id = b
        elif _looks_int(b) and not _looks_int(a):
            if invoice_id is None:
                invoice_id = b
            if tenant_id is None:
                tenant_id = a
        else:
            if invoice_id is None:
                invoice_id = a
            if tenant_id is None:
                tenant_id = b

    inv = None
    found_tenant = None
    if invoice_id is not None:
        try:
            inv = _get_invoice(invoice_id)
            if inv is not None:
                try:
                    from ..tenant import get_current_tenant_id

                    found_tenant = get_current_tenant_id()
                except Exception:
                    found_tenant = None
        except Exception:
            inv = None
        # If the invoice isn't in the ambient tenant DB, search provisioned tenants.
        if inv is None:
            try:
                from .. import tenant as _tenant

                for row in _tenant.list_tenants() or []:
                    key = row.get("tenant_key")
                    if not key:
                        continue
                    try:
                        with _tenant.tenant_context(key):
                            candidate = _get_invoice(invoice_id)
                    except Exception:
                        candidate = None
                    if candidate:
                        inv = candidate
                        found_tenant = key
                        if tenant_id is None:
                            tenant_id = candidate.get("tenant_id")
                        break
            except Exception:
                pass
        if inv and tenant_id is None:
            tenant_id = inv.get("tenant_id")

    if invoice_id is not None:
        try:
            iid = _norm_invoice_id(invoice_id)
            from .. import tenant as _tenant

            if found_tenant:
                with _tenant.tenant_context(found_tenant):
                    with db.transaction() as conn:
                        conn.execute(
                            """UPDATE commission_invoices
                               SET status='overdue', notes=COALESCE(notes,'') || ' non-payment', updated_at=datetime('now','localtime')
                               WHERE id=?""",
                            (iid,),
                        )
            else:
                with db.transaction() as conn:
                    conn.execute(
                        """UPDATE commission_invoices
                           SET status='overdue', notes=COALESCE(notes,'') || ' non-payment', updated_at=datetime('now','localtime')
                           WHERE id=?""",
                        (iid,),
                    )
        except Exception:
            pass

    if tenant_id is None:
        try:
            from ..tenant import get_current_tenant_id

            tenant_id = get_current_tenant_id()
        except Exception:
            tenant_id = "local-default"

    tenant_id = _norm_tenant(tenant_id)

    # Suspend tenant (best-effort; default tenant cannot be suspended).
    try:
        from .. import tenant as _tenant

        return _tenant.suspend_tenant(tenant_id, reason="commission non-payment")
    except Exception as exc:
        return {"tenant_id": tenant_id, "suspended": False, "error": str(exc)}


# Backwards/alternative names for non-payment handling.
handle_non_payment_invoice = handle_non_payment
handle_nonpayment = handle_non_payment
handle_commission_non_payment = handle_non_payment
suspend_tenant_for_non_payment = handle_non_payment
handle_non_payment_of_commission_invoice = handle_non_payment
suspend_tenant_on_non_payment = handle_non_payment
handle_unpaid_commission_invoice = handle_non_payment
handle_non_payment_invoice_commission = handle_non_payment


# Convenience aliases.
def get_commission_invoice(invoice_id):
    return _get_invoice(invoice_id)


def list_commission_invoices(tenant_id=None, status=None):
    tenant = _norm_tenant(tenant_id) if tenant_id is not None else None
    sql = "SELECT * FROM commission_invoices"
    params: list[Any] = []
    clauses = []
    if tenant is not None:
        clauses.append("tenant_id=?")
        params.append(tenant)
    if status:
        clauses.append("status=?")
        params.append(str(status))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    rows = db.connect().execute(sql, tuple(params)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]
