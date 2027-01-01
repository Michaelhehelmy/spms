# Deployment Guide (Local, LAN, Remote)

This guide covers practical deployment for the **Web UI** (FastAPI/HTMX) with the shared `app_core` backend and SQLite datastore.

## 1) Deployment model and constraints

- **Shared backend:** `src/app_core/` is the source of business logic/data access.
- **SQLite:** local-first, single-file database in the configured data directory.
- **Web server constraint:** always run with **`--workers 1`**. Do **not** increase workers (SQLite/shared state).
- **Runtime data:** DB, exports, invoices, and configured data dir (`PM_DATA_DIR` or defaults/legacy locations) are preserved across source/app updates. Migrations run on startup (additive where applicable).
- **Entry points:** `python launcher.py --web`, `python main.py`, or `python -m uvicorn ui.web.server:app --host <HOST> --port <PORT> --workers 1`.

## 2) Choose a topology

| Topology | Use when | Bind/transport | Notes |
|---|---|---|---|
| **Local workstation/server** | Single operator on same machine | Web on `127.0.0.1` | Lowest exposure; easiest ops |
| **LAN (trusted network)** | Phones/tablets/desktops on same network | Web on `0.0.0.0:<PORT>` | Set `PM_WEB_SECRET_KEY`; restrict firewall to trusted subnets; prefer HTTPS reverse proxy if possible |
| **Remote (internet)** | Off-site access | Web on `127.0.0.1` behind **HTTPS** reverse proxy / VPN / Tailscale | Never expose plain HTTP publicly; enforce strong secrets and access controls |
| **Constrained devices (e.g. iSH)** | Limited toolchain/resources | Web on a supported host (recommended) or local if web deps/toolchain work | Web dependency builds may be impractical on-device |

## 3) Prerequisites

- Python **3.10+** (3.11+ recommended), `pip`, `venv`
- Git (for clone/update workflows)
- SQLite bundled with Python
- Build tools may be needed if wheels unavailable (platform/arch dependent)
- Runtime deps: `requirements.txt` (FastAPI, Uvicorn, Jinja2, python-multipart, itsdangerous; web-only app)

## 4) Install / bootstrap (automated) and update (automated/manual)

### 4.1 One-line bootstrap (recommended)
Use the OS-appropriate one-liner from `README.md` (Unix `scripts/install.sh`, Windows `scripts/install_windows.ps1`/`.cmd`). Intended for first install and re-runs:
- **Automated:** prerequisite bootstrap where supported (package manager/winget as available), clone or fast-forward update, venv + dependency refresh, runtime-data preservation, and launch/run per mode.
- **Pinned/reproducible installs:** pass `GIT_REF=<tag|commit|branch>` (or `TAG`/`COMMIT`; Windows: `-GitRef` / `$env:GIT_REF`) and, for reproducible installer behavior, fetch the bootstrap script from the same raw ref (e.g. `.../raw/<tag-or-commit>/scripts/install.sh` or `install_windows.ps1`).
- **Dependency/install robustness:** if web deps fail to build/install on constrained environments (e.g. `pydantic-core`/Rust wheel issues on iSH/Termux/limited toolchains), install required build deps/toolchain or run the Web UI on a supported host.
- **Operational:** provide correct env vars (`PM_WEB_SECRET_KEY`, `PM_DATA_DIR`, `HOST`, `PORT`, network/firewall/TLS decisions). Keep web on `--workers 1` and use HTTPS reverse proxy/VPN for shared/non-local access. Runtime data (DB/exports/invoices/`PM_DATA_DIR`) is preserved.

### 4.2 Setup scripts (from checkout)
- **Unix-like:** `sh scripts/setup.sh` (compatibility wrapper: `scripts/setup_ish_alpine.sh`)
  - `MODE=web` (legacy values map to web), `ACTION=auto|setup|run|deploy`, `SKIP_WEB=auto|0|1`
  - Examples:
    - `MODE=web ACTION=deploy sh scripts/setup.sh`
    - `MODE=web HOST=127.0.0.1 PORT=8000 ACTION=deploy sh scripts/setup.sh`
    - `MODE=web HOST=0.0.0.0 PORT=8000 ACTION=deploy sh scripts/setup.sh` (LAN; set secret)
