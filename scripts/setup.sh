#!/bin/sh
# Dynamic setup/deploy script for SPMS (Super Property Management System, web-only).
# Detects environment (iSH/Alpine, Termux, Debian/Ubuntu, macOS, generic Linux)
# and installs dependencies + prepares/runs the Web UI.
#
# Idempotent and data-preserving: never deletes DB/exports/invoices/PM_DATA_DIR.
# Web mode is SQLite-safe only with --workers 1.
#
# Usage:
#   sh scripts/setup.sh
#   MODE=web|auto ACTION=setup|run|deploy|auto sh scripts/setup.sh
#   REPO_URL=... INSTALL_DIR=... BRANCH=main GIT_REF=<branch|tag|commit> HOST=0.0.0.0 PORT=8000 sh scripts/setup.sh
#   REPAIR=1 sh scripts/setup.sh  # recover dirty/stuck git checkout
#   ALLOW_UNPINNED_FALLBACK=1 sh scripts/setup.sh  # explicitly allow pip fallback to unpinned requirements.txt
#
# Examples:
#   ACTION=setup MODE=web sh scripts/setup.sh
#   MODE=web HOST=0.0.0.0 PM_WEB_SECRET_KEY='...' ACTION=deploy sh scripts/setup.sh
#   ACTION=run MODE=web sh scripts/setup.sh
set -eu

REPO_URL="${REPO_URL:-https://github.com/Michaelhehelmy/spms.git}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/spms}"
BRANCH="${BRANCH:-main}"
GIT_REF="${GIT_REF:-${TAG:-${COMMIT:-$BRANCH}}}"
MODE="${MODE:-auto}"                # web (legacy values map to web)
ACTION="${ACTION:-setup}"           # auto|setup|run|deploy
SKIP_WEB="${SKIP_WEB:-auto}"        # auto|0|1
INSTALL_DEV="${INSTALL_DEV:-0}"
RUN_TESTS="${RUN_TESTS:-0}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
if [ -z "${PYTHON:-}" ] && command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON="${PYTHON:-python3}"; fi
REPAIR="${REPAIR:-${FORCE_RESET:-0}}"
# Falling back from hash-pinned lockfiles to unpinned requirements.txt is
# never silent: it requires this explicit opt-in.
ALLOW_UNPINNED_FALLBACK="${ALLOW_UNPINNED_FALLBACK:-0}"

log() { printf '%s\n' "==> $*"; }
warn() { printf '%s\n' "WARNING: $*" >&2; }
err() { printf '%s\n' "ERROR: $*" >&2; }

validate_web_target() {
  case "$HOST" in
    ""|*[!A-Za-z0-9._:-\[\]]*) warn "Invalid HOST='$HOST'; falling back to 127.0.0.1"; HOST="127.0.0.1" ;;
  esac
  case "$PORT" in
    ''|*[!0-9]*) warn "Invalid PORT='$PORT'; falling back to 8000"; PORT="8000" ;;
    *) if [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then warn "Invalid PORT='$PORT'; falling back to 8000"; PORT="8000"; fi ;;
  esac
}

print_security_guidance() {
  # Non-fatal guidance: SQLite + workers=1, strong secret, HTTPS for shared/non-local access.
  if [ "$HOST" = "0.0.0.0" ] || [ "$HOST" = "::" ]; then
    warn "Web host is non-local ($HOST). Use a reverse proxy with HTTPS (Caddy/Nginx/Traefik) for shared/network deployments."
  fi
  if [ "$HOST" != "127.0.0.1" ] && [ "$HOST" != "localhost" ] && [ "$HOST" != "::1" ] && [ -z "${PM_WEB_SECRET_KEY:-}" ]; then
    warn "PM_WEB_SECRET_KEY is not set for non-local host '$HOST'. Set a strong random secret (e.g. openssl rand -hex 32)."
  fi
}

