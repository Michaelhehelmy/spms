from __future__ import annotations

import json

import app_core.assistant.memory as memory


class _FakeRow(dict):
    def __getitem__(self, k):
        return super().__getitem__(k)


class _FakeConn:
    def __init__(self, row):
        self._row = row
        self.executed = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))
        if "SELECT memory_json" in sql:
            return self
        return self

    def fetchone(self):
        return self._row


class _FakeCtx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


def test_load_for_chat_naive_expiry_is_treated_as_utc(monkeypatch):
    """Covers memory.py line 104 (naive expiry gets UTC tzinfo)."""
    monkeypatch.setattr(memory, "_enabled", lambda: True)
    row = _FakeRow({
        "memory_json": json.dumps({"last_intent": "occupancy", "last_reservation_id": 7}),
        # naive ISO (no tzinfo) in the future => should be accepted and line 104 hit
        "expires_at": "2099-01-01T00:00:00",
    })
    conn = _FakeConn(row)
    monkeypatch.setattr(memory.db, "connect", lambda: _FakeCtx(conn))
    cleared = []
    monkeypatch.setattr(memory, "clear_session", lambda sid: cleared.append(sid))

    out = memory.load_for_chat(ui_context={"session_id": "sess-1"})
    assert out["memory"]["last_intent"] == "occupancy"
    assert out["slots"]["reservation_id"] == 7
    assert cleared == []


def test_load_for_chat_corrupt_expiry_fails_closed(monkeypatch):
    """Covers memory.py lines 108,110,111 (corrupt expiry -> clear + empty)."""
    monkeypatch.setattr(memory, "_enabled", lambda: True)
    row = _FakeRow({
        "memory_json": json.dumps({"last_intent": "x"}),
        "expires_at": "not-a-date",
    })
    conn = _FakeConn(row)
    monkeypatch.setattr(memory.db, "connect", lambda: _FakeCtx(conn))
    cleared = []
    monkeypatch.setattr(memory, "clear_session", lambda sid: cleared.append(sid))

    out = memory.load_for_chat(ui_context={"session_id": "sess-2"})
    assert out == {}
    assert cleared == ["sess-2"]