- **Windows:** `scripts/install_windows.ps1` or `scripts/setup_windows.ps1` / `.cmd`
  - `-Action setup|run|deploy`, `-Mode web` (legacy values map to web), `-BindHost`, `-Port`, `-SkipWeb`, `-InstallDev`, `-RunTests`
  - Example: `powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Action deploy -Mode web -BindHost 127.0.0.1 -Port 8000`

### 4.3 Manual run
```bash
# Web UI (ALWAYS --workers 1)
export PM_WEB_SECRET_KEY='replace-with-strong-random-secret'
python3 launcher.py --web --host 127.0.0.1 --port 8000
# or
python3 main.py --host 127.0.0.1 --port 8000
# or
PYTHONPATH=src python3 -m uvicorn ui.web.server:app --host 127.0.0.1 --port 8000 --workers 1
```

Helper: `scripts/update_and_run_web.sh` (git fast-forward if repo, activates venv, sets `PYTHONPATH`, applies secret guidance, runs uvicorn `--workers 1`).

## 5) Web deployment details

### 5.1 Required/strongly recommended settings
- **`--workers 1`** (mandatory for SQLite/shared state; never increase workers).
- **`PM_WEB_SECRET_KEY`**: strong random secret for any non-local/shared use (sessions/signing; required for non-loopback deployment unless an explicit local/dev insecure override is set). Never reuse weak defaults.
- **`PM_DATA_DIR`** (optional): explicit data directory for DB/exports/invoices isolation and backup targeting.
- **`HOST`/`PORT`**: choose bind interface and port deliberately.
- **Data directory & permissions:** ensure the service user can read/write the configured/default data directory and runtime locations (single writer). Readiness checks include data-dir writability.

### 5.2 Health checks / probes
- `GET /health` / `GET /healthz`: liveness/basic health endpoints returning health/readiness summary (status may be degraded if readiness checks fail).
- `GET /readyz`: readiness endpoint with runtime checks (including data-dir writability and related checks) for service/proxy/monitor readiness gating.
Use for liveness/readiness in process managers, reverse proxies, or external monitors. Keep web on `--workers 1`.

### 5.3 Reverse proxy + HTTPS (recommended for LAN/remote)

Run the app bound to localhost and terminate TLS at a reverse proxy.

**Caddy (example, automatic TLS for a real domain):**
```caddyfile
pm.example.com {
    encode gzip zstd
    reverse_proxy 127.0.0.1:8000
}
```

**Nginx (example):**
```nginx
server {
    listen 443 ssl http2;
    server_name pm.example.com;

    ssl_certificate     /etc/letsencrypt/live/pm.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/pm.example.com/privkey.pem;

    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_redirect off;
    }

    location = /healthz { proxy_pass http://127.0.0.1:8000/healthz; }
    location = /readyz { proxy_pass http://127.0.0.1:8000/readyz; }
}
```

**Traefik:** route HTTPS entrypoint/router to service `http://127.0.0.1:8000` with TLS cert resolver; keep app private on localhost.

**Operational notes:** restrict proxy/admin ports, keep app on loopback when proxied, enable HSTS/modern TLS at proxy, and monitor cert renewal.

## 6) Process supervision / autostart

### 6.1 systemd (Linux, example)

`/etc/systemd/system/spms-web.service`:
```ini
[Unit]
Description=SPMS Web UI
After=network.target

[Service]
Type=simple
User=pmapp
Group=pmapp
WorkingDirectory=/opt/spms
Environment=PYTHONPATH=/opt/spms/src:/opt/spms
Environment=PM_WEB_SECRET_KEY=replace-with-strong-random-secret
Environment=PM_DATA_DIR=/var/lib/property-manager
ExecStart=/opt/spms/.venv/bin/python -m uvicorn ui.web.server:app --host 127.0.0.1 --port 8000 --workers 1
Restart=on-failure
RestartSec=5
# Optional hardening examples (validate paths/perms first):
# NoNewPrivileges=true
# PrivateTmp=true

[Install]
WantedBy=multi-user.target
```
Commands: `systemctl daemon-reload && systemctl enable --now property-manager-web && systemctl status property-manager-web`.

