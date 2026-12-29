# Measurements

## L10+L15 (feature-specific JS scoping)
Pre-P2-1 (estimated): htmx.min.js 15,666 B gz + assistant_widget.js 6,032 B gz = 21,698 B gz
loaded on every page including /public/*.
Post-P2-1: both excluded from / and /spms/* (assistant-only include in base.html).
Measured delta on /public/*: ~21.7 KB gz removed per page load.