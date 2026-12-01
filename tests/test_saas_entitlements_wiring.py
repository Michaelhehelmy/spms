"""Tests for SaaS entitlement wiring into service-layer create paths (local mode must allow)."""

from __future__ import annotations

import pytest


def test_local_mode_allows_add_room(clean_db, monkeypatch):
    from app_core import mode
    from app_core.services import _monolith as svc

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"

    rid = svc.add_room("R-ENT-1", "Standard", 123.45)
    assert rid is not None
    assert int(rid) > 0


def test_local_mode_allows_add_inventory_item(clean_db, monkeypatch):
    from app_core import mode
    from app_core.services import _monolith as svc

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"

    item_id = svc.add_inventory_item(
        name="Entitlement Test Item",
        category="General",
        unit="pcs",
        stock=1,
        unit_cost=10.0,
        selling_price=15.0,
        low=0,
        over=100,
        password="testpass",
    )
    assert item_id is not None
    assert int(item_id) > 0


def test_local_mode_allows_create_user(clean_db, monkeypatch):
    from app_core import mode
    from app_core.services import _monolith as svc

    monkeypatch.delenv("SPMS_MODE", raising=False)
    assert mode.get_mode() == "local"

    uid = svc.create_user("ent_user_1", display_name="Ent User", role="staff", password="pw", active=True)
    assert uid is not None
    assert int(uid) > 0
