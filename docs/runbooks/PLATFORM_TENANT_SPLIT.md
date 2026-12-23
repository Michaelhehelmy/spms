# Runbook: Split the root tenant into a normal tenant + clean platform DB

Use this when a single-host install still keeps business data in the root
database (`PM_DATA_DIR/property_manager.db`), which also serves as the
platform/control database. After the split:

- `tenants/<tenant-key>/property_manager.db` is a **normal tenant** (all
  business data, exports and invoices live there);
- the root `property_manager.db` is a **clean platform database** used only by
  the platform admin (`admin.<base-domain>`, e.g. `admin.spmsos.com`): registry
  (`saas_tenants`), usage counters and the platform super password.

The platform DB and the platform admin are deliberately the same context.
The archived pre-split DB is **never deleted** by the script.

Script: `scripts/split_platform_tenant.py`
Exit codes: `0` ok, `1` failure, `2` refused (precondition not met).

## 0. Pre-checks

1. Work from the deploy checkout, as the deploy user, with the runtime data dir
   exported (adjust to your host):

   ```bash
   cd /opt/spms
   export PM_DATA_DIR=/var/lib/spms
   ```

2. Confirm the tenant key is free: canonical slug (`acacia-camp`), not
   reserved, not `local-default`, and **no existing tenant data**:

   ```bash
   python3 scripts/provision_tenant.py list
   ls -la "$PM_DATA_DIR/tenants/acacia-camp" 2>/dev/null || true
   ```

   The script refuses if `tenants/<slug>/property_manager.db` already contains
   rows.

3. Check free disk space for: a verified backup, the archived root DB and the
   tenant copy (each roughly the size of the root DB) plus `exports/`/
   `invoices/` copies:

   ```bash
   df -h "$PM_DATA_DIR"
   du -sh "$PM_DATA_DIR/property_manager.db" "$PM_DATA_DIR/exports" "$PM_DATA_DIR/invoices"
   ```

4. If you want custom hostnames (`--hostnames`), make sure no other tenant row
   already claims them (the script refuses with exit 2 if one does). Clear them
   from the old owner first (admin UI or SQL on the platform DB), and never pass
   `<slug>.<base-domain>` - that host is routed automatically.

5. **Stop the app.** The script refuses when the DB is locked, but that check is
   not a substitute for a maintenance window:

   ```bash
   sudo systemctl stop spms-web
   sudo systemctl status spms-web --no-pager   # expect inactive
   ```

6. Optional but recommended: copy `exports/` and `invoices/` somewhere else as
   well - the script only copies them, it never moves or deletes them.

## 1. Dry-run (default, no changes)

```bash
python3 scripts/split_platform_tenant.py \
  --tenant-key acacia-camp \
  --name "Acacia Camp" \
  --plan starter \
  --hostnames booking.acaciacamp.com
```

Without `--confirm` this only plans. Read the JSON on stdout
(`mode: "dry-run"`, `planned_actions`, `planned.backup`,
`planned.pre_split_archive`) and the human summary on stderr. Nothing is
created, no backup is taken.

If you want the audit log in the new platform DB, add `--keep-audit`
(default: it stays in the archived DB).

## 2. Execute

Keep the app stopped. Re-run the same command with `--confirm`:

```bash
python3 scripts/split_platform_tenant.py \
  --tenant-key acacia-camp \
  --name "Acacia Camp" \
  --plan starter \
  --hostnames booking.acaciacamp.com \
  --confirm
```

Password handling:

- `--platform-password '...'` sets the platform super password yourself (it is
  never echoed).
- Omit it and the script generates a strong password, prints it **once** in the
  JSON report under `platform_password_generated`, and never again. Store it in
  the password manager immediately.

What happens, in order:

1. Verified backup of the root DB
   (`property_manager.pre-split-backup-<ts>.db` + `.sha256`/`.meta.json`).
2. SQLite backup API copy of the root DB to
   `tenants/<slug>/property_manager.db`, verified with
   `PRAGMA integrity_check` and per-table row counts; `exports/`/`invoices/`
   are **copied** into the tenant dirs.
3. WAL checkpoint, then the root DB is atomically moved to
   `property_manager.pre-split-<ts>.db` (never deleted).
