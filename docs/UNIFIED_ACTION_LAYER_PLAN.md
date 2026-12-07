# Unified action/command layer: full implementation plan

## Status

The requested `unlazy` skill is not installed in this environment (`skill id="unlazy"` cannot be loaded). Implementation proceeds with the same no-shortcut standard: real shared code, existing service transactions, focused tests, full regression, and explicit reporting of anything not completed.

No test, audit log, database record, local data file, or generated model artifact is used to fake success. Existing uncommitted user data is not modified.

## Current audit baseline

The preceding audit identified five parallel writes (W1–W5) and sixteen read-model overlaps (R1–R16), plus internal service-layer duplication. See that audit for evidence. This plan turns those findings into implementation work rather than only a recommendation.

## Target architecture

```text
Web UI / CLI / API ─┐
Assistant schema ────┼→ execute_action(name, input, ActionContext)
MCP ────────────────┘       │
                            ├→ canonical alias + strict scalar normalization
                            ├→ domain validation (again at transaction boundary)
                            ├→ policy / permission / proof / unlock / demo checks
                            ├→ idempotency + replay
                            ├→ one app_core.services transaction
                            ├→ audit + read-back verification
                            └→ ActionResult
```

* `app_core.commands` is the canonical action/command layer.
* `app_core.services` remains the transactional domain layer; it is not bypassed.
* UI routes, CLI, assistant, and MCP are thin adapters. They do not independently implement business rules.
* `app_core.assistant.action_validation` produces model-facing previews, but calls the same normalization and read checks; it does not have a second executor.
* `app_core.assistant.actions` keeps durable proposal/confirmation workflow; its `_exec_*` functions delegate to `execute_action`.
* MCP keeps transport authentication/write gating and delegates writes to `execute_pending_action` → `execute_action`.
* `ActionResult` separates execution status, domain data, effects, warnings, error, and verification.
* `ActionContext` carries source, actor, tenant, session, unlock, confirmation, proofs, permissions, demo mode, request ID, and idempotency key.
* App-level CSRF, RBAC, service-password collection, and confirmation rendering remain thin adapters, but canonical policy is evaluated once in `execute_action`.
* Assistant policy remains an additional restriction; it can never weaken service/domain invariants.
* Transactional inner operations are extracted only where needed. Public nested actions never open a second transaction accidentally.

## Canonical write actions (W1–W5)

| ID | Canonical action | Current app path | Current assistant path | Required consolidation |
|---|---|---|---|---|
| W1 | `add_pos_item` | `POST /pos/add` → `services.add_pos_item` | `propose_add_pos_item` / `execute_add_pos_item` → `_exec_add_pos_item` → `services.add_pos_item` | One `AddPosItemInput`; strict positive integer quantity; no fractional truncation; non-negative price; optional explicit inventory price; canonical batch/lot/activity handling; canonical stock policy; one result. |
| W2 | `complete_walkin_sale` | `POST /pos/walkin` + app cart → `services.complete_walkin_sale` | `propose_complete_walkin_sale` / `execute_complete_walkin_sale` → `_exec_complete_walkin_sale` → `services.complete_walkin_sale` | One `WalkinItem`; shared validation; shared `_record_payment_tx`; canonical `payment_type`; receipt in result; app cart is adapter-only. |
| W3 | `record_payment` | accounting + reservation + group routes → `services.record_payment` | `propose_record_payment` / `execute_record_payment` → `_exec_record_payment` → `services.record_payment` | Preserve `reservation_id=None`; `reference`, `allocation_json`, `shift_id`, `idempotency_key`; group membership check; one positive-amount policy; one `PaymentResult`; service + action replay idempotency. |
| W4 | `book_activity` | reservation route → `services.book_activity` | `propose_book_activity` / `execute_book_activity` → `_exec_book_activity` → `services.book_activity` | Strict `quantity >= 1`; no invalid→1 fallback; shared scheduling/notes; `add_pos_item` called internally, not exposed as duplicate public write. |
| W5 | `create_reservation` | `POST /reservations/create` → `services.create_reservation` | `propose_create_reservation` / `execute_create_reservation` → `_exec_create_reservation` → `services.create_reservation` | One guest/room/pricing model; preserve `guest_id`, `room_number`, `source_detail`, `market_segment`, `booking_notes`, `notes`, `deposit`; shared quote; no app/assistant rate/default drift; atomic reservation + optional `_record_payment_tx`. |

## Canonical read actions (R1–R16)