### 6.2 Windows (NSSM / Task Scheduler)
- Run venv Python with args: `-m uvicorn ui.web.server:app --host 127.0.0.1 --port 8000 --workers 1`
- Set working directory to install root and env vars (`PYTHONPATH`, `PM_WEB_SECRET_KEY`, `PM_DATA_DIR`) in the service/task configuration.
- Configure restart-on-failure and log capture per tool.

### 6.3 macOS (launchd) / generic supervisor
- Use `launchd`, `supervisord`, or equivalent to run the same uvicorn command with `--workers 1`, correct working directory, env vars, and restart policy.

## 7) Containers / Docker (guidance)

No official image is bundled. Minimal example:
```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir -r requirements.txt
ENV PYTHONPATH=/app/src:/app \
    PM_WEB_SECRET_KEY=change-me \
    PM_DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "ui.web.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
```
Run: `docker run -d --restart unless-stopped -p 127.0.0.1:8000:8000 -v pmdata:/data -e PM_WEB_SECRET_KEY=... property-manager`
- Keep **`--workers 1`**.
- Mount a persistent volume for `PM_DATA_DIR` (DB/exports/invoices) and back it up.
- Prefer publishing on localhost and fronting with a TLS reverse proxy.

## 8) LAN / client access notes

- `127.0.0.1`: local machine only.
- `0.0.0.0`: all interfaces; open firewall deliberately for trusted clients only.
- Mobile browsers can "Add to Home Screen" against the web URL (use HTTPS/VPN for non-local networks where possible).
- For remote administration, prefer SSH/VPN to the host and access the Web UI over a secure channel.

## 9) App icon and launch shortcuts (platform guidance)

This is a Python web app, so icons/shortcuts are provided by the OS/browser or added as assets; no bundled native installer icon package is included by default.

- **Web UI (browser tab / installable shortcut):** for "Add to Home Screen" / install prompt, add icons (e.g. 192/512 PNG, favicon) under `ui/web/static/` and a `manifest.webmanifest` (name, `start_url` `/`, `display` `standalone`, icons), then link `<link rel="manifest" ...>` and favicon/theme meta in `ui/web/templates/base.html`. Serve over **HTTPS** for best installability on non-localhost.
- **Windows:** create a shortcut (`.lnk`) to the install venv Python/launcher (e.g. `.venv\Scripts\python.exe launcher.py --web`) with **Start in** set to the install root and a custom `.ico`. Pin to Start/Taskbar or place in Startup; Task Scheduler/NSSM can auto-start services (keep web `--workers 1`, set `PM_WEB_SECRET_KEY`).
- **Linux:** create a `.desktop` entry in `~/.local/share/applications/` with `Exec`, `Path`/working dir, and `Icon` (PNG/SVG path or theme name). Use `Terminal=false` for web launch wrappers (or `Terminal=true` only if you want a visible console).
- **Android (Termux):** use browser **Add to Home screen** for the web UI (recommended icon experience), or Termux:Widget/home-screen script shortcuts to launch venv commands. Termux:Boot/cron can automate starts/checks with safeguards.
- **iOS/iPadOS:** host the Web UI on a reachable server and use Safari **Share → Add to Home Screen** (provide web manifest/apple-touch-icon if desired).

## 10) Post-deploy verification (automated checks available)

- Web responds: `curl -fsS http://127.0.0.1:8000/health`, `/healthz`, and `/readyz`
- Doctor/integrity: `PYTHONPATH=src python -m app_core.doctor --json`
- Backup sanity: `python3 scripts/backup_runtime.py --backup` (safe, non-destructive) and verify result
- Confirm `PM_WEB_SECRET_KEY` set, `--workers 1`, correct `PM_DATA_DIR`, and TLS/proxy behavior if applicable

## 11) What is automated vs operational/manual

- **Automated/tooling:** bootstrap/setup scripts, dependency install, git fast-forward updates (when clean), in-app update check/apply (ff-only), DB migrations on startup, health probes, doctor checks, backup/verify helpers.
- **Operational/manual:** choosing topology and TLS/proxy/VPN, DNS/domain/cert lifecycle (except ACME automation at proxy if configured), firewall/network segmentation, secret generation/rotation/storage, service account/permissions hardening, monitoring/alerting/SIEM, backup scheduling/offsite retention, restore execution and validation, capacity/DR planning, go-live/pilot sign-off.

