# SPMS on Oracle Cloud (Canada Toronto) + Cloudflare frontend/edge

> Setup guide captured from a working session. **Nothing here has been executed
> against your Oracle Cloud or Cloudflare accounts; verify every step.**
> No secrets are included. Public app repo: <https://github.com/Michaelhehelmy/spms>.

## Your environment (as stated)

- `oracle.key` = **SSH private key** for the VM (not an OCI API key; Oracle Cloud
  Shell does **not** need it). `chmod 600 ~/oracle.key`. **Never** print it
  (`cat`/`echo`), never commit it, never paste it. Only the matching **public**
  key goes on the instance / GitHub.
- **VM** (Oracle Compute), region **Canada (Toronto) = `ca-toronto-1`**.
- **Oracle Linux** assumed; default SSH user **`opc`** (`ubuntu` if Ubuntu image).
- **spms is public**: `https://github.com/Michaelhehelmy/spms.git`, branch
  `main`. No GitHub auth needed to *clone*; pushing needs your own auth.
- **Frontend on Cloudflare**: SPMS already ships Cloudflare support (see Part B).
- App repo on disk here: `~/property-manager-tui` (origin `git@github.com:Michaelhehelmy/spms.git`).

## What SPMS is (from the repo, verified)

- **SPMS (Super Property Management System, `spms`)**, **Python >= 3.10**
  (3.10–3.13 supported; containers use 3.12/3.13). **FastAPI + HTMX, full-stack**
  (serves its own app frontend from `ui/web/templates`), **SQLite-safe,
  `--workers 1`**. `PYTHONPATH=src`. ASGI app **`ui.web.server:app`**.
- Deps (`requirements.txt`): `fastapi>=0.110`, `uvicorn[standard]>=0.27`,
  `jinja2>=3.1`, `python-multipart>=0.9`, `itsdangerous>=2.1`. Optional extras
  (`boto3`, `PyJWT`, `psycopg`, …) not in base.
- **Runtime env:** `PM_WEB_SECRET_KEY` (strong random; **required** for
  non-local/shared; `docker compose` refuses without it), `PM_DATA_DIR`
  (persistent DB/exports/invoices; single process), `PM_WEB_COOKIE_SECURE=1`
  behind HTTPS, `HOST`, `PORT=8000`, `TZ`, `PM_WEB_UNLOCK_RATE_LIMIT`, …
- **Cloud/SaaS env (additive, `.env.cloud.example` / `docs/CLOUD_DEPLOYMENT_SCAFFOLD.md`):**
  `SPMS_MODE=local|demo|cloud` (`cloud` needs real provider creds for real
  integrations), `SPMS_STORAGE_BACKEND=local|r2`, `SPMS_POSTGRES_URL`,
  `SPMS_R2_*`, **Cloudflare:** `SPMS_TRUST_PROXY_HEADERS`,
  `SPMS_TRUSTED_PROXY_CIDRS`, `SPMS_TURNSTILE_*`, `SPMS_CF_ACCESS_*`, `SPMS_R2_*`.
- **Health:** `GET /health`, `/healthz`, `/readyz`, `/api/saas/status`;
  `python3 -m app_core.doctor [--json]`. **Backups:** `scripts/backup_runtime.py`
  (`--backup`, `--verify`, `--restore-precheck`; restore manual/offline).
- **No CORS middleware** in SPMS (`CORSMiddleware` not used). Keep Cloudflare
  frontend + `/api/*` **same-origin**; verify before splitting origins.
- **Nothing Oracle-specific inside SPMS.** SPMS is cloud-agnostic; Oracle Cloud
  is infrastructure. `oracle.key` is **not** consumed by SPMS.
- **Deploy artifacts in repo:** `scripts/install.sh`, `scripts/setup.sh`,
  `scripts/update_and_run_web.sh`, `deploy/property-manager-web.service.example`
  (systemd), `deploy/Caddyfile*`, `deploy/nginx.conf.example`, `Dockerfile`,
  `deploy/Dockerfile`, `docker-compose.yml`, `deploy/docker-compose.cloud.yml`
  (+ `edge` Caddy profile), `deploy/helm/spms`, `deploy/cloudflare/*`,
  `wrangler.toml`, `website/`, `.github/workflows/cloudflare-deploy.yml`,
  `.github/workflows/cloudflare-smoke.yml`, `scripts/cloudflare_smoke_check.py`.

