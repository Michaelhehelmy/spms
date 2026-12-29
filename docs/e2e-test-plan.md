# E2E Test Implementation Plan

## Goal
Comprehensive browser-based (Playwright) E2E coverage for manual data-entry flows, validation,
ordering dependencies, empty states, and field-level checks — on top of the existing seeded-data suite.

## Current state
- 50 E2E test files, all depend on seeded defaults (rooms, rate plans, inventory).
- No E2E test starts from an empty tenant.
- No E2E test verifies empty-state CTAs, field-level validation errors, or ordering dependencies.
- Unit/web tests cover service-level validation and authz; E2E covers happy-path UI flows.

## Plan — new E2E test files

### 1. `test_e2e_empty_state_and_ordering.py` (NEW)
Tests the manual data-entry flow from an empty tenant:
1. Fresh tenant with no rooms → rooms tab shows "No rooms yet" + "Add your first room" CTA.
2. Fresh tenant with no room types → room form shows "No room types yet — create one first" + room type creation form.
3. Create a room type → it appears in the room type list / dropdown.
4. Create a room selecting the new type → room appears in rooms table.
5. Attempt to create a room without a room type → field error, form values preserved.
6. Attempt to create a duplicate room number → field error "Room number already exists in this tenant".
7. Create a reservation using the new room → reservation appears in list.
8. Attempt to create a reservation before any rooms exist → empty state / clear error.

### 2. `test_e2e_field_validation.py` (NEW)
For each form (room, guest, reservation, settings), submit invalid data and assert:
- Field-level error message rendered.
- Entered values preserved (except password).
- Focus on first invalid field.
- HTML constraint hints present (required, min, maxlength, pattern).

Fields to cover (Room): room_number (required, unique), room_type_id (required, valid), base_price (>=0), capacity_guests (>=1), included_guests (<=capacity), extra_guest_price (>=0).

### 3. `test_e2e_cross_tenant_isolation.py` (NEW)
Browser-level cross-tenant checks:
- Tenant A creates room "1"; Tenant B creates room "1" → both succeed.
- Tenant A cannot see Tenant B's rooms/reservations/guests.
- Custom domain alias serves correct tenant's public page.

### 4. `test_e2e_empty_states.py` (NEW)
For each list page (rooms, rate plans, packages, products, guests, reservations):
- Empty tenant → empty-state CTA visible, no blank table.

### 5. Modifications to existing tests
- `test_settings_admin.py::test_settings_rooms_add_room` — already updated to create room type first.
- Add validation-error scenarios to existing happy-path tests.

## Implementation priority
1. Empty-state + ordering (highest — validates the core data model).
2. Field validation (high — validates Task 4).
3. Empty states for all lists (medium).
4. Cross-tenant isolation (medium — unit tests already cover; E2E adds browser-level).
5. Form state preservation E2E (medium — unit tests cover service level).

## Dependencies
- Empty tenant fixture: modify conftest to support `setup_app_empty` (no seed).
- Room type CRUD UI: already added (form in settings rooms tab).
- Validation error rendering: needs server-side form re-render (partially done for reservations).

## Estimated scope
- 4 new test files, ~80-120 test functions.
- 2-3 conftest fixture additions.
- Template wiring for empty states (already partial).
- Form re-render on error for remaining handlers (P4-1 work).