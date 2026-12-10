from __future__ import annotations

import io
from pathlib import Path

import app_core.assistant.training_data_share as tds


def test_record_sanitized_interaction_trim_stat_failure_is_swallowed(monkeypatch, tmp_path):
    """Covers training_data_share.py lines 447-448 (trim block exception swallowed)."""

    real_path = tmp_path / "interactions.jsonl"

    class FakePath:
        # mimic the Path API used by record_sanitized_interaction
        parent = real_path.parent

        def open(self, mode="r", encoding=None):
            return real_path.open(mode, encoding=encoding)

        def stat(self):
            raise RuntimeError("stat failed")

        def read_text(self, encoding="utf-8", errors="ignore"):
            return real_path.read_text(encoding=encoding, errors=errors)

        def write_text(self, data, encoding="utf-8"):
            return real_path.write_text(data, encoding=encoding)

    monkeypatch.setattr(tds, "INTERACTIONS_PATH", FakePath())

    # Should not raise even though stat() fails in the trim block
    tds.record_sanitized_interaction(
        message="hello",
        answer="world",
        intent="greeting_smalltalk",
        confidence=0.9,
        tools_used=["t1"],
        source="test",
        ok=True,
        session_id="sess-1",
    )

    # The record was still written before the trim attempt
    lines = real_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert '"intent": "greeting_smalltalk"' in lines[0]