## 12) Hosted multi-tenant hosting (Cloudflare)

Domain model: `spmsos.com` (apex) is the marketing + registration site;
each tenant gets `<tenant>.spmsos.com` (public) and
`<tenant>.spmsos.com/spms` (app). When a tenant's custom domain is
**verified** (both `custom-domain.com` and `spms.custom-domain.com`
active in Cloudflare for SaaS), the slug host 301-redirects to the
custom domain; until both verify, the slug host serves normally.

Operator configuration required (cannot be done from the app):

- **Apex registration route:** add a Cloudflare route (Workers route or
  Page Rule / Origin Rule) sending `spmsos.com/register*` — and the
  auth-flow paths `/verify-email*`, `/forgot-password*`,
  `/reset-password*` — to the FastAPI origin, bypassing the static
  Workers marketing site for those paths. The Workers site links
  "Register your business" to `https://spmsos.com/register`. Do **not**
  put Cloudflare Access in front of these paths (public signup must be
  anonymous-reachable; the app also exempts them from its Access guard).
  Enable registrations with `SPMS_TENANT_REGISTRATION_ENABLED=1`.
- **Tenant slug hosts:** wildcard DNS/route `<tenant>.spmsos.com` (and
  fallthrough origin) to the FastAPI origin with host routing enabled
  (`SPMS_TENANT_HOST_ROUTING=1`).
- **CF for SaaS custom hostnames:** per tenant, register **both**
  hostnames — `custom-domain.com` (public) and
  `spms.custom-domain.com` (app) — as custom hostnames on the SaaS zone.
  The app creates both when a tenant registers a domain in
  Settings → Domains and marks each verified only when Cloudflare
  reports it active. The 301 canonical redirect fires only when both
  are verified.
- **Tenant DNS instructions to show customers:** `CNAME custom-domain.com
  → <tenant>.spmsos.com` (via your SaaS fallback origin), plus the
  verification TXT records Cloudflare returns, and
  `CNAME spms.custom-domain.com → <tenant>.spmsos.com`.
- **Admin host:** `admin.spmsos.com` → FastAPI origin, protected by
  Cloudflare Access at the edge (plus the app's own unlock gate).
- **Custom-domain apex serving:** any registered custom domain (verified
  or still pending) serves the tenant's public storefront at `/` when the
  public page is enabled; app paths on the apex are rejected (the app
  lives on `spms.<custom-domain>`). Verification only gates the slug-host
  301 redirect and canonical preference.

### 12.1 Same-account auto-provisioning

When a tenant adds a domain that is a zone in the **same Cloudflare
account as the platform**, the app provisions everything automatically —
no tenant DNS work: DNS records (`CNAME @` + `CNAME spms` to the SaaS
fallback origin, A-record fallback), both custom hostnames, and
certificate polling (`verified_at` is stamped when Cloudflare reports
both hostnames active; the Settings → Domains page polls on load, and
**Trigger verification** polls on demand). Domains on other accounts
follow the manual flow (custom hostnames registered, tenant shown the
DNS records to add, same polling).

Required environment (only for custom-domain provisioning):

- `CF_API_TOKEN` — platform token with `Zone.DNS:Edit` on zones in the
  account and `SSL and Certificates:Edit` on the platform (SaaS) zone.
  (`CLOUDFLARE_API_TOKEN` / `SPMS_CF_API_TOKEN` also accepted.)
- `CF_ACCOUNT_ID` — platform Cloudflare account ID used for the
  same-account comparison (`GET /zones?name=<domain>`).
- `CF_PLATFORM_ZONE_ID` — the `spmsos.com` zone ID hosting the
  custom-hostnames API (`CLOUDFLARE_ZONE_ID` / `CF_ZONE_ID` also accepted).
- `CF_SAAS_FALLBACK_ORIGIN` — SaaS fallback origin hostname that tenant
  DNS records point at (e.g. `spms-origin.spmsos.com`).

Enable CF for SaaS on the platform zone first (custom hostnames +
fallback origin), then set the variables above. If
`CF_SAAS_FALLBACK_ORIGIN` is unset or auto-DNS fails, registration falls
back to the manual flow and the tenant sees DNS instructions.
