from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app_core.assistant.intent_training import build as it_build


def test_load_jsonl_missing_blank_invalid_non_object_and_valid_unicode(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    assert it_build.load_jsonl(missing) == []

    path = tmp_path / "rows.jsonl"
    path.write_text(
        "\n   \n"
        "not-json\n"
        "[1,2]\n"
        '"string"\n'
        '{"text": "hello", "label": "greeting", "extra": 1}\n'
        '{"message": "msg", "corrected_intent": "x"}\n'
        + json.dumps({"text": "café", "label": "unicode", "source": "test"}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    rows = it_build.load_jsonl(path)
    assert rows == [
        {"text": "hello", "label": "greeting", "extra": 1},
        {"message": "msg", "corrected_intent": "x"},
        {"text": "café", "label": "unicode", "source": "test"},
    ]


def test_dedupe_rows_filters_required_fields_and_duplicate_keys() -> None:
    rows = [
        {"text": "", "label": "x"},
        {"text": "x", "label": ""},
        {"text": None, "label": "x"},
        {"text": "x", "label": None},
        {"text": " x ", "label": "y"},
        {"text": "X", "label": "y"},  # duplicate lower-case text + same label
        {"text": "x", "label": "Y"},  # different label case
        {"text": "x", "label": "y"},  # duplicate original key
    ]
    assert it_build.dedupe_rows(rows) == [
        {"text": "x", "label": "y"},
        {"text": "x", "label": "Y"},
    ]


def test_dedupe_rows_keeps_only_non_empty_optional_extras() -> None:
    assert it_build.dedupe_rows([{"text": "a", "label": "x", "source": None, "target_answer": ""}]) == [
        {"text": "a", "label": "x"}
    ]
    assert it_build.dedupe_rows([{"text": "a", "label": "x", "source": [], "target_answer": {}}]) == [
        {"text": "a", "label": "x"}
    ]
    assert it_build.dedupe_rows([{"text": "a", "label": "x", "source": 0, "target_answer": "answer"}]) == [
        {"text": "a", "label": "x", "source": 0, "target_answer": "answer"}
    ]


def test_rows_from_record_all_sources_and_invalid_inputs() -> None:
    assert it_build.rows_from_record(None) == []  # type: ignore[arg-type]
    assert it_build.rows_from_record({}) == []
    assert it_build.rows_from_record({"text": "hello", "label": "greeting", "source": "unit"}) == [
        {"text": "hello", "label": "greeting", "source": "unit"}
    ]
    assert it_build.rows_from_record({"text": "hello"}) == []
    assert it_build.rows_from_record({"label": "greeting"}) == []

    assert it_build.rows_from_record({"message": "hello", "corrected_intent": "greeting", "predicted_intent": "other", "rating": 0}) == [
        {"text": "hello", "label": "greeting", "source": "feedback"}
    ]
    assert it_build.rows_from_record({"message": "hello", "predicted_intent": "greeting", "rating": 1}) == [
        {"text": "hello", "label": "greeting", "source": "feedback"}
    ]
    assert it_build.rows_from_record({"message": "hello", "predicted_intent": "greeting", "rating": "1"}) == [
        {"text": "hello", "label": "greeting", "source": "feedback"}
    ]
    assert it_build.rows_from_record({"message": "hello", "predicted_intent": "greeting", "rating": 1, "corrected_intent": " "}) == [
        {"text": "hello", "label": "greeting", "source": "feedback"}
    ]
    assert it_build.rows_from_record({"message": "hello", "predicted_intent": "greeting", "rating": 2}) == []
    assert it_build.rows_from_record({"message": "hello", "rating": 1}) == []

    assert it_build.rows_from_record({"type": "history_qa", "question": "Q", "intent": "greeting"}) == [
        {"text": "Q", "label": "greeting", "source": "history_qa"}
    ]
    assert it_build.rows_from_record({"type": "history_qa", "question": "Q"}) == []
    assert it_build.rows_from_record({"type": "app_knowledge", "module": "reservations"}) == [
        {"text": "How does reservations work in SPMS?", "label": "capabilities_help", "source": "app_knowledge"}
    ]
    assert it_build.rows_from_record({"type": "app_knowledge"}) == []
    assert it_build.rows_from_record({"type": "ops_playbook", "name": "Checkout"}) == [
        {"text": "What is the SOP for Checkout?", "label": "capabilities_help", "source": "ops_playbook"}
    ]
    assert it_build.rows_from_record({"type": "ops_playbook"}) == []
    assert it_build.rows_from_record({"type": "unknown", "module": "x", "name": "y"}) == []


def test_load_rows_from_paths_combines_and_dedupes(tmp_path: Path) -> None:
    p1 = tmp_path / "a.jsonl"
    p2 = tmp_path / "b.jsonl"
    p1.write_text(
        '{"text": "hello", "label": "greeting"}\n{"message": "help", "corrected_intent": "capabilities_help"}\n',
        encoding="utf-8",
    )
    p2.write_text(
        '{"text": "HELLO", "label": "greeting"}\n{"type": "app_knowledge", "module": "Guests"}\n',
        encoding="utf-8",
    )
    assert it_build.load_rows_from_paths([p1, p2, tmp_path / "missing.jsonl"]) == [
        {"text": "hello", "label": "greeting"},
        {"text": "help", "label": "capabilities_help", "source": "feedback"},
        {"text": "How does Guests work in SPMS?", "label": "capabilities_help", "source": "app_knowledge"},
    ]


def test_split_rows_stratification_sizes_shuffle_and_boundaries() -> None:
    assert it_build.split_rows([]) == ([], [])

    one_per_label = [{"text": f"x{i}", "label": label} for i, label in enumerate(("a", "b", "c"))]
    train, test = it_build.split_rows(one_per_label)
    # Labels with one item cannot produce both sides.
    assert len(test) == 0
    assert sorted(row["text"] for row in train) == ["x0", "x1", "x2"]

    rows: list[dict[str, Any]] = []
    for label in ("a", "b"):
        for i in range(4):
            rows.append({"text": f"{label}{i}", "label": label})
    train, test = it_build.split_rows(rows, test_ratio=0.25, seed=42)
    assert len(test) == 2
    assert len(train) == 6
    assert {row["label"] for row in test} == {"a", "b"}
    assert {row["label"] for row in train} == {"a", "b"}

    train1, test1 = it_build.split_rows(rows, test_ratio=0.25, seed=42)
    assert (train1, test1) == (train, test)


def test_build_intent_examples_combines_seed_persona_extra_and_dedupes(tmp_path: Path) -> None:
    seed = tmp_path / "seed.jsonl"
    extra = tmp_path / "extra.jsonl"
    seed.write_text('{"text": "hello", "label": "greeting"}\n', encoding="utf-8")
    extra.write_text('{"text": "HELLO", "label": "greeting"}\n{"type": "ops_playbook", "name": "Checkout"}\n', encoding="utf-8")
    out = it_build.build_intent_examples(
        seed_paths=[seed, tmp_path / "missing.jsonl"],
        persona_rows=[{"text": "hello", "label": "greeting"}, {"message": "who are you", "corrected_intent": "capabilities_help"}],
        extra_paths=[extra],
    )
    assert out == [
        {"text": "hello", "label": "greeting"},
        {"text": "who are you", "label": "capabilities_help", "source": "feedback"},
        {"text": "What is the SOP for Checkout?", "label": "capabilities_help", "source": "ops_playbook"},
    ]
