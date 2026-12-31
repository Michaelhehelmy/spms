# Measurements

## L10+L15 (feature-specific JS scoping)
Pre-P2-1 (estimated): htmx.min.js 15,666 B gz + assistant_widget.js 6,032 B gz = 21,698 B gz
loaded on every page including /public/*.
Post-P2-1: `htmx.min.js` is included only on `/assistant*` pages.
`assistant_widget.js` is excluded from `/public/*` and included on
authenticated app pages so the floating assistant remains available to
staff. Measured delta on `/public/*`: ~21.7 KB gz removed per page load;
on `/` and `/spms/*`, `htmx.min.js` (~15.7 KB gz) is saved.

## Issue #174 lightness pass (measured after fixes)

Fonts (axis-pinned + Latin-subset via `scripts/subset_fonts.py`; `wght`
range preserved, `opsz`/`SOFT`/`WONK` pinned at defaults):
- `inter.woff2`: 64,528 B → 41,548 B
- `fraunces.woff2`: 120,884 B → 35,396 B
- Combined: 185,412 B → 76,944 B (within the 100 KB budget)

Other assets (raw / gz):
- `app.css`: 23,554 / 6,426 (was 22,546 / 6,158) — coarse-pointer rules added
- `app.js`: 10,913 / 3,202 (was 6,280 / 2,018 at first measurement) —
  growth is feature-driven (drawer + focus trap, theme toggle, SW purge,
  delegated confirm/stepper handlers, submit guard); still well under the
  12 KB gz budget
- `assistant_widget.js`: 21,733 / 6,012 (unchanged) — now **lazy-loaded**
  on app pages (launcher button; injected on click or idle, immediately
  when previously open); eager only on `/assistant`
- `sw.js`: 5,160 / 1,850 (v5; precached core assets are cache-eligible
  via stale-while-revalidate)

Origin compression: `GZipMiddleware` (min 500 B) is now enabled in
`ui/web/server.py`, so HTML/CSS/JS are gzipped at origin as well as at
the edge (verified `content-encoding: gzip` on the production apex).