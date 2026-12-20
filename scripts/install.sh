#!/bin/sh
# One-line bootstrap installer for SPMS Web UI (Unix-like OSes).
# - Idempotent clone/update (git) with optional pinned ref (branch/tag/commit)
# - Preserves runtime data (DB/exports/invoices/PM_DATA_DIR) across updates/runs
# - Safe defaults: Web runs with --workers 1 (SQLite); strong secret + HTTPS for non-local use
#
# Usage (preferred: download, verify, then run):
#   curl -fsSLO https://raw.githubusercontent.com/Michaelhehelmy/spms/main/scripts/install.sh
#   sha256sum install.sh   # compare with the published checksum / release notes
#   sh install.sh
# Piping is still possible but executes unverified code immediately:
#   curl -fsSL .../install.sh | sh
#   wget -qO-  https://raw.githubusercontent.com/Michaelhehelmy/spms/main/scripts/install.sh | sh
#
# Setup-script integrity: when setup.sh is not already present in the checkout,
# install.sh downloads it over HTTPS only and refuses to execute it unless
#   SETUP_SHA256=<sha256>          verifies the download, or
#   ALLOW_UNVERIFIED_SETUP=1      explicitly accepts an unverified script.
#
# Examples:
#   curl -fsSL .../install.sh | MODE=web sh
#   curl -fsSL .../install.sh | MODE=web HOST=0.0.0.0 PORT=8000 PM_WEB_SECRET_KEY="$(openssl rand -hex 32)" sh
#   curl -fsSL .../install.sh | ACTION=setup sh
#   curl -fsSL .../install.sh | GIT_REF=v1.2.3 sh        # pinned tag/branch/commit
#   curl -fsSL .../install.sh | TAG=v1.2.3 sh            # alias for pinned ref
#   curl -fsSL .../install.sh | COMMIT=<sha> sh          # alias for pinned ref
#   curl -fsSL .../install.sh | REPAIR=1 sh              # recover dirty/stuck git checkout
#
# Env vars: REPO_URL, INSTALL_DIR, BRANCH, GIT_REF, TAG, COMMIT, MODE, ACTION, SKIP_WEB,
#           HOST, PORT, REPAIR/FORCE_RESET, INSTALL_DEV, RUN_TESTS, PYTHON, PM_DATA_DIR, PM_WEB_SECRET_KEY,
#           SETUP_SHA256, ALLOW_UNVERIFIED_SETUP, ALLOW_UNPINNED_FALLBACK
# ACTION: auto|setup|run|deploy (default: auto). MODE: web (legacy values map to web).
set -eu

REPO_URL="${REPO_URL:-https://github.com/Michaelhehelmy/spms.git}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/spms}"
BRANCH="${BRANCH:-main}"
# Pinned ref support: GIT_REF wins, then TAG, then COMMIT, else BRANCH.
GIT_REF="${GIT_REF:-${TAG:-${COMMIT:-$BRANCH}}}"
MODE="${MODE:-auto}"
ACTION="${ACTION:-auto}"
SKIP_WEB="${SKIP_WEB:-auto}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
REPAIR="${REPAIR:-${FORCE_RESET:-0}}"
# Optional integrity pin for a remotely fetched setup.sh, and explicit opt-ins
# for cases that must never happen silently.
SETUP_SHA256="${SETUP_SHA256:-}"
ALLOW_UNVERIFIED_SETUP="${ALLOW_UNVERIFIED_SETUP:-0}"
ALLOW_UNPINNED_FALLBACK="${ALLOW_UNPINNED_FALLBACK:-0}"

