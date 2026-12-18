# Quarterly Restore Rehearsal Checklist

Repeat this drill **every quarter** (and after any storage, schema, or
deployment change) in a scratch environment that is not production. The
automated version runs in CI (`tests/test_restore_drill.py`); this checklist
covers the operational procedure including environment rebuild.

Record each rehearsal in the table at the bottom (and attach logs/artifacts).

## 1) Preparation

- [ ] Pick a real, recent backup (prefer the latest nightly verified snapshot).
- [ ] Confirm you have the matching app version/runtime available
      (`git log` / release tag of the production deploy) and Python environment.
- [ ] Create a scratch directory and host (container/VM/staging), never the
      production data directory.
- [ ] Record the RPO target: how many transactions would be lost if this
      backup were the real restore point?

## 2) Verify the artifact

- [ ] Backup file exists and is non-empty.
- [ ] `python scripts/backup_runtime.py --verify <backup.db>` passes
      (integrity check, schema version, SHA-256 sidecar if present).
- [ ] If `<backup.db>.sha256` exists:
      `sha256sum -c <backup.db>.sha256` passes.
- [ ] If `<backup.db>.meta.json` exists: the recorded `schema_version` is not
      newer than the running code's `SCHEMA_VERSION` and matches expectations.
- [ ] A deliberately corrupted copy **fails** verification (prove the check
      is real, not vacuous).

## 3) Restore into the scratch environment

- [ ] Stop any app process pointing at the scratch data directory.
- [ ] Copy the verified backup to the scratch `PM_DATA_DIR` as
      `property_manager.db` (and restore `exports/`/`invoices/` if consistent
      with that restore point).
- [ ] Remove stale `-wal`/`-shm` sidecars from the scratch directory.
- [ ] Fix ownership/permissions for the service user.

## 4) Start and validate

- [ ] Start the app with `--workers 1` in scratch mode.
- [ ] Startup migrations run without error (additive).
- [ ] `PYTHONPATH=src python -m app_core.doctor --json` reports healthy.
- [ ] `GET /health`, `/healthz`, `/readyz` return OK (if web).
- [ ] Unlock/login works with a known account.
- [ ] Row-count spot checks vs the source system at backup time
      (reservations, payments, ledger, inventory) are within expectations.
- [ ] Spot-check recent records: last reservation, last payment, ledger
      balance for one reservation, one inventory batch.
- [ ] Generate one invoice/receipt and one report in scratch.

## 5) Close out

- [ ] Record RTO actually achieved (minutes from start to validated app).
- [ ] Record any drift/anomalies and fixes.
- [ ] Rotate the scratch secrets if production secrets were copied.
- [ ] Destroy the scratch environment (or keep it isolated with a note).
- [ ] File follow-up issues for any step that failed or was ambiguous.
- [ ] Update this document if the procedure changed.

## Rehearsal log

| Date | Backup used | Verified | RPO (lost window) | RTO achieved | Result | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| _example 2026-12-17_ | `backup-2026-12-16.db` | yes | ~24h | 35 min | pass | migration v31→v32 applied cleanly |
