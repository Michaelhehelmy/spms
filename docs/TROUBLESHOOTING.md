# Troubleshooting Guide

Practical diagnostics for common installation, runtime, web, update, backup, and data issues. Start with **doctor/health checks** before making destructive changes.

## 1) First-response diagnostics (safe/read-oriented)

```bash
# App/DB/integrity/backup/update hints (read-oriented; --backup creates a safe copy)
PYTHONPATH=src python -m app_core.doctor --json
PYTHONPATH=src python -m app_core.doctor --check-updates
python3 scripts/backup_runtime.py --doctor --json

# Web liveness/readiness (if server running)
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz

# Git/install state (if git-based)
git -C <install-dir> status --porcelain --branch
git -C <install-dir> rev-parse --short HEAD
```

Collect: OS/platform, install method, command used, full error output, whether Web UI/web, bind host/port, and `PM_DATA_DIR` if customized.

## 2) Install & environment issues

### Python/venv/pip problems
- **`python3 -m venv` fails or missing:** install venv package for distro (e.g. Debian/Ubuntu `python3-venv`), or re-run setup scripts.
- **Wrong Python version:** requires **Python 3.10+**. Ensure venv uses correct interpreter (`python3 --version`).
- **Permission errors installing packages:** use project `.venv`; avoid system-wide installs unless intentional.
- **Windows PATH / Store alias issues:** disable App Execution Aliases for `python.exe`/`python3.exe` if they shadow real Python; reopen shell; re-run installer/setup. Use `py -3` where available.

### Web dependency build failures
- **Symptoms:** `pip install -r requirements.txt` fails (common on constrained envs like iSH or missing compilers/rust for some deps, e.g. pydantic-core/uvicorn extras).
- **Mitigations:** use **Web UI mode** (`run on a supported host or install required web dependencies`), install system build deps if supported, or run web on a more capable host and access via browser.
- **Check installed deps:** `python -c "import fastapi, uvicorn, jinja2; import multipart"`.

### Git/bootstrap issues
- **`git` missing or clone fails:** install git/CA certificates and check network/proxy/firewall; bootstrap scripts attempt install on supported platforms.
- **SSL/cert issues on minimal images:** install/update CA certificates package.

## 3) Web UI issues

- **Web UI fails to start:** ensure runtime deps installed (`requirements.txt`), run from install root, and `PYTHONPATH` includes `src` when running directly (launcher/main handle typical cases).
- **Terminal rendering/input issues (constrained terminals/iSH):** prefer Web UI mode there; resize terminal, use compatible font/encoding, or run via SSH from a fuller terminal.

## 4) Web server issues

### Server won't start
- **Port in use:** change `PORT`/`--port` or stop conflicting process.
- **`uvicorn`/module import errors:** install web deps, activate correct venv, set `PYTHONPATH=src:<repo>` if needed.
- **Invalid host/port:** use valid bind address and port range (1-65535).
- **Missing/weak secret in non-local use:** set strong `PM_WEB_SECRET_KEY` for non-local/shared deployments (required for non-loopback unless explicit local/dev insecure override).

### Cannot access from browser/other devices
- **Local only works:** `127.0.0.1` is loopback-only; bind `0.0.0.0` for LAN (trusted networks only) and use host LAN IP.
- **Firewall/NAT:** allow inbound port on host firewall/router as appropriate.
- **Reverse proxy/HTTPS:** for LAN/remote access use HTTPS reverse proxy or private network (VPN/Tailscale/SSH tunnel). Verify proxy target `127.0.0.1:8000`, forwarded headers, TLS certs, and health endpoints.
- **HTTPS/session issues behind proxy:** ensure correct scheme/forwarding and access via HTTPS in production contexts.

### Web behavior/auth issues
- **403/CSRF/unlock related failures:** state-changing actions require CSRF (centrally enforced in server middleware); sensitive/admin actions require super-password unlock. Ensure forms/clients include required tokens/proofs and session is unlocked where required. See `docs/web_authz_matrix.md` and `docs/SECURITY.md`.
- **Session/secret issues:** set stable strong `PM_WEB_SECRET_KEY` for shared deployments (changing it invalidates signed sessions/cookies).
- **`--workers` misconfiguration:** must be **`--workers 1`** for SQLite; multiple workers can cause locking/corruption/data issues.
- **Health probe interpretation:** `GET /health` and `/healthz` report liveness/basic health (with readiness summary); `GET /readyz` reports runtime readiness (including data-dir writability). Probe failures/degraded state warrant checking logs, data-dir permissions, and config.

## 5) Data, permissions, and integrity

- **DB locked / write errors:** ensure single writer/process pattern, **`--workers 1`** for web, no concurrent external writers, and storage not read-only.
- **Permission denied on DB/exports/invoices/data dir:** fix ownership/permissions for service user; verify `PM_DATA_DIR` path exists and is writable.
- **Data appears missing after move/update:** check `PM_DATA_DIR` vs default/legacy locations; updates preserve runtime data but running against wrong data dir can look like data loss.
- **Integrity warnings/failures:** run `python -m app_core.doctor --json` and in-app integrity checks. **Take/verify a backup before repair attempts.** Restore from verified backup if corruption is confirmed.

## 6) Updates