4. A fresh platform DB is created and migrated through the normal
   `app_core.db.migrate` path. Platform tables (`saas_tenants`,
   `saas_usage_counters`, and `audit_log` only with `--keep-audit`) are copied
   from the archive with matching column lists.
5. The platform super password is set, platform branding is reset
   (`SPMS Admin` / branding configured, no setup-wizard path), and the tenant
   is registered with `tenant.provision_tenant_data(...)` (idempotent migrate
   of the existing tenant DB + registry row).
6. Final verification: registry row exists, tenant business row counts match
   the source, new platform DB has no business rows.

## 3. Verify

1. Exit code was `0` and the JSON report says `"ok": true`,
   `"tenant_row_counts_match": true`, `"platform_password_verified": true`.
   Keep the report - it contains the paths, backup, archive, per-table row
   counts and the rollback hint.

2. Registry and tenant presence:

   ```bash
   python3 scripts/provision_tenant.py list
   sqlite3 "$PM_DATA_DIR/property_manager.db" \
     "select tenant_key, status, plan_name from saas_tenants order by id;"
   sqlite3 "$PM_DATA_DIR/tenants/acacia-camp/property_manager.db" \
     "select count(*) from guests; select count(*) from reservations; select count(*) from payments;"
   ```

3. The platform DB must be clean (guests/reservations/payments = 0) and have
   the registry row:

   ```bash
   sqlite3 "$PM_DATA_DIR/property_manager.db" \
     "select count(*) from guests; select count(*) from reservations; select count(*) from payments;"
   ```

4. The archive and backup still exist (do not delete them):

   ```bash
   ls -la "$PM_DATA_DIR"/property_manager.pre-split-*.db
   ```

5. Restart and smoke-test:

   ```bash
   sudo systemctl start spms-web
   ```

   - `admin.spmsos.com` (platform admin): unlock with the platform password.
   - `https://acacia-camp.spmsos.com` (or the custom hostname): the property's
     data is visible, exports/invoices are served from the tenant dirs.
   - Keep `spms-web` running against the *new* root DB only as the platform
     instance; the tenant should run from its own instance/container (see
     `docs/runbooks/TENANT_LIFECYCLE.md`).

## 4. Rollback

Everything needed is kept: the pre-split archive, the verified backup and the
tenant copy. Rollback is manual and offline.

1. Stop the app:

   ```bash
   sudo systemctl stop spms-web
   ```

2. Move the archive back (and its sidecars, if any were moved):

   ```bash
   cd "$PM_DATA_DIR"
   mv property_manager.db property_manager.failed-split.db      # keep the new one
   mv property_manager.pre-split-<ts>.db property_manager.db
   # only if they exist:
   mv property_manager.pre-split-<ts>.db-wal property_manager.db-wal 2>/dev/null || true
   mv property_manager.pre-split-<ts>.db-shm property_manager.db-shm 2>/dev/null || true
   ```

3. Keep `tenants/<slug>/` untouched until the platform DB is verified. Delete
   it only after you deliberately abandon the split.

4. Restart and verify the original data is back:

   ```bash
   sqlite3 property_manager.db "select count(*) from guests;"
   sudo systemctl start spms-web
   ```

If the archive is somehow unusable, restore the verified backup
(`property_manager.pre-split-backup-<ts>.db`) with the normal backup/restore
procedure (`docs/runbooks/TENANT_LIFECYCLE.md`, `docs/BACKUP_RESTORE.md`).

## Notes

- The script never deletes the archived pre-split DB or the tenant DB.
- `exports/` and `invoices/` are copied, never moved; the originals stay in
  `$PM_DATA_DIR` for the platform instance. Review/retire them after the
  tenant has been running for a while.
- `audit_log` stays in the archive by default. Pass `--keep-audit` if the
  platform admin needs the historical audit trail.
- The tenant copy keeps the old platform registry tables and the old super
  password hash; that is expected for a full DB copy. Treat the tenant DB as
  containing the old secrets: rotate the tenant's admin password after the
  split if needed.
- Re-running after a successful split is refused because the tenant DB already
  has data. Roll back first if you need to retry.
