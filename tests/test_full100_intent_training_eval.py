from __future__ import annotations

import json
import os
import runpy
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from app_core.assistant.intent_training import eval as it_eval


def test_load_json_valid_invalid_and_tmp_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "spec.json"
    path.write_text('{"cases": []}', encoding="utf-8")
    assert it_eval._load_json(path) == {"cases": []}
    assert it_eval._load_json(str(path)) == {"cases": []}

    bad = Path("_spms_bad_json_test.json")
    bad.write_text("not-json", encoding="utf-8")
    try:
        with pytest.raises(json.JSONDecodeError):
            it_eval._load_json(bad)
    finally:
        bad.unlink()

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    name = "termux-no-prefix.json"
    requested = tmp_path / "subdir" / name
    fallback = tmp_path / name
    fallback.write_text('{"ok": true}', encoding="utf-8")
    monkeypatch.delenv("PREFIX", raising=False)
    assert it_eval._load_json(requested) == {"ok": True}

    name2 = "termux-prefix.json"
    requested2 = tmp_path / "subdir2" / name2
    prefix = tmp_path / "termux"
    prefixed_fallback = prefix / "tmp" / name2
    prefixed_fallback.parent.mkdir(parents=True, exist_ok=True)
    prefixed_fallback.write_text('{"prefix": true}', encoding="utf-8")
    monkeypatch.setenv("PREFIX", str(prefix))
    assert it_eval._load_json(requested2) == {"prefix": True}


def test_load_json_all_candidates_fail_raises_last_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delenv("PREFIX", raising=False)
    missing = tmp_path / "subdir" / "missing.json"
    with pytest.raises(FileNotFoundError):
        it_eval._load_json(missing)


def test_as_cases_all_shapes_and_invalid_rows() -> None:
    valid = [{"a": 1}, "x", None, {"b": 2}, []]
    assert it_eval._as_cases(valid) == [{"a": 1}, {"b": 2}]
    assert it_eval._as_cases(None) == []
    assert it_eval._as_cases("x") == []
    assert it_eval._as_cases(1) == []
    assert it_eval._as_cases([]) == []
    assert it_eval._as_cases({}) == []
    assert it_eval._as_cases({"cases": [{"a": 1}, 2, None, {"b": 3}]}) == [{"a": 1}, {"b": 3}]
    assert it_eval._as_cases({"cases": {}}) == []
    assert it_eval._as_cases({"data": [{"a": 1}, "x"]}) == [{"a": 1}]
    assert it_eval._as_cases({"items": [{"a": 1}, "x"]}) == [{"a": 1}]
    assert it_eval._as_cases({"examples": [{"a": 1}, "x"]}) == [{"a": 1}]
    assert it_eval._as_cases({"cases": [], "data": [{"a": 1}]}) == []


def test_get_query_all_keys_priority_whitespace_and_invalid() -> None:
    assert it_eval._get_query({}) is None
    assert it_eval._get_query({"query": ""}) is None
    assert it_eval._get_query({"query": "   "}) is None
    assert it_eval._get_query({"query": 1}) is None
    assert it_eval._get_query({"query": "  hello  "}) == "hello"
    assert it_eval._get_query({"query": "q", "input": "i"}) == "q"
    assert it_eval._get_query({"query": "", "input": "i"}) == "i"
    assert it_eval._get_query({"input": "i"}) == "i"
    assert it_eval._get_query({"text": "t"}) == "t"
    assert it_eval._get_query({"question": "q"}) == "q"
    assert it_eval._get_query({"message": "m"}) == "m"
    assert it_eval._get_query({"utterance": "u"}) == "u"


def test_get_expected_nested_and_top_level_lists_strings_and_invalid() -> None:
    assert it_eval._get_expected({}) is None
    assert it_eval._get_expected({"expected": None}) is None
    assert it_eval._get_expected({"expected": {}}) is None
    assert it_eval._get_expected({"expected": "greeting"}) is None
    assert it_eval._get_expected({"expected": {"intent": " greeting "}}) == "greeting"
    assert it_eval._get_expected({"expected": {"label": "label"}}) == "label"
    assert it_eval._get_expected({"expected": {"name": "name"}}) == "name"
    assert it_eval._get_expected({"expected": {"intent": "", "label": "x"}}) == "x"
    assert it_eval._get_expected({"expected": {"intent": ["greeting", "x"]}}) == "greeting"
    assert it_eval._get_expected({"expected": {"intent": [""], "label": "x"}}) == "x"
    assert it_eval._get_expected({"expected": {"intent": [1], "label": "x"}}) == "x"
    assert it_eval._get_expected({"expected": {"intent": []}}) is None

    assert it_eval._get_expected({"intent": " greeting "}) == "greeting"
    assert it_eval._get_expected({"expected_intent": "greeting"}) == "greeting"
    assert it_eval._get_expected({"label": "label"}) == "label"
    assert it_eval._get_expected({"gold_intent": "gold"}) == "gold"
    assert it_eval._get_expected({"intent": ""}) is None
    assert it_eval._get_expected({"intent": []}) is None
    assert it_eval._get_expected({"intent": [""]}) is None
    assert it_eval._get_expected({"intent": [1]}) is None
    assert it_eval._get_expected({"intent": ["x"]}) == "x"