detect_env() {
  OS="$(uname -s 2>/dev/null || echo unknown)"
  ARCH="$(uname -m 2>/dev/null || echo unknown)"
  IS_ISH=0; IS_TERMUX=0; IS_ALPINE=0; IS_DEBIAN=0; IS_MAC=0
  PMGR=""
  [ -f /proc/ish/version ] && IS_ISH=1
  [ "${ISH_VERSION:-}" != "" ] && IS_ISH=1
  case "$OS" in
    *iSH*|*ish*) IS_ISH=1 ;;
  esac
  [ -d "${PREFIX:-}/com.termux" ] || [ "${TERMUX_VERSION:-}" != "" ] && IS_TERMUX=1
  [ -f /etc/alpine-release ] && IS_ALPINE=1
  [ -f /etc/debian_version ] && IS_DEBIAN=1
  [ "$OS" = "Darwin" ] && IS_MAC=1
  if command -v apk >/dev/null 2>&1; then PMGR="apk"; IS_ALPINE=1; fi
  if command -v apt-get >/dev/null 2>&1; then PMGR="apt"; [ $IS_ALPINE -eq 0 ] && IS_DEBIAN=1; fi
  if command -v pkg >/dev/null 2>&1 && [ $IS_TERMUX -eq 1 ]; then PMGR="pkg"; fi
  if command -v brew >/dev/null 2>&1 && [ "$PMGR" = "" ]; then PMGR="brew"; fi

  if [ "$SKIP_WEB" = "auto" ]; then SKIP_WEB=0; fi
  # Legacy mode values mapped to web-only
  case "$MODE" in auto|web|both|"") MODE="web" ;; esac
  log "Environment: OS=$OS ARCH=$ARCH pkg=$PMGR ish=$IS_ISH alpine=$IS_ALPINE termux=$IS_TERMUX debian=$IS_DEBIAN mac=$IS_MAC"
  log "Selected: MODE=$MODE ACTION=$ACTION SKIP_WEB=$SKIP_WEB HOST=$HOST PORT=$PORT ref=$GIT_REF"
}

install_system_packages() {
  log "Installing system packages (best-effort, idempotent)..."
  case "$PMGR" in
    apk)
      apk update || warn "apk update failed; continuing..."
      apk add --no-cache \
        bash git ca-certificates curl wget python3 py3-pip py3-virtualenv sqlite tzdata \
        build-base python3-dev libffi-dev openssl-dev \
        || warn "Some apk packages failed; continuing..."
      if [ "$SKIP_WEB" != "1" ]; then
        apk add --no-cache cargo rust || warn "cargo/rust not installed (web deps may fail to build)"
      fi
      ;;
    apt)
      if command -v sudo >/dev/null 2>&1 && [ "$(id -u 2>/dev/null || echo 1)" != "0" ]; then SUDO=sudo; else SUDO=""; fi
      $SUDO apt-get update || warn "apt-get update failed; continuing..."
      $SUDO apt-get install -y \
        bash git ca-certificates curl wget python3 python3-pip python3-venv sqlite3 \
        build-essential python3-dev libffi-dev libssl-dev \
        || warn "Some apt packages failed; continuing..."
      ;;
    pkg)
      pkg update -y || warn "pkg update failed; continuing..."
      pkg install -y git python sqlite build-essential libffi openssl rust binutils || \
        pkg install -y git python sqlite clang libffi openssl || \
        warn "Some pkg packages failed; continuing..."
      ;;
    brew)
      brew install python git sqlite || warn "Some brew packages failed; continuing..."
      ;;
    *)
      warn "No supported package manager detected (apk/apt/pkg/brew). Ensure git, python3, pip, and build deps are installed."
      ;;
  esac
}

