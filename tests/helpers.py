"""Shared, importable test helpers (no fixtures, no pytest plugin state).

Historically these lived in ``tests/conftest.py`` and were imported with
``from conftest import ...``.  That breaks under pytest's default prepend
import mode as soon as another ``conftest.py`` (tests/property, tests/e2e)
wins the ``conftest`` module name.  Importing from ``tests.helpers`` (a
namespace package under the repo root) works under both prepend and
importlib modes.

Date defaults are computed relative to *today* so the helpers never turn
into time bombs once a hard-coded year passes (P7-5).
"""

from __future__ import annotations

from datetime import date, timedelta

from app_core import db, services

TEST_PASSWORD = "e2e-pass-123"

_DEFAULT_STAY_OFFSET_DAYS = 30
_DEFAULT_STAY_NIGHTS = 2


def future_date(days: int = _DEFAULT_STAY_OFFSET_DAYS) -> str:
    """ISO date ``days`` from today (positive = future)."""
    return (date.today() + timedelta(days=int(days))).isoformat()


def default_stay(ci: str | None = None, co: str | None = None) -> tuple[str, str]:
    """Return a (check-in, check-out) pair that is always in the future.

    Explicit values are preserved; a missing side is derived from the other
    (2-night stay) or from today + 30 days when both are missing.
    """
    if ci and co:
        return str(ci), str(co)
    if ci:
        start = date.fromisoformat(str(ci)[:10])
        return str(ci), (start + timedelta(days=_DEFAULT_STAY_NIGHTS)).isoformat()
    if co:
        end = date.fromisoformat(str(co)[:10])
        return (end - timedelta(days=_DEFAULT_STAY_NIGHTS)).isoformat(), str(co)
    start = date.today() + timedelta(days=_DEFAULT_STAY_OFFSET_DAYS)
    return start.isoformat(), (start + timedelta(days=_DEFAULT_STAY_NIGHTS)).isoformat()


def make_reservation(
    rate=100.0,
    ci=None,
    co=None,
    room_id=1,
    guest="Test Guest",
    deposit=0.0,
    source="Direct",
):
    """Create a reservation with future-dated defaults. Room 1 = seed room 101."""
    ci, co = default_stay(ci, co)
    return services.create_reservation(guest, source, room_id, None, rate, ci, co, deposit)


def count_ledger(entry_type=None, ref_type=None):
    q = "SELECT COUNT(*) FROM general_ledger WHERE 1=1"
    p = []
    if entry_type:
        q += " AND entry_type=?"
        p.append(entry_type)
    if ref_type:
        q += " AND ref_type=?"
        p.append(ref_type)
    return db.connect().execute(q, p).fetchone()[0]


def sum_ledger(column, entry_type=None):
    q = f"SELECT COALESCE(SUM({column}), 0) FROM general_ledger"
    p = []
    if entry_type:
        q += " WHERE entry_type=?"
        p.append(entry_type)
    return db.connect().execute(q, p).fetchone()[0]


def get_guest_count():
    return db.connect().execute("SELECT COUNT(*) FROM guests").fetchone()[0]