## Oracle Cloud Shell facts (verified against Oracle docs)

- **Where:** Console → **Developer tools / Cloud Shell** (`>_`); persistent
  frame; **Oracle Linux 8**, Bash; **region `ca-toronto-1`** in your case.
- **Auth:** **pre-authenticated OCI CLI**; no key setup; `oracle.key` not used.
  `OCI_CLI_AUTH=instance_obo_user`, `OCI_CLI_CONFIG_FILE=/etc/oci/config`,
  `OCI_CLI_PROFILE=<region>`, `OCI_REGION`, `OCI_TENANCY`, `OCI_CS_USER_OCID`.
  **No `sudo`/root**; can't install system packages; can't add Cloud Shell VM to
  a dynamic group. **IAM:** `allow group <GROUP-NAME> to use cloud-shell in tenancy`
  + permissions to create/read resources.
- **Tools:** `oci`, `git`, `jq`, `python3` + `pip` (`csruntimectl python …`),
  `node`, **`podman` + `buildah`** (**Docker Engine no longer installed; `docker`
  alias → `podman`, daemonless; no guaranteed `docker compose`**), `kubectl`,
  `helm`, `terraform`, `ansible`, `sqlcl`, `wget`, `tmux`, `nano`, Fn CLI.
  Internet only if IAM/network policy allows.
