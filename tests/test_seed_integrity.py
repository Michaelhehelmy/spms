"""Seed integrity: fresh seeded DB soundness + seed export/import round-trip.

Complements ``tests/test_products_seed_projection.py`` (which owns the
exhaustive seed-import guard/product-projection coverage): here the focus is
database integrity -- the seeded DB is intact, a valid export -> import
round-trip keeps it intact and re-projects the products catalog, and every
rejected import leaves the DB byte-for-purpose unchanged (same counts, same
integrity results).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app_core import db, services

_COUNTED_TABLES = (
    "settings",
    "rooms",
    "rate_plans",
    "inventory",
    "inventory_batches",
    "meals",
    "activities",
    "service_catalog",
    "packages",
    "products",
)


def _assert_db_intact() -> None:
    ok, details = db.integrity_check()
    assert ok, details
    conn = db.connect()
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def _counts() -> dict[str, int]:
    conn = db.connect()
    return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in _COUNTED_TABLES}


def test_fresh_seeded_db_is_intact(clean_db):
    _assert_db_intact()
    conn = db.connect()
    # Seeding really happened (not an empty schema).
    assert conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] > 0


def test_seed_export_import_roundtrip_stays_intact(clean_db):
    exported = Path(services.export_seed_config())
    assert exported.is_file()
    config = json.loads(exported.read_text(encoding="utf-8"))
    assert config["format"] == services.SEED_CONFIG_FORMAT

    before = _counts()
    result = services.import_seed_config(str(exported), "testpass", "APPLY SEED CONFIG")
    assert result["ok"] is True, result
    assert result["summary"]["rooms"] == len(config["rooms"]) == before["rooms"]
    assert result["summary"]["inventory"] == len(config["inventory"]) == before["inventory"]

    _assert_db_intact()
    # Catalog re-projected from the replaced legacy master data.
    assert db.connect().execute("SELECT COUNT(*) FROM products").fetchone()[0] > 0


@pytest.mark.parametrize(
    "payload, match",
    [
        ({"format": "other_app", "rooms": []}, "Unsupported seed config format"),
        (
            {"format": services.SEED_CONFIG_FORMAT, "version": services.SEED_CONFIG_VERSION + 1, "rooms": []},
            "newer than this app supports",
        ),
        ({"foo": 1}, "no recognized sections"),
    ],
    ids=["foreign_format", "newer_version", "no_known_sections"],
)
def test_rejected_import_leaves_db_unchanged(clean_db, tmp_path, payload, match):
    before = _counts()
    _assert_db_intact()

    path = tmp_path / "rejected-seed.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        services.import_seed_config(str(path), "testpass", "APPLY SEED CONFIG")

    # The guard fires before any write: integrity and row counts are unchanged.
    _assert_db_intact()
    assert _counts() == before