log() { printf '%s\n' "==> $*"; }
warn() { printf '%s\n' "WARNING: $*" >&2; }
err() { printf '%s\n' "ERROR: $*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

detect_pm() {
  PM=""
  if have apk; then PM=apk
  elif have apt-get; then PM=apt
  elif have pkg && [ -n "${PREFIX:-}" ] && echo "${PREFIX}" | grep -q "com.termux"; then PM=pkg
  elif have dnf; then PM=dnf
  elif have yum; then PM=yum
  elif have pacman; then PM=pacman
  elif have zypper; then PM=zypper
  elif have brew; then PM=brew
  elif have pkg; then PM=pkg_generic
  fi
  echo "$PM"
}

install_bootstrap_deps() {
  # Best-effort: ensure git and CA/fetch tools so we can clone/update.
  if have git; then
    return 0
  fi
  PM="$(detect_pm)"
  log "git not found; attempting to install bootstrap prerequisites (pm=${PM:-unknown})..."
  case "$PM" in
    apk)
      (apk update && apk add --no-cache git ca-certificates curl wget bash) || warn "apk bootstrap install had issues"
      ;;
    apt)
      SUDO=""; [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && have sudo && SUDO="sudo"
      ($SUDO apt-get update && $SUDO apt-get install -y git ca-certificates curl wget) || warn "apt bootstrap install had issues"
      ;;
    pkg)
      (pkg update -y && pkg install -y git ca-certificates curl wget) || warn "pkg bootstrap install had issues"
      ;;
    dnf)
      SUDO=""; [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && have sudo && SUDO="sudo"
      ($SUDO dnf install -y git ca-certificates curl wget) || warn "dnf bootstrap install had issues"
      ;;
    yum)
      SUDO=""; [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && have sudo && SUDO="sudo"
      ($SUDO yum install -y git ca-certificates curl wget) || warn "yum bootstrap install had issues"
      ;;
    pacman)
      SUDO=""; [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && have sudo && SUDO="sudo"
      ($SUDO pacman -Sy --noconfirm git ca-certificates curl wget) || warn "pacman bootstrap install had issues"
      ;;
    zypper)
      SUDO=""; [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && have sudo && SUDO="sudo"
      ($SUDO zypper --non-interactive install git ca-certificates curl wget) || warn "zypper bootstrap install had issues"
      ;;
    brew)
      (brew install git) || warn "brew bootstrap install had issues"
      ;;
    *)
      warn "No supported package manager detected. Please install 'git' (and python3) manually, then re-run."
      ;;
  esac
}

print_ops_guidance() {
  log "Ops guidance: SQLite web mode requires --workers 1. Runtime data (DB/exports/invoices/PM_DATA_DIR) is preserved across updates/restarts."
  log "Pinned/reproducible install: set GIT_REF=<tag|commit|branch> (or TAG/COMMIT). For pinned bootstrap, fetch this script from raw/<ref>/scripts/install.sh."
  if [ "${PM_WEB_SECRET_KEY:-}" = "" ] && [ "${HOST:-127.0.0.1}" != "127.0.0.1" ] && [ "${HOST:-127.0.0.1}" != "localhost" ]; then
    warn "PM_WEB_SECRET_KEY is not set and HOST=$HOST is non-local. Set a strong random secret (e.g. openssl rand -hex 32)."
  fi
  if [ "${HOST:-127.0.0.1}" = "0.0.0.0" ] || [ "${HOST:-127.0.0.1}" = "::" ]; then
    warn "Non-local/LAN bind requested. Use HTTPS via a reverse proxy (Caddy/Nginx) for shared/network deployments."
  fi
  log "If web dependency builds fail (e.g. pydantic-core/Rust wheels on constrained environments), install build deps/Rust or run on a fuller host."
}

sha256_of() {
  _file="$1"
  if have sha256sum; then sha256sum "$_file" | awk '{print $1}'
  elif have shasum; then shasum -a 256 "$_file" | awk '{print $1}'
  elif have openssl; then openssl dgst -sha256 "$_file" | awk '{print $NF}'
  else return 1
  fi
}

