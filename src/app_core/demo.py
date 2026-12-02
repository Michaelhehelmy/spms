"""Demo mode scaffold (C4).

Additive helpers for demo-mode detection, diagnostics, and guarded actions.
Default behavior is unchanged when not in demo mode.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from . import mode, paths

# Actions that must not run in demo mode (destructive or secret-bearing).
DEMO_BLOCKED_ACTIONS: set[str] = {
    "update_apply",
    "restore_backup",
    "factory_reset",
    "secret_rotation",
    "export_data",
    "destructive_action",
}


def is_demo_mode() -> bool:
    """Return True when the app is running in demo mode. Delegates to mode."""
    return bool(mode.is_demo())


def demo_diagnostics() -> dict[str, Any]:
    """Small, safe diagnostics snapshot for demo mode."""
    seed = get_demo_seed_path()
    seed_path = str(seed) if seed is not None else None
    seed_exists = bool(seed.exists()) if seed is not None else False
    return {
        "demo_mode": is_demo_mode(),
        "mode": mode.get_mode(),
        "blocked_actions": sorted(DEMO_BLOCKED_ACTIONS),
        "demo_seed_path": seed_path,
        "demo_seed_exists": seed_exists,
        "data_dir": str(paths.DATA_DIR),
        "db_path": str(paths.DB_PATH),
    }


def demo_guard(action: str) -> tuple[bool, str]:
    """Return (allowed, reason) for an action under current mode.

    In demo mode, dangerous actions are blocked. In local/cloud modes, allowed.
    """
    action_name = str(action or "").strip()
    if is_demo_mode() and action_name in DEMO_BLOCKED_ACTIONS:
        return False, f"Action '{action_name}' is blocked in demo mode"
    return True, "allowed"


def _resolve_demo_seed_path(seed_db_path: str | Path | None = None) -> Path | None:
    if seed_db_path is not None:
        raw = str(seed_db_path).strip()
        if not raw:
            return None
        p = Path(raw).expanduser()
        try:
            return p.resolve(strict=False)
        except Exception:
            return p.absolute()

    env = os.environ.get("SPMS_DEMO_SEED_DB", "").strip()
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env).expanduser())
    # Common default locations (project/data scoped).
    candidates.append(Path(paths.PROJECT_ROOT) / "data" / "demo_seed.db")
    candidates.append(Path(paths.DATA_DIR) / "demo_seed.db")
    candidates.append(Path(paths.PROJECT_ROOT) / "demo_seed.db")

    for c in candidates:
        try:
            rp = c.resolve(strict=False)
        except Exception:
            rp = c.absolute()
        if rp.exists() and rp.is_file():
            return rp
    # If nothing exists, return the first sensible default for diagnostics.
    try:
        return (Path(paths.PROJECT_ROOT) / "data" / "demo_seed.db").resolve(strict=False)
    except Exception:
        return Path(paths.PROJECT_ROOT) / "data" / "demo_seed.db"


def get_demo_seed_path(seed_db_path: str | Path | None = None) -> Path | None:
    """Return the resolved demo seed DB path (may not exist)."""
    return _resolve_demo_seed_path(seed_db_path)


def _is_within(path: Path, root: Path) -> bool:
    try:
        p = path.resolve(strict=False)
        r = root.resolve(strict=False)
        return p == r or r in p.parents
    except Exception:
        return False


def reset_demo_db(seed_db_path: str | Path | None = None) -> dict[str, Any]:
    """Reset the demo DB by copying a seed DB over the active DB.

    Safety checks:
    - only allowed in demo mode
    - only operates on DB_PATH within DATA_DIR
    - seed must exist and be a file
    - refuses to overwrite outside demo data dir
    """
    if not is_demo_mode():
        raise PermissionError("reset_demo_db is only allowed in demo mode")

    paths.ensure_data_dirs()
    data_dir = Path(paths.DATA_DIR).resolve(strict=False)
    db_path = Path(paths.DB_PATH).resolve(strict=False)

    if not _is_within(db_path, data_dir):
        raise PermissionError(f"Refusing to reset DB outside DATA_DIR: {db_path}")
    # Extra guard: never operate outside the resolved runtime data dir.
    if db_path == data_dir:
        raise PermissionError("Refusing to reset DB: DB_PATH resolves to DATA_DIR")

    seed = _resolve_demo_seed_path(seed_db_path)
    if seed is None:
        raise FileNotFoundError("No demo seed path resolved")
    seed = seed.resolve(strict=False)
    if not seed.exists() or not seed.is_file():
        raise FileNotFoundError(f"Demo seed DB not found: {seed}")
    if seed == db_path:
        raise ValueError("Demo seed path must differ from DB_PATH")
    # Do not allow seed to be the target outside data dir (target already checked),
    # and avoid copying from obviously unsafe locations like filesystem root.
    if seed.parent == seed:
        raise ValueError(f"Unsafe demo seed path: {seed}")

    # Close active DB connection if present, then replace file.
    try:
        from . import db as dbmod

        try:
            dbmod.close()
        except Exception:
            pass
        try:
            dbmod._conn = None  # type: ignore[attr-defined]
        except Exception:
            pass
    except Exception:
        # If db module cannot be imported, proceed with file copy; caller owns risk.
        pass

    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Copy to temp then replace for a bit more safety.
    tmp_path = db_path.with_name(db_path.name + ".reset_tmp")
    try:
        shutil.copy2(seed, tmp_path)
        os.replace(tmp_path, db_path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass

    return {
        "ok": True,
        "demo_mode": True,
        "db_path": str(db_path),
        "seed_path": str(seed),
    }
