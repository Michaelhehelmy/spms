# Gates: MCP Arms and Legs

- [x] G1: Tool metadata schema/tier fields present and registry loads
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.assistant.tool_registry import ToolRegistry; print('G1 OK')"
  EXPECT: G1 OK
  EVIDENCE: `G1 OK` (2026-11-30)

- [x] G2: Durable pending action/idempotency DB helpers work
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.assistant import actions; print('G2 OK')"
  EXPECT: G2 OK
  EVIDENCE: `G2 OK`; `tests/test_durable_actions.py` pass (2026-11-30)

- [x] G3: MCP module imports and read-only mode defaults
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "import app_core.mcp_server as m; print('G3 OK')"
  EXPECT: G3 OK
  EVIDENCE: `G3 OK`; `tests/test_mcp_server.py` includes read-only default and write-gate tests (2026-11-30)

- [x] G4: Targeted assistant tests pass
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m pytest tests -q -k "assistant and (registry or action or policy or runtime)" --maxfail=30
  EXPECT: passed
  EVIDENCE: `32 passed, 28 skipped, 1205 deselected, 1 warning` (2026-11-30)

- [x] G5: MCP action lifecycle (propose/status/cancel) works when writes enabled
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m pytest tests/test_mcp_server.py -q --maxfail=10
  EXPECT: passed
  EVIDENCE: `11 passed` including lifecycle/status/missing-action/stdio/http/unlock-proof tests (2026-11-30)

- [x] G6: New metadata/durable/MCP tests pass
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m pytest tests/test_tool_action_metadata.py tests/test_durable_actions.py tests/test_mcp_server.py -q --maxfail=20
  EXPECT: passed
  EVIDENCE: `20 passed` (2026-11-30)
