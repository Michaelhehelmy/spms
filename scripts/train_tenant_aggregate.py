#!/usr/bin/env python3
"""On-device multi-tenant training aggregation (P6).

For each active tenant in the control registry (plus the local-default
tenant only with ``--include-default``), enter that tenant's context and
collect the sanitized rows from
``app_core.assistant.training_data_share.build_training_share_package()``.
Rows are merged, deduplicated, and written to ``aggregated.jsonl`` next to a
``manifest.json`` with aggregate counts only -- no tenant slug/key is added
to any row payload.

Consent is never silently enabled here: a tenant whose
``assistant_training_share_enabled`` setting is off (checked via
``training_data_share._enabled()`` inside the tenant context) is recorded
in ``skipped_tenants`` and contributes no rows.

The package builder reads tenant feedback from
``PROJECT_ROOT/data/assistant_nlu/feedback.jsonl`` and interactions from a
module-level ``INTERACTIONS_PATH`` captured at import time, neither of
which is tenant-scoped. To collect genuinely per-tenant rows this script
temporarily rebinds those two globals per tenant: interactions point at
``<tenant-data-dir>/assistant_nlu/interactions.jsonl`` and ``PROJECT_ROOT``
points at a small shim tree whose ``data/assistant_nlu/feedback.jsonl``
links to the tenant's own feedback file (all other shim paths are absent,
so the shared seed/curated sections of the package come back empty --
those are identical for every tenant and are re-added by the intent
trainer itself). The original globals are always restored. Policy-audit
rows already come from the tenant-scoped DB via the builder. Because the
builder's feedback section reads only the JSONL file, sanitized
``assistant_feedback`` DB rows (the tenant-scoped side of
``assistant.record_feedback``) are supplemented through the same
``_sanitize_feedback`` sanitizer and merged/deduplicated with the package
rows.

Usage:
    python scripts/train_tenant_aggregate.py [--data-dir DIR] [--train]
        [--include-default] [--out DIR]

Prints a single JSON summary line to stdout. Exit 0 on successful
aggregation even if some tenants were skipped; nonzero only when
``--train`` was requested and training failed (e.g. sklearn unavailable).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core import db as app_db  # noqa: E402
from app_core import paths as app_paths  # noqa: E402
from app_core import services as app_services  # noqa: E402
from app_core import tenant as app_tenant  # noqa: E402
from app_core.assistant import training_data_share as tds  # noqa: E402


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _apply_data_dir(data_dir: str | Path | None) -> Path:
    """Resolve the effective data dir, rebinding path globals if overridden.

    When ``data_dir`` is None the current ``paths.DATA_DIR`` wins (this is
    what tests monkeypatch). When given, rebind paths/db (and the
    training-share module defaults) and drop cached DB connections so
    tenant routing resolves under the new root.
    """
    if data_dir is None:
        return Path(app_paths.DATA_DIR)
    resolved = Path(data_dir).expanduser().resolve(strict=False)
    try:
        app_db.close()
    except Exception:
        pass
    app_paths.DATA_DIR = resolved
    app_paths.DB_PATH = resolved / "property_manager.db"
    app_paths.BASE_DIR = resolved
    app_paths.EXPORT_DIR = resolved / "exports"
    app_paths.INVOICE_DIR = resolved / "invoices"
    app_db.DATA_DIR = resolved
    app_db.DB_PATH = resolved / "property_manager.db"
    app_db.BASE_DIR = resolved
    app_db._conn = None  # noqa: SLF001 - intentional reset after rebinding
    try:
        app_db._conns.clear()  # noqa: SLF001
        app_db._conn_paths.clear()  # noqa: SLF001
    except Exception:
        pass
    mono = getattr(app_services, "_monolith", None)
    for mod in (app_services, mono):
        if mod is None:
            continue
        for attr, value in (
            ("DATA_DIR", resolved),
            ("EXPORT_DIR", resolved / "exports"),
            ("INVOICE_DIR", resolved / "invoices"),
        ):
            try:
                setattr(mod, attr, value)
            except Exception:
                pass
    tds.SHARE_STATE_PATH = resolved / "assistant_training_share_state.json"
    tds.INTERACTIONS_PATH = resolved / "assistant_nlu" / "interactions.jsonl"
    return resolved


def _discover_tenants(*, include_default: bool) -> list[str]:
    """Active control-registry slugs, unioned with tenants/ subdirs."""
    slugs: set[str] = set()
    try:
        with app_tenant.tenant_context(app_tenant.DEFAULT_TENANT_ID):
            try:
                app_services.init_db()
            except Exception:
                pass
            for row in app_tenant.list_tenants(status="active", limit=1000):
                key = str(row.get("tenant_key") or "").strip()
                if key and key != app_tenant.DEFAULT_TENANT_ID:
                    slugs.add(key)
    except Exception:
        pass
    tenants_dir = Path(app_paths.DATA_DIR) / "tenants"
    try:
        if tenants_dir.is_dir():
            for child in sorted(tenants_dir.iterdir()):
                if child.is_dir() and (child / "property_manager.db").exists():
                    slugs.add(child.name)
    except Exception:
        pass
    if include_default:
        slugs.add(app_tenant.DEFAULT_TENANT_ID)
    return sorted(slugs)


def _build_scoped_package(tenant_root: Path) -> dict[str, Any]:
    """Call the share-package builder scoped to one tenant's data root.

    Temporarily rebinds ``tds.INTERACTIONS_PATH`` to the tenant's
    interactions file and ``tds.PROJECT_ROOT`` to a shim tree linking the
    tenant's feedback file at the path the builder reads. Restores both
    globals afterwards, even on error.
    """
    orig_root = tds.PROJECT_ROOT
    orig_interactions = tds.INTERACTIONS_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="spms-train-shim-") as tmp:
            shim = Path(tmp)
            feedback_src = tenant_root / "assistant_nlu" / "feedback.jsonl"
            if feedback_src.exists():
                dest = shim / "data" / "assistant_nlu" / "feedback.jsonl"
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    dest.symlink_to(feedback_src.resolve())
                except OSError:
                    shutil.copyfile(feedback_src, dest)
            tds.PROJECT_ROOT = shim
            tds.INTERACTIONS_PATH = tenant_root / "assistant_nlu" / "interactions.jsonl"
            return tds.build_training_share_package()
    finally:
        tds.PROJECT_ROOT = orig_root
        tds.INTERACTIONS_PATH = orig_interactions


def _package_rows(package: dict[str, Any]) -> list[dict[str, Any]]:
    """All sanitized list rows from a share package (no tenant tagging)."""
    rows: list[dict[str, Any]] = []
    data = package.get("data") if isinstance(package, dict) else None
    if not isinstance(data, dict):
        return rows
    for value in data.values():
        if isinstance(value, list):
            for row in value:
                if isinstance(row, dict):
                    rows.append(row)
    return rows


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = hashlib.sha256(
            json.dumps(row, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _train_intent(aggregated_path: Path, data_dir: Path) -> dict[str, Any]:
    """Train the sklearn intent router on canonical seed + aggregated rows.

    Publishes ``<data_dir>/models/intent-router/assistant_intent_sklearn.joblib``
    (the sklearn bundle layout from scripts/train_assistant_intent.py,
    rooted under the data dir) plus ``metrics.json`` alongside it.
    Raises ImportError when sklearn/joblib are unavailable.
    """
    from app_core.assistant.intent_training import load_intent_dataset, train_intent_model

    rows = load_intent_dataset(app_paths.PROJECT_ROOT, extra_jsonl=str(aggregated_path))
    if not rows:
        raise ValueError("No training rows produced from the aggregated dataset.")
    bundle_dir = data_dir / "models" / "intent-router"
    out_file = bundle_dir / "assistant_intent_sklearn.joblib"
    metrics = train_intent_model(rows, backend="sklearn", out_file=out_file)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )
    metrics = dict(metrics)
    metrics["bundle_dir"] = str(bundle_dir)
    metrics["output"] = str(out_file)
    return metrics


def aggregate_tenant_training(
    *,
    data_dir: str | Path | None = None,
    include_default: bool = False,
    out_dir: str | Path | None = None,
    train: bool = False,
) -> dict[str, Any]:
    """Aggregate sanitized per-tenant training rows into one dataset.

    Returns the manifest dict plus summary fields (``ok``, output paths,
    and -- when ``train`` succeeds -- ``trained``/``train_metrics``). When
    training is requested but fails (e.g. sklearn unavailable) the
    aggregation files are still written and the returned summary carries
    ``ok=False`` and an ``error`` string; ``main`` maps that to a nonzero
    exit. Aggregation itself never raises for a skipped tenant.
    """
    effective_data_dir = _apply_data_dir(data_dir)

    if out_dir is None:
        out_path = effective_data_dir / "training"
        aggregated_path = out_path / "aggregated.jsonl"
        manifest_path = out_path / "manifest.json"
    else:
        out_path = Path(out_dir).expanduser()
        if out_path.suffix == ".jsonl":
            aggregated_path = out_path
            manifest_path = out_path.parent / "manifest.json"
        else:
            aggregated_path = out_path / "aggregated.jsonl"
            manifest_path = out_path / "manifest.json"

    per_tenant_counts: dict[str, int] = {}
    skipped_tenants: list[dict[str, str]] = []
    collected: list[dict[str, Any]] = []

    for slug in _discover_tenants(include_default=include_default):
        try:
            with app_tenant.tenant_context(slug):
                if not tds._enabled():
                    skipped_tenants.append({"tenant": slug, "reason": "consent_disabled"})
                    continue
                tenant_root = Path(app_paths.tenant_data_dir(slug))
                package = _build_scoped_package(tenant_root)
                rows = _package_rows(package)
                # Builder feedback reads the JSONL file only; also take the
                # tenant-scoped assistant_feedback DB rows through the same
                # sanitizer (dedupe below collapses file/DB duplicates).
                try:
                    from app_core.assistant.feedback import list_feedback

                    rows.extend(tds._sanitize_feedback(list_feedback(limit=5000)))
                except Exception:
                    pass
                per_tenant_counts[slug] = len(rows)
                collected.extend(rows)
        except Exception as exc:  # one bad tenant must not sink the run
            skipped_tenants.append({"tenant": slug, "reason": f"error:{type(exc).__name__}"})

    deduped = _dedupe(collected)

    aggregated_path.parent.mkdir(parents=True, exist_ok=True)
    with aggregated_path.open("w", encoding="utf-8") as fh:
        for row in deduped:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    manifest: dict[str, Any] = {
        "generated_at": _now_iso(),
        "per_tenant_counts": per_tenant_counts,
        "total_rows": len(deduped),
        "skipped_tenants": skipped_tenants,
    }
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )

    summary: dict[str, Any] = {
        "ok": True,
        "generated_at": manifest["generated_at"],
        "per_tenant_counts": per_tenant_counts,
        "total_rows": len(deduped),
        "skipped_tenants": skipped_tenants,
        "data_dir": str(effective_data_dir),
        "aggregated_path": str(aggregated_path),
        "manifest_path": str(manifest_path),
        "include_default": bool(include_default),
    }

    if train:
        try:
            metrics = _train_intent(aggregated_path, effective_data_dir)
        except ImportError as exc:
            summary["ok"] = False
            summary["trained"] = False
            summary["error"] = f"sklearn_unavailable: {exc}"
            return summary
        except Exception as exc:
            summary["ok"] = False
            summary["trained"] = False
            summary["error"] = f"training_failed: {type(exc).__name__}: {exc}"
            return summary
        summary["trained"] = True
        summary["train_metrics"] = metrics

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Aggregate sanitized per-tenant training rows and optionally train the intent router."
    )
    parser.add_argument("--data-dir", default="", help="Data dir holding tenants/ and the control DB.")
    parser.add_argument("--train", action="store_true", help="Also train/publish the sklearn intent router.")
    parser.add_argument(
        "--include-default",
        action="store_true",
        help="Include the local-default tenant (excluded by default).",
    )
    parser.add_argument("--out", default="", help="Output directory for aggregated.jsonl + manifest.json.")
    args = parser.parse_args(argv)

    try:
        summary = aggregate_tenant_training(
            data_dir=args.data_dir or None,
            include_default=bool(args.include_default),
            out_dir=args.out or None,
            train=bool(args.train),
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
