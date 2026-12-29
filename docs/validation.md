# Validation Guide

This document lists validation rules for Room and App (tenant settings) forms.
All rules are enforced **server-side**; HTML constraints are UX only.

## Room form

| field | required? | type | constraints | used by | keep/remove/relabel |
|---|---|---|---|---|---|
| room_number | yes | str | trimmed; per-tenant unique; non-empty | reservations, public listing | keep |
| room_type_id | yes | int (FK room_types.id) | must reference existing active room_type in same tenant DB | room, public listing, rates | keep (replaces free-text type) |
| base_price | yes | float | >= 0 | rates, invoices | keep |
| housekeeping_status | yes | enum | {Clean, Dirty, Inspected, Out of Order, Maintenance} | housekeeping | keep |
| capacity_guests | no | int | >= 1 (default 2) | public booking, extra-guest pricing | keep |
| included_guests | no | int | >= 0; blank = capacity | extra-guest pricing | keep |
| extra_guest_price | no | float | >= 0 (2 decimals) | extra-guest pricing | keep |
| max_occupancy | derived | int | >= base_occupancy (base = capacity) | booking | keep (derived) |
| description | no | str | trim; maxlength 2000 | public listing | keep |
| amenities | no | str | trim; maxlength 2000 | public listing | keep |
| size_sqm | no | float | >= 0 | public listing | keep |
| image_path | no | str | URL/path; trim | public listing | keep |
| sort_order | no | int | >= 0 | public listing | keep |
| is_public | no | bool | 0/1 | public listing | keep |

Cross-field rules:
- `included_guests <= capacity_guests` when provided.
- `max_occupancy >= base_occupancy` (base = capacity).
- Room number uniqueness is per-tenant (DB unique index inside tenant DB); duplicate within tenant returns field error "Room number already exists in this tenant".

## App (tenant settings) form

Every key in `SETTINGS_CATALOG` is validated by type:
- `str`: trim; maxlength 255 (unless noted).
- `text`: trim; maxlength 4000.
- `int`/numeric: range per field (e.g. vat_rate 0-100, usd_to_egp > 0).
- `enum`: must be in allowed set.
- `bool`: 0/1.
- `email`: lowercase + format check.
- `url`: normalize + format check.
- Cross-field: check_out_time > check_in_time where applicable; min_nights <= max_nights.

Errors are rendered field-level on the form; entered values are preserved.

## Error messages
- Room number already exists in this tenant
- Room type is required / inactive / unknown
- Base price must be a number / cannot be negative
- Capacity must be at least 1 guest
"""