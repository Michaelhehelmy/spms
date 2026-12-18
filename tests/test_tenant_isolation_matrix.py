"""Multi-tenant isolation matrix (ADR-001: one SQLite file per tenant).

Every test runs against two provisioned tenant databases under the test
DATA_DIR (``two_tenants``) and asserts that reads, writes, storage keys,
jobs, settings/grounding and backup/restore never cross the tenant boundary.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from app_core import db, jobs, mode, paths, services, storage, tenant
from app_core.assistant import runtime
from app_core.services import products as products_mod

ROOT = Path(__file__).resolve().parents[1]


# ── Helpers ───────────────────────────────────────────────────────────────


def _tenant_db(slug: str) -> Path:
    return Path(paths.DATA_DIR) / "tenants" / slug / "property_manager.db"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_backup_script():
    spec = importlib.util.spec_from_file_location("tenant_backup_matrix", ROOT / "scripts" / "tenant_backup.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run_backup_main(module, argv: list[str]) -> tuple[int, dict]:
    buf = StringIO()
    with redirect_stdout(buf):
        rc = module.main(argv)
    lines = [line for line in buf.getvalue().strip().splitlines() if line.strip()]
    assert lines, "tenant_backup produced no JSON output"
    return rc, json.loads(lines[-1])


# ── 1. Data isolation: rooms + public products ───────────────────────────


def test_room_and_public_product_isolation(two_tenants, tenant_switch):
    alpha, beta = two_tenants

    with tenant_switch(alpha):
        services.add_room("A-901", "Safari Tent", 150.0)
        conn = db.connect()
        products_mod._insert_product(
            conn,
            {
                "tenant_id": alpha,
                "type": "product",
                "name": "Alpha Only Mug",
                "base_price": 12.5,
                "is_active": 1,
                "is_public": 1,
            },
        )
        conn.commit()

    with tenant_switch(beta):
        assert "A-901" not in {row["room_number"] for row in services.get_all_rooms()}
        assert "Alpha Only Mug" not in {row["name"] for row in products_mod.list_public_products()}

    with tenant_switch(alpha):
        assert "A-901" in {row["room_number"] for row in services.get_all_rooms()}
        public = {row["name"]: row for row in products_mod.list_public_products()}
        assert "Alpha Only Mug" in public
        assert products_mod.get_public_product(public["Alpha Only Mug"]["id"]) is not None


# ── 2. Reservations / guests / stats isolation ────────────────────────────


def test_reservation_and_guest_isolation(two_tenants, tenant_switch):
    alpha, beta = two_tenants

    with tenant_switch(alpha):
        rid = services.create_reservation(
            "Alpha Guest", "Direct", 1, None, 100.0, "2026-12-01", "2026-12-03", 0.0
        )
        assert rid
        alpha_stats = services.get_property_stats()["stats"]
        assert alpha_stats["guests_total"] == 1
        assert alpha_stats["reservations_total"] == 1

    with tenant_switch(beta):
        found = services.search_reservations()
        assert found["count"] == 0 and found["reservations"] == []
        assert services.search_reservations(query="Alpha Guest")["reservations"] == []
        assert services.get_all_guests() == []
        beta_stats = services.get_property_stats()["stats"]
        assert beta_stats["guests_total"] == 0
        assert beta_stats["reservations_total"] == 0

    assert alpha_stats["guests_total"] > beta_stats["guests_total"]
    assert alpha_stats["reservations_total"] > beta_stats["reservations_total"]


# ── 3. Business profile + assistant grounding ────────────────────────────


@pytest.mark.parametrize("index", [0, 1])
def test_business_profile_is_tenant_scoped(two_tenants, tenant_switch, index):
    slug = two_tenants[index]
    other = two_tenants[1 - index]
    names = {two_tenants[0]: "Alpha Camp Profile", two_tenants[1]: "Beta Camp Profile"}
    for tenant_slug, name in names.items():
        with tenant_switch(tenant_slug):
            services.set_setting("property_name", name)

    with tenant_switch(slug):
        profile = services.get_business_profile()
        assert profile["name"] == names[slug]
        assert profile["name"] != names[other]


def test_assistant_grounding_excludes_other_tenant_name(two_tenants, tenant_switch):
    alpha, beta = two_tenants
    with tenant_switch(alpha):
        services.set_setting("property_name", "Alpha Grounding Camp")
    with tenant_switch(beta):
        services.set_setting("property_name", "Beta Grounding Camp")

    with tenant_switch(alpha):
        grounding = runtime._assistant_grounding_context("what can you do")
        assert "Business profile" in grounding
        assert "Alpha Grounding Camp" in grounding
        assert "Beta Grounding Camp" not in grounding


# ── 4. Storage keys ──────────────────────────────────────────────────────


@pytest.mark.parametrize("index", [0, 1])
def test_storage_keys_are_tenant_prefixed(two_tenants, tenant_switch, index):
    slug = two_tenants[index]
    with tenant_switch(slug):
        key = storage.storage_key_for_artifact("invoice", "x.txt", tenant_prefix=True)
        plain = storage.storage_key_for_artifact("invoice", "x.txt", tenant_prefix=False)
    assert key == f"tenants/{slug}/invoices/x.txt"
    assert plain == "invoices/x.txt"


# ── 5. Strict fallback for unprovisioned tenants ─────────────────────────


@pytest.mark.parametrize("strict_env,expect_error", [(None, True), ("0", False)])
def test_unprovisioned_tenant_strict_fallback(two_tenants, tenant_switch, monkeypatch, strict_env, expect_error):
    monkeypatch.delenv("SPMS_TENANT_STRICT", raising=False)
    monkeypatch.setattr(mode, "get_mode", lambda: "cloud")
    if strict_env is not None:
        monkeypatch.setenv("SPMS_TENANT_STRICT", strict_env)

    with tenant.tenant_context("ghost-camp"):
        if expect_error:
            with pytest.raises(RuntimeError, match="not provisioned"):
                db.effective_db_path()
        else:
            assert db.effective_db_path() == db.DB_PATH

    # Provisioned tenants keep their own file even under cloud/strict mode.
    with tenant_switch(two_tenants[0]):
        assert Path(db.effective_db_path()) == _tenant_db(two_tenants[0])


# ── 6. Jobs ──────────────────────────────────────────────────────────────


def test_jobs_are_filtered_by_tenant(two_tenants):
    alpha, beta = two_tenants
    queue = jobs.InMemoryJobQueue()
    with tenant.tenant_context(alpha):
        job = queue.enqueue("matrix.probe", {"alpha": True})
    assert job.tenant_id == alpha

    assert queue.dequeue(tenant_id=beta) is None
    claimed = queue.dequeue(tenant_id=alpha)
    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.tenant_id == alpha


# ── 7. Per-tenant backup / restore ───────────────────────────────────────


def test_tenant_backup_and_restore_keeps_other_tenant_untouched(two_tenants):
    alpha, beta = two_tenants
    module = _load_backup_script()
    data_dir = Path(paths.DATA_DIR)

    with tenant.tenant_context(alpha):
        services.set_setting("property_name", "Alpha Camp Original")
    with tenant.tenant_context(beta):
        services.set_setting("property_name", "Beta Camp Untouched")

    db.close()  # checkpoint WAL so file hashes are stable

    beta_db = _tenant_db(beta)
    beta_hash_before = _sha256(beta_db)

    rc, payload = _run_backup_main(module, [alpha, "--data-dir", str(data_dir)])
    assert rc == 0
    assert payload["ok"] is True and payload["integrity_ok"] is True
    snapshot = Path(payload["snapshot"])
    assert snapshot.is_file()

    # Mutate A after the snapshot, then restore the snapshot over it.
    with tenant.tenant_context(alpha):
        services.set_setting("property_name", "Alpha Camp Mutated")
        assert services.get_setting("property_name") == "Alpha Camp Mutated"
    db.close()

    rc, restored = _run_backup_main(module, [alpha, "--data-dir", str(data_dir), "--restore", str(snapshot)])
    assert rc == 0
    assert restored["ok"] is True
    assert restored["integrity_ok"] is True
    assert restored["restored"] is True

    # Restoring A must not touch B's database file.
    assert _sha256(beta_db) == beta_hash_before

    with tenant.tenant_context(alpha):
        assert services.get_setting("property_name") == "Alpha Camp Original"
    with tenant.tenant_context(beta):
        assert services.get_setting("property_name") == "Beta Camp Untouched"


# ── 8. Cross-tenant write guard ──────────────────────────────────────────


def test_cross_tenant_write_not_visible_in_other_tenant_db(two_tenants, tenant_switch):
    alpha, beta = two_tenants

    with tenant_switch(alpha):
        alpha_path = Path(db.effective_db_path())
    with tenant_switch(beta):
        beta_path = Path(db.effective_db_path())
        conn = db.connect()
        products_mod._insert_product(
            conn,
            {
                "tenant_id": beta,
                "type": "product",
                "name": "Beta Secret Item",
                "is_active": 1,
                "is_public": 1,
            },
        )
        conn.commit()

    assert alpha_path != beta_path
    assert alpha_path.is_file() and beta_path.is_file()

    # Read A's DB directly (bypassing tenant routing): B's write is never there.
    conn = sqlite3.connect(str(alpha_path))
    try:
        row = conn.execute("SELECT 1 FROM products WHERE name=?", ("Beta Secret Item",)).fetchone()
    finally:
        conn.close()
    assert row is None

    # Routed reads agree: A cannot see B's product.
    with tenant_switch(alpha):
        assert "Beta Secret Item" not in {row["name"] for row in products_mod.list_public_products()}