clone_or_update() {
  if [ -d "$INSTALL_DIR/.git" ]; then
    log "Updating existing repo in $INSTALL_DIR (data-preserving)"
    [ -f "$INSTALL_DIR/.git/index.lock" ] && { warn "Removing stale .git/index.lock"; rm -f "$INSTALL_DIR/.git/index.lock"; }
    git -C "$INSTALL_DIR" merge --abort >/dev/null 2>&1
    git -C "$INSTALL_DIR" rebase --abort >/dev/null 2>&1
    git -C "$INSTALL_DIR" cherry-pick --abort >/dev/null 2>&1
    git -C "$INSTALL_DIR" fetch --all --tags --prune || warn "git fetch failed; continuing with existing checkout."
    if [ "$REPAIR" = "1" ]; then
      warn "REPAIR=1: resetting local source to origin/$BRANCH (discards local source changes/untracked files inside repo; PM_DATA_DIR/external runtime data unaffected)"
      git -C "$INSTALL_DIR" checkout -B "$BRANCH" "origin/$BRANCH" || git -C "$INSTALL_DIR" checkout "$BRANCH" || { err "Repair checkout failed"; exit 1; }
      git -C "$INSTALL_DIR" reset --hard "origin/$BRANCH" || { err "Repair reset failed"; exit 1; }
      git -C "$INSTALL_DIR" clean -fd >/dev/null 2>&1
      if [ -n "$GIT_REF" ] && [ "$GIT_REF" != "$BRANCH" ]; then
        log "Checking out requested ref after repair: $GIT_REF"
        if git -C "$INSTALL_DIR" rev-parse --verify --quiet "refs/remotes/origin/$GIT_REF" >/dev/null; then
          git -C "$INSTALL_DIR" checkout -B "$GIT_REF" "origin/$GIT_REF" || git -C "$INSTALL_DIR" checkout "$GIT_REF" || { err "Failed to checkout ref '$GIT_REF' after repair"; exit 1; }
        else
          git -C "$INSTALL_DIR" checkout "$GIT_REF" || { err "Failed to checkout ref '$GIT_REF' after repair"; exit 1; }
        fi
      fi
    else
      _dirty_porcelain="$(git -C "$INSTALL_DIR" status --porcelain 2>/dev/null)"
      if [ -n "$_dirty_porcelain" ]; then
        _d_count=$(printf '%s\n' "$_dirty_porcelain" | grep -c '^ D\|^D')
        _m_count=$(printf '%s\n' "$_dirty_porcelain" | grep -c '^ M\|^M\|^MM')
        _u_count=$(printf '%s\n' "$_dirty_porcelain" | grep -c '^??')
        _other_count=$(printf '%s\n' "$_dirty_porcelain" | grep -vc '^ D\|^D\|^ M\|^M\|^MM\|^??')
        warn "Local changes detected in $INSTALL_DIR (deleted=${_d_count} modified=${_m_count} untracked=${_u_count} other=${_other_count})."
        git -C "$INSTALL_DIR" status --short --branch 2>/dev/null
        printf '%s\n' "$_dirty_porcelain" | head -n 40 >&2
        _total_lines=$(printf '%s\n' "$_dirty_porcelain" | wc -l | tr -d ' ')
        [ "$_total_lines" -gt 40 ] && warn "... and $((_total_lines - 40)) more lines omitted"
        if [ "$_d_count" -gt 0 ] && [ "$_m_count" -eq 0 ] && [ "$_other_count" -eq 0 ]; then
          warn "Only tracked files are deleted (no local modifications). Safe recovery: git -C \"$INSTALL_DIR\" reset --hard HEAD (restores deleted tracked files; keeps untracked files)."
        fi
        if [ "$_m_count" -gt 0 ] || [ "$_other_count" -gt 0 ]; then
          warn "Local modifications/conflicts detected. Commit/stash/discard them, or rerun with REPAIR=1/FORCE_RESET=1."
        fi
        if [ "$_u_count" -gt 0 ] && [ "$_d_count" -eq 0 ] && [ "$_m_count" -eq 0 ] && [ "$_other_count" -eq 0 ]; then
          warn "Only untracked files detected. You can remove them with git -C \"$INSTALL_DIR\" clean -fd (review first), or rerun with REPAIR=1."
        fi
        warn "REPAIR=1/FORCE_RESET=1 will run: git checkout -B $BRANCH origin/$BRANCH && git reset --hard origin/$BRANCH && git clean -fd (discards local source changes and deletes untracked files inside repo; PM_DATA_DIR/external runtime data unaffected)."
        err "Working tree is not clean. See diagnostics above. Set REPAIR=1/FORCE_RESET=1 for automatic recovery, or recover manually."
        exit 1
      fi
      if [ -n "$GIT_REF" ]; then
        log "Checking out requested ref: $GIT_REF"
        if git -C "$INSTALL_DIR" rev-parse --verify --quiet "refs/remotes/origin/$GIT_REF" >/dev/null; then
          git -C "$INSTALL_DIR" checkout -B "$GIT_REF" "origin/$GIT_REF" || git -C "$INSTALL_DIR" checkout "$GIT_REF" || warn "Failed to checkout ref '$GIT_REF'"
        else
          git -C "$INSTALL_DIR" checkout "$GIT_REF" || warn "Failed to checkout ref '$GIT_REF'"
        fi
        # Fast-forward only if on a branch tracking same name
        if git -C "$INSTALL_DIR" symbolic-ref -q HEAD >/dev/null 2>&1; then
          git -C "$INSTALL_DIR" pull --ff-only origin "$GIT_REF" 2>/dev/null || git -C "$INSTALL_DIR" pull --ff-only 2>/dev/null || { err "git pull --ff-only failed. Rerun with REPAIR=1/FORCE_RESET=1 or resolve manually."; exit 1; }
        fi
      else
        git -C "$INSTALL_DIR" checkout "$BRANCH" 2>/dev/null
        git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH" 2>/dev/null || git -C "$INSTALL_DIR" pull --ff-only 2>/dev/null || { err "git pull --ff-only failed. Rerun with REPAIR=1/FORCE_RESET=1 or resolve manually."; exit 1; }
      fi
    fi
  else
    log "Cloning repo into $INSTALL_DIR"
    mkdir -p "$(dirname "$INSTALL_DIR")"
    if ! git clone --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR" 2>/dev/null; then
      git clone "$REPO_URL" "$INSTALL_DIR"
    fi
    if [ -n "$GIT_REF" ]; then
      git -C "$INSTALL_DIR" checkout "$GIT_REF" || warn "Failed to checkout requested ref '$GIT_REF'"
    fi
  fi
  cd "$INSTALL_DIR"
}

