from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app_core import db, services
from app_core.assistant import memory


def test_memory_sanitize_and_redaction_helpers(clean_db):
    assert memory._redact_pii("") == ""
    assert memory._sanitize("x", "user_password") == "<redacted>"

    class Weird:
        def __str__(self):
            return "weird-object"

    # falls through to str() sanitization (line 76)
    assert memory._sanitize(Weird(), "note") == "weird-object"


def test_memory_load_expiry_paths(clean_db, monkeypatch):
    services.set_setting("assistant_session_memory_enabled", "true")
    sid = "sess-expiry"

    # naive datetime (no tzinfo) that is expired -> should add tzinfo (line 104) then clear
    naive_expired = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)).isoformat()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO assistant_session_memory(session_id, actor_user_id, memory_json, updated_at, expires_at) VALUES (?,?,?,?,?)",
            (sid, None, json.dumps({"last_intent": "x"}), "now", naive_expired),
        )
        conn.commit()
    out = memory.load_for_chat(ui_context={"session_id": sid})
    assert out == {}
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM assistant_session_memory WHERE session_id=?", (sid,)).fetchone()
    assert row is None

    # corrupt expiry -> exception path clears session (lines 108-111)
    sid2 = "sess-corrupt"
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO assistant_session_memory(session_id, actor_user_id, memory_json, updated_at, expires_at) VALUES (?,?,?,?,?)",
            (sid2, None, json.dumps({"last_intent": "x"}), "now", "not-a-date"),
        )
        conn.commit()
    out2 = memory.load_for_chat(ui_context={"session_id": sid2})
    assert out2 == {}
    with db.connect() as conn:
        row2 = conn.execute("SELECT 1 FROM assistant_session_memory WHERE session_id=?", (sid2,)).fetchone()
    assert row2 is None


def test_memory_update_existing_non_dict_and_trim(clean_db, monkeypatch):
    services.set_setting("assistant_session_memory_enabled", "true")
    services.set_setting("assistant_session_memory_ttl_minutes", "120")
    sid = "sess-trim"

    # existing row is a JSON list (non-dict) -> lines 147-149
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO assistant_session_memory(session_id, actor_user_id, memory_json, updated_at, expires_at) VALUES (?,?,?,?,?)",
            (sid, None, json.dumps([1, 2, 3]), "now", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()),
        )
        conn.commit()

    # make sanitize return a huge payload to force trim path (172-175)
    real_sanitize = memory._sanitize
    def fake_sanitize(value, key="", depth=0):
        if isinstance(value, dict) and value.get("last_intent") == "big":
            # return dict that will serialize huge
            return {"last_intent": "big", "last_message_preview": "m" * 13000, "last_proposed_action": {"summary": "x"}, "keep": "y"}
        return real_sanitize(value, key, depth)
    monkeypatch.setattr(memory, "_sanitize", fake_sanitize)

    memory.update_after_chat(
        message="hello",
        result={"intent": "big", "slots": {}, "proposed_action": {"action_type": "x", "status": "p", "summary": "s"}},
        ui_context={"session_id": sid},
    )

    with db.connect() as conn:
        row = conn.execute("SELECT memory_json FROM assistant_session_memory WHERE session_id=?", (sid,)).fetchone()
    assert row is not None
    mem = json.loads(row["memory_json"])
    # trimmed path may keep minimal structure; at minimum should be valid dict and not include huge preview
    assert isinstance(mem, dict)
    assert len(json.dumps(mem)) <= 12050


def test_memory_update_exception_swallowed(clean_db, monkeypatch):
    services.set_setting("assistant_session_memory_enabled", "true")
    # force db.connect to blow up
    monkeypatch.setattr(memory.db, "connect", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    # should not raise (lines 197-198)
    memory.update_after_chat("hi", {"intent": "x"}, ui_context={"session_id": "s1"})