fetch_setup_if_needed() {
  # If running inside an existing checkout with setup.sh, use it.
  if [ -f "$INSTALL_DIR/scripts/setup.sh" ]; then
    return 0
  fi
  # If local setup.sh missing (e.g. piped and clone failed), try to fetch from pinned ref/branch.
  FETCH_REF="$GIT_REF"
  [ -n "$FETCH_REF" ] || FETCH_REF="$BRANCH"
  SETUP_URL="https://raw.githubusercontent.com/Michaelhehelmy/spms/${FETCH_REF}/scripts/setup.sh"
  case "$SETUP_URL" in
    https://*) ;;
    *) err "Refusing to fetch setup.sh over a non-HTTPS URL: $SETUP_URL"; return 1 ;;
  esac
  TMP_SETUP="$(mktemp "${TMPDIR:-/tmp}/spms-setup.sh.XXXXXX")" || return 1
  if have curl; then
    curl -fsSL --proto '=https' --tlsv1.2 "$SETUP_URL" -o "$TMP_SETUP" || { rm -f "$TMP_SETUP"; return 1; }
  elif have wget; then
    wget -qO "$TMP_SETUP" "$SETUP_URL" || { rm -f "$TMP_SETUP"; return 1; }
  else
    rm -f "$TMP_SETUP"
    return 1
  fi
  if [ -n "$SETUP_SHA256" ]; then
    _actual=""
    if ! _actual="$(sha256_of "$TMP_SETUP")"; then _actual=""; fi
    if [ -z "$_actual" ] || [ "$_actual" != "$SETUP_SHA256" ]; then
      err "setup.sh SHA256 mismatch (expected $SETUP_SHA256, got ${_actual:-unavailable}); refusing to execute it."
      rm -f "$TMP_SETUP"
      return 1
    fi
    log "Verified setup.sh SHA256 ($SETUP_SHA256)."
  elif [ "$ALLOW_UNVERIFIED_SETUP" != "1" ]; then
    err "Refusing to execute an unverified remote setup.sh."
    err "Set SETUP_SHA256=<sha256 of scripts/setup.sh at the selected ref>, or ALLOW_UNVERIFIED_SETUP=1 to override."
    rm -f "$TMP_SETUP"
    return 1
  else
    warn "ALLOW_UNVERIFIED_SETUP=1: executing remote setup.sh without integrity verification."
  fi
  chmod +x "$TMP_SETUP" 2>/dev/null
  FETCHED_SETUP="$TMP_SETUP"
  return 0
}

