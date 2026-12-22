# Backup, Verify, Restore & Disaster Recovery

This runbook covers **data preservation**, backup creation/verification, and **manual offline restore** for SPMS.

## 1) Data locations and what to protect

Runtime data is preserved across source/app updates and must be included in backup/DR planning:

- **Database (SQLite):** primary application state.
- **Exports / generated artifacts:** reports/exports as stored by the app.
- **Invoices / receipts / related files:** generated documents/assets as stored by the app.
- **Configured data directory:** `PM_DATA_DIR` if set; otherwise app defaults/legacy locations managed by `app_core.paths` (commonly `data/`, and/or legacy `property_manager.db`, `exports/`, `invoices/` where applicable).

**Operational guidance:** standardize on an explicit `PM_DATA_DIR` for deployments, document its path, and ensure the service user has least-privilege read/write access.

## 2) Backup strategy (recommended)

- **Frequency:** at least daily; increase for high-transaction environments (e.g. periodic during day) based on RPO.
- **Before risky operations:** always take and verify a backup before upgrades/migrations, updates/applies that include migrations risk, bulk imports/seed applies, restores, or maintenance.
- **Retention:** keep multiple restore points (e.g. daily + weekly + monthly) per policy.
- **Offsite/off-host:** copy verified backups to separate storage (different disk/host/location) with encryption and access controls.
- **Integrity:** verify every backup artifact (automated helper available) and periodically perform **restore drills** (manual offline restore in a non-production/staging copy) to validate procedures.

## 3) Create backups (automated/helpers)

### 3.1 In-app (Web UI)
- **Settings → Backup now** creates a database backup in the app exports/data area (subject to unlock/CSRF as applicable in Web).
- Suitable for operator-triggered backups; still follow verification and offsite copy practices.

### 3.2 CLI / scripts (safe, non-destructive)

```bash
# Create backup (default location chosen by app/doctor logic)
python3 scripts/backup_runtime.py --backup
PYTHONPATH=src python -m app_core.doctor --backup

# Create backup to explicit path
python3 scripts/backup_runtime.py --backup --to /path/to/backup.db
PYTHONPATH=src python -m app_core.doctor --backup --backup-to /path/to/backup.db

# Verify a backup/candidate DB (read-only)
python3 scripts/backup_runtime.py --verify /path/to/backup.db
PYTHONPATH=src python -m app_core.doctor --verify-backup /path/to/backup.db

# Health/doctor report (optionally JSON / update check)
python3 scripts/backup_runtime.py --doctor --json
PYTHONPATH=src python -m app_core.doctor --json --check-updates
```

Wrappers:
- Unix: `./scripts/backup_runtime.sh [--backup|--verify <path>|--doctor ...]`
- Windows CMD: `scripts\backup_runtime.cmd ...`
- Windows PowerShell: `powershell -ExecutionPolicy Bypass -File scripts\backup_runtime.ps1 --backup`

**Behavior:** helpers create/verify SQLite backups without deleting runtime data. Always verify before relying on a backup for restore.

### 3.3 Hosted multi-tenant backups (per tenant + control DB)

```bash
# One tenant (snapshot under <DATA_DIR>/backups/<slug>/):
python3 scripts/tenant_backup.py sunrise-camp --upload --retain 14

# All active tenants + the control DB, uploaded to storage, with a manifest:
python3 scripts/tenant_backup.py --all-tenants --upload --retain 14

# Inspect remote snapshots / restore one tenant (stop its app first):
python3 scripts/tenant_backup.py sunrise-camp --list-storage
python3 scripts/tenant_backup.py sunrise-camp --restore-from-storage backups/sunrise-camp/backup-<ts>.db
```

`--all-tenants` reads the tenant registry from the control DB, skips tenants
whose status is not `active`, always backs up the control DB (the
`local-default` tenant DB), writes `backups/<slug>/backup-<ts>.db` per tenant
plus `backups/manifest-<ts>.json` / `manifest-latest.json`, and exits non-zero
when any tenant (or the manifest upload) fails.

## 4) Verify backups

- Use `--verify` / `--verify-backup` on the backup file (read-only integrity/schema checks as implemented).
- Treat verification failures as **do not restore**; create a new backup and investigate storage/media/app health.
- For higher assurance, perform periodic test restores in an isolated/staging copy of the environment and run `python -m app_core.doctor --json` plus application smoke tests.

## 5) Restore (manual, offline) — required procedure

There is **no destructive one-click in-app restore**. Restores must be deliberate and offline.

