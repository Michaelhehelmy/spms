# Seed Data

## Schema version
`"schema_version": 1`

## Scope
Tenant-scoped reference/configuration data only:
- room types, rooms, rate plans, rate rules
- POS items/categories, inventory items
- public site pages, tax/fee config

Excluded: secrets (passwords, API keys, tokens, payout details) and transactional data
(reservations, orders, payments, audit logs, inventory movement history).

## Export
UI: Settings → Data → Export seed config. Produces deterministic JSON with stable
ordering and sorted keys. CLI: `python -m app_core.seed_data export --tenant <slug> --out seed.json`.

## Import
UI upload (JSON/CSV) or CLI `import --tenant <slug> --in seed.json [--dry-run]`.
- Validates schema version; rejects unknown fields (or reports them).
- Dry-run previews create/update/skip counts.
- Idempotent upsert keyed by natural keys (room type name, room number within tenant, rate plan code).
- Transactional: all-or-nothing; rollback on validation error.
- Tenant-scoped: writes only to current tenant DB; rejects cross-tenant IDs.
- Conflict policy: `skip | update | fail` (default skip).

## Excluded entities
reservations, orders, payments, audit logs, inventory batches/logs, sessions, users/passwords.
"""