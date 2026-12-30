# Measurements

## L10+L15 (feature-specific JS scoping)
Pre-P2-1 (estimated): htmx.min.js 15,666 B gz + assistant_widget.js 6,032 B gz = 21,698 B gz
loaded on every page including /public/*.
Post-P2-1: `htmx.min.js` is included only on `/assistant*` pages.
`assistant_widget.js` is excluded from `/public/*` and included on
authenticated app pages so the floating assistant remains available to
staff. Measured delta on `/public/*`: ~21.7 KB gz removed per page load;
on `/` and `/spms/*`, `htmx.min.js` (~15.7 KB gz) is saved.