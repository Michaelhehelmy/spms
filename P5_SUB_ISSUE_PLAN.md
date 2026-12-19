# P5 Deep Dive — Assistant Hardening (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P5 (execute after P4)
**Status:** Proposed
**Labels:** `enhancement`, `assistant`, `ai`, `security`, `p5`

---

## 1. Summary

P5 covers assistant/AI hardening: write-proposal heuristics running before read routing, missing idempotency keys (double execution), execution failures clearing pending actions (no retry), verification failures still returning `ok: True`, client-controlled `ui_context`, unenforced manifest/read_only metadata, LLM rephrase replacing grounded answers unvalidated, chat cancel not clearing pending actions, unbounded composite recursion reporting success despite failures, corrupt models cached as disabled forever, `service_read` as a generic dispatcher over any service attribute, and `validate_policy_config` temporarily writing a real setting.

**Acceptance criteria (from #152, via P0):**
- No security gate disabled by caller-supplied proof data.
- Assistant writes require server-verified proofs and idempotency keys.

---

## 2. All P5 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P5-1 | Write-proposal heuristics run before read routing (`runtime.py:853-863`) — "show me the new order" proposes creating one. | High | `src/app_core/assistant/engine.py:190-206`, `runtime.py:853-863` |
| P5-2 | No default idempotency key; double-Allow can execute a write twice; web route never passes one. | Critical | `src/app_core/assistant/actions.py:658,1878,2012`, `ui/web/routes/assistant.py` |
| P5-3 | Any execution failure clears the pending action (retry impossible) despite the comment. | High | `ui/web/routes/assistant.py:1176-1180` |
| P5-4 | Verification failure still returns `ok: True`. | Critical | `src/app_core/assistant/actions.py:2077-2086` |
| P5-5 | Client `ui_context` wins (`setdefault`) for `unlocked`, `actor_role`, `actor`, `session_id`. | Critical | `ui/web/routes/assistant.py:574-592` |
| P5-6 | Manifest/`read_only` metadata not enforced; unknown tools default to read. | High | `src/app_core/assistant/executor.py:114-184`, `tool_registry.py:37,243` |
| P5-7 | LLM rephrase replaces the grounded answer unvalidated; prompt-injection tests never cover the LLM path. | High | `src/app_core/assistant/runtime.py:299-324,902-927` |
| P5-8 | Chat "cancel" never clears the real pending action. | Medium | `runtime.py:492-511`, `ui/web/routes/assistant.py:760-779` |
| P5-9 | Composite recursion unbounded; reports success despite failed steps. | Medium | `src/app_core/assistant/executor.py:266-288` |
| P5-10 | Corrupt/missing optional models cached as disabled forever with no log; llama.cpp cache never invalidated on model change. | Medium | `feedback.py:239-341`, `runtime.py:208-223` |
| P5-11 | `service_read` is a read-only-classified generic dispatcher over any public services attribute (`add_inventory_item`, `delete_room`, ...). | Critical | `src/app_core/commands.py:1023-1047` |
| P5-12 | `validate_policy_config` temporarily writes a real setting. | Medium | `src/app_core/assistant/policy.py:368-374` |

---

## 3. Implementation plan

### P5-1 — Read routing before write proposals; classify intent correctly
**Files:** `src/app_core/assistant/engine.py:190-206`, `runtime.py:853-863`

Changes:
1. Route read-only queries (e.g., "show me ...") to read paths first; do not propose writes for read intents.
2. Separate read-intent detection from write-proposal heuristics; a question about an order should not propose creating one.
3. Require explicit user confirmation (server-verified proof) before any write proposal is executed.

Verification:
- Test: "show me the new order" → read response, not a create proposal.
- Test: write proposals require confirmation.

Definition of done: reads never trigger write proposals without explicit confirmation.

### P5-2 — Default idempotency key for all writes
**Files:** `src/app_core/assistant/actions.py:658,1878,2012`, `ui/web/routes/assistant.py`

Changes:
1. Generate a server-side idempotency key for every assistant write action by default.
2. Require the web route to pass (or generate) an idempotency key; never allow a write without one.
3. On replay with the same key, return the previous result instead of re-executing.

Verification:
- Test: double-Allow with same idempotency key → single execution, repeated result.
- Test: write without idempotency key → rejected.

Definition of done: no double execution; idempotency key mandatory.

### P5-3 — Execution failure does not clear pending action (retry possible)
**Files:** `ui/web/routes/assistant.py:1176-1180`

Changes:
1. On execution failure, keep the pending action intact so the user can retry.
2. Only clear the pending action on explicit success or explicit user cancellation/rejection.

Verification:
- Test: failed execution → pending action still present, retryable.
- Test: successful execution → pending action cleared.

Definition of done: failed actions remain pending for retry.

### P5-4 — Verification failure returns `ok: False`, never `ok: True`
**Files:** `src/app_core/assistant/actions.py:2077-2086`

Changes:
1. When action verification fails, return `ok: False` with a clear error; do not mask as success.
2. Callers must treat `ok: False` as a blocked action.

Verification:
- Test: verification failure → `ok: False`, action not executed.

Definition of done: no false `ok: True` on verification failure.

### P5-5 — Server-derived `ui_context`; client cannot set auth fields
**Files:** `ui/web/routes/assistant.py:574-592`, `ui/web/deps.py:377-393`

Changes:
1. Derive `unlocked`, `actor_role`, `actor`, `session_id` from the verified server session, not from client `ui_context`.
2. Remove `setdefault` for these fields from client input; ignore/override client-supplied values.

Verification:
- Test: client-supplied `unlocked=true` ignored unless server session is unlocked.
- Test: `actor` cannot be spoofed via `ui_context`.

Definition of done: client context cannot elevate privileges.

### P5-6 — Enforce manifest/read_only metadata; unknown tools default to deny
**Files:** `src/app_core/assistant/executor.py:114-184`, `tool_registry.py:37,243`

Changes:
1. Enforce `read_only` metadata: read-only tools cannot perform writes; write tools require explicit confirmation.
2. Unknown/unregistered tools default to **deny** (or read-only with a warning), never default to read with write capability.
3. Validate manifest before execution; reject tools not in the manifest.

Verification:
- Test: unknown tool → denied, not executed as read.
- Test: read_only tool → cannot write.

Definition of done: tool metadata enforced; unknown tools denied.

### P5-7 — LLM rephrase cannot replace grounded answer unvalidated
**Files:** `src/app_core/assistant/runtime.py:299-324,902-927`

Changes:
1. LLM rephrase must be validated against the grounded answer (must not change facts, numbers, or deny/allow decisions).
2. If rephrase fails validation, fall back to the grounded answer.
3. Add prompt-injection coverage for the LLM path.

Verification:
- Test: rephrase that alters a number → rejected, grounded answer used.
- Test: prompt injection attempt → grounded answer preserved.

Definition of done: LLM rephrase validated; grounded answer authoritative.

### P5-8 — Chat cancel clears the real pending action
**Files:** `runtime.py:492-511`, `ui/web/routes/assistant.py:760-779`

Changes:
1. When a user cancels a chat/action, clear the actual pending action server-side (not just UI state).

Verification:
- Test: cancel → pending action cleared server-side; cannot be resumed.

Definition of done: cancel server-side clears pending action.

### P5-9 — Bounded composite recursion; report partial failures
**Files:** `src/app_core/assistant/executor.py:266-288`

Changes:
1. Bound composite recursion depth (e.g., max 5-10).
2. Report composite success only if all steps succeeded; surface failed steps explicitly.

Verification:
- Test: deep recursion → bounded, not stack overflow.
- Test: composite with one failed step → reported as partial failure.

Definition of done: recursion bounded; partial failures reported.

### P5-10 — Model cache invalidation; no permanent disable on corruption
**Files:** `feedback.py:239-341`, `runtime.py:208-223`

Changes:
1. Corrupt/missing optional models should not be cached as disabled forever; log the failure and allow retry on next request/model change.
2. Invalidate llama.cpp cache when the model changes.

Verification:
- Test: corrupt model → error logged, retryable on next request.
- Test: model change → cache invalidated.

Definition of done: model failures not permanently cached; cache invalidated on change.

### P5-11 — `service_read` not a generic dispatcher over all service attributes
**Files:** `src/app_core/commands.py:1023-1047`

Changes:
1. Restrict `service_read` to an explicit allow-list of read-only service methods.
2. Do not expose `add_inventory_item`, `delete_room`, or any mutating attribute through a "read-only" classifier.
3. Reclassify mutating methods as write, requiring confirmation.

Verification:
- Test: `service_read` cannot call `delete_room` or `add_inventory_item`.
- Test: only explicit read methods allowed.

Definition of done: no write methods reachable via `service_read`.

### P5-12 — `validate_policy_config` must not write real settings
**Files:** `src/app_core/assistant/policy.py:368-374`

Changes:
1. Validate policy config against a copy/sandbox or in-memory representation, not by writing a real setting.
2. Restore or avoid mutating persistent state during validation.

Verification:
- Test: validation does not change persisted settings.

Definition of done: policy validation is non-mutating.

---

## 4. Verification / exit criteria for P5

| Criterion | How to verify |
|-----------|---------------|
| Reads never trigger write proposals | P5-1: "show me X" → read, not create |
| Idempotency key mandatory | P5-2: double-Allow = single execution |
| Failed actions remain pending | P5-3: failure → retryable, not cleared |
| Verification failure = `ok: False` | P5-4: no false success |
| Client can't spoof auth fields | P5-5: `ui_context` auth fields ignored |
| Unknown tools denied | P5-6: unknown → denied |
| LLM rephrase validated | P5-7: fact-altering rephrase rejected |
| Cancel clears pending action | P5-8: cancel → server-side clear |
| Recursion bounded + partial failure | P5-9: depth bounded, failures reported |
| Model failures retryable, cache invalidated | P5-10: corrupt model not permanently disabled |
| `service_read` read-only allow-list | P5-11: no delete/add via read |
| Policy validation non-mutating | P5-12: settings unchanged after validation |

**Suggested test file:** `tests/test_p5_assistant_hardening.py`.

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `assistant`, `ai`, `security`, `p5`
5. Reference it back in #152 under the P5 section