def test_get_case_id_priority_blank_and_unicode() -> None:
    assert it_eval._get_case_id({}, 7) == "case_7"
    assert it_eval._get_case_id({"case_id": " id ", "id": "x"}, 1) == "id"
    assert it_eval._get_case_id({"case_id": "", "id": 2}, 1) == "2"
    assert it_eval._get_case_id({"case_id": None, "id": None, "name": " n "}, 1) == "n"
    assert it_eval._get_case_id({"id": 0}, 1) == "0"


def test_evaluate_cases_full_matrix_with_classifier_monkeypatched(monkeypatch: pytest.MonkeyPatch) -> None:
    import app_core.assistant.nlu as nlu

    def fake_classify(query: str) -> Any:
        if query == "explode":
            raise RuntimeError("classifier boom")
        if query == "string":
            return "greeting"
        if query == "none":
            return None
        if query == "nonstring":
            return 123
        if query == "intent-none":
            return {"intent": None}
        return {"intent": query.split(" ", 1)[0], "confidence": 0.75, "router": "test"}

    monkeypatch.setattr(nlu, "classify_intent", fake_classify)
    cases: list[dict[str, Any]] = [
        {},
        {"query": "x"},
        {"query": "   ", "intent": "greeting"},
        {"query": "x", "intent": "   "},
        {"query": "x", "intent": []},
        {"query": "x", "intent": [""]},
        {"query": "x", "intent": [1]},
        {"query": "greeting hello", "intent": "greeting", "case_id": "ok"},
        {"query": "greeting hello", "intent": ["greeting"], "id": "ok-list"},
        {"query": "help", "intent": "greeting", "name": "wrong"},
        {"query": "string", "intent": "greeting"},
        {"query": "none", "intent": "greeting"},
        {"query": "nonstring", "intent": "greeting", "case_id": "nonstring"},
        {"query": "intent-none", "intent": "greeting"},
        {"query": "explode", "intent": "greeting", "case_id": "explode"},
        {"query": "x", "expected": {"intent": "x"}, "case_id": "nested"},
    ]
    report = it_eval.evaluate_cases(cases)

    skipped_count = sum(1 for c in cases if not it_eval._get_query(c) or not it_eval._get_expected(c))
    total_count = len(cases) - skipped_count
    assert report["total"] == total_count == 9
    assert report["correct"] == 4
    assert report["accuracy"] == 4 / 9
    assert report["skipped_count"] == skipped_count
    assert {"case_id": "case_0", "reason": "missing_query"} in report["skipped"]
    assert {"case_id": "case_1", "reason": "missing_expected_intent"} in report["skipped"]
    assert not any(item["case_id"] == "ok" for item in report["failures"])
    assert not any(item["case_id"] == "ok-list" for item in report["failures"])

    wrong = next(item for item in report["failures"] if item["case_id"] == "wrong")
    assert wrong["confidence"] == 0.75
    assert wrong["router"] == "test"

    explode = next(item for item in report["failures"] if item["case_id"] == "explode")
    assert explode["predicted"] is None
    assert explode["confidence"] is None
    assert explode["router"] is None

    nonstring = next(item for item in report["failures"] if item["case_id"] == "nonstring")
    assert nonstring["confidence"] is None
    assert nonstring["router"] is None

    per = report["per_intent"]
    assert per["greeting"]["total"] == 8
    assert per["greeting"]["correct"] == 3
    assert per["greeting"]["accuracy"] == 0.375


def test_evaluate_cases_empty_and_import_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import app_core.assistant.nlu as nlu

    monkeypatch.setattr(nlu, "classify_intent", lambda q: {"intent": "x"})
    assert it_eval.evaluate_cases([]) == {
        "total": 0,
        "correct": 0,
        "accuracy": 0.0,
        "per_intent": {},
        "failures": [],
        "skipped": [],
        "skipped_count": 0,
    }

    real_import = __import__

    def failing_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "app_core.assistant.nlu":
            raise RuntimeError("no nlu")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", failing_import)
    with pytest.raises(RuntimeError, match="Failed to import classify_intent: no nlu"):
        it_eval.evaluate_cases([])


def test_compare_baseline_full_matrix() -> None:
    report = {"accuracy": 0.5, "per_intent": {"a": {"accuracy": 0.5}, "b": {"accuracy": 1.0}, "c": {"accuracy": 0.25}}}
    assert it_eval._compare_baseline(report, {}) == (True, [])
    assert it_eval._compare_baseline(report, {"accuracy": 0.4})[0] is True

    ok, regressions = it_eval._compare_baseline(report, {"accuracy": 0.6})
    assert ok is False
    assert regressions == ["accuracy regressed: baseline=0.600000 current=0.500000"]

    baseline = {
        "accuracy": 0.1,
        "per_intent": {
            "a": {"accuracy": 0.6},
            "b": {"accuracy": 1.0},
            "c": {"accuracy": 0.25},
            "d": {"accuracy": 0.0},
            "e": {"accuracy": 1.0},
            "f": "not-dict",
        },
    }
    ok, regressions = it_eval._compare_baseline(report, baseline)
    assert ok is False
    assert "intent regressed: a baseline=0.600000 current=0.500000" in regressions
    assert "intent missing/regressed: d baseline=0.000000 current=missing" in regressions
    assert "intent missing/regressed: e baseline=1.000000 current=missing" in regressions
    assert all("f" not in r for r in regressions)
    assert it_eval._compare_baseline({"accuracy": 1, "per_intent": []}, {"accuracy": 0, "per_intent": []}) == (True, [])


