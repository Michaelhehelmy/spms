from __future__ import annotations

import app_core.assistant.engine as engine


def test_execute_single_capabilities_help_enrichment_exception(monkeypatch):
    """Covers engine.py 556-557 (business_map/playbooks enrichment except)."""
    monkeypatch.setattr(engine, "execute_tool", lambda name, args: {"ok": True, "data": {"tools": []}})
    import app_core.assistant.business_map as bmap

    def boom():
        raise RuntimeError("map broken")

    monkeypatch.setattr(bmap, "get_map", boom)

    out = engine._execute_single("capabilities_help", "what can you do", {}, ui_context={})
    assert out["ok"] is True
    assert out["intent"] == "capabilities_help"
    assert "capabilities" in out.get("tools_used", []) or "list_capabilities" in out.get("tools_used", [])
