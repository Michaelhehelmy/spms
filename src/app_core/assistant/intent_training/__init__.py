"""Shared intent example building/training (single canonical implementation)."""
from .build import load_jsonl, dedupe_rows, rows_from_record, load_rows_from_paths, split_rows, build_intent_examples  # noqa: F401
from .train import load_intent_dataset, train_intent_model, DEFAULT_DATA_REL, OPTIONAL_COCAMP_PERSONA_REL  # noqa: F401
