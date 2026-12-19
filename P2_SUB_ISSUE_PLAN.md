# P2 Deep Dive — Money / Stock / Booking Correctness (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P2 (execute after P1)
**Status:** Proposed
**Labels:** `enhancement`, `money`, `stock`, `booking`, `p2`

---

## 1. Summary

P2 covers correctness invariants for money, stock, and bookings: double-booking TOCTOU, partial-commit reservation approval, fractional batch stock going negative, double reversal/refund, unlinked refunds, POS voids that don't reverse payments, uncollectable checkout balances, storefront orders bypassing stock/ledger, float vs Decimal rounding mismatches, negative stock acceptance, invalid dates, and missing validation. Several of these overlap with P0 (fail-open money paths) and P1 (ledger idempotency).

**Acceptance criteria (from #152):**
- Stock batches can never go negative from rounding; reversing a ledger ref is idempotent.

---

## 2. All P2 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P2-1 | Availability checked **before** write transaction; no overlap constraint on `reservations` → double-booking TOCTOU. | Critical | `src/app_core/services/_monolith.py:3211-3213 vs :3242`, `db.py:429-436` |
| P2-2 | Booking-request approval commits one reservation per room independently (partial commit on failure) and confirms at `base_price` instead of quoted rate. | Critical | `_monolith.py:2371-2396` |
| P2-3 | Fractional batch quantities rounded to int, clamped only to request: selling 2 from 0.6 batch leaves `quantity_remaining = -0.4`. | High | `_monolith.py:5301-5370` |
| P2-4 | `_reverse` selects `reverses_id IS NULL` without excluding already-reversed rows → double reversal / double refund on retry or race. | Critical | `_monolith.py:1014-1022`, `:3437-3443` (status guard outside txn) |
| P2-5 | Refunds are standalone negative payments, not linked to the refunded payment; cancellation refunds booked as Cash with no shift; kept deposits never become revenue. | High | `_monolith.py:6556-6616`, `:3452-3465`, `:3423-3471` |
| P2-6 | Voiding a walk-in POS line never reverses the walk-in payment. | High | `_monolith.py:5706-5717`, `:5631-5640` |
| P2-7 | Checkout allowed with open balance (`checkout_requires_payment` default false), but payments after checkout rejected → balance uncollectable. | High | `_monolith.py:6527-6532`, `_seed_data.py:111`, `:3349-3353` |
| P2-8 | Storefront orders never touch stock or ledger; marks order paid for any amount; mixes currencies, assumes 2 decimals. | High | `src/app_core/services/web_orders.py` (whole file), `:431-452`, `:456-486` |
| P2-9 | Float + banker's rounding vs Decimal HALF_UP; gross is not the sum of stored components. | Medium | `_monolith.py:625-636` vs `domain/money.py:46-49`, `:991-1009` |
| P2-10 | `allow_negative_stock` fallback disagrees with seeded default. | Medium | `_monolith.py:5115` vs `_seed_data.py:116` |
| P2-11 | Batch creation with empty password skips verification entirely while increasing stock and posting ASSET ledger. | High | `_monolith.py:4720-4739,4836-4851` |
| P2-12 | Negative stock/unit_cost/selling_price accepted at creation. | Medium | `_monolith.py:5846-5850` |
| P2-13 | `_nights` returns 1 for reversed dates instead of raising. | Low | `_monolith.py:2906-2909` |
| P2-14 | "Out of Order" housekeeping status doesn't block availability. | Medium | `_monolith.py:2981-2993,1796-1814` |
| P2-15 | Room and rate plan existence not validated on reservation create (no FK on `reservations.room_id`). | Medium | `_monolith.py:3187-3213` |
| P2-16 | Booking status exposes guest details when `?phone=` omitted. | Medium | `_monolith.py:2332-2342`, `ui/web/routes/public_pages.py:408-415` |
| P2-17 | `dataset_financial_summary` ignores its date range while labelling output with it. | Medium | `_monolith.py:8984-9000` |
| P2-18 | Audit writes swallow all failures → compliance trail can vanish silently. | Medium | `_monolith.py:711-720` |

---

## 3. Implementation plan

### P2-1 — DB-level overlap constraint + availability inside write transaction
**Files:** `src/app_core/services/_monolith.py:3211-3213 vs :3242`, `src/app_core/db.py:429-436`

Changes:
1. Add a partial unique/exclusion constraint (or trigger) on `reservations` preventing overlapping date ranges for the same room (where status is not terminal/cancelled). SQLite supports partial indexes; use a trigger or application-level `SELECT ... FOR UPDATE` inside the transaction.
2. Move the availability check **inside** the write transaction, using `SELECT ... FOR UPDATE` or `BEGIN IMMEDIATE` to serialize room allocation.
3. Re-check availability immediately before INSERT/UPDATE within the same transaction.

Verification:
- Test: concurrent reservation creates for same room/dates → only one succeeds.
- Test: overlap constraint rejects overlapping ranges at DB level.

Definition of done: no double-booking TOCTOU; overlap enforced at DB level.

### P2-2 — Atomic, single-transaction booking approval at quoted rate
**Files:** `_monolith.py:2371-2396`

Changes:
1. Wrap per-room reservation creation in a single transaction (all-or-nothing).
2. Confirm booking requests at the **quoted rate**, not `base_price`.
3. On any failure, roll back the entire approval (no partial reservations).

Verification:
- Test: approval failure mid-chain → no reservations created, request not confirmed.
- Test: confirmed reservation uses quoted rate, not base_price.

Definition of done: approval is atomic and price-accurate.

### P2-3 — Batch stock cannot go negative from fractional rounding
**Files:** `_monolith.py:5301-5370`

Changes:
1. Keep batch quantities as Decimal through the sell path; do not round to int prematurely.
2. Clamp the **sell quantity** to `quantity_remaining`, and reject sales that would drive remaining below zero.
3. Add a DB CHECK constraint `quantity_remaining >= 0` on stock batches.

Verification:
- Test: selling 2 from a 0.6 batch is rejected (or clamped to 0.6), never leaves -0.4.
- Test: `quantity_remaining` never negative after any sell.

Definition of done: stock batches cannot go negative.

### P2-4 — Idempotent ledger reversal (no double refund)
**Files:** `_monolith.py:1014-1022`, `:3437-3443`

Changes:
1. In `_reverse`, exclude already-reversed rows (`reverses_id IS NOT NULL`) when selecting the source to reverse.
2. Perform the status guard read **inside** the transaction (not outside at `:3437-3443`).
3. Make reversal idempotent: reversing an already-reversed ref returns the existing reversal, no new row.

Verification:
- Test: reversing an already-reversed ref → no double refund, returns existing reversal.
- Test: concurrent reverse attempts → only one reversal row.

Definition of done: ledger reversal is idempotent.

### P2-5 — Refunds linked to original payment; deposits become revenue correctly
**Files:** `_monolith.py:6556-6616`, `:3452-3465`, `:3423-3471`

Changes:
1. Refunds must reference the original payment (`refund_of_payment_id`) and be the opposite sign, not standalone negative payments.
2. Cancellation refunds should not be booked as plain Cash without shift context; tie to drawer/shift.
3. Kept deposits must transition to revenue (not stay as liability) per policy.

Verification:
- Test: refund row links to original payment via FK.
- Test: kept deposit becomes revenue after stay.

Definition of done: refunds are traceable; deposits correctly become revenue.

### P2-6 — POS void reverses the walk-in payment
**Files:** `_monolith.py:5706-5717`, `:5631-5640`

Changes:
1. When voiding a walk-in POS line, reverse the associated walk-in payment (or void it) within the same transaction.
2. Post a compensating ledger entry.

Verification:
- Test: voided walk-in line → payment reversed/voided, ledger balanced.

Definition of done: POS voids reverse payments.

### P2-7 — Checkout requires payment; balance collectable
**Files:** `_monolith.py:6527-6532`, `_seed_data.py:111`, `:3349-3353`

Changes:
1. Default `checkout_requires_payment` to `true` (or enforce at the property level).
2. Reject checkout when `balance_due > 0` unless an explicit super-password override is recorded.
3. Allow post-checkout payments (or settle before checkout) so balances are collectable.

Verification:
- Test: checkout with unpaid balance → rejected unless override.
- Test: post-checkout payment path works.

Definition of done: no uncollectable balances after checkout.

### P2-8 — Storefront orders touch stock + ledger, currency-safe
**Files:** `src/app_core/services/web_orders.py` (whole file)

Changes:
1. Decrement stock on order creation/payment; post ledger entries.
2. Reject payment unless amount covers the order total (not "paid for any amount").
3. Reject/validate currency mixing; require explicit currency handling (no silent 2-decimal assumption).
4. Use Decimal money path (see P0/P1 money work).

Verification:
- Test: storefront order decrements stock and posts ledger.
- Test: partial payment does not mark order paid.
- Test: mixed-currency orders rejected or explicitly converted.

Definition of done: storefront orders are financially and inventory-complete.

### P2-9 — Decimal money end-to-end (align with P0/P1 money work)
**Files:** `_monolith.py:625-636` vs `src/app_core/domain/money.py:46-49`, `:991-1009`

Changes:
1. Route all money writes through `domain/money.py` Decimal helpers (`to_decimal`, `quantize_money`, `money_add/sub/mul/div`).
2. Use ROUND_HALF_UP, 2 dp at each transaction boundary; never carry float through a write.
3. Ensure `gross == sum(stored components)`.

Verification:
- Test: money operations produce Decimal, not float artifacts.
- Test: gross equals sum of components to the cent.

Definition of done: no float leakage in money writes.

### P2-10 — `allow_negative_stock` consistent with seed default
**Files:** `_monolith.py:5115` vs `_seed_data.py:116`

Changes:
1. Align the fallback default with `_seed_data.py:116` (default should disallow negative stock unless explicitly enabled).
2. Make the setting explicit and auditable.

Verification:
- Test: effective default matches seed.

Definition of done: single source of truth for negative-stock default.

### P2-11 — Batch creation requires password verification
**Files:** `_monolith.py:4720-4739,4836-4851`

Changes:
1. Reject batch creation with empty/missing password; do not skip verification.
2. Only increase stock/post ASSET ledger after successful verification.

Verification:
- Test: empty password batch creation → rejected, no stock increase.

Definition of done: no unverified batch stock creation.

### P2-12 — Reject negative stock/unit_cost/selling_price at creation
**Files:** `_monolith.py:5846-5850`

Changes:
1. Add validation (and DB CHECK constraints) rejecting `stock < 0`, `unit_cost < 0`, `selling_price < 0` at creation/update.

Verification:
- Test: negative values rejected at creation.

Definition of done: no negative stock/cost/price.

### P2-13 — `_nights` raises on reversed dates
**Files:** `_monolith.py:2906-2909`

Changes:
1. Return error/raise when `check_out < check_in` instead of returning 1.

Definition of done: reversed dates are an error.

### P2-14 — "Out of Order" housekeeping blocks availability
**Files:** `_monolith.py:2981-2993,1796-1814`

Changes:
1. Treat "Out of Order" room status as unavailable (block new reservations).

Definition of done: OOO rooms not bookable.

### P2-15 — Validate room + rate plan existence on reservation create
**Files:** `_monolith.py:3187-3213`

Changes:
1. Validate `room_id` and `rate_plan_id` exist before inserting reservation (add FK or explicit check).

Definition of done: no reservations referencing nonexistent rooms/rates.

### P2-16 — Booking status doesn't leak guest details without phone
**Files:** `_monolith.py:2332-2342`, `ui/web/routes/public_pages.py:408-415`

Changes:
1. Require `?phone=` (or authentication) to expose guest details in booking status lookups.

Definition of done: no guest detail leakage via unauthenticated status lookup.

### P2-17 — Financial summary honors date range
**Files:** `_monolith.py:8984-9000`

Changes:
1. Apply the date range filter to `dataset_financial_summary` output.

Definition of done: summary respects date range.

### P2-18 — Audit writes never silently fail
**Files:** `_monolith.py:711-720`

Changes:
1. Audit write failures must raise/log loudly, not be swallowed.

Definition of done: compliance trail never vanishes silently.

---

## 4. Verification / exit criteria for P2

| Criterion | How to verify |
|-----------|---------------|
| No double-booking TOCTOU | P2-1: concurrent same-room reservations → one succeeds |
| Atomic approval at quoted rate | P2-2: failure rolls back; price = quoted |
| Stock never negative | P2-3 + P2-12: fractional/negative rejected; CHECK constraint |
| Reversal idempotent | P2-4: reverse already-reversed → no double refund |
| Refunds linked to original payment | P2-5: refund FK to payment |
| POS void reverses payment | P2-6: voided line → payment reversed |
| Checkout requires payment | P2-7: unpaid checkout rejected |
| Storefront orders touch stock+ledger | P2-8: order decrements stock, posts ledger, full amount required |
| Decimal money only | P2-9: no float artifacts; gross = sum of components |
| Negative-stock default consistent | P2-10: fallback matches seed |
| No unverified batch creation | P2-11: empty password rejected |
| Audit writes surface failures | P2-18: audit errors raised |

**Suggested test file:** `tests/test_p2_money_stock_booking.py`.

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `money`, `stock`, `booking`, `p2`
5. Reference it back in #152 under the P2 section