setup_venv_and_deps() {
  cd "$INSTALL_DIR"
  if [ ! -d ".venv" ]; then
    log "Creating virtual environment (.venv)..."
    "$PYTHON" -m venv .venv || {
      warn "venv module unavailable, trying virtualenv..."
      "$PYTHON" -m pip install --user virtualenv
      "$PYTHON" -m virtualenv .venv
    }
  fi
  # shellcheck disable=SC1091
  . .venv/bin/activate
  python -m pip install --require-hashes -r requirements/ci-bootstrap-tools.txt || warn "pip bootstrap upgrade failed; continuing..."

  log "Installing runtime dependencies (web-only app)..."
  _pyver="$(python - <<'PY'
import sys
print(f"{sys.version_info.major}.{sys.version_info.minor}")
PY
)"
  if [ "$_pyver" != "3.12" ]; then
    warn "Python $_pyver selected ($PYTHON); SPMS hash-pinned lockfiles target 3.12."
    if [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then
      warn "macOS: install the matching interpreter with: brew install python@3.12  (then re-run; or set PYTHON=python3.12)"
    else
      warn "Install Python 3.12 (or set PYTHON=<path-to-python3.12>) and re-run for a reproducible install; continuing with loose requirements."
    fi
  fi
  _rt_lock=""
  _dev_lock=""
  case "$(uname -s 2>/dev/null || echo unknown):$(uname -m 2>/dev/null || echo unknown):${_pyver}" in
    Linux:x86_64:3.10) _rt_lock="requirements/runtime-linux-cp310.txt"; _dev_lock="requirements/dev-linux-cp310.txt" ;;
    Linux:x86_64:3.11) _rt_lock="requirements/runtime-linux-cp311.txt"; _dev_lock="requirements/dev-linux-cp311.txt" ;;
    Linux:x86_64:3.12) _rt_lock="requirements/runtime-linux-cp312.txt"; _dev_lock="requirements/dev-linux-cp312.txt" ;;
  esac
  if [ "$SKIP_WEB" = "1" ]; then
    log "Skipping runtime dependency install (SKIP_WEB=1). SPMS is web-only and will be unavailable until dependencies are installed."
  elif [ -n "$_rt_lock" ] && [ -f "$_rt_lock" ]; then
    if ! python -m pip install --require-hashes -r "$_rt_lock"; then
      warn "Hash-pinned runtime dependency installation failed."
      if [ "$ALLOW_UNPINNED_FALLBACK" = "1" ]; then
        warn "ALLOW_UNPINNED_FALLBACK=1: falling back to UNVERIFIED, unpinned requirements.txt."
        if [ -f requirements.txt ] && ! python -m pip install -r requirements.txt; then
          warn "Runtime dependency installation failed. SPMS requires web dependencies (FastAPI/Uvicorn/Jinja2/etc.)."
          warn "Constrained environments (iSH/Termux/older CPU archs, limited build toolchains): some packages (e.g. pydantic-core) may require Rust/cargo or a prebuilt wheel for your Python version/architecture."
          warn "Install build deps/Rust and retry, or run on a supported host. To continue setup without runtime deps, rerun with SKIP_WEB=1 ACTION=setup."
          SKIP_WEB=1
        fi
      else
        warn "Refusing to silently fall back to unpinned requirements.txt."
        warn "Fix the toolchain and retry, or re-run with ALLOW_UNPINNED_FALLBACK=1 to explicitly allow an unverified install."
        warn "To continue setup without runtime deps, rerun with SKIP_WEB=1 ACTION=setup."
        SKIP_WEB=1
      fi
    fi
  elif [ -f requirements.txt ]; then
    if [ -z "$_rt_lock" ]; then
      warn "No hash-pinned runtime lockfile for this OS/arch/Python ($_pyver); installing UNPINNED requirements.txt."
    fi
    if ! python -m pip install -r requirements.txt; then
      warn "Runtime dependency installation failed. SPMS requires web dependencies (FastAPI/Uvicorn/Jinja2/etc.)."
      warn "Constrained environments (iSH/Termux/older CPU archs, limited build toolchains): some packages (e.g. pydantic-core) may require Rust/cargo or a prebuilt wheel for your Python version/architecture."
      warn "Install build deps/Rust and retry, or run on a supported host. To continue setup without runtime deps, rerun with SKIP_WEB=1 ACTION=setup."
      SKIP_WEB=1
    fi
  else
    warn "requirements.txt not found; continuing."
  fi

  if [ "$INSTALL_DEV" = "1" ]; then
    log "Installing dev/test dependencies..."
    if [ -n "$_dev_lock" ] && [ -f "$_dev_lock" ]; then
      python -m pip install --require-hashes -r "$_dev_lock" || warn "Dev dependency install had issues."
    elif [ -f requirements-dev.txt ]; then
      python -m pip install -r requirements-dev.txt || warn "Dev dependency install had issues."
    else
      python -m pip install "pytest>=7.0" "httpx>=0.24" || warn "Dev dependency install had issues."
    fi
  fi

  # Preserve runtime data across setup/updates (never delete DB/exports/invoices/data dir).
  mkdir -p data exports invoices 2>/dev/null
  if [ -n "${PM_DATA_DIR:-}" ]; then
    mkdir -p "$PM_DATA_DIR" "$PM_DATA_DIR/exports" "$PM_DATA_DIR/invoices" 2>/dev/null
  fi

  if [ "$RUN_TESTS" = "1" ]; then
    log "Running tests..."
    export PYTHONPATH="$INSTALL_DIR/src:$INSTALL_DIR${PYTHONPATH:+:$PYTHONPATH}"
    if ! python -m pytest --version >/dev/null 2>&1; then
      warn "RUN_TESTS=1 but pytest is not installed; installing dev/test dependencies (best-effort)..."
      if [ -n "$_dev_lock" ] && [ -f "$_dev_lock" ]; then
        python -m pip install --require-hashes -r "$_dev_lock" || warn "Could not install dev/test dependencies."
      elif [ -f requirements-dev.txt ]; then
        python -m pip install -r requirements-dev.txt || warn "Could not install dev/test dependencies."
      else
        python -m pip install "pytest>=7.0" "httpx>=0.24" || warn "Could not install dev/test dependencies."
      fi
    fi
    # Repo-root pytest.ini is the real config (testpaths=tests); there is no tests/pytest.ini.
    if python -m pytest -q; then
      log "Tests passed."
    else
      warn "Tests failed."
    fi
  fi
}

