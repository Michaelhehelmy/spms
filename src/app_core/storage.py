"""Storage abstraction (C3).

Minimal backend interface with a local-filesystem default. Additive only;
existing code paths are not refactored to use it yet.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from . import paths


@runtime_checkable
class StorageBackend(Protocol):
    """Minimal storage contract used by higher-level services."""

    def put_bytes(self, key: str, data: bytes) -> str:
        """Store bytes at key. Returns a backend-local reference (path/url)."""

    def get_bytes(self, key: str) -> bytes:
        """Read bytes for key. Raises FileNotFoundError if missing."""

    def exists(self, key: str) -> bool:
        """Return True if key exists."""

    def delete(self, key: str) -> bool:
        """Delete key if present. Returns True if something was deleted."""

    def path(self, key: str) -> str:
        """Return a local filesystem path for key (or a backend-specific path string)."""

    def url(self, key: str) -> str:
        """Return a URL/path reference for key."""

    def list(self, prefix: str = "") -> list[str]:
        """List keys under prefix."""


def _normalize_key(key: str) -> str:
    raw = str(key or "").replace("\x00", "").strip().replace("\\", "/")
    # Collapse leading slashes and dot segments; keep it simple and safe.
    parts: list[str] = []
    for part in raw.split("/"):
        part = part.strip()
        if not part or part == ".":
            continue
        if part == "..":
            # Do not allow traversal; skip to keep within root.
            continue
        parts.append(part)
    return "/".join(parts)


class LocalFSStorage:
    """Local filesystem storage rooted under runtime data directories.

    Keys may be plain relative paths (resolved under DATA_DIR) or may target
    known subroots via prefixes like "exports/..." and "invoices/...".
    """

    def __init__(self, base_dir: str | Path | None = None):
        self.base_dir = Path(base_dir) if base_dir is not None else Path(paths.DATA_DIR)
        # Expose canonical runtime dirs (default layout under DATA_DIR).
        self.data_dir = Path(paths.DATA_DIR)
        self.export_dir = Path(paths.EXPORT_DIR)
        self.invoice_dir = Path(paths.INVOICE_DIR)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        norm = _normalize_key(key)
        base = self.base_dir.resolve()
        target = (base / norm).resolve() if norm else base
        # Confine to base dir.
        if target != base and base not in target.parents:
            raise ValueError(f"Storage key escapes base dir: {key!r}")
        return target

    def put_bytes(self, key: str, data: bytes) -> str:
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(data))
        return str(target)

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve(key)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(str(target))
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        target = self._resolve(key)
        return target.exists()

    def delete(self, key: str) -> bool:
        target = self._resolve(key)
        if target.exists() and target.is_file():
            target.unlink()
            return True
        if target.exists() and target.is_dir():
            # Minimal: do not recursively delete dirs; only files.
            return False
        return False

    def path(self, key: str) -> str:
        return str(self._resolve(key))

    def url(self, key: str) -> str:
        # Local default: URL is the local path.
        return self.path(key)

    def list(self, prefix: str = "") -> list[str]:
        norm = _normalize_key(prefix)
        base = self.base_dir.resolve()
        root = self._resolve(norm) if norm else base
        if not root.exists():
            return []
        if root.is_file():
            rel = root.resolve().relative_to(base).as_posix()
            return [rel]
        out: list[str] = []
        for p in sorted(root.rglob("*")):
            if p.is_file():
                try:
                    out.append(p.resolve().relative_to(base).as_posix())
                except Exception:
                    continue
        return out

    def list_prefix(self, prefix: str = "") -> list[str]:
        """Alias for list(prefix=...)."""
        return self.list(prefix)


_default_storage: StorageBackend | None = None


def get_storage() -> StorageBackend:
    """Return the configured storage backend (local default)."""
    global _default_storage
    if _default_storage is None:
        # Use paths.DATA_DIR as base so exports/invoices/data are addressable.
        paths.ensure_data_dirs()
        _default_storage = LocalFSStorage(base_dir=paths.DATA_DIR)
    return _default_storage


def reset_storage_for_tests() -> None:
    """Test helper to clear the cached default backend."""
    global _default_storage
    _default_storage = None