- **Storage/session:** 5 GB persistent home **only in home region**; **no incoming
  connections / no public IP**; can't host the app; session max 24 h, idle 60
  min; **Oracle Linux FIPS mode** (can't generate PKCS#1 keys; PKCS#8 only);
  UTC; no `ping`. **Cloud Shell is a control plane, not app hosting.**

---

## Part A — App on Oracle VM, driven from Cloud Shell

### 0. Clean + push your local repo first
SPMS `setup.sh` **refuses a dirty working tree**, and uncommitted changes won't
reach the VM until pushed. **Don't** blindly `reset --hard`/`clean`.
```bash
cd ~/property-manager-tui
git status && git diff                       # review; check for secrets
git add -A && git commit -m "wip oracle+cloudflare"   # or: git stash push -m wip
git push origin main                          # your GitHub auth; don't print tokens
```
Never commit `.env`, `.env.cloud`, `oracle.key`, `*.key`, `*.pem`, `*.db`, runtime
`PM_DATA_DIR`, or generated model artifacts (see `.gitignore`; large untracked
`data/assistant_models/` + `data/support_reports/` must NOT be committed).

### 1. Open Cloud Shell (Canada Toronto) + sanity check
```bash
echo "$OCI_REGION"; echo "$OCI_TENANCY"        # expect ca-toronto-1
oci --version
oci iam tenancy get --tenancy-id "$OCI_TENANCY"            # IAM read; likely blocker
oci iam availability-domain list --compartment-id "$OCI_TENANCY"
```
Root compartment: `COMPARTMENT_OCID="$OCI_TENANCY"`. Can't fix IAM from shell.

### 2. VM requirements (create once; Console simplest, or `oci compute instance launch`)
- Oracle Linux (`opc`; `sudo` on VM, unlike Cloud Shell); adequate shape; Always
  Free Ampere A1 **ARM** only if you confirm ARM wheels/images; boot volume.
- **SSH:** add the **public** half matching `oracle.key`. `chmod 600 ~/oracle.key`.
- **Network:** VCN + public subnet + public IPv4; **Security List/NSG ingress**
  TCP **22** (SSH, restrict to your IP; Cloud Shell has no public IP, connects
  *out*); **80/443** only if NOT using Tunnel; **no public 8000**; egress allowed.
- **Cloudflare Tunnel (recommended) needs no inbound 80/443.**

### 3. SSH from Cloud Shell
```bash
chmod 600 ~/oracle.key
ssh -i ~/oracle.key opc@<VM_PUBLIC_IP>
```

### 4. Install runtime + app on the VM (`sudo`/`dnf` here, not Cloud Shell)
```bash
sudo dnf -y update
sudo dnf -y install git python3.12 python3.12-pip python3.12-devel gcc make libffi-devel openssl-devel \
  || sudo dnf -y install git python3 python3-pip python3-devel gcc make libffi-devel openssl-devel
python3.12 --version 2>/dev/null || python3 --version     # need >=3.10
```
Exact Oracle Linux `dnf` names vary; verify. (Containers on a VM avoid host
Python toolchain.) SPMS `setup.sh` package step does NOT use `dnf`; it warns and
continues — install system packages yourself.

**SPMS's own installer** (public repo; review first; skip native build):
```bash
cd ~
curl -fsSL https://raw.githubusercontent.com/Michaelhehelmy/spms/main/scripts/install.sh -o install.sh
MODE=web ACTION=setup HOST=127.0.0.1 PORT=8000 \
  PM_WEB_SECRET_KEY="$(openssl rand -hex 32)" PM_DATA_DIR=/var/lib/spms BUILD_NATIVE=0 sh install.sh
```
venv `~/spms/.venv`, `PYTHONPATH=src`. **Save `PM_WEB_SECRET_KEY` securely;
don't print/commit it.** Manual equivalent:
```bash
git clone https://github.com/Michaelhehelmy/spms.git ~/spms && cd ~/spms
python3.12 -m venv .venv && . .venv/bin/activate && python -m pip install --upgrade pip
python -m pip install -r requirements.txt         # or hash-pinned requirements/runtime-linux-cp312.txt (x86_64/3.12)
export PM_WEB_SECRET_KEY="$(openssl rand -hex 32)"  # persist securely; don't print
export PM_DATA_DIR=/var/lib/spms; export PM_WEB_COOKIE_SECURE=1
PYTHONPATH=src python -m uvicorn ui.web.server:app --host 127.0.0.1 --port 8000 --workers 1
# or: PYTHONPATH=src python3 launcher.py --web --host 127.0.0.1 --port 8000
```

### 5. systemd (repo template `deploy/property-manager-web.service.example`)
```bash
sudo cp ~/spms/deploy/property-manager-web.service.example /etc/systemd/system/spms-web.service
sudo $EDITOR /etc/systemd/system/spms-web.service
# User/Group, WorkingDirectory, PYTHONPATH, PM_DATA_DIR, PM_WEB_SECRET_KEY,
# PM_WEB_COOKIE_SECURE=1, HOST=127.0.0.1, PORT=8000, --workers 1
# prefer root-only EnvironmentFile=/etc/spms/spms.env (chmod 600)
sudo systemctl daemon-reload && sudo systemctl enable --now spms-web.service
journalctl -u spms-web -e --no-pager
```
Persist `PM_DATA_DIR`; **`--workers 1` always with SQLite**; back up before
updates; `git pull --ff-only` + re-setup + restart on a **clean** tree; keep
secrets out of repo/logs. **`SPMS_MODE=cloud` needs real provider creds.**

### 6. Verify
```bash
curl -fsS http://127.0.0.1:8000/healthz && echo OK
curl -fsS http://127.0.0.1:8000/readyz  && echo OK
PYTHONPATH=src ~/spms/.venv/bin/python3 -m app_core.doctor --json
# then through Cloudflare: GET /health, /readyz, /api/saas/status
```
Keep app on `127.0.0.1`; never expose plain HTTP publicly.

---

## Part B — Frontend + edge on Cloudflare

Repo's `deploy/cloudflare/README.md` = **"SPMS edge baseline"**. SPMS stays
FastAPI `--workers 1`. Cloudflare does DNS/TLS, WAF/CDN/DDoS, Turnstile, Access,
R2, rate-limit hints. **Don't commit secrets; use Cloudflare secrets.**

### B1. SPMS app behind Cloudflare (app frontend still served by SPMS) — recommended
**Cloudflare Tunnel** (no inbound origin ports; repo recommends it):
```bash
# on VM; install cloudflared (latest .rpm from Cloudflare docs; verify)
cloudflared tunnel login
cloudflared tunnel create spms
cloudflared tunnel route dns spms app.example.com
# ingress -> http://127.0.0.1:8000 ; run via cloudflared systemd service
# template: deploy/cloudflare/cloudflared-config.example.yml (don't commit tunnel UUID/creds JSON)
```
SPMS env: `SPMS_TRUST_PROXY_HEADERS=1`, `SPMS_TRUSTED_PROXY_CIDRS=<tunnel CIDR>`
(or loopback when `cloudflared` is local), `PM_WEB_COOKIE_SECURE=1`,
`SPMS_MODE=cloud` (real creds only); optional `SPMS_TURNSTILE_SITE_KEY`/
`SPMS_TURNSTILE_SECRET_KEY`, `SPMS_CF_ACCESS_*`
(`SPMS_CF_ACCESS_ENABLED=1`, `SPMS_CF_ACCESS_JWT_VERIFY=1`,
`SPMS_CF_ACCESS_TEAM_DOMAIN`, `SPMS_CF_ACCESS_AUD`, `pip install PyJWT`); keep
edge enforcement; don't trust spoofed headers. **R2 (optional):**
`SPMS_STORAGE_BACKEND=r2`, `SPMS_R2_BUCKET`, `SPMS_R2_ENDPOINT_URL`,
`SPMS_R2_ACCESS_KEY_ID`, `SPMS_R2_SECRET_ACCESS_KEY`, `SPMS_R2_REGION=auto`,
`pip install boto3`. If using Cloudflare **proxy** instead of Tunnel: public IP,
80/443, restrict origin to Cloudflare IPs, `SPMS_TRUSTED_PROXY_CIDRS`.
**No CORS in SPMS** → keep frontend + `/api/*` same-origin.

### B2. Cloudflare-served frontend `website/` (Worker static assets + Functions)
Repo `wrangler.toml`:
```toml
name = "spms"
[assets]
directory = "./website"        # landing page; website/functions excluded via website/.assetsignore
```
Deploy from **repo root**; on your machine/CI (not necessarily Oracle Cloud Shell):
```bash
npx wrangler dev
npx wrangler login             # OAuth; or CLOUDFLARE_API_TOKEN=… (OAuth callback unreliable in Cloud Shell)
npx wrangler deploy
```
`website/functions/api/report.js` + `website/functions/api/training-data.js` =
Cloudflare Functions calling GitHub; page calls same-origin `/api/report`; put
GitHub tokens in **Cloudflare secrets**. Exact `wrangler` version/flags verify.
**Note:** `website/` is a *landing page*; SPMS app UI is served by SPMS. Choose
B1 vs B2 vs both. Separate-origin frontend needs CORS review (SPMS has none).

### CI (repo-provided)
`.github/workflows/cloudflare-deploy.yml` (`workflow_dispatch`, tests, build/push
**linux/amd64** image to GHCR, optional SSH `docker compose pull/up`, Cloudflare
cache purge, smoke `scripts/cloudflare_smoke_check.py --expect-cloudflare`) and
`.github/workflows/cloudflare-smoke.yml`. Secrets in **GitHub Secrets**/
**Cloudflare**; never in git. These don't create Cloudflare accounts/zones/tunnels.

---

## Part C — Hosted multi-tenant mode (`<tenant>.spmsos.com`)

This is how the live VM is deployed: one `spms-web.service` process (uvicorn,
`--workers 1`, `127.0.0.1:8000`) behind the `cloudflared` tunnel, with tenants at
`https://<tenant>.spmsos.com`, public pages at
`https://<tenant>.spmsos.com/public`, and base domain `spmsos.com`. The detailed
operator runbook is [runbooks/HOSTED_DEPLOYMENT.md](runbooks/HOSTED_DEPLOYMENT.md);
[SPMSOS_CLOUD_OPS.md](SPMSOS_CLOUD_OPS.md) covers Access/registration operations.

### C1. Data layout (existing data becomes the control tenant)

`PM_DATA_DIR=/var/lib/spms` (`src/app_core/paths.py`):

- `/var/lib/spms/property_manager.db` = **control DB and default tenant DB**
  (`local-default`): tenant registry plus the operator's own data.
- `/var/lib/spms/tenants/<slug>/property_manager.db` = one DB per tenant.

Switching from local to hosted needs **no migration**: the existing data
already sits at the control path (`tenant_data_dir(None) == PM_DATA_DIR`). The
deploy creates `/var/lib/spms/tenants`, then runs `db.migrate()` against the
control DB before restarting the service. Nothing is moved or deleted.

### C2. `spms.env` contract (never overwrites secrets)

`/etc/spms/spms.env` (root, `600`) is updated by the deploy:

- existing values are **never overwritten** - missing keys are appended;
- `SPMS_MODE=local` is upgraded to `cloud`, and `SPMS_STORAGE_BACKEND=local`
  to `r2` **only** when R2 is fully configured and `boto3` is installed;
- any other value is an operator override and is preserved;
- values are never echoed.

Non-secret keys managed automatically: `PM_DATA_DIR=/var/lib/spms`,
`SPMS_MODE=cloud`, `SPMS_TENANT_HOST_ROUTING=1`, `SPMS_TENANT_STRICT=1`,
`SPMS_TENANT_BASE_DOMAIN=spmsos.com`, `PM_WEB_COOKIE_SECURE=1`,
`HOST=127.0.0.1`, `PORT=8000`, `SPMS_JOB_WORKER=1`,
`SPMS_ASSISTANT_MODEL_PULL=0`, `SPMS_TENANT_REGISTRATION_ENABLED=0` (set `1` to
expose `/register`), `SPMS_TRUST_PROXY_HEADERS=1`,
`SPMS_TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128`,
`SPMS_STORAGE_BACKEND=local|r2`.

### C3. Secret checklist

GitHub Actions secrets (environment `oracle`):

- required: `DEPLOY_SSH_HOST`, `DEPLOY_SSH_USER`, `DEPLOY_SSH_KEY`,
  `DEPLOY_PATH` (optional `DEPLOY_SSH_PORT`)
- optional, merged into `spms.env` only when absent: `SPMS_R2_ENDPOINT_URL`,
  `SPMS_R2_BUCKET`, `SPMS_R2_REGION`, `SPMS_R2_ACCESS_KEY_ID`,
  `SPMS_R2_SECRET_ACCESS_KEY`, `SPMS_METRICS_TOKEN`, `SPMS_MCP_HTTP_TOKEN`

Add manually to `/etc/spms/spms.env` (`sudoedit`, then restart):

- `PM_WEB_SECRET_KEY` (generated on first boot; rotate deliberately)
- `SPMS_TURNSTILE_SITE_KEY` / `SPMS_TURNSTILE_SECRET_KEY`
- `SPMS_CF_ACCESS_ENABLED=1`, `SPMS_CF_ACCESS_TEAM_DOMAIN`, `SPMS_CF_ACCESS_AUD`,
  optional `SPMS_CF_ACCESS_JWT_VERIFY=1`, `SPMS_CF_ACCESS_EXEMPT_HOSTS`
- `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_ZONE_ID` for the
  tenant/Access/tunnel helper scripts
- `SPMS_POSTGRES_URL` only for the Postgres migration CLI

Never commit, print, or paste these; `.env`/`*.key`/`*.pem` stay ignored.

### C4. DNS and Cloudflare edge

Proxied records in the `spmsos.com` zone, all pointed at the tunnel
(`cloudflared tunnel route dns spms <host>`):

| Name | Type | Target | Purpose |
| --- | --- | --- | --- |
| `*.spmsos.com` | CNAME | `<tunnel-id>.cfargotunnel.com` | all tenant hosts |
| `spmsos.com` | flattened CNAME | tunnel | apex/landing |
| `app.spmsos.com` | CNAME | tunnel | operator host: registration + public landing |

Universal SSL covers the one-level `*.spmsos.com` wildcard. Deeper or
customer-owned domains use Cloudflare for SaaS custom hostnames (see
[SPMSOS_CLOUD_OPS.md](SPMSOS_CLOUD_OPS.md) §5b). Apply tunnel ingress with
`scripts/cloudflare_tunnel_ingress.py --apply` and restart `cloudflared.service`.
Access apps are per tenant host (`tenant-<slug>` group, AUD appended to
`SPMS_CF_ACCESS_AUD`). Public pages stay on the tenant host under `/public` -
no separate `public.` host. With a tunnel no inbound 80/443 is needed; if you
use a proxied origin instead, restrict origin 443 to Cloudflare IP ranges.

### C5. Hardened systemd unit

`/etc/systemd/system/spms-web.service` is rewritten on deploy with
`Restart=always`, `UMask=0077`, `NoNewPrivileges`, `PrivateTmp`,
`PrivateDevices`, `ProtectSystem=strict`, `ProtectHome=read-only`,
`ReadWritePaths=/var/lib/spms` (plus kernel/namespace restrictions). The repo
checkout is read-only to the service, so in-app self-update is disabled by
design; update via GitHub Actions. The sudoers contract (restart
`spms-web.service`/`cloudflared.service`) is unchanged.

### C6. Rollback to local mode

```bash
sudo cp -a /etc/spms/spms.env "/etc/spms/spms.env.bak-$(date -u +%Y%m%dT%H%M%SZ)"
sudo sed -i -e 's/^SPMS_MODE=.*/SPMS_MODE=local/' \
  -e 's/^SPMS_TENANT_HOST_ROUTING=.*/SPMS_TENANT_HOST_ROUTING=0/' \
  -e 's/^SPMS_TENANT_STRICT=.*/SPMS_TENANT_STRICT=0/' \
  -e 's/^SPMS_STRICT_TENANT=.*/SPMS_STRICT_TENANT=0/' /etc/spms/spms.env
sudo systemctl restart spms-web.service
curl -fsS http://127.0.0.1:8000/healthz && echo OK
```

Data needs no rollback (default tenant data never left `/var/lib/spms`;
`tenants/<slug>` stays untouched). The next `oracle-provision.yml` run upgrades
`SPMS_MODE=local` back to `cloud`, so pause the workflow while rolled back.

---

## Container / Kubernetes variants (if not VM+systemd)

- **Podman/Buildah in Cloud Shell** (no Docker daemon; `docker`→`podman`) →
  **OCI Container Registry (OCIR)** → **OCI Container Instances**; `--workers 1`;
  persistent `PM_DATA_DIR` + volume (verify OCI mount semantics); TLS at edge.
  `podman build -f Dockerfile -t spms:local .`; `podman login <region-key>.ocir.io …`
  (auth token, not printed); verify OCIR namespace/endpoint + IAM. OCIR uses a
  **region key** (not the region name; `ca-toronto-1` → `yyz` in OCI, verify)
  `<region-key>.ocir.io` — verify OCIR availability + current docs.
- **VM + repo compose scaffold** `deploy/docker-compose.cloud.yml` +
  `.env.cloud.example` (`docker compose … up --build`, `spms_data`, optional
  `edge` Caddy; **not** guaranteed in Cloud Shell; run on VM).
- **OKE + Helm** `deploy/helm/spms`; `kubectl`+`helm` in Cloud Shell; registry
  image + persistent volume + secret + single replica (SQLite) + TLS.
- **Cloudflare Workers for app hosting**: repo `wrangler.toml` currently serves
  **`website/`**, not the FastAPI app; Oracle VM still runs SPMS backend.

---

## Secrets hygiene (hard rule)

`PM_WEB_SECRET_KEY` (`openssl rand -hex 32`; don't print),
`SPMS_R2_*`, `SPMS_TURNSTILE_SECRET_KEY`, `SPMS_CF_*`, SSH `oracle.key`, OCI API
keys, Cloudflare `CLOUDFLARE_API_TOKEN`, GitHub tokens, GHCR creds, tunnel
credentials JSON → env file `chmod 600` / OCI Vault / Cloudflare secrets / GitHub
Secrets. **Never** commit, print, `cat`, log, or repeat them; `.env`/`*.key`/
`*.pem` ignored. `oracle.key` (SSH) ≠ OCI API key ≠ Cloudflare token.

## Verification status / what I could NOT verify

- Prepared from repo inspection + Oracle Cloud Shell docs + SPMS's own
  `deploy/cloudflare` docs; **nothing executed against your Oracle Cloud or
  Cloudflare**; no `oci`/`ssh`/`cloudflared`/`wrangler`/`dnf` run; not verified
  that SPMS boots on your VM; can't see tenancy/IAM/quotas/VM/`oracle.key`
  format/Cloudflare account/zone/tunnel. `ca-toronto-1`, `opc`,
  `oracle.key`, `spms`, `website/`, OCIR region-key, exact
  Oracle/Cloudflare CLI versions, OCIR details, DNS, `firewalld`, systemd paths,
  IAM names are tenancy-specific — check current official docs.
- `git status` showed pre-existing **uncommitted** work + untracked **large
  model artifacts** (`data/assistant_models/`, `data/support_reports/`); commit
  source/docs only, don't commit runtime data or secrets.

## Open question

App behind Cloudflare edge (**B1**, recommended) vs Cloudflare-served `website/`
frontend (**B2**) vs both? And if B2 with a separate API origin, SPMS has no
CORS — routing must be confirmed.