| ID | Canonical action | App counterpart to converge | Assistant counterpart to converge | Consolidation target |
|---|---|---|---|---|
| R1 | `search_reservations` | `list_res` direct SQL | `tool_search_reservations` direct SQL | Shared reservation query; explicit `include_deleted`, filters, order, pagination; projection separate. |
| R2 | `get_property_stats` | dashboard + front-desk services | `tool_get_property_stats` SQL | Shared stats; one status/date definition. |
| R3 | `get_today_ops` + `get_front_desk_ops` + `get_housekeeping_summary` | dashboard/front desk/housekeeping | `tool_get_today_ops`, `tool_get_front_desk_*`, `tool_get_housekeeping_summary` | `get_today_ops` composes shared services; no nested duplicate queries; no independent housekeeping SQL. |
| R4 | `get_outstanding_balances` | balance + folio services | `tool_get_outstanding_balances` SQL | Expose/reuse `services.reports_metrics.outstanding_summary`; one status, rounding, error policy, result. |
| R5 | `get_payments_summary` | `report_payment_methods`, `get_payment_method_dict`, recent ledger | `tool_get_payments_summary` raw `payments` SQL | Shared summary; explicit `payment_source=ledger|payments`; canonical totals, walk-ins, voids, dates. |
| R6 | `get_top_selling_items` | report/POS app paths | `tool_get_top_selling_items` SQL | Shared top-seller query; canonical grouping, voided, gross, ordering, limit. |
| R7 | `get_expenses_summary` | accounting + expense services | `tool_get_expenses_summary` SQL | Shared expense query; raw operational vs ledger mode explicit; one void/date/category policy. |
| R8 | `get_sales_breakdown` | report/POS services | `tool_get_sales_breakdown` SQL | Shared POS, payment, reservation-source queries; no combined ambiguous totals. |
| R9 | `get_reservation_pipeline` | reservation list/front desk | `tool_get_reservation_pipeline` SQL | Compose `search_reservations`; canonical upcoming range/status/order/cap. |
| R10 | `get_walkin_sales_summary` | `list_walkin_pos` + `list_walkin_payments` + app rendering | `tool_get_walkin_sales_summary` + own totals | Shared summary over shared row services; canonical totals and limits. |
| R11 | `trace_barcode` | `resolve_barcode` + app enrichment | `tool_trace_barcode` + movement query | `trace_barcode` service; canonical barcode result + optional `batch_movements`; shared expiry. |
| R12 | `list_rate_plans` | `get_all_rate_plans` + app direct `_plans` + usage | `tool_list_rate_plans` + usage | `list_rate_plans(include_usage)`; no app duplicate SQL; same per-plan error policy. |
| R13 | `search_inventory` | app `get_inventory_items`, existing `services.search_inventory` | `tool_search_inventory` + compact projection | Always call shared `search_inventory`; canonical filters, inactive, ordering, limit, projection. |
| R14 | `list_meals` / `get_menu_info` | POS meals + meal management | `tool_get_menu_info` | `list_meals` canonical; `get_menu_info` alias; no divergent cap/projection. |
| R15 | `get_app_update_status`, `check_for_updates`, `apply_update` | Settings updater routes | `tool_get_app_update_status` | Read local + optional remote check; apply remains separate guarded command; no assistant-only wording as logic. |
| R16 | `get_health_diagnostics`, `verify_ledger_integrity`, backup verify | doctor CLI + settings integrity | `tool_get_health_diagnostics` + `tool_verify_ledger_integrity` | `collect_health`; explicit `check_updates`; same result; `verify_ledger_integrity`, `create_backup`, `verify_backup` separate commands. |

## Internal service duplication to remove

1. `record_payment` vs `complete_walkin_sale`: share `_record_payment_tx`.
2. `create_reservation` deposit vs `record_payment`: share `_record_payment_tx` inside reservation transaction.
3. `book_activity` → `add_pos_item`: keep internal call; canonical activity wrapper.
4. `complete_walkin_sale` → `_add_pos_item_tx`: keep internal call; share payment transaction.
5. `calculate_guest_balance` vs `get_balance_breakdown`: derive both from one charge/payment query result.
6. `reports_metrics`: expose and use existing canonical read services; remove duplicate outstanding SQL.
7. Existing `services.search_inventory`: use everywhere.
8. App raw SQL for `_plans`, `_rooms`, `list_res`, `_enrich_pos_rows`, scan, and property stats: extract shared services.

## Registry cleanup

* One action registry for names, schema, handler, permission, tier, confirmation, proofs, idempotency, demo policy, and audit metadata.
* `TOOLS`, `ACTION_METADATA`, `ACTION_MAP`, `REQUIRED_PROOFS`, `SENSITIVE_ACTION_TYPES`, `_EXECUTORS`, and MCP placeholders become generated views over canonical specs.
* `propose_*`, `preview_*`, `execute_*` are workflow names, not duplicate implementations.
* `mcp_server` uses canonical registry and canonical dispatcher.
* Fix `REGISTRY.list_enabled` / `register_tools_dict(replace=...)` mismatch.
* Remove `TypeError` → retry-with-fewer-args fallback for actions; it can duplicate side effects. Use explicit signatures.
* No hidden test bypass, no-skipping, mock-only proof, or read-back `ok=true` without checking actual state.

## Implementation phases and checkpoints

