"""Baseline/eval harness for assistant intent routing (no GGUF)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_json(path: str | Path) -> Any:
    import os
    import tempfile

    p = Path(path)
    candidates = [p]
    p_str = str(p)
    tmp_markers = (os.sep + "tmp" + os.sep, tempfile.gettempdir() + os.sep)
    if p_str.startswith(tmp_markers):
        termux_tmp = os.environ.get("PREFIX")
        if termux_tmp:
            candidates.append(Path(termux_tmp) / "tmp" / p.name)
        else:
            candidates.append(Path(tempfile.gettempdir()) / p.name)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            with open(cand, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError(f"Unable to read JSON: {path}")


def _as_cases(spec: Any) -> list[dict[str, Any]]:
    if isinstance(spec, list):
        return [c for c in spec if isinstance(c, dict)]
    if isinstance(spec, dict):
        cases = spec.get("cases")
        if isinstance(cases, list):
            return [c for c in cases if isinstance(c, dict)]
        # Some formats may use "data" or be a single-case-like dict.
        for key in ("data", "items", "examples"):
            v = spec.get(key)
            if isinstance(v, list):
                return [c for c in v if isinstance(c, dict)]
    return []


def _get_query(case: dict[str, Any]) -> str | None:
    for key in ("query", "input", "text", "question", "message", "utterance"):
        v = case.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _get_expected(case: dict[str, Any]) -> str | None:
    expected = case.get("expected")
    if isinstance(expected, dict):
        for key in ("intent", "label", "name"):
            v = expected.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
            if isinstance(v, list) and v:
                first = v[0]
                if isinstance(first, str) and first.strip():
                    return first.strip()
    for key in ("intent", "expected_intent", "label", "gold_intent"):
        v = case.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, list) and v:
            first = v[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
    return None


def _get_case_id(case: dict[str, Any], idx: int) -> str:
    for key in ("case_id", "id", "name"):
        v = case.get(key)
        if v is not None and str(v).strip():
            return str(v).strip()
    return f"case_{idx}"


def evaluate_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        from app_core.assistant.nlu import classify_intent
    except Exception as e:
        raise RuntimeError(f"Failed to import classify_intent: {e}") from e

    total = 0
    correct = 0
    per_intent: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for idx, case in enumerate(cases):
        query = _get_query(case)
        expected = _get_expected(case)
        case_id = _get_case_id(case, idx)
        if not query or not expected:
            skipped.append(
                {
                    "case_id": case_id,
                    "reason": "missing_query" if not query else "missing_expected_intent",
                }
            )
            continue

        try:
            pred_obj = classify_intent(query)
        except Exception as e:
            pred_obj = {"intent": None, "error": str(e)}

        predicted = None
        if isinstance(pred_obj, dict):
            p = pred_obj.get("intent")
            if p is not None:
                predicted = str(p)
        elif isinstance(pred_obj, str):
            predicted = pred_obj

        ok = predicted == expected
        total += 1
        if ok:
            correct += 1

        stats = per_intent.setdefault(expected, {"total": 0, "correct": 0, "accuracy": 0.0})
        stats["total"] += 1
        if ok:
            stats["correct"] += 1

        if not ok:
            failures.append(
                {
                    "case_id": case_id,
                    "query": query,
                    "expected": expected,
                    "predicted": predicted,
                    "confidence": pred_obj.get("confidence") if isinstance(pred_obj, dict) else None,
                    "router": pred_obj.get("router") if isinstance(pred_obj, dict) else None,
                }
            )

    for intent, stats in per_intent.items():
        t = stats["total"]
        c = stats["correct"]
        stats["accuracy"] = (c / t) if t else 0.0

    accuracy = (correct / total) if total else 0.0
    report = {
        "total": total,
        "correct": correct,
        "accuracy": accuracy,
        "per_intent": dict(sorted(per_intent.items())),
        "failures": failures,
        "skipped": skipped,
        "skipped_count": len(skipped),
    }
    return report


def _compare_baseline(report: dict[str, Any], baseline: dict[str, Any]) -> tuple[bool, list[str]]:
    regressions: list[str] = []
    base_acc = float(baseline.get("accuracy", 0.0) or 0.0)
    cur_acc = float(report.get("accuracy", 0.0) or 0.0)
    if cur_acc + 1e-12 < base_acc:
        regressions.append(f"accuracy regressed: baseline={base_acc:.6f} current={cur_acc:.6f}")

    raw_base_pi = baseline.get("per_intent")
    base_pi: dict[Any, Any] = raw_base_pi if isinstance(raw_base_pi, dict) else {}
    raw_cur_pi = report.get("per_intent")
    cur_pi: dict[Any, Any] = raw_cur_pi if isinstance(raw_cur_pi, dict) else {}
    for intent, bstats in base_pi.items():
        if not isinstance(bstats, dict):
            continue
        bacc = float(bstats.get("accuracy", 0.0) or 0.0)
        cstats = cur_pi.get(intent)
        if not isinstance(cstats, dict):
            regressions.append(f"intent missing/regressed: {intent} baseline={bacc:.6f} current=missing")
            continue
        cacc = float(cstats.get("accuracy", 0.0) or 0.0)
        if cacc + 1e-12 < bacc:
            regressions.append(f"intent regressed: {intent} baseline={bacc:.6f} current={cacc:.6f}")

    return (len(regressions) == 0), regressions


def _write_report(path: str | Path, report: dict[str, Any]) -> str:
    import os
    import tempfile

    p = Path(path)
    candidates = [p]
    # Termux may not allow /tmp; fall back to PREFIX tmp.
    p_str = str(p)
    tmp_markers = (os.sep + "tmp" + os.sep, tempfile.gettempdir() + os.sep)
    if p_str.startswith(tmp_markers):
        termux_prefix = os.environ.get("PREFIX")
        if termux_prefix:
            candidates.append(Path(termux_prefix) / "tmp" / p.name)
        else:
            candidates.append(Path(tempfile.gettempdir()) / p.name)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            if cand.parent and str(cand.parent) not in ("", "."):
                cand.parent.mkdir(parents=True, exist_ok=True)
            with open(cand, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2, sort_keys=True)
                f.write("\n")
            return str(cand)
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError(f"Unable to write report: {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate assistant intent routing baseline.")
    parser.add_argument("--spec", required=True, help="Path to dataset spec JSON (meta/cases).")
    parser.add_argument("--out", required=True, help="Path to write JSON report.")
    parser.add_argument("--baseline", help="Baseline report JSON to compare against.")
    args = parser.parse_args(argv)

    spec = _load_json(args.spec)
    cases = _as_cases(spec)
    report = evaluate_cases(cases)

    meta = spec.get("meta") if isinstance(spec, dict) else None
    report["spec"] = str(args.spec)
    if isinstance(meta, dict):
        report["meta"] = meta

    _write_report(args.out, report)

    if args.baseline:
        baseline = _load_json(args.baseline)
        ok, regressions = _compare_baseline(report, baseline)
        if ok:
            print("eval passed")
            return 0
        print("eval failed")
        for r in regressions:
            print(f"- {r}")
        return 1

    print("baseline report written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