### 5.1 Preconditions
- Identify correct target environment and active data directory (`PM_DATA_DIR` or defaults).
- Select a **verified** backup matching the intended restore point.
- Have operator access to stop/start the service/app and to the filesystem.
- Communicate downtime/impact to users.

### 5.2 Steps
1. **Stop the application/server** (stop uvicorn/web launcher/service manager). Ensure no writers are active. Web must run with `--workers 1` when started.
2. **Verify the candidate backup**: `scripts/backup_runtime.* --verify <backup.db>` or `python -m app_core.doctor --verify-backup <backup.db>`. Do not proceed if verification fails.
3. **Back up current state** (safety copy): copy the current active DB and, if applicable, relevant `exports/`/`invoices/`/data-dir contents before replacement.
4. **Restore files**: replace the active database file in the correct data directory with the verified backup. Restore related `exports/`/`invoices/`/artifacts if required for consistency with that restore point.
5. **Set permissions/ownership** so the app/service user can read/write restored files and directories.
6. **Start the application/server**. DB migrations run on startup (additive where applicable).
7. **Verify after restore**:
   - `PYTHONPATH=src python -m app_core.doctor --json` (and/or `--strict` as appropriate)
   - in-app integrity/health checks
   - web probes `GET /health`, `GET /healthz` (if web)
   - targeted smoke tests (login/unlock flows, key records, reports, recent transactions)

### 5.3 Roll-forward / partial considerations (operational)
- Restoring an older DB may lose transactions after the backup point (RPO). Plan accordingly.
- If exports/invoices are out of sync with restored DB, reconcile from retained artifacts/backups.
- Document any manual corrections and retain pre-restore safety copies until validation is complete.

## 6) Data preservation across updates (not a substitute for backups)

- **Preserved automatically by update workflows:** DB, exports, invoices, configured data dir (`PM_DATA_DIR`/defaults) are not modified by source updates (in-app git fast-forward or `git pull --ff-only`).
- **Still required:** backups before updates/migrations and independent offsite copies. Updates can succeed while data later becomes corrupted or accidentally deleted by operational actions.

## 7) Disaster recovery (DR) guidance

- **Define objectives:** RPO (acceptable data loss) and RTO (acceptable downtime) per business needs.
- **DR assets:** verified backups + documented restore procedure + known install/bootstrap steps + recorded secrets/config locations (stored securely, separately as appropriate).
- **Recovery environment:** ability to provision a host with Python/runtime (or compatible environment), restore `PM_DATA_DIR` contents, configure `PM_WEB_SECRET_KEY`/TLS/networking, and start with `--workers 1`.
- **Drills:** test full rebuild-and-restore periodically; validate integrity, permissions, and critical workflows.
- **Security:** protect backups in transit/at rest; restrict access; rotate secrets if backup media/hosts are compromised.

## 8) Automated vs operational/manual

- **Automated/helpers:** in-app/CLI backup creation, backup verification, doctor health checks, startup migrations, data preservation during source updates.
- **Operational/manual:** backup scheduling, retention, offsite replication/encryption, access control, restore execution, environment rebuild, DNS/TLS/network cutover, DR drills, and business validation/sign-off.

## 9) Scheduled backups (cron / systemd timer)

The app does not run its own scheduler for backups; use the host's. Every
scheduled run should create **and verify** a backup, then prune old files.

### 9.1 Cron example (nightly 02:15, keep 14 days)

```cron
# /etc/cron.d/spms-backup
SHELL=/bin/bash
15 2 * * * spms cd /opt/spms && \
  ./.venv/bin/python scripts/backup_runtime.py --backup >> /var/log/spms-backup.log 2>&1 && \
  ./.venv/bin/python scripts/backup_runtime.py --verify "$(ls -t data/backups/backup-*.db | head -1)" >> /var/log/spms-backup.log 2>&1 && \
  find data/backups -name 'backup-*.db*' -mtime +14 -delete
```

Adjust the backup glob to wherever your `create_backup()` output lands (the
default is the app data directory; `--to` writes an explicit path). Per-tenant
hosted installs should instead use the registry-wide job in §9.4 (see also
`docs/SPMSOS_CLOUD_OPS.md`).

### 9.2 systemd timer example

`/etc/systemd/system/spms-backup.service`:

```ini
[Unit]
Description=SPMS nightly verified backup

[Service]
Type=oneshot
User=spms
WorkingDirectory=/opt/spms
ExecStart=/opt/spms/.venv/bin/python scripts/backup_runtime.py --backup
ExecStartPost=/bin/bash -c 'f=$(ls -t /opt/spms/data/backups/backup-*.db | head -1); /opt/spms/.venv/bin/python /opt/spms/scripts/backup_runtime.py --verify "$f"'
```