- **"Update now" not shown:** open **Settings → Updates & Health → App updates**, click **Check for updates** first — apply appears only when an update is available. Ensure network/GitHub access and a git install.
- **No automatic check when online:** auto-check is not enabled by default; checks are manual (UI/doctor) unless you add in-app periodic/startup checks or schedule external checks.
- **In-app apply blocked (local changes):** `git status` and commit/stash/discard local source changes, then retry.
- **Non-fast-forward/diverged history:** resolve manually (`git fetch`, review divergence, merge/rebase/reset as appropriate for your controlled workflow) then `git pull --ff-only` if applicable.
- **Update applied but behavior unchanged:** restart app/server; verify running commit/version and that correct install/venv is launched.
- **Windows installer/update fails with git reset/checkout/pull errors (e.g. `Reset branch 'main'` followed by failure):** usually caused by a dirty/conflicted checkout, diverged/non-ff state, stale `.git/index.lock`, or stuck git operations. **Built-in recovery:** rerun with `-Repair` / `$env:REPAIR='1'` (or `$env:FORCE_RESET='1'`) to auto-abort stuck ops, remove stale lock, fetch, and reset local source to `origin/main` (discards local source changes/untracked files inside repo; runtime data in external `PM_DATA_DIR` is not removed by git). Examples: `$env:REPAIR='1'; irm https://raw.githubusercontent.com/Michaelhehelmy/spms/main/scripts/install_windows.ps1 | iex` or `powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1 -Action setup -Repair`. Manual fix if needed: `git status --porcelain --branch`; commit/stash/discard local changes, resolve locks/stuck states, then `git fetch --all --tags --prune && git checkout -B main origin/main && git reset --hard origin/main && git clean -fd`; re-run setup. If corrupted, back up runtime data (`PM_DATA_DIR`/DB/exports/invoices), reclone/reinstall, and restore data.
- **Dependency/import errors after update:** re-run setup/dependency install for the environment; compare with `requirements.txt`/`requirements-dev.txt`/`pyproject.toml` (Windows: `scripts\setup_windows.ps1 -Action setup`; Unix/Termux: `ACTION=setup sh scripts/setup.sh`).
- **Termux web update issues:** if web deps fail to build (e.g. `pydantic-core`/Rust), use Web UI-only (`run on a supported host or install required web dependencies`) or update on a fuller host; always run web with `--workers 1`.
- **Rollback needed:** stop app, restore known-good code and matching deps; if schema/data incompatible, restore verified pre-update backup (see `docs/UPDATES.md`, `docs/BACKUP_RESTORE.md`).

## 7) Backups & restore

- **Backup creation fails:** check free disk space, permissions on destination/data dir, and DB accessibility (stop writers if needed for consistent operational practice).
- **Verify fails:** do not restore from that file; inspect storage/media and create a fresh verified backup.
- **Restore issues:** restore must be **manual/offline** (app stopped), files placed in correct `PM_DATA_DIR`, permissions fixed, app restarted, and integrity rechecked. Keep pre-restore safety copies.

## 7b) Tenant host errors: "no such table" (stale tenant DB)

Symptom: a page on one tenant host (e.g. `/settings?tab=rooms`) fails with
`OperationalError: no such table: room_types` while other pages work.
Cause: that tenant's DB file (`<PM_DATA_DIR>/tenants/<slug>/property_manager.db`)
predates a schema upgrade and was never migrated. Tenant DBs are created
at the current schema on provisioning, and stale ones now self-heal:

- **Automatic:** on the first request to the tenant host after an upgrade
  (lazy check in middleware), at startup (hosted mode), and the doctor's
  schema section reports the *request tenant's* DB (`db.path`,
  `db.tenant_id`, `user_version` vs expected, missing tables) — not the
  control DB.
- **Manual backfill:** `PYTHONPATH=src python3 -m app_core.doctor --migrate-tenants`
  migrates every tenant DB and prints per-tenant results (snapshot first).
- **Inspect:** `sqlite3 <PM_DATA_DIR>/tenants/<slug>/property_manager.db
  "PRAGMA user_version; SELECT name FROM sqlite_master WHERE type='table';"`
  or `PYTHONPATH=src python3 -m app_core.doctor --all-tenants` (read-only
  per-tenant `user_version` + quick_check listing).
- **Health endpoints vs doctor:** `/healthz`/`/readyz` are app-liveness
  only (control DB initialized, data dirs writable) — they do **not**
  probe tenant DBs, so a green `/healthz` never proves a tenant is
  healthy. Per-tenant truth comes from the doctor: `--all-tenants` to
  inspect (read-only), `--migrate-tenants` to backfill (writes, with
  snapshots), or the in-app support report (now tenant-aware).
- Never fix by copying tables from the control DB or deleting the tenant
  DB; run the migration pass above.
- Pre-migration snapshots land in `<PM_DATA_DIR>/pre-migration/` (one per
  DB upgrade). They are not auto-pruned; delete older ones per your
  retention policy. A failed migration leaves the DB at its previous
  version (per-step rollback) — fix the cause (usually disk/snapshot
  failure) and re-run; the next request retries automatically.

## 8) Performance and operational issues (basic)

- **Slow responses on low-resource devices:** prefer Web UI; reduce concurrent load; keep web single-worker as required; ensure adequate storage I/O.
- **Disk growth:** monitor DB/exports/invoices/backups; apply retention/archival policies operationally (with verified backups before deletions).
- **Service not auto-starting:** verify service manager config, env vars (`PYTHONPATH`, `PM_WEB_SECRET_KEY`, `PM_DATA_DIR`), working directory, executable path, and logs.

## 9) Escalation checklist (before making risky changes)

- [ ] Capture doctor/health output and relevant logs/errors.
- [ ] Create and verify a fresh backup.
- [ ] Avoid deleting or overwriting DB/data files until root cause is understood.
- [ ] Test fixes in a copy/staging environment when possible.
- [ ] For suspected corruption, security incident, or failed restore: follow `docs/BACKUP_RESTORE.md` and `docs/SECURITY.md` incident guidance.