main() {
  log "SPMS web bootstrap installer"
  log "repo=$REPO_URL dir=$INSTALL_DIR ref=$GIT_REF mode=$MODE action=$ACTION skip_web=$SKIP_WEB host=$HOST port=$PORT"

  install_bootstrap_deps
  if ! have git; then
    err "git is required but was not found/installed. Install git and re-run."
    exit 1
  fi

  # Idempotent clone or update (never delete runtime data dirs/files).
  if [ -d "$INSTALL_DIR/.git" ]; then
    log "Updating existing checkout in $INSTALL_DIR"
    [ -f "$INSTALL_DIR/.git/index.lock" ] && { warn "Removing stale .git/index.lock"; rm -f "$INSTALL_DIR/.git/index.lock"; }
    git -C "$INSTALL_DIR" merge --abort >/dev/null 2>&1
    git -C "$INSTALL_DIR" rebase --abort >/dev/null 2>&1
    git -C "$INSTALL_DIR" cherry-pick --abort >/dev/null 2>&1
    if ! git -C "$INSTALL_DIR" fetch --all --tags --prune; then
      warn "git fetch failed; continuing with existing local checkout."
    fi
    if [ "$REPAIR" = "1" ]; then
      warn "REPAIR=1: resetting local source to origin/$BRANCH (discards local source changes/untracked files inside repo; PM_DATA_DIR/external runtime data unaffected)"
      git -C "$INSTALL_DIR" checkout -B "$BRANCH" "origin/$BRANCH" || git -C "$INSTALL_DIR" checkout "$BRANCH" || { err "Repair checkout failed for branch '$BRANCH'."; exit 1; }
      git -C "$INSTALL_DIR" reset --hard "origin/$BRANCH" || { err "Repair reset failed."; exit 1; }
      git -C "$INSTALL_DIR" clean -fd >/dev/null 2>&1
      # if a different pinned ref was requested, checkout after repair
      if [ -n "$GIT_REF" ] && [ "$GIT_REF" != "$BRANCH" ]; then
        log "Checking out requested ref after repair: $GIT_REF"
        if git -C "$INSTALL_DIR" rev-parse --verify --quiet "refs/remotes/origin/$GIT_REF" >/dev/null; then
          git -C "$INSTALL_DIR" checkout -B "$GIT_REF" "origin/$GIT_REF" || git -C "$INSTALL_DIR" checkout "$GIT_REF"
        else
          git -C "$INSTALL_DIR" checkout "$GIT_REF" || { err "Failed to checkout ref '$GIT_REF' after repair."; exit 1; }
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
      # Best-effort: only fast-forward when on a local branch (avoid breaking detached pinned refs).
      if git -C "$INSTALL_DIR" symbolic-ref -q HEAD >/dev/null 2>&1; then
        git -C "$INSTALL_DIR" pull --ff-only || { err "git pull --ff-only failed. Rerun with REPAIR=1/FORCE_RESET=1 or resolve manually."; exit 1; }
      fi
    fi
  else
    log "Cloning into $INSTALL_DIR"
    mkdir -p "$(dirname "$INSTALL_DIR")"
    # Try a direct branch clone first for speed; fall back to full clone for tags/commits.
    if ! git clone --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR" 2>/dev/null; then
      git clone "$REPO_URL" "$INSTALL_DIR"
    fi
  fi

  # Checkout pinned ref (branch/tag/commit) safely and idempotently (skip if repair already handled).
  if [ -n "$GIT_REF" ] && [ -d "$INSTALL_DIR/.git" ]; then
    if [ "$REPAIR" = "1" ] && [ "$GIT_REF" = "$BRANCH" ]; then
      :
    elif [ "$REPAIR" = "1" ] && [ "$GIT_REF" != "$BRANCH" ]; then
      : # handled after repair above
    else
      log "Checking out requested ref: $GIT_REF"
      git -C "$INSTALL_DIR" fetch --all --tags --prune >/dev/null 2>&1
      if git -C "$INSTALL_DIR" rev-parse --verify --quiet "refs/remotes/origin/$GIT_REF" >/dev/null; then
        git -C "$INSTALL_DIR" checkout -B "$GIT_REF" "origin/$GIT_REF" || git -C "$INSTALL_DIR" checkout "$GIT_REF"
      else
        git -C "$INSTALL_DIR" checkout "$GIT_REF" || {
          err "Failed to checkout ref '$GIT_REF'. Verify branch/tag/commit exists."
          exit 1
        }
      fi
    fi
  fi

  SETUP="$INSTALL_DIR/scripts/setup.sh"
  if [ ! -f "$SETUP" ]; then
    warn "setup.sh not found in checkout; attempting to fetch from GitHub..."
    FETCHED_SETUP=""
    if fetch_setup_if_needed && [ -n "${FETCHED_SETUP:-}" ] && [ -f "$FETCHED_SETUP" ]; then
      SETUP="$FETCHED_SETUP"
    else
      err "Could not locate scripts/setup.sh. Check repo/ref and network access."
      exit 1
    fi
  fi

  print_ops_guidance

  # Export config for setup script (preserve runtime data on updates).
  export REPO_URL INSTALL_DIR BRANCH GIT_REF TAG COMMIT MODE ACTION SKIP_WEB HOST PORT
  [ -n "${INSTALL_DEV:-}" ] && export INSTALL_DEV
  [ -n "${RUN_TESTS:-}" ] && export RUN_TESTS
  [ -n "${PYTHON:-}" ] && export PYTHON
  [ -n "${PM_DATA_DIR:-}" ] && export PM_DATA_DIR
  [ -n "${PM_WEB_SECRET_KEY:-}" ] && export PM_WEB_SECRET_KEY
  # Explicit opt-in only: setup.sh may fall back to unpinned requirements.txt.
  export ALLOW_UNPINNED_FALLBACK

  log "Running setup script..."
  rc=0
  sh "$SETUP" || rc=$?
  if [ -n "${FETCHED_SETUP:-}" ]; then rm -f "$FETCHED_SETUP"; fi
  # If setup returned (e.g. ACTION=setup), optionally offer native build/report for maintainers/community.
  if [ "${BUILD_NATIVE:-ask}" != "0" ] && [ -f "$INSTALL_DIR/scripts/community_native_build.sh" ]; then
    case "${BUILD_NATIVE:-ask}" in
      1|yes|YES|y|Y) ans=y ;;
      ask)
        ans=""
        if [ -t 0 ]; then
          printf '%s' 'Build a native app for this OS now and prepare a sanitized report to share with the maintainer? [y/N]: '
          read -r ans || ans=""
        elif [ -r /dev/tty ]; then
          printf '%s' 'Build a native app for this OS now and prepare a sanitized report to share with the maintainer? [y/N]: ' > /dev/tty
          read -r ans < /dev/tty || ans=""
        else
          ans=""
        fi
        ;;
      *) ans="" ;;
    esac
    case "$ans" in
      y|Y|yes|YES)
        log "Starting community native build (best-effort, may take a while; requires compiler/toolchain)..."
        (cd "$INSTALL_DIR" && sh scripts/community_native_build.sh) || warn "Community native build step failed (you can retry later with: sh scripts/community_native_build.sh)."
        ;;
    esac
  fi
  exit $rc
}

main "$@"