def test_write_report_regular_and_tmp_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = {"z": 1, "a": {"café": True}}
    out = tmp_path / "nested" / "report.json"
    result = it_eval._write_report(out, report)
    assert result == str(out)
    assert json.loads(out.read_text(encoding="utf-8")) == report
    rendered = out.read_text(encoding="utf-8")
    assert rendered.endswith("\n")
    assert rendered.index('"a"') < rendered.index('"z"')

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delenv("PREFIX", raising=False)
    name = "termux-report-no-prefix.json"
    requested = tmp_path / "subdir" / name
    requested.mkdir(parents=True)  # force first destination to fail; fallback must be used
    written = tmp_path / name
    assert it_eval._write_report(requested, report) == str(written)
    assert json.loads(written.read_text(encoding="utf-8")) == report

    name2 = "termux-report-prefix.json"
    requested2 = tmp_path / "subdir2" / name2
    requested2.mkdir(parents=True)
    prefix = tmp_path / "prefix"
    monkeypatch.setenv("PREFIX", str(prefix))
    written2 = prefix / "tmp" / name2
    assert it_eval._write_report(requested2, report) == str(written2)
    assert json.loads(written2.read_text(encoding="utf-8")) == report


def test_main_without_baseline_with_meta_and_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import app_core.assistant.nlu as nlu

    monkeypatch.setattr(nlu, "classify_intent", lambda q: {"intent": "greeting"})
    spec = tmp_path / "spec.json"
    out = tmp_path / "out" / "report.json"
    spec.write_text(
        json.dumps(
            {
                "meta": {"name": "unit", "café": True},
                "cases": [
                    {"query": "hello", "intent": "greeting", "case_id": "a"},
                    {"query": "hello", "intent": "other", "case_id": "b"},
                    {"query": "hello"},
                ],
                "extra": 1,
            }
        ),
        encoding="utf-8",
    )
    assert it_eval.main(["--spec", str(spec), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.strip() == "baseline report written"
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["total"] == 2
    assert report["correct"] == 1
    assert report["spec"] == str(spec)
    assert report["meta"] == {"name": "unit", "café": True}
    assert report["skipped_count"] == 1


def test_main_baseline_pass_fail_and_case_shapes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import app_core.assistant.nlu as nlu

    monkeypatch.setattr(nlu, "classify_intent", lambda q: {"intent": "greeting"})
    spec = tmp_path / "list-spec.json"
    spec.write_text(json.dumps([{"query": "hello", "intent": "greeting"}, "skip"]), encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    out = tmp_path / "report.json"

    baseline.write_text(json.dumps({"accuracy": 1.0, "per_intent": {"greeting": {"accuracy": 1.0}}}), encoding="utf-8")
    assert it_eval.main(["--spec", str(spec), "--out", str(out), "--baseline", str(baseline)]) == 0
    assert capsys.readouterr().out.strip() == "eval passed"

    baseline.write_text(json.dumps({"accuracy": 1.0, "per_intent": {"greeting": {"accuracy": 1.0}, "other": {"accuracy": 1.0}}}), encoding="utf-8")
    assert it_eval.main(["--spec", str(spec), "--out", str(out), "--baseline", str(baseline)]) == 1
    printed = capsys.readouterr().out
    assert printed.startswith("eval failed\n")
    assert "- intent missing/regressed: other baseline=1.000000 current=missing" in printed
    assert "- accuracy regressed:" not in printed  # current accuracy is 1.0


def test_write_report_raises_last_error_when_all_candidates_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delenv("PREFIX", raising=False)
    name = "all-fail.json"
    requested = tmp_path / "subdir" / name
    requested.mkdir(parents=True)
    (tmp_path / name).mkdir()  # fallback destination also cannot be opened for writing
    with pytest.raises(OSError):
        it_eval._write_report(requested, {"x": 1})


def test_module_entrypoint_runs_main_and_raises_system_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app_core.assistant.nlu as nlu

    monkeypatch.setattr(nlu, "classify_intent", lambda q: {"intent": "greeting"})
    spec = tmp_path / "spec.json"
    out = tmp_path / "out.json"
    spec.write_text(json.dumps({"cases": [{"query": "hello", "intent": "greeting"}]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["eval.py", "--spec", str(spec), "--out", str(out)])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(Path(it_eval.__file__)), run_name="__main__")
    assert exc_info.value.code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["total"] == 1
    assert report["correct"] == 1
