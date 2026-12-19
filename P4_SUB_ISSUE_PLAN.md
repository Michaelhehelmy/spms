# P4 Deep Dive — Missing Logic: Implemented but Never Wired (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P4 (execute after P3)
**Status:** Proposed
**Labels:** `enhancement`, `wiring`, `dead-code`, `p4`

---

## 1. Summary

P4 covers code that exists but is never used in production: a dormant job worker thread, an unmounted MCP HTTP router, an unexported `orders` service, an uninstantiated workflow engine, a dead rate limiter, unused report/metrics helpers, test-only path utilities, and barcode renderers that silently output plain text. Each module must be either wired into a production entry point or deleted.

**Acceptance criteria (from #152):**
- Every module in P4 is either wired into a production entry point or deleted.

---

## 2. All P4 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P4-1 | `start_job_worker_thread` has zero production callers; nothing in `src/`/`ui/` imports `jobs`. Durable queue runtime is dormant. | High | `src/app_core/jobs.py` (1331 lines) |
| P4-2 | MCP HTTP router never mounted; MCP tool calls carry no tenant/actor context. | High | `src/app_core/mcp_server.py` |
| P4-3 | `services/orders.py` (695 lines) not exported by `services/__init__.py`; only tests import it. | Medium | `src/app_core/services/orders.py`, `src/app_core/services/__init__.py` |
| P4-4 | `assistant/workflow_engine.py` never instantiated. | Medium | `src/app_core/assistant/workflow_engine.py` |
| P4-5 | `rate_limit.py` dead; web has a separate limiter (`ui/web/deps.py:609-665`). | Low | `src/app_core/rate_limit.py`, `ui/web/deps.py:609-665` |
| P4-6 | `reports_metrics.py:28,74` canonical report helpers unused; monolith keeps duplicates (`_monolith.py:7645-7678,7904-7949`). | Low | `src/app_core/services/reports_metrics.py`, `_monolith.py` |
| P4-7 | `paths.py:242-256` `safe_child_path` is test-only. | Low | `src/app_core/paths.py:242-256` |
| P4-8 | Barcode renderers (qr/code128/escpos/tspl/epl) silently render as plain text; `_escpos_text_barcode` never called. | Low | `src/app_core/barcodes.py:169-178,233-247` |

---

## 3. Implementation plan

For each module, the team must make a **wire-or-delete** decision. Below is the recommended default action per finding, with the alternative noted.

### P4-1 — Wire the job worker thread into production (RECOMMENDED: wire)
**Files:** `src/app_core/jobs.py`

Changes:
1. Identify production entry points where the job worker should run (e.g., `ui/web/server.py` startup, or a CLI/worker entry point).
2. Call `start_job_worker_thread()` at app initialization (gated behind a config flag like `SPMS_JOB_WORKER=1` for opt-in).
3. Ensure the worker connects to the job queue (`InMemoryJobQueue` or `SQLiteJobQueue`) and processes `saas_jobs`.
4. Wire backup/email job handlers into the queue so durable jobs actually run.

Alternative: delete `jobs.py` and all queue code if durable jobs are out of scope.

Verification:
- Test: worker thread starts on app boot when enabled.
- Test: a queued job is picked up and executed by the worker.

Definition of done: job worker either running in production entry point or module deleted.

### P4-2 — Mount MCP HTTP router with auth + tenant context (RECOMMENDED: wire, only after P0-12)
**Files:** `src/app_core/mcp_server.py`

Changes:
1. Mount the MCP HTTP router in `ui/web/server.py` (or the ASGI app).
2. Require `SPMS_MCP_HTTP_TOKEN` (constant-time compare) — do not allow optional auth.
3. Inject tenant/actor context into MCP tool calls from the authenticated request.
4. Add ownership checks on pending actions (see P0-4/P0-12).

Alternative: delete `mcp_server.py` if MCP is out of scope.

Verification:
- Test: MCP router mounted at a route.
- Test: unauthenticated MCP calls rejected.

Definition of done: MCP either mounted securely or deleted.

### P4-3 — Export `orders` service or delete (RECOMMENDED: wire/export)
**Files:** `src/app_core/services/orders.py`, `src/app_core/services/__init__.py`

Changes:
1. Export `orders` from `services/__init__.py` so application code can import it.
2. Identify call sites that should use the orders service and wire them in.

Alternative: delete `orders.py` if its functionality is duplicated elsewhere.

Verification:
- Test: `from app_core.services import orders` works.
- Test: orders service used by at least one production call site.

Definition of done: orders service exported and used, or deleted.

### P4-4 — Instantiate workflow engine or delete (RECOMMENDED: delete unless assistant workflows are planned)
**Files:** `src/app_core/assistant/workflow_engine.py`

Changes:
1. If assistant workflows are part of the roadmap, instantiate `workflow_engine` in the assistant runtime and wire action execution through it.
2. Otherwise, delete the file and any imports referencing it.

Verification:
- Test: workflow engine used by assistant runtime, or file removed.

Definition of done: workflow engine wired or deleted.

### P4-5 — Remove dead `rate_limit.py` (RECOMMENDED: delete)
**Files:** `src/app_core/rate_limit.py`, `ui/web/deps.py:609-665`

Changes:
1. Confirm no production code imports `rate_limit.py`.
2. Delete `rate_limit.py`; the web limiter in `deps.py` is the canonical one.

Verification:
- Test: `rate_limit.py` removed; no imports break.

Definition of done: dead rate limiter removed.

### P4-6 — Use canonical reports/metrics or delete duplicates (RECOMMENDED: consolidate)
**Files:** `src/app_core/services/reports_metrics.py`, `_monolith.py:7645-7678,7904-7949`

Changes:
1. Replace monolith duplicates with calls to `reports_metrics.py` helpers.
2. Export and use the canonical helpers in report endpoints.
3. Or delete `reports_metrics.py` if the monolith versions are canonical.

Verification:
- Test: report endpoints use a single implementation.

Definition of done: one canonical reports/metrics implementation.

### P4-7 — Use `safe_child_path` in production or delete (RECOMMENDED: delete or use)
**Files:** `src/app_core/paths.py:242-256`

Changes:
1. If path-traversal protection is needed, use `safe_child_path` where user-controlled paths are joined (e.g., tenant dirs, file uploads).
2. Otherwise, delete the test-only utility.

Verification:
- Test: `safe_child_path` used in production paths, or removed.

Definition of done: path utility used or deleted.

### P4-8 — Implement barcode renderers or delete (RECOMMENDED: delete unless barcode printing is required)
**Files:** `src/app_core/barcodes.py:169-178,233-247`

Changes:
1. Implement actual QR/Code128/ESC-POS/TSPL/EPL rendering, or
2. Delete the stub renderers that silently output plain text (misleading).

Verification:
- Test: barcode output is machine-readable (image/ESC-POS), not plain text; or module removed.

Definition of done: barcode renderers real or removed.

---

## 4. Verification / exit criteria for P4

| Criterion | How to verify |
|-----------|---------------|
| Job worker wired or jobs.py deleted | P4-1: worker starts on boot, or file removed |
| MCP mounted securely or deleted | P4-2: router mounted + auth, or file removed |
| orders service exported/used or deleted | P4-3: importable and used, or file removed |
| workflow_engine wired or deleted | P4-4: used by assistant, or file removed |
| rate_limit.py removed | P4-5: no imports, file gone |
| One reports/metrics implementation | P4-6: no duplicates |
| safe_child_path used or deleted | P4-7: used in production, or gone |
| barcode renderers real or deleted | P4-8: real output, or stubs gone |

**Suggested test file:** `tests/test_p4_wiring.py` (imports/use checks; or delete-and-verify).

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `wiring`, `dead-code`, `p4`
5. Reference it back in #152 under the P4 section
