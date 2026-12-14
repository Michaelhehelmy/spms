"""Scanner auto-add (POST /pos/scan-add) + printer autodetect (GET /settings/printers)."""

from __future__ import annotations

import pytest

from app_core import services
from tests.web.conftest import set_session


@pytest.fixture
def cola_item():
    return services.add_inventory_item(
        "Scan Cola", "Drinks", "pcs", 50, 1.0, 5.0, 0, 100, "testpass", sku="SKU-COLA", barcode="8901234"
    )


def _post_scan(client, token, payload):
    return client.post(
        "/pos/scan-add",
        json=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json", "X-CSRF-Token": token},
    )


def test_scan_add_merges_repeat_scans_into_cart(client, cola_item):
    token = set_session(client, unlocked=False)
    r = _post_scan(client, token, {"code": "8901234"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True and data["mode"] == "cart"
    assert data["added"]["inv_id"] == cola_item
    assert data["added"]["qty"] == 1
    assert len(data["cart"]) == 1

    # Session cookie now carries the cart; a second scan of same item merges qty.
    r2 = _post_scan(client, token, {"code": "SKU-COLA", "qty": 2})
    assert r2.status_code == 200, r2.text
    data2 = r2.json()
    assert data2["ok"] is True
    assert len(data2["cart"]) == 1
    assert data2["cart"][0]["qty"] == 3


def test_scan_add_unknown_code_400(client, cola_item):
    token = set_session(client, unlocked=False)
    r = _post_scan(client, token, {"code": "NOPE-404"})
    assert r.status_code == 400
    assert r.json()["error"] == "unknown_code"


def test_scan_add_validation_errors(client, cola_item):
    token = set_session(client, unlocked=False)
    assert _post_scan(client, token, {"code": ""}).json()["error"] == "code_required"
    assert _post_scan(client, token, {"code": "8901234", "qty": 0}).json()["error"] == "invalid_qty"
    assert _post_scan(client, token, {"code": "8901234", "qty": "x"}).json()["error"] == "invalid_qty"
    bad = client.post(
        "/pos/scan-add",
        content="not-json",
        headers={"Content-Type": "application/json", "X-CSRF-Token": token},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_json"
    lst = client.post(
        "/pos/scan-add",
        json=[1, 2],
        headers={"Content-Type": "application/json", "X-CSRF-Token": token},
    )
    assert lst.status_code == 400
    assert lst.json()["error"] == "invalid_json"


def test_scan_add_reservation_mode(client, cola_item, monkeypatch):
    calls = {}

    def fake_add(reservation_id, desc, qty, price, inv_id=None, batch_id=None, lot_code=None):
        calls.update(
            reservation_id=reservation_id, desc=desc, qty=qty, price=price,
            inv_id=inv_id, batch_id=batch_id, lot_code=lot_code,
        )
        return 1

    monkeypatch.setattr(services, "add_pos_item", fake_add)
    token = set_session(client, unlocked=False)
    r = _post_scan(client, token, {"code": "8901234", "qty": 2, "reservation_id": 7})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True and data["mode"] == "reservation" and data["reservation_id"] == 7
    assert calls["inv_id"] == cola_item and calls["qty"] == 2
    assert calls["desc"].startswith("Scan Cola")

    r_bad = _post_scan(client, token, {"code": "8901234", "reservation_id": "abc"})
    assert r_bad.status_code == 400
    assert r_bad.json()["error"] == "invalid_reservation_id"

    monkeypatch.setattr(
        services, "add_pos_item", lambda *a, **k: (_ for _ in ()).throw(ValueError("folio closed"))
    )
    r_fail = _post_scan(client, token, {"code": "8901234", "reservation_id": 7})
    assert r_fail.status_code == 400
    assert r_fail.json()["error"] == "add_failed"


def test_scan_add_resolve_failure(client, monkeypatch):
    monkeypatch.setattr(
        services, "resolve_barcode", lambda code: (_ for _ in ()).throw(RuntimeError("db down"))
    )
    token = set_session(client, unlocked=False)
    r = _post_scan(client, token, {"code": "8901234"})
    assert r.status_code == 400
    assert r.json()["error"] == "resolve_failed"


def test_scan_add_requires_csrf(client, cola_item):
    set_session(client, unlocked=False)
    r = client.post(
        "/pos/scan-add",
        json={"code": "8901234"},
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    # Middleware rejects missing/invalid CSRF token with 400.
    assert r.status_code == 400


def test_printers_locked_403(client):
    set_session(client, unlocked=False)
    r = client.get("/settings/printers")
    assert r.status_code == 403


def test_printers_unlocked_returns_detected(client, monkeypatch):
    monkeypatch.setattr(
        services,
        "list_printers",
        lambda: {"queues": ["LabelPrinter", "Office"], "default": "Office", "source": "cups"},
    )
    set_session(client, unlocked=True)
    r = client.get("/settings/printers")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True
    assert data["queues"] == ["LabelPrinter", "Office"]
    assert data["default"] == "Office"
    assert data["source"] == "cups"


def test_printers_detect_failure_400(client, monkeypatch):
    monkeypatch.setattr(
        services, "list_printers", lambda: (_ for _ in ()).throw(RuntimeError("lpstat missing"))
    )
    set_session(client, unlocked=True)
    r = client.get("/settings/printers")
    assert r.status_code == 400
    assert r.json()["ok"] is False
