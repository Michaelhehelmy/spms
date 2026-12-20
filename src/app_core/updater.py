"""In-app update checks and safe self-update (git-based installs).

Preserves runtime/user data: DB, exports, invoices, and configured data dirs live
under paths.DATA_DIR / PM_DATA_DIR and are ignored or untracked by git in normal
installs. Updates only fast-forward tracked source files.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths

APP_VERSION = "1.0.0"
REPO_SLUG = "Michaelhehelmy/spms"
REPO_URL = f"https://github.com/{REPO_SLUG}"
API_COMMITS_URL = f"https://api.github.com/repos/{REPO_SLUG}/commits"
DEFAULT_BRANCH = "main"
USER_AGENT = "spms-updater"
API_RELEASE_LATEST_URL = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")
_UPDATE_CACHE: dict[str, Any] = {"checked_at_ts": 0.0, "result": None}


def _validate_ref(name: str, value: str) -> str:
    v = str(value or "").strip()
    if not v or not _SAFE_REF_RE.match(v) or v.startswith("-") or ".." in v or v.endswith(".lock"):
        raise ValueError(f"Invalid {name}: {value!r}")
    return v


def _project_root() -> Path:
    try:
        return Path(paths.PROJECT_ROOT)
    except Exception:
        try:
            import sys

            if bool(getattr(sys, "frozen", False)) or "__compiled__" in globals():
                exe = Path(getattr(sys, "executable", "") or "").resolve()
                if str(exe):
                    return exe.parent
        except Exception:
            pass
        return Path(__file__).resolve().parents[2]


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(int(value if value is not None else default), hi))
    except Exception:
        return default


def _redact_git_text(text: Any) -> str:
    """Redact remote credentials from git output (stdout/stderr/errors)."""
    try:
        return _redact_remote_url(str(text or "")) or ""
    except Exception:
        return "<redacted>"


def _run_git(args: list[str], cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
    cwd = cwd or _project_root()
    t = _clamp_int(timeout, 20, 1, 300)
    env = os.environ.copy()
    # non-interactive, no prompts/pagers; avoids hangs in web/CLI contexts
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_PAGER", "cat")
    try:
        p = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=t,
            check=False,
            env=env,
        )
        return p.returncode, _redact_git_text((p.stdout or "").strip()), _redact_git_text((p.stderr or "").strip())
    except FileNotFoundError:
        return 127, "", "git not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"git command timed out after {t}s"
    except Exception as e:
        return 1, "", _redact_git_text(e)


def _redact_remote_url(url: str | None) -> str | None:
    if not url:
        return url
    try:
        u = str(url)
        # redact credentials in URLs like https://user:token@host/repo.git
        u = re.sub(r"(https?://)([^/@\s]+)@", r"\1<redacted>@", u)
        u = re.sub(r"(ssh://)([^/@\s]+)@", r"\1<redacted>@", u)
        return u
    except Exception:
        return "<redacted>"


def get_local_state(redact_remote: bool = True) -> dict[str, Any]:
    root = _project_root()
    state: dict[str, Any] = {
        "app_version": APP_VERSION,
        "project_root": str(root),
        "is_git_repo": (root / ".git").exists(),
        "branch": None,
        "commit": None,
        "commit_short": None,
        "commit_date": None,
        "commit_subject": None,
        "dirty": None,
        "remote": None,
        "data_dir": str(getattr(paths, "DATA_DIR", "")),
        "db_path": str(getattr(paths, "DB_PATH", "")),
    }
    if not state["is_git_repo"]:
        return state
    rc, out, _ = _run_git(["rev-parse", "HEAD"])
    if rc == 0 and out:
        state["commit"] = out
        state["commit_short"] = out[:7]
    rc, out, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
    if rc == 0:
        state["branch"] = out or None
    rc, out, _ = _run_git(["log", "-1", "--format=%ci|%s"])
    if rc == 0 and out:
        parts = out.split("|", 1)
        state["commit_date"] = parts[0].strip() if parts else None
        state["commit_subject"] = parts[1].strip() if len(parts) > 1 else None
    rc, out, _ = _run_git(["status", "--porcelain"])
    if rc == 0:
        state["dirty"] = bool(out.strip())
    rc, out, _ = _run_git(["remote", "get-url", "origin"])
    if rc == 0:
        state["remote"] = _redact_remote_url(out) if redact_remote else (out or None)
    return state


def _github_get(url: str, timeout: int = 12) -> Any:
    # Fixed-host transport: only api.github.com over https is ever contacted;
    # the caller-supplied path is appended to that constant origin.
    import http.client
    from urllib.parse import urlparse

    parsed = urlparse(str(url))
    if parsed.scheme != "https" or parsed.hostname != "api.github.com" or parsed.username or parsed.password:
        raise ValueError(f"Refusing non-GitHub API URL: {parsed.scheme}://{parsed.hostname}")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # Hard timeout to avoid hanging on network issues
    t = _clamp_int(timeout, 12, 1, 30)
    conn = http.client.HTTPSConnection("api.github.com", timeout=t)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", errors="replace")
        if resp.status >= 400:
            import io as _io
            from email.message import Message as _Message

            raise urllib.error.HTTPError(
                url, resp.status, f"GitHub API HTTP {resp.status}", _Message(), _io.BytesIO(data.encode())
            )
    finally:
        conn.close()
    return json.loads(data)


def _parse_version_tag(tag: str | None) -> tuple:
    """Best-effort semantic-ish version parser for tags like v1.2.3."""
    s = str(tag or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    parts = []
    for p in re.split(r"[.\-+_]", s):
        if p.isdigit():
            parts.append(int(p))
        else:
            m = re.match(r"(\d+)", p)
            if m:
                parts.append(int(m.group(1)))
    return tuple(parts) if parts else (0,)


def _shape_release_asset(asset: Any) -> dict[str, Any] | None:
    if not isinstance(asset, dict):
        return None
    return {
        "name": asset.get("name"),
        "browser_download_url": asset.get("browser_download_url"),
        "size": asset.get("size"),
        "content_type": asset.get("content_type"),
    }


def get_latest_release(timeout: int = 12) -> dict[str, Any]:
    """Fetch latest GitHub release metadata (read-only)."""
    timeout = _clamp_int(timeout, 12, 2, 30)
    data = _github_get(API_RELEASE_LATEST_URL, timeout=timeout)
    if not isinstance(data, dict):
        raise ValueError("Unexpected release response")
    tag = data.get("tag_name") or data.get("name")
    assets = [a for a in (_shape_release_asset(x) for x in (data.get("assets") or [])) if a]
    return {
        "tag_name": tag,
        "name": data.get("name"),
        "html_url": data.get("html_url"),
        "published_at": data.get("published_at"),
        "body": data.get("body"),
        "assets": assets,
        "prerelease": bool(data.get("prerelease")),
        "draft": bool(data.get("draft")),
    }


def _default_update_interval_sec() -> int:
    try:
        # optional setting; fall back to 6h
        from .services import get_setting

        v = get_setting("auto_update_check_interval_hours", "6")
        hours = float(v)
        if hours <= 0:
            return 0
        return int(max(300, min(hours * 3600, 7 * 24 * 3600)))
    except Exception:
        return 6 * 3600


def auto_update_checks_enabled() -> bool:
    try:
        from .services import get_setting

        v = str(get_setting("auto_check_updates", "true") or "true").strip().lower()
        return v in ("1", "true", "yes", "on")
    except Exception:
        return True


def _new_update_notice(now: float | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "checked_at_ts": time.time() if now is None else now,
        "update_available": False,
        "kind": "none",  # git|release|none
        "message": "",
        "url": f"{REPO_URL}/releases/latest",
        "latest_release": None,
        "git": None,
        "local": None,
        "error": None,
    }


def _notice_cache_fresh(now: float | None = None) -> bool:
    interval = _default_update_interval_sec()
    if interval <= 0 or _UPDATE_CACHE.get("result") is None:
        return False
    age = (time.time() if now is None else now) - float(_UPDATE_CACHE.get("checked_at_ts") or 0.0)
    return age < interval


def _remaining_timeout(deadline: float) -> int:
    """Clamped seconds left before a hard deadline (min 1s for the network client)."""
    return max(1, min(30, int(deadline - time.monotonic())))


def get_cached_update_notice(force: bool = False, timeout: int = 8) -> dict[str, Any]:
    """Cached update notification for web UI.

    Non-force calls are cache-only and never touch the network: they return the
    cached notice (even when stale) or a local placeholder, so render paths
    cannot block on git/network checks. Use ``force=True`` for a synchronous
    check or :func:`maybe_refresh_update_notice` to refresh in the background.
    """
    now = time.time()
    cached = _UPDATE_CACHE.get("result")
    if not force:
        if cached is not None:
            return cached
        notice = _new_update_notice(now)
        notice["local"] = get_local_state()
        if not auto_update_checks_enabled():
            notice["message"] = "Automatic update checks are disabled."
        else:
            notice["message"] = "Update check pending."
            notice["pending"] = True
        return notice

    # Force path: bounded network work with a hard overall deadline.
    deadline = time.monotonic() + _clamp_int(timeout, 8, 2, 30)
    local = get_local_state()
    notice: dict[str, Any] = _new_update_notice(now)
    notice["local"] = local

    # Prefer git-based check when in a git repo (source/dev installs)
    try:
        if local.get("is_git_repo"):
            git = check_for_updates(timeout=_remaining_timeout(deadline))
            notice["git"] = {
                "ok": git.get("ok"),
                "update_available": bool(git.get("update_available")),
                "commits_behind": git.get("commits_behind"),
                "latest": git.get("latest"),
                "compare_url": git.get("compare_url"),
                "error": git.get("error"),
            }
            if git.get("ok") and git.get("update_available"):
                n = git.get("commits_behind")
                notice["update_available"] = True
                notice["kind"] = "git"
                notice["message"] = (
                    f"Update available ({n} commit(s) behind)." if n is not None else "Update available."
                )
                notice["url"] = git.get("compare_url") or notice["url"]
            elif not git.get("ok") and git.get("error"):
                notice["error"] = git.get("error")
    except Exception as e:
        notice["error"] = str(e)

    # Also check latest release (useful for packaged/native installs and release notifications)
    try:
        rel = get_latest_release(timeout=_remaining_timeout(deadline))
        notice["latest_release"] = {
            "tag_name": rel.get("tag_name"),
            "name": rel.get("name"),
            "html_url": rel.get("html_url"),
            "published_at": rel.get("published_at"),
            "assets": rel.get("assets") or [],
        }
        if rel.get("html_url"):
            notice["url"] = rel.get("html_url")
        latest_tag = rel.get("tag_name") or rel.get("name")
        if latest_tag:
            if not notice["update_available"]:
                local_v = _parse_version_tag(APP_VERSION)
                remote_v = _parse_version_tag(latest_tag)
                if remote_v > local_v and remote_v != (0,):
                    notice["update_available"] = True
                    notice["kind"] = "release"
                    notice["message"] = f"New release available: {latest_tag}."
                elif (
                    remote_v == (0,)
                    and local_v == (0,)
                    and str(latest_tag).strip()
                    and str(latest_tag).strip() not in (APP_VERSION, "")
                ):
                    notice["update_available"] = True
                    notice["kind"] = "release"
                    notice["message"] = f"New release available: {latest_tag}."
            if notice["kind"] == "git" and latest_tag and str(latest_tag).strip():
                notice["message"] = notice["message"] + f" Latest release: {latest_tag}."
    except Exception as e:
        if not notice.get("error"):
            notice["error"] = str(e)

    notice["ok"] = bool(
        notice.get("update_available") or not notice.get("error") or notice.get("git") or notice.get("latest_release")
    )
    _UPDATE_CACHE["checked_at_ts"] = now
    _UPDATE_CACHE["result"] = notice
    return notice


def refresh_update_notice(timeout: int = 8) -> dict[str, Any]:
    """Synchronously refresh the cached notice (network path; keep off render paths)."""
    return get_cached_update_notice(force=True, timeout=timeout)


_UPDATE_CHECK_LOCK = threading.Lock()
_UPDATE_CHECK_IN_FLIGHT = False


def update_check_in_flight() -> bool:
    with _UPDATE_CHECK_LOCK:
        return _UPDATE_CHECK_IN_FLIGHT


def maybe_refresh_update_notice(timeout: int = 8) -> bool:
    """Start a background refresh when the cache is missing/stale; never blocks.

    Returns True when a refresh thread was started. Render paths should call
    this instead of forcing a synchronous git/network check.
    """
    global _UPDATE_CHECK_IN_FLIGHT
    if not auto_update_checks_enabled() or _notice_cache_fresh():
        return False
    with _UPDATE_CHECK_LOCK:
        if _UPDATE_CHECK_IN_FLIGHT:
            return False
        _UPDATE_CHECK_IN_FLIGHT = True

    def _worker() -> None:
        global _UPDATE_CHECK_IN_FLIGHT
        try:
            get_cached_update_notice(force=True, timeout=timeout)
        except Exception:
            pass
        finally:
            with _UPDATE_CHECK_LOCK:
                _UPDATE_CHECK_IN_FLIGHT = False

    threading.Thread(target=_worker, name="spms-update-check", daemon=True).start()
    return True


def check_for_updates(branch: str = DEFAULT_BRANCH, limit: int = 20, timeout: int = 12) -> dict[str, Any]:
    """Check GitHub for newer commits and return changelog/details. Read-only."""
    local = get_local_state()
    result: dict[str, Any] = {
        "ok": True,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "local": local,
        "remote_branch": branch,
        "update_available": False,
        "latest": None,
        "commits_behind": None,
        "changelog": [],
        "compare_url": None,
        "error": None,
        "notes": [],
    }
    result["notes"].append(
        "Runtime data (DB, exports, invoices, PM_DATA_DIR/DATA_DIR) is preserved during updates/backups/restores."
    )
    try:
        branch = _validate_ref("branch", branch)
        result["remote_branch"] = branch
    except Exception as e:
        result["ok"] = False
        result["error"] = str(e)
        return result
    timeout = _clamp_int(timeout, 12, 2, 30)
    local_commit = local.get("commit")
    try:
        safe_limit = _clamp_int(limit, 20, 1, 100)
        q = urllib.parse.urlencode({"sha": branch, "per_page": str(safe_limit)})
        commits = _github_get(f"{API_COMMITS_URL}?{q}", timeout=timeout)
    except Exception as e:
        result["ok"] = False
        result["error"] = f"Could not check for updates: {e}"
        result["notes"].append(
            "Update check needs network access to GitHub (or configure GITHUB_TOKEN/GH_TOKEN if rate-limited)."
        )
        if not local.get("is_git_repo"):
            result["notes"].append(
                "Not a git-based install: auto-update/apply is unavailable; reinstall from the latest release/installer to update source while preserving runtime data."
            )
        return result

    if not isinstance(commits, list) or not commits:
        result["ok"] = False
        result["error"] = "No commits returned from GitHub."
        return result

    latest = commits[0] if isinstance(commits[0], dict) else {}
    latest_sha = latest.get("sha")
    latest_info = {
        "commit": latest_sha,
        "commit_short": (latest_sha or "")[:7] if latest_sha else None,
        "date": (((latest.get("commit") or {}).get("author") or {}).get("date")),
        "subject": (((latest.get("commit") or {}).get("message") or "").splitlines() or [""])[0],
        "url": latest.get("html_url"),
    }
    result["latest"] = latest_info
    if local_commit and latest_sha:
        result["compare_url"] = f"{REPO_URL}/compare/{local_commit[:7]}...{latest_sha[:7]}"

    # Build changelog: commits from newest down to (but not including) local commit, if found.
    changelog = []
    found_local = False
    for c in commits:
        if not isinstance(c, dict):
            continue
        sha = c.get("sha") or ""
        if local_commit and sha == local_commit:
            found_local = True
            break
        msg = (c.get("commit") or {}).get("message") or ""
        subject = (msg.splitlines() or [""])[0].strip()
        body_lines = [ln.rstrip() for ln in (msg.splitlines()[1:] if len(msg.splitlines()) > 1 else []) if ln.strip()]
        changelog.append(
            {
                "commit": sha,
                "commit_short": sha[:7] if sha else "",
                "date": (((c.get("commit") or {}).get("author") or {}).get("date")),
                "author": (((c.get("commit") or {}).get("author") or {}).get("name")),
                "subject": subject,
                "details": body_lines[:6],
                "url": c.get("html_url"),
            }
        )

    if local_commit and latest_sha and local_commit == latest_sha:
        result["update_available"] = False
        result["commits_behind"] = 0
        result["changelog"] = []
        result["notes"].append("You are up to date.")
    elif local_commit and found_local:
        result["update_available"] = len(changelog) > 0
        result["commits_behind"] = len(changelog)
        result["changelog"] = changelog
    elif local_commit and not found_local:
        # Local commit not in recent history: could be ahead, diverged, or far behind.
        result["update_available"] = True if latest_sha != local_commit else False
        result["commits_behind"] = None
        result["changelog"] = changelog  # recent commits as context
        result["notes"].append(
            "Local version not found in recent remote history (ahead, diverged, or many commits behind). Review changes before updating."
        )
    else:
        result["update_available"] = bool(latest_sha)
        result["commits_behind"] = None
        result["changelog"] = changelog
        result["notes"].append("Local git commit unknown; showing recent remote changes.")

    return result


_UPDATE_LOCK_FILENAME = "update.lock"


class MaintenanceLockBusy(RuntimeError):
    """Another maintenance/update operation already holds the lock."""


@contextmanager
def _maintenance_lock(name: str = _UPDATE_LOCK_FILENAME):
    """Exclusive, non-blocking file lock under DATA_DIR for update/maintenance work.

    Runtime data lives in DATA_DIR (never tracked by git), so the lock file is
    untouched by the update itself and serializes concurrent update attempts
    across threads/processes.
    """
    lock_dir = Path(paths.DATA_DIR)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / name
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows installs
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise MaintenanceLockBusy(
                f"Another update or maintenance task is already running (lock: {lock_path})."
            ) from exc
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"pid={os.getpid()}\n".encode("ascii", "ignore"))
        except OSError:
            pass
        yield lock_path
    finally:
        if locked:
            try:
                if os.name == "nt":  # pragma: no cover - exercised on Windows installs
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _runtime_db_has_data(path: Path) -> bool:
    """True when the runtime DB exists and holds at least one user table.

    An empty/schema-less SQLite file has no runtime data worth protecting;
    anything that cannot be inspected is treated as data (fail closed).
    """
    import sqlite3

    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=2.0)
        row = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()
        return bool(row and int(row[0]) > 0)
    except Exception:
        return True
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _pre_update_backup() -> dict[str, Any]:
    """Verified backup of runtime data before the source tree is mutated.

    A missing or empty runtime DB means there is nothing to protect yet
    (ok/skipped); every other failure is fatal for the caller.
    """
    try:
        from . import db as _db

        source = Path(_db.effective_db_path())
        if not source.exists():
            return {"ok": True, "skipped": True, "reason": f"no runtime database at {source}"}
        if not _runtime_db_has_data(source):
            return {"ok": True, "skipped": True, "reason": f"runtime database at {source} is empty"}
        from . import doctor

        backup = doctor.create_backup()
    except Exception as exc:
        return {"ok": False, "error": _redact_git_text(exc)}
    return {
        "ok": bool(backup.get("ok")),
        "backup_path": backup.get("backup_path"),
        "sha256": backup.get("sha256"),
        "verified": bool((backup.get("verified") or {}).get("ok")),
        "error": _redact_git_text(backup.get("error") or backup.get("warning")),
    }


def _apply_update_locked(branch: str, root: Path, res: dict[str, Any]) -> dict[str, Any]:
    backup = _pre_update_backup()
    res["backup"] = backup
    if not backup.get("ok"):
        res["error"] = f"Pre-update backup failed: {backup.get('error') or 'unknown error'}"
        res["local_after"] = get_local_state()
        return res
    for name, args in [
        ("fetch", ["fetch", "--prune", "origin", branch, "--tags"]),
        ("pull", ["pull", "--ff-only", "origin", branch]),
    ]:
        rc, out, err = _run_git(args, cwd=root, timeout=180)
        res["steps"].append({"step": name, "rc": rc, "stdout": out, "stderr": err})
        if rc != 0:
            msg = err or out or f"{name} failed"
            res["error"] = f"Update failed during {name}: {msg}"
            res["local_after"] = get_local_state()
            return res

    res["ok"] = True
    res["restart_required"] = True
    res["local_after"] = get_local_state()
    return res


def apply_update(branch: str = DEFAULT_BRANCH) -> dict[str, Any]:
    """Safely update a git-based install (fast-forward only). Preserves data dirs/DB."""
    local = get_local_state()
    root = _project_root()
    res: dict[str, Any] = {
        "ok": False,
        "steps": [],
        "local_before": local,
        "local_after": None,
        "error": None,
        "restart_required": False,
        "preserved": [
            str(getattr(paths, "DATA_DIR", "")),
            "property_manager.db / exports / invoices (ignored runtime data)",
        ],
        "notes": [
            "A verified pre-update backup is created automatically; the update aborts if it fails.",
            "Update uses 'git pull --ff-only' and does not modify ignored runtime data (DB, exports, invoices, PM_DATA_DIR).",
            "Stop or schedule a maintenance window if needed; run web with --workers 1 (SQLite).",
            "Restart the app/service after a successful update and run doctor/health checks.",
        ],
    }
    try:
        branch = _validate_ref("branch", branch)
    except Exception as e:
        res["error"] = str(e)
        return res
    if not local.get("is_git_repo"):
        res["error"] = (
            "Not a git installation; cannot auto-update. Reinstall/update from a supported release while preserving runtime data (DB/exports/invoices/PM_DATA_DIR)."
        )
        return res
    if local.get("dirty"):
        res["error"] = (
            "Local source has uncommitted changes. Commit/stash/discard them before updating to avoid conflicts or data/source drift."
        )
        return res
    if local.get("branch") and local.get("branch") not in ("HEAD", branch):
        res["notes"].append(
            f"Current branch is '{local.get('branch')}'; update will fetch/pull origin/{branch} via fast-forward only."
        )

    try:
        with _maintenance_lock():
            return _apply_update_locked(branch, root, res)
    except MaintenanceLockBusy as e:
        res["error"] = str(e)
        return res
