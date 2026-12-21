"""P6 on-device trainer: multi-tenant aggregation of sanitized share packages."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from app_core import db, paths, services, tenant
from app_core.assistant import training_data_share as tds

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "train_tenant_aggregate.py"
_spec = importlib.util.spec_from_file_location("train_tenant_aggregate", _SCRIPT)
assert _spec is not None and _spec.loader is not None
trainer = importlib.util.module_from_spec(_spec)
sys.modules["train_tenant_aggregate"] = trainer
_spec.loader.exec_module(trainer)


@pytest.fixture
def tenant_env(tmp_path, monkeypatch):
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "property_manager.db", raising=False)
    monkeypatch.setattr(db, "_conn", None, raising=False)
    monkeypatch.setattr(services, "EXPORT_DIR", tmp_path / "exports", raising=False)
    monkeypatch.setattr(services, "INVOICE_DIR", tmp_path / "invoices", raising=False)
    monkeypatch.setattr(services, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    from app_core.services import _monolith as _mono

    monkeypatch.setattr(_mono, "EXPORT_DIR", tmp_path / "exports", raising=False)
    monkeypatch.setattr(_mono, "INVOICE_DIR", tmp_path / "invoices", raising=False)
    monkeypatch.setattr(_mono, "ANALYTICS_EXPORT_DIR", tmp_path / "exports" / "analytics", raising=False)
    # Keep share-state writes inside the tmp tree; per-tenant overrides below.
    monkeypatch.setattr(tds, "SHARE_STATE_PATH", tmp_path / "share_state.json", raising=False)
    monkeypatch.delenv("SPMS_TENANT_ID", raising=False)
    yield tmp_path
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
def _seed_tenant(
    tenant_env, monkeypatch, slug: str, *, unique: str, email: str, consent: bool = True,
    db_only_feedback: bool = False,
):
    """Provision (unless default) and seed 1 interaction + 1 feedback + 1 policy row."""
    if slug == tenant.DEFAULT_TENANT_ID:
        services.init_db()
    else:
        tenant.provision_tenant_data(slug, name=slug)
    root = paths.tenant_data_dir(slug)
    nlu = root / "assistant_nlu"
    nlu.mkdir(parents=True, exist_ok=True)
    with tenant.tenant_context(slug):
        if consent:
            monkeypatch.setattr(tds, "SHARE_STATE_PATH", tenant_env / f"share-{slug}.json", raising=False)
            # set_share_consent REQUIRES explicit consent text when enabling.
            tds.set_share_consent(True, actor="tester", consent_text="I consent to on-device aggregation")
        monkeypatch.setattr(tds, "INTERACTIONS_PATH", nlu / "interactions.jsonl", raising=False)
        tds.record_sanitized_interaction(
            message=f"show profile for {unique} guest #48291037 contact {email}",
            answer=f"profile for {unique}",
            intent="guest_profile",
            confidence=0.9,
            tools_used=["guest_profile"],
            source="test",
            ok=True,
            session_id=f"sess-{slug}",
        )
        feedback = {
            "created_at": "2026-12-01 10:00:00",
            "message": f"find guest {unique} guest #987654321 email {email}",
            "predicted_intent": "greeting_smalltalk",
            "corrected_intent": "guest_search",
            "rating": 1,
            "expected_answer": "found the guest",
            "user_note": "correct intent please",
            "source": "test",
            "status": "new",
        }
        (nlu / "feedback.jsonl").write_text(json.dumps(feedback) + "\n", encoding="utf-8")
        if db_only_feedback:
            # DB-only assistant_feedback row (no JSONL counterpart): the
            # builder reads the file, so aggregation must supplement from DB.
            db.execute(
                "INSERT INTO assistant_feedback"
                " (message, predicted_intent, corrected_intent, rating, answer_preview, user_note, source, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f"dbonly {unique} guest #555666777 {email}", "greeting_smalltalk",
                 "guest_search", 1, "found via db", "db note", "test", "new"),
            )
        db.execute(
            "INSERT INTO assistant_policy_audit"
            " (at, actor_role, action_type, effect, reason)"
            " VALUES (?, ?, ?, ?, ?)",
            ("2026-12-01 10:00:00", "manager", "guest_search", "allow", f"policy {unique} guest #111222333"),
        )
    return root


def _read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_aggregate_merges_both_tenants_redacts_and_skips(tenant_env, monkeypatch):
    _seed_tenant(tenant_env, monkeypatch, "alpha-camp", unique="alphauniquephrase",
                 email="zqxalpha987@example.test")
    _seed_tenant(tenant_env, monkeypatch, "beta-camp", unique="betauniquephrase",
                 email="zqxbeta654@example.test", db_only_feedback=True)
    # No consent for gamma: must be skipped, never silently enabled.
    _seed_tenant(tenant_env, monkeypatch, "gamma-camp", unique="gammauniquephrase",
                 email="zqxgamma321@example.test", consent=False)
    # Default tenant seeded + consented, but excluded without the flag.
    _seed_tenant(tenant_env, monkeypatch, tenant.DEFAULT_TENANT_ID, unique="defaultuniquephrase",
                 email="zqxdefault111@example.test")

    out_dir = tenant_env / "training-out"
    summary = trainer.aggregate_tenant_training(out_dir=out_dir)

    assert summary["ok"] is True
    aggregated = out_dir / "aggregated.jsonl"
    text = aggregated.read_text(encoding="utf-8")
    rows = _read_lines(aggregated)

    # Entries from BOTH consented tenants; gamma (no consent) and default excluded.
    assert "alphauniquephrase" in text
    assert "betauniquephrase" in text
    assert "gammauniquephrase" not in text
    assert "defaultuniquephrase" not in text

    # Redaction: distinctive guest identifiers seeded in feedback/interactions
    # (emails and long guest IDs, the patterns the sanitizer redacts) are gone.
    for secret in ("zqxalpha987@example.test", "zqxbeta654@example.test",
                   "48291037", "987654321", "111222333", "555666777"):
        assert secret not in text
    assert "[REDACTED_EMAIL]" in text
    # Long guest IDs are caught by the sanitizer's phone/number patterns first.
    assert "[REDACTED_PHONE]" in text

    # No tenant slug/key inside row payloads (counts live only in the manifest).
    assert "alpha-camp" not in text
    assert "beta-camp" not in text
    assert all("tenant" not in row and "tenant_key" not in row for row in rows)

    # Manifest counts: 1 feedback + 1 interaction + 1 policy row per tenant,
    # plus beta's DB-only feedback row (4th row, still sanitized/deduped).
    assert "dbonly betauniquephrase" in text
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generated_at"]
    assert manifest["per_tenant_counts"] == {"alpha-camp": 3, "beta-camp": 4}
    assert manifest["total_rows"] == 7 == len(rows)
    skipped = {entry["tenant"]: entry["reason"] for entry in manifest["skipped_tenants"]}
    assert skipped == {"gamma-camp": "consent_disabled"}
    assert summary["per_tenant_counts"] == manifest["per_tenant_counts"]
    assert summary["total_rows"] == manifest["total_rows"]


def test_aggregate_include_default(tenant_env, monkeypatch):
    _seed_tenant(tenant_env, monkeypatch, "alpha-camp", unique="alphauniquephrase",
                 email="zqxalpha987@example.test")
    _seed_tenant(tenant_env, monkeypatch, tenant.DEFAULT_TENANT_ID, unique="defaultuniquephrase",
                 email="zqxdefault111@example.test")

    out_dir = tenant_env / "training-out-default"
    summary = trainer.aggregate_tenant_training(out_dir=out_dir, include_default=True)

    text = (out_dir / "aggregated.jsonl").read_text(encoding="utf-8")
    assert "alphauniquephrase" in text
    assert "defaultuniquephrase" in text
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["per_tenant_counts"] == {"alpha-camp": 3, tenant.DEFAULT_TENANT_ID: 3}
    assert manifest["total_rows"] == 6
    assert summary["skipped_tenants"] == []


def test_main_prints_single_json_line(tenant_env, monkeypatch, capsys):
    _seed_tenant(tenant_env, monkeypatch, "alpha-camp", unique="alphauniquephrase",
                 email="zqxalpha987@example.test")

    out_dir = tenant_env / "training-out-cli"
    rc = trainer.main(["--out", str(out_dir)])

    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    summary = json.loads(lines[0])
    assert summary["ok"] is True
    assert summary["total_rows"] == 3
    assert (out_dir / "aggregated.jsonl").exists()
    assert (out_dir / "manifest.json").exists()


def test_train_publishes_bundle_with_stubbed_trainer(tenant_env, monkeypatch):
    _seed_tenant(tenant_env, monkeypatch, "alpha-camp", unique="alphauniquephrase",
                 email="zqxalpha987@example.test")

    def _fake_load(root, extra_jsonl="", include_cocamp_persona=False, include_paths=None):
        assert Path(extra_jsonl).exists()
        return [{"text": "find a guest", "label": "guest_search"}]

    def _fake_train(rows, *, backend="sklearn", base_model="", out_dir=None, out_file=None):
        assert backend == "sklearn"
        assert out_file is not None
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"fake-joblib")
        return {"backend": backend, "train": len(rows), "output": str(out_file)}

    monkeypatch.setattr(
        "app_core.assistant.intent_training.load_intent_dataset", _fake_load, raising=False
    )
    monkeypatch.setattr(
        "app_core.assistant.intent_training.train_intent_model", _fake_train, raising=False
    )

    summary = trainer.aggregate_tenant_training(out_dir=tenant_env / "training-out-train", train=True)

    assert summary["ok"] is True
    assert summary["trained"] is True
    bundle_dir = tenant_env / "models" / "intent-router"
    assert (bundle_dir / "assistant_intent_sklearn.joblib").read_bytes() == b"fake-joblib"
    metrics = json.loads((bundle_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["train"] == 1
    assert summary["total_rows"] == 3
