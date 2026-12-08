"""Real read-only report coverage on an empty seeded database."""
from __future__ import annotations

from app_core.services import _monolith


def test_report_functions_on_clean_db(clean_db):
    start = "2026-01-01"
    end = "2026-12-31"
    assert _monolith.report_pl_statement(start, end)
    assert _monolith.report_cash_flow(start, end)
    assert _monolith.report_payment_methods(start, end)
    assert _monolith.report_vat(start, end)
    assert _monolith.report_occupancy(start, end)
    assert _monolith.report_daily_ops(end)
    assert _monolith.report_housekeeping_ops()
    assert _monolith.report_reservation_groups()
    assert _monolith.report_packages_summary()
    assert _monolith.report_cash_shifts_summary(limit=5)
    assert _monolith.report_night_audit_summary(limit=5)
    assert _monolith.report_front_desk_summary(end)
