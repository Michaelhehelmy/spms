# ADR-002: Unified product model, additive-catalog direction

- Status: Accepted
- Date: 2026-12-17
- Issue: #150 (Phase 7 docs)

## Context

SPMS started as a property manager (rooms, reservations) and grew adjacent
catalogs at different times: inventory + recipe components (v5), meals
(v6), activities (v8), service catalog (v11), packages/bundles (v19), plus
transactional tables attached to each (POS tabs, reservation services,
reservation packages). The public face then needed one catalog across all
of them: publishable flags and images on rooms/inventory/meals/activities
(v29) and on services/packages (v30), booking requests (v29), UTM capture
(v30), extra-guest pricing on rooms (v31).

Running systems in the field are upgraded in place by `db.migrate()`
(idempotent, `user_version`-guarded step functions `_migrate_to_5` …
`_migrate_to_31`; see `tests/test_migration_steps.py`). Any breaking schema
change would strand or corrupt live camp data.

## Decision

**One additive catalog model, extended only additively.** Rooms,
inventory items, meals, activities, services, and packages remain distinct
tables (each with its own pricing/booking semantics), but they are treated
as one *product catalog* for operators and the public page:

- New capabilities land as new tables or nullable/defaulted columns via a
  new `_migrate_to_N` step; existing columns/tables are never dropped or
  repurposed (v9 identity columns, v12 pricing snapshots, v20 shift links,
  v29/v30 publishable fields, v31 extra-guest pricing are all additive
  with defaults that preserve prior behaviour exactly).
- Public/catalog concerns are flags on the existing item
  (`is_public`, `image_path`, `sort_order`, `gallery_json`) rather than
  parallel public tables, so one row is both the operational item and its
  published face; unpublished (`is_public = 0`) by default where not
  previously public.
- Cross-cutting concepts (booking requests, packages referencing services,
  reservation services/packages line tables) attach by FK to the catalog
  item and snapshot what they need (e.g. `snapshot_json`), so later catalog
  edits do not rewrite history.
- Each migration version is exercised stepwise (tests) and `migrate()`
  refuses DBs newer than the code (`user_version > SCHEMA_VERSION`).

## Consequences

- Upgrades are boring: any field DB migrates forward through every
  intermediate step without data loss, and old binaries fail loudly rather
  than half-writing a newer schema.
- The catalog UI/public API (`/api/public/catalog`) can present one
  sellable inventory while internal modules keep their domain tables;
  adding a new sellable kind means a new `_migrate_to_N` plus a catalog
  mapping entry, not a schema redesign.
- Cost: schema breadth grows (many similar tables/flags); some duplication
  between kinds (e.g. `name`/`description`/`active` per table) is accepted
  in exchange for per-kind semantics and migration safety. Queries that
  span kinds must union explicitly.
- Defaults carry meaning: e.g. v31 `included_guests IS NULL` means "up to
  capacity included; extra-guest price 0" — identical to pre-v31 pricing.
  New columns must always have a behaviour-preserving default.

## Alternatives considered

- **Single generic `products` table with type discriminator + EAV.**
  Rejected: rooms, meals, and inventory have disjoint, evolving columns
  (capacity, recipes, stock); EAV would fight SQLite typing/FKs and make
  the additive-migration story opaque. The FK-linked line tables already
  give composition (meals → ingredients, packages → services).
- **Separate public/store schema synced from operational tables.**
  Rejected for now: a second copy to keep consistent, with no consumer
  needing eventual-consistency semantics. Publishable flags give the same
  operator control with one source of truth.
- **Breaking redesign (rename/merge tables in one version).**
  Rejected: field DBs upgrade in place; `migrate()` has no down-migrations.
  Additive-only is the price of safe in-place upgrades.