print_hints() {
  validate_web_target
  print_security_guidance
  echo ""
  log "Ready. (dir: $INSTALL_DIR, mode: $MODE, web_skipped: $SKIP_WEB, ref: $GIT_REF)"
  cat <<EOF

Run (activate venv first):
  cd "$INSTALL_DIR"
  . .venv/bin/activate

  # Web UI (SQLite-safe: ALWAYS --workers 1)
  export PM_WEB_SECRET_KEY='replace-with-a-long-random-secret'
  python3 launcher.py --web --host ${HOST} --port ${PORT}
  # or: python3 -m uvicorn ui.web.server:app --host ${HOST} --port ${PORT} --workers 1

Client/server & ops:
  - Same device browser: HOST=127.0.0.1 -> http://127.0.0.1:${PORT}
  - LAN/other devices: HOST=0.0.0.0 -> http://<device-ip>:${PORT} (set strong PM_WEB_SECRET_KEY and use HTTPS reverse proxy)
  - HTTPS: use Caddy/Nginx/Traefik in front of uvicorn for any shared/non-local deployment.
  - Runtime data is preserved: DB, exports, invoices, and PM_DATA_DIR are never deleted by setup/update scripts.
  - Updates (git): Settings → App updates (fast-forward) or git pull --ff-only + re-run ACTION=setup; restart after updates.
  - Health: python3 -m app_core.doctor --json (probes: /health, /healthz)
  - Backup/verify: python3 scripts/backup_runtime.py --backup | --verify <backup.db>
  - Deployment examples: deploy/ (systemd, Caddyfile, nginx) and Dockerfile/docker-compose.yml
EOF
  if [ $IS_ISH -eq 1 ]; then
    echo "  - iSH/constrained: web deps/builds may require toolchain support; run on a fuller host if unavailable."
  fi
  if [ $IS_TERMUX -eq 1 ]; then
    echo "  - Termux: bind 0.0.0.0 for LAN access from other devices (HTTPS/proxy recommended for shared access)."
  fi
}

