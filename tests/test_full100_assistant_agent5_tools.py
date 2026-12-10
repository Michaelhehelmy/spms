from __future__ import annotations

from app_core.assistant import tools


class _Res:
    def __init__(self, value):
        self.value = value
    def unwrap(self):
        return self.value


def test_tool_list_capabilities_hits_registry_path(monkeypatch):
    # Line 62: all_tools = tool_registry.REGISTRY.list_enabled()
    res = tools.tool_list_capabilities({})
    assert isinstance(res, dict)
    assert "tools" in res
    assert "mcp" in res


def test_tool_search_reservations_clamps_low_limit(monkeypatch):
    captured = {}

    def fake_execute_action(name, args, ctx=None, **kwargs):
        captured["name"] = name
        captured["args"] = args
        return _Res({"rows": [], "total": 0})

    monkeypatch.setattr("app_core.commands.execute_action", fake_execute_action)
    out = tools.tool_search_reservations({"query": "john", "limit": 0})
    assert captured["name"] == "search_reservations"
    assert captured["args"]["limit"] == 30
    assert out == {"rows": [], "total": 0}


def test_tool_search_inventory_clamps_low_limit(monkeypatch):
    captured = {}

    def fake_execute_action(name, args, ctx=None, **kwargs):
        captured["name"] = name
        captured["args"] = args
        return _Res([{"id": 1, "item_name": "Coke", "category": "Drinks"}])

    monkeypatch.setattr("app_core.commands.execute_action", fake_execute_action)
    out = tools.tool_search_inventory({"query": "coke", "limit": -5})
    assert captured["name"] == "search_inventory"
    assert captured["args"]["limit"] == 40
    assert isinstance(out, dict)
    assert out["count"] == 1
    item = out["items"][0]
    assert item.get("item_name") == "Coke" or item.get("name") == "Coke"