### Phase 0 — safety and compatibility

1. Baseline full non-E2E suite; record current failures.
2. Add contract tests before changing shared semantics.
3. Preserve public `app_core.services.*` names for backward compatibility.
4. Preserve existing HTTP form aliases and assistant aliases at the edge.
5. Never rewrite user data or reset test/audit tables.

### Phase 1 — canonical `execute_action`

1. Add `ActionContext`, `ActionResult`, `ActionError`, canonical `ActionSpec`.
2. Add strict scalar conversion (`int` rejects bool/fraction/string junk; `float` rejects bool/non-finite; string trim; no invalid→default).
3. Add canonical aliases without changing source keys.
4. Centralize confirmation, unlock, permissions, proofs, demo policy, source, actor/tenant, idempotency.
5. Preserve app CSRF and assistant proof UIs as adapters.
6. Add unit tests proving app + assistant call one handler once with identical canonical input/service call.

### Phase 2 — W3 `record_payment` first

1. Share positive amount, reservation type/status, `payment_type`, notes, method, reference, allocation, shift, idempotency.
2. Preserve walk-in `reservation_id=None`.
3. Share group-membership validation in app adapter only if inherently app-specific, but execute same action.
4. One `PaymentResult`; one read-back verification.
5. Extract `_record_payment_tx` for reuse by W2/W5.
6. Regression-test ledger, refunds, voids, allocations, cash shift, duplicate replay, rollback, permissions.

### Phase 3 — W2 walk-in sale

1. Canonical `WalkinItem`, strict quantities/prices, shared POS + payment transaction.
2. Return `total_gross`, `payment_id`, `pos_ids`, receipt fields as structured data.
3. App cart handling remains adapter; assistant explicit items remain schema.
4. Preserve atomic rollback and receipt-save best effort **outside** DB transaction, accurately reported.
5. App and assistant call same action once.

### Phase 4 — W1 POS

1. Strict integer quantity; no truncation.
2. Canonical `price_override`, inventory selling-price fallback, explicit default.
3. Shared inventory/batch/FEFO/recipe/`allow_negative_stock` handling.
4. Preserve `activity_id`, `batch_id`, `lot_code`, `inventory_item_id`, walk-in semantics.
5. One result and verification.

### Phase 5 — W4 activity

1. Strict `quantity >= 1`, no invalid→1.
2. Shared scheduling/notes and output.
3. Keep `book_activity` as public action and `add_pos_item` as internal implementation.

### Phase 6 — W5 reservation + quote

1. `quote_reservation` read action and `create_reservation` write action share `PricingInput`.
2. Canonical `GuestRef`, `RoomRef`, `rate`, `rate_plan_id`, source, `source_detail`, `market_segment`, `booking_notes`, `notes`, `deposit`.
3. Same `guest_id`, `room_number`, availability, min/max-night, rate, and guest-creation policy.
4. Atomic reservation + optional deposit + `_record_payment_tx`.
5. App and assistant call same action.

### Phase 7 — read-model consolidation R1–R16

For each row in the R table:

1. Extract SQL/read logic into shared `app_core.services` / `app_core.services.read_models`.
2. Choose one canonical status, void, date, rounding, ordering, pagination, error, and result policy.
3. Explicit compatibility options only where app and assistant truly need different presentation.
4. Change app route + assistant tool to call shared action; keep projection thin.
5. Add app-vs-assistant equivalence tests against the same seeded DB.

### Phase 8 — internal service deduplication

1. `_record_payment_tx`.
2. `_record_walkin_payment` removal.
3. reservation deposit through `_record_payment_tx`.
4. shared balance query.
5. `reports_metrics` exposure.
6. `search_inventory`.
7. Remove raw app SQL where shared services exist.

### Phase 9 — dispatcher and MCP cleanup

1. Unified registry.
2. Fix registry methods.
3. Remove unsafe `TypeError` retry.
4. Generate MCP schemas from canonical specs.
5. Keep MCP transport token/write gating as thin adapter.
6. `list_capabilities` uses actual registry API.

### Phase 10 — full verification

1. Formatting/static checks.
2. Full non-E2E suite.
3. E2E where dependencies/browser available.
4. Contract tests for app ↔ assistant ↔ MCP ↔ CLI equivalence.
5. `git diff` audit: no tests weakened, no logs/records altered, no user data touched.
6. Final explicit list of completed / not completed / blocked checks.

## Definition of done

* App, CLI, service, assistant, and MCP callers use `execute_action`.
* No UI/CLI/assistant path reimplements canonical domain validation.
* No assistant `_exec_*` duplicate of a service operation remains.
* No app route executes equivalent raw business SQL when shared service exists.
* Canonical schema/default/error/result/permission/confirmation/idempotency semantics are tested.
* One transaction protects domain + ledger + inventory side effects.
* Receipt/verification ordering and failures are honestly reported.
* Full regression passes, or exact blockers are reported without claiming success.
