"""G1 coverage for services/_monolith pure + safe DB helpers."""
from __future__ import annotations

import json

import pytest

from app_core import db
from app_core.services import _monolith


def test_rate_rule_applies_branches():
    base = {"active": 1, "room_type": "suite", "rate_plan_id": 2, "source": "web",
            "market_segment": "direct", "start_date": "2026-01-01", "end_date": "2026-12-31",
            "min_nights": 2, "max_nights": 5}
    assert _monolith._rate_rule_applies(base, room_type="Suite", rate_plan_id=2, source="web",
                                        market_segment="direct", check_in="2026-06-01", nights=3) is True
    assert _monolith._rate_rule_applies(None) is False
    assert _monolith._rate_rule_applies({"active": 0}) is False
    assert _monolith._rate_rule_applies(base, room_type="standard") is False
    assert _monolith._rate_rule_applies(base, rate_plan_id=99) is False
    assert _monolith._rate_rule_applies(base, source="ota") is False
    assert _monolith._rate_rule_applies(base, market_segment="corporate") is False
    assert _monolith._rate_rule_applies(base, check_in="2025-12-31", nights=3) is False
    assert _monolith._rate_rule_applies(base, check_in="2027-01-01", nights=3) is False
    assert _monolith._rate_rule_applies(base, check_in="2026-06-01", nights=1) is False
    assert _monolith._rate_rule_applies(base, check_in="2026-06-01", nights=99) is False
    assert _monolith._rate_rule_applies(base, check_in="2026-06-01", nights="bad") is False


def test_net_types_ledger_scalar_and_charges(clean_db):
    assert _monolith._net_types("CHARGE") == ("CHARGE", "VOID_CHARGE")
    assert _monolith._net_types(["CHARGE", "VOID_X"]) == ("CHARGE", "VOID_CHARGE", "VOID_X")
    conn = db.connect()
    assert _monolith._ledger_scalar(conn, "SUM(net)", "1=1") == 0
    assert _monolith._reservation_charge_net(conn, 999) == 0  # type: ignore
    comp = _monolith._reservation_charge_components(conn, 999)
    assert isinstance(comp, (dict, tuple))  # type: ignore


def test_cancellation_refund_and_reservation_payments(clean_db):
    conn = db.connect()
    assert _monolith._cancellation_refund_amount(conn, 999, "full_refund") == (0, 0)  # type: ignore
    assert _monolith._cancellation_refund_amount(conn, 999, "keep_deposit") == (0, 0)  # type: ignore
    assert _monolith._cancellation_refund_amount(conn, 999, "keep_first_night") == (0, 0)  # type: ignore
    assert _monolith._reservation_has_payments(999, conn=conn) is False
    assert _monolith.estimate_cancellation_outcome(999, "cancel") is None


def test_norm_text_phone_name_score_and_range_where():
    assert _monolith._norm_text("  A   B\tC ") == "a b c"  # type: ignore
    assert _monolith._norm_text(None) == ""  # type: ignore
    assert _monolith._norm_phone("+1 (555) 123-4567").endswith("5551234567")  # type: ignore
    assert _monolith._norm_phone("not a phone") == ""  # type: ignore
    assert _monolith._name_score("Acme Corp", "acme corporation") > 0.5  # type: ignore
    assert _monolith._name_score("", "x") == 0.0  # type: ignore
    assert _monolith._name_score("a", "b") == 0.0  # type: ignore
    where, params = _monolith._range_where("2026-01-01", "2026-01-31", col="at")
    assert where.startswith("date(at)") and params == ["2026-01-01", "2026-01-31"]


def test_safe_export_filename_confined_json_csv(tmp_path, monkeypatch):
    assert _monolith._safe_export_filename("a/b c!.txt", suffix="csv").endswith(".csv")
    assert _monolith._safe_export_filename("", suffix=".txt") == "label.txt"
    root = tmp_path / "exp"; root.mkdir()
    monkeypatch.setattr(_monolith, "ANALYTICS_EXPORT_DIR", root, raising=False)
    monkeypatch.setattr("app_core.services.ANALYTICS_EXPORT_DIR", root, raising=False)
    out = root / "x.json"; _monolith._write_json(out, {"a": 1})
    assert json.loads(out.read_text()) == {"a": 1}
    csv_out = root / "x.csv"; _monolith._write_csv(csv_out, [])
    assert csv_out.read_text() == ""
    csv_out2 = root / "y.csv"; _monolith._write_csv(csv_out2, [{"a": 1, "b": 2}])
    assert "a,b" in csv_out2.read_text()
    with pytest.raises(ValueError):
        _monolith._confined_export_path(tmp_path / "outside", root=root)


def test_export_metadata_and_dataset_by_name(clean_db):
    md = _monolith._export_metadata("pl", "2026-01-01", "2026-01-31", extra={"x": 1})
    assert md["preset"] == "pl" and md["x"] == 1 and md["currency"] == _monolith.CURRENCY  # type: ignore
    assert _monolith._dataset_by_name("nope", "2026-01-01", "2026-01-31") is None
    assert _monolith._dataset_by_name("daily_ops", "2026-01-01", "2026-01-01") is not None
    assert _monolith.list_analytics_presets()


def test_integrity_append_issue_and_checks(clean_db):
    issues: list = []; warnings: list = []
    _monolith._integrity_append_issue(issues, "t", "d"); assert issues == [{"type": "t", "detail": "d"}]
    conn = db.connect()
    _monolith._integrity_check_ledger_refs(conn, issues, warnings)
    _monolith._integrity_check_inventory_batches(conn, issues, warnings)
    assert isinstance(issues, list) and isinstance(warnings, list)


def test_record_payment_manual_and_allocation(clean_db):
    # manual-only payment recording still works with no external gateway
    rid = _monolith.record_payment(None, 10, "cash", notes="manual", payment_type="Payment",
                                   allocation_json={"accommodation": 10}, reference="ref")
    assert isinstance(rid, int)
    with pytest.raises(ValueError): _monolith.record_payment(None, 0, "cash")
    with pytest.raises(ValueError): _monolith.record_payment("bad", 10, "cash")  # type: ignore

def test_post_reverse_and_ledger_scalars(clean_db):
    conn = db.connect(); cur = conn.cursor()
    rid = _monolith._post(cur, "RES", 1, "CHARGE", "room", 100, 10, 14, 0, "cash", "x", gross_override=124)
    assert rid == 1
    assert _monolith._ledger_scalar(conn, "SUM(net)", "1=1") == 100
    assert _monolith._net_types("CHARGE") == ("CHARGE", "VOID_CHARGE")
    rev_count = _monolith._reverse(cur, "RES", 1, ("CHARGE",))
    assert rev_count == 1
    assert _monolith._ledger_scalar(conn, "SUM(net)", "1=1") == 0
