# PLAN: MCP Arms and Legs
Implement canonical action/tool system + durable pending actions/idempotency + MCP read-only/propose-confirm + assistant integration.
## Contract
C1 metadata schema, C2 durable pending actions/idempotency, C3 shared propose/policy/confirm/audit, C4 MCP read-only, C5 MCP propose/confirm/cancel, C6 security defaults, C7 no regressions.
## Waves
W1 parallel: metadata/registry, db/actions store, mcp scaffold, tests
W2 integrate and fix
