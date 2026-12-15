"""Session cookie size guard: serialized cookie must stay under browser limits."""

from __future__ import annotations

from ui.web import deps


def _size(data) -> int:
    return len(deps._serializer.dumps(deps._trim_session_for_cookie(data)))


def test_trim_keeps_small_session_unchanged():
    data = {"csrf": "x" * 32, "web_unlock_last": 123, "flashes": []}
    out = deps._trim_session_for_cookie(dict(data))
    assert out == data


def _blob(n: int) -> str:
    # Incompressible-ish payload (serializer compresses; repeated chars would
    # legitimately stay under the limit and skip trimming entirely).
    import hashlib

    out = []
    seed = 0
    while sum(len(x) for x in out) < n:
        out.append(hashlib.sha256(f"blob-{seed}".encode()).hexdigest())
        seed += 1
    return "".join(out)[:n]


def test_trim_bounds_huge_assistant_history():
    hist = [
        {
            "role": "assistant",
            "content": _blob(4000),
            "proposed_action": {"action_id": f"a{i}", "preview": {"blob": _blob(1500)}, "resolved": {"blob": _blob(1000)}},
            "action_result": {"ok": True, "verification": {"checks": [{"detail": _blob(1000)}]}},
        }
        for i in range(12)
    ]
    data = {
        "csrf": "x" * 32,
        "web_unlock_last": 456,
        "flashes": [],
        "assistant_history": hist,
        "assistant_pending_action": {"action_id": "act-1", "id": "act-1", "preview": {"blob": _blob(3000)}, "summary": "s"},
    }
    out = deps._trim_session_for_cookie(data)
    assert _size(data) <= deps._SESSION_COOKIE_MAX
    # Core auth keys survive trimming.
    assert out["csrf"] == "x" * 32
    assert out["web_unlock_last"] == 456
    # Pending pointer survives (durable store holds the full payload).
    assert out["assistant_pending_action"]["action_id"] == "act-1"
    assert "preview" not in out["assistant_pending_action"]


def test_trim_drops_oldest_history_first():
    hist = [{"role": "assistant", "content": f"entry-{i} " + _blob(800)} for i in range(30)]
    data = {"csrf": "y" * 32, "assistant_history": hist}
    out = deps._trim_session_for_cookie(data)
    assert _size(data) <= deps._SESSION_COOKIE_MAX
    kept = out["assistant_history"]
    assert kept, "newest history should survive"
    assert kept[-1]["content"].startswith("entry-29")