`/etc/systemd/system/spms-backup.timer`:

```ini
[Unit]
Description=Run SPMS backup nightly

[Timer]
OnCalendar=*-*-* 02:15:00
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
```

Enable with `systemctl enable --now spms-backup.timer` and check
`systemctl list-timers spms-backup.timer` / `journalctl -u spms-backup`.

### 9.3 Optional: Litestream continuous WAL replication

[Litestream](https://litestream.io) is a separate Go binary that continuously
streams SQLite WAL frames to object storage (S3/R2-compatible). It is an
**optional extra layer**, not a replacement for verified snapshots:

- It shrinks the RPO window from "since last backup" to seconds.
- It is a separate binary and may not be installable on every platform
  (Termux/iSH/offline hosts) — the Python backup path keeps working without it.
- Restores from Litestream are point-in-time and must still be verified with
  `scripts/backup_runtime.py --verify` before use.

Minimal `/etc/litestream.yml` (R2 example):

```yaml
dbs:
  - path: /opt/spms/data/property_manager.db
    replicas:
      - type: s3
        bucket: spms-backups
        path: litestream/local-default
        endpoint: https://<account-id>.r2.cloudflarestorage.com
        region: auto
        access-key-id: ${LITESTREAM_ACCESS_KEY_ID}
        secret-access-key: ${LITESTREAM_SECRET_ACCESS_KEY}
```

Run `litestream replicate -config /etc/litestream.yml` as a systemd service;
restore with `litestream restore -config /etc/litestream.yml -o /tmp/restored.db`.
Combine with the nightly verified snapshots above: Litestream for RPO,
snapshots for provable integrity.

### 9.4 Hosted multi-tenant schedule (all tenants + control DB into R2)

On the control host (`PM_DATA_DIR=/var/lib/spms`, R2 credentials in the
service environment) a single command backs up every active tenant, the
control DB, and a manifest:

```bash
/opt/spms/.venv/bin/python /opt/spms/scripts/tenant_backup.py \
  --all-tenants --upload --retain 14
```

What it does:

- Reads the registry (`saas_tenants`) from the control DB; tenants whose
  status is not `active` are skipped and listed under `skipped_inactive`.
- Always backs up the control DB (it *is* the `local-default` tenant DB).
- Per tenant: `backups/<slug>/backup-<UTC timestamp>.db` (+ `.sha256`).
- Writes `backups/manifest-<ts>.json` and `manifest-latest.json` (sha256 +
  per-table row counts per snapshot) locally and, with `--upload`, to R2.
- Exits **non-zero** if any tenant fails or the manifest upload fails, while
  still recording every successful tenant in the manifest (alert on the exit
  code; inspect `failed` in the manifest).

`/etc/systemd/system/spms-tenant-backup.service`:

```ini
[Unit]
Description=SPMS hosted backup (all tenants + control DB)
After=network-online.target

[Service]
Type=oneshot
User=spms
WorkingDirectory=/opt/spms
EnvironmentFile=/etc/spms/backup.env
# backup.env: PM_DATA_DIR=/var/lib/spms
#             SPMS_STORAGE_BACKEND=r2
#             SPMS_R2_BUCKET=... SPMS_R2_ENDPOINT_URL=...
#             SPMS_R2_ACCESS_KEY_ID=... SPMS_R2_SECRET_ACCESS_KEY=...
ExecStart=/opt/spms/.venv/bin/python /opt/spms/scripts/tenant_backup.py --all-tenants --upload --retain 14
```

Use the timer from §9.2 (`OnCalendar=*-*-* 02:15:00`). Keep `/etc/spms/backup.env`
mode `600`: it holds the R2 credentials. Run a second copy at a different hour
(e.g. 14:15) if the RPO needs to be shorter than a day.

## 10) Hosted object storage (R2): layout, retention and protection

Recommended bucket layout (one bucket, e.g. `spms-backups`):

```text
backups/
  local-default/backup-<ts>.db (+ .sha256)     # control DB
  <tenant-slug>/backup-<ts>.db (+ .sha256)     # one prefix per tenant
  manifest-<ts>.json
  manifest-latest.json
exports/<tenant-slug>/...                      # artifact mirroring, when enabled
invoices/<tenant-slug>/...
```

`backups/<slug>/...` is deliberately tenant-prefixed: it is the layout matched
by backup metrics (`spms_backup_age_hours`), by `scripts/storage_lifecycle.py`
retention rules, and `storage_key_for_local_path` never adds a second
`tenants/<tid>/` prefix to paths already under `tenants/` or `backups/`.

Bucket protection (recommended for the hosted deployment):

- **Versioning: enabled** - an overwrite or delete of a good backup keeps the
  previous version recoverable.
- **Object lock: enabled** (governance or compliance mode) on the `backups/`
  prefix. Choose a lock window at or below the lifecycle expiration (e.g.
  lock 30 days, expire after 35+). Locked versions cannot be deleted before
  expiry - not by a mistaken lifecycle rule, a bad script, or a compromised
  key - and a new upload only adds a version, it never destroys the locked one.
- **Lifecycle** (`python3 scripts/storage_lifecycle.py` applies the defaults to
  R2; or configure in the R2 dashboard):
  - `backups/` → expire after `PM_BACKUP_RETENTION_DAYS` (default 30 in
    `storage_lifecycle.py`; raise it above the object-lock window),
  - abort incomplete multipart uploads after 7 days,
  - other prefixes: `exports/` 365d, `invoices/` 2555d (7 years),
    `support_reports/` 180d.
  Never set expiration shorter than the object-lock retention: locked objects
  simply stay until the lock expires (deletes fail, no data is lost).
- **Access control:** least-privilege R2 tokens - the backup timer token can
  only write/list the `backups/` prefix; restore/drill uses a separate
  read-only token. Encryption at rest is the R2 default.

Retention is two-layered: `--retain N` prunes to the N newest snapshots per
tenant (local and remote), while the bucket lifecycle is the hard floor for
anything the script misses (orphaned objects, manifest history). Keep daily
snapshots for at least the RPO window plus one full restore-drill cycle, and
monthly copies for a year if the business needs point-in-time recovery further
back (use a separate `backups/monthly/` prefix with its own lifecycle rule).

## 11) Restore drills (quarterly)

Goal: prove a backup actually restores and measure RTO - without touching live
data. The automated drill is `scripts/restore_drill.py` (unit drill:
`tests/test_restore_drill.py`; checklist: `docs/RESTORE_REHEARSAL.md`).

1. Pick a recent snapshot (or use the latest manifest):

   ```bash
   ls -t /var/lib/spms/backups/*/backup-*.db | head
   ```

2. Run the drill. It restores through the SQLite backup API into a fresh
   scratch directory, runs `PRAGMA integrity_check`/`foreign_key_check`,
   verifies tables and row counts against the manifest, and writes a JSON
   report with per-step timings:

   ```bash
   PM_DATA_DIR=/var/lib/spms /opt/spms/.venv/bin/python /opt/spms/scripts/restore_drill.py \
     --backup /var/lib/spms/backups/sunrise-camp/backup-<ts>.db \
     --manifest /var/lib/spms/backups/manifest-latest.json \
     --tenant-slug sunrise-camp \
     --scratch-dir /var/tmp/spms-drill \
     --report /var/log/spms/restore-drill-sunrise-camp.json

   # or straight from R2 (verifies the .sha256 sidecar):
   PM_DATA_DIR=/var/lib/spms /opt/spms/.venv/bin/python /opt/spms/scripts/restore_drill.py \
     --backup backups/sunrise-camp/backup-<ts>.db --from-storage \
     --scratch-dir /var/tmp/spms-drill --cleanup
   ```

   The drill **refuses** (exit 2) any scratch directory inside the live
   `DATA_DIR`; it can never overwrite a live tenant DB. Exit codes: 0 ok,
   1 drill failed (integrity/manifest), 2 refused/invalid input.

3. Review the report: `ok: true`, `integrity.integrity_check: ["ok"]`,
   `manifest.row_count_mismatches: []`, and record `rto_seconds`. A missing or
   extra table is a finding - investigate before trusting the backup set.

4. Quarterly full-platform drill: repeat for every active tenant (or at least
   the three largest plus a random sample), then do one end-to-end rehearsal:
   restore into a staging copy, start the app with `--workers 1`, run
   `python -m app_core.doctor --json` and `GET /health`, log in, and spot-check
   recent records. Log the measured numbers and any manual steps.

5. Remove the scratch copy after review (`--cleanup` removes it automatically
   on success; without it the restored copy is kept for inspection).

Expected RTO (input for the DR plan):

- Measured: `rto_seconds` from each drill report (restore + integrity +
  manifest verification on the host that will actually perform a restore).
- Target: < 30 minutes per tenant for full service restore (download +
  restore + startup migrations + smoke test), < 2 hours for the whole
  platform. Re-baseline the target from measured drills each quarter; a drill
  exceeding the target is a finding, not a pass.