run_deploy() {
  [ -d "$INSTALL_DIR/.venv" ] || { err "Install not found at $INSTALL_DIR. Run ACTION=setup or ACTION=auto first."; exit 1; }
  cd "$INSTALL_DIR"
  # shellcheck disable=SC1091
  . .venv/bin/activate
  export PYTHONPATH="$INSTALL_DIR/src:$INSTALL_DIR${PYTHONPATH:+:$PYTHONPATH}"
  validate_web_target
  case "$MODE" in
    web|auto|both)
      if [ "$SKIP_WEB" = "1" ]; then
        err "Web dependencies are not installed/skipped; cannot start web UI. Re-run with SKIP_WEB=0 ACTION=setup."
        exit 1
      fi
      print_security_guidance
      log "Launching Web server on ${HOST}:${PORT} (workers=1)..."
      log "Runtime data (DB/exports/invoices/PM_DATA_DIR) is preserved. Health: python3 -m app_core.doctor"
      exec python3 -m uvicorn ui.web.server:app --host "$HOST" --port "$PORT" --workers 1
      ;;
    *)
      err "Unknown MODE=$MODE (supported: web)"
      exit 1
      ;;
  esac
}

main() {
  detect_env
  case "$ACTION" in
    auto)
      # Smart, idempotent: first install -> full setup + launch; existing install -> update/refresh deps + launch.
      if [ -d "$INSTALL_DIR/.git" ] && [ -d "$INSTALL_DIR/.venv" ]; then
        log "Existing install detected: checking for updates and launching..."
        clone_or_update
        setup_venv_and_deps
        run_deploy
      else
        log "No existing install detected: running full setup and launch..."
        install_system_packages
        clone_or_update
        setup_venv_and_deps
        print_hints
        run_deploy
      fi
      ;;
    setup)
      install_system_packages
      clone_or_update
      setup_venv_and_deps
      print_hints
      # Optional: build native app for this OS and prepare sanitized report/prefilled issue for maintainer.
      if [ "${BUILD_NATIVE:-0}" = "1" ] || [ "${BUILD_NATIVE:-0}" = "ask" ]; then
        if [ -f "$INSTALL_DIR/scripts/community_native_build.sh" ]; then
          bn_ans=""
          if [ "${BUILD_NATIVE}" = "1" ]; then bn_ans=y; else
            if [ -t 0 ]; then printf '%s' 'Build a native app for this OS now and prepare a sanitized report to share with the maintainer? [y/N]: '; read -r bn_ans || bn_ans="";
            elif [ -r /dev/tty ]; then printf '%s' 'Build a native app for this OS now and prepare a sanitized report to share with the maintainer? [y/N]: ' > /dev/tty; read -r bn_ans < /dev/tty || bn_ans=""; fi
          fi
          case "$bn_ans" in y|Y|yes|YES) (cd "$INSTALL_DIR" && sh scripts/community_native_build.sh) || warn "Community native build step failed." ;; esac
        fi
      fi
      ;;
    run)
      [ -d "$INSTALL_DIR/.venv" ] || { err "Install not found at $INSTALL_DIR. Run ACTION=setup or ACTION=auto first."; exit 1; }
      run_deploy
      ;;
    deploy)
      install_system_packages
      clone_or_update
      setup_venv_and_deps
      print_hints
      run_deploy
      ;;
    *)
      err "Unknown ACTION=$ACTION (use auto|setup|run|deploy)"
      exit 1
      ;;
  esac
}

main "$@"