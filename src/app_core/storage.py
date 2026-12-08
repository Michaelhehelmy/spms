"""Storage abstraction (C3/C1 cloud prep).

Minimal backend interface with a local-filesystem default. Additive only;
existing code paths are not refactored to use it yet.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Protocol, runtime_checkable

from . import paths, tenant

STORAGE_BACKEND_ENV = "SPMS_STORAGE_BACKEND"  # local|r2
R2_BUCKET_ENV = "SPMS_R2_BUCKET"
R2_ENDPOINT_ENV = "SPMS_R2_ENDPOINT_URL"
R2_ACCESS_KEY_ENV = "SPMS_R2_ACCESS_KEY_ID"
R2_SECRET_KEY_ENV = "SPMS_R2_SECRET_ACCESS_KEY"
R2_REGION_ENV = "SPMS_R2_REGION"


@runtime_checkable
class StorageBackend(Protocol):
    """Minimal storage contract used by higher-level services."""

    def put_bytes(self, key: str, data: bytes) -> str:
        """Store bytes at key. Returns a backend-local reference (path/url)."""
        ...

    def get_bytes(self, key: str) -> bytes:
        """Read bytes for key. Raises FileNotFoundError if missing."""
        ...

    def exists(self, key: str) -> bool:
        """Return True if key exists."""
        ...

    def delete(self, key: str) -> bool:
        """Delete key if present. Returns True if something was deleted."""
        ...

    def path(self, key: str) -> str:
        """Return a local filesystem path for key (or a backend-specific path string)."""
        ...

    def url(self, key: str) -> str:
        """Return a URL/path reference for key."""
        ...

    def list(self, prefix: str = "") -> list[str]:
        """List keys under prefix."""
        ...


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


class R2StorageBackend:
    """Cloudflare R2/S3-compatible storage backend (optional dependency).

    Active only when explicitly configured and boto3 is available. No hard dependency.
    Local default remains unchanged.
    """

    name = "r2"

    def __init__(
        self,
        *,
        bucket: str | None = None,
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        region: str | None = None,
    ):
        self.bucket = (bucket if bucket is not None else os.environ.get(R2_BUCKET_ENV, "")).strip()
        self.endpoint_url = (endpoint_url if endpoint_url is not None else os.environ.get(R2_ENDPOINT_ENV, "")).strip()
        self.access_key_id = (
            access_key_id if access_key_id is not None else os.environ.get(R2_ACCESS_KEY_ENV, "")
        ).strip()
        self.secret_access_key = (
            secret_access_key if secret_access_key is not None else os.environ.get(R2_SECRET_KEY_ENV, "")
        ).strip()
        self.region = (region if region is not None else os.environ.get(R2_REGION_ENV, "auto")).strip() or "auto"
        self._client = None
        self._validate_config()

    def _validate_config(self) -> None:
        missing = []
        if not self.bucket:
            missing.append(R2_BUCKET_ENV)
        if not self.endpoint_url:
            missing.append(R2_ENDPOINT_ENV)
        if not self.access_key_id:
            missing.append(R2_ACCESS_KEY_ENV)
        if not self.secret_access_key:
            missing.append(R2_SECRET_KEY_ENV)
        if missing:
            raise RuntimeError(
                "R2 storage backend selected but not configured. Missing: "
                + ", ".join(missing)
                + ". Set SPMS_STORAGE_BACKEND=local (default) or provide R2 config."
            )

    def _s3(self):
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
        except Exception as e:
            raise RuntimeError(
                "R2 storage backend requires optional dependency 'boto3'. "
                "Install boto3 or use SPMS_STORAGE_BACKEND=local (default)."
            ) from e
        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name=self.region,
        )
        return self._client

    def _key(self, key: str) -> str:
        norm = _normalize_key(key)
        if not norm:
            raise ValueError("Storage key is required")
        return norm

    def put_bytes(self, key: str, data: bytes) -> str:
        k = self._key(key)
        self._s3().put_object(Bucket=self.bucket, Key=k, Body=bytes(data))
        return f"s3://{self.bucket}/{k}"

    def get_bytes(self, key: str) -> bytes:
        k = self._key(key)
        try:
            obj = self._s3().get_object(Bucket=self.bucket, Key=k)
        except Exception as e:
            # Normalize common not-found errors
            code = ""
            try:
                code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "") or "")
            except Exception:
                pass
            if code in ("NoSuchKey", "404", "NotFound") or "NoSuchKey" in str(e):
                raise FileNotFoundError(k)
            raise
        body = obj.get("Body")
        return body.read() if body is not None else b""

    def exists(self, key: str) -> bool:
        k = self._key(key)
        try:
            self._s3().head_object(Bucket=self.bucket, Key=k)
            return True
        except Exception as e:
            code = ""
            try:
                code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "") or "")
            except Exception:
                pass
            if code in ("404", "NoSuchKey", "NotFound") or "Not Found" in str(e):
                return False
            return False

    def delete(self, key: str) -> bool:
        k = self._key(key)
        existed = self.exists(k)
        if not existed:
            return False
        self._s3().delete_object(Bucket=self.bucket, Key=k)
        return True

    def path(self, key: str) -> str:
        k = self._key(key)
        return f"s3://{self.bucket}/{k}"

    def url(self, key: str) -> str:
        # Return an S3-style URI; callers needing presigned URLs should add a higher-level helper.
        return self.path(key)

    def list(self, prefix: str = "") -> list[str]:
        norm = _normalize_key(prefix)
        client = self._s3()
        paginator = getattr(client, "get_paginator", None)
        keys: list[str] = []
        if callable(paginator):
            try:
                pager = client.get_paginator("list_objects_v2")
                for page in pager.paginate(Bucket=self.bucket, Prefix=norm):
                    for item in page.get("Contents", []) or []:
                        k = item.get("Key")
                        if k:
                            keys.append(str(k))
                return keys
            except Exception:
                pass
        # Fallback non-paginated
        resp = client.list_objects_v2(Bucket=self.bucket, Prefix=norm)
        for item in resp.get("Contents", []) or []:
            k = item.get("Key")
            if k:
                keys.append(str(k))
        return keys

    def list_prefix(self, prefix: str = "") -> list[str]:
        return self.list(prefix)


_default_storage: StorageBackend | None = None


def _selected_storage_backend() -> str:
    return str(os.environ.get(STORAGE_BACKEND_ENV, "local") or "local").strip().lower()


def get_storage(*, refresh: bool = False) -> StorageBackend:
    """Return the configured storage backend (local default).

    Config: SPMS_STORAGE_BACKEND=local|r2. Default is local.
    """
    global _default_storage
    if _default_storage is not None and not refresh:
        return _default_storage

    backend = _selected_storage_backend()
    if backend in ("", "local", "fs", "filesystem", "default"):
        paths.ensure_data_dirs()
        _default_storage = LocalFSStorage(base_dir=paths.DATA_DIR)
        return _default_storage
    if backend == "r2":
        # Stub is instantiated only when explicitly selected; constructor validates config.
        _default_storage = R2StorageBackend()
        return _default_storage
    raise ValueError(f"Unsupported {STORAGE_BACKEND_ENV}={backend!r}; expected 'local' or 'r2'")


def reset_storage_for_tests() -> None:
    """Test helper to clear the cached default backend."""
    global _default_storage
    _default_storage = None


def storage_key_for_local_path(path: str | Path, *, tenant_prefix: bool | None = None) -> str | None:
    """Map a local runtime path to a storage key (relative to DATA_DIR).

    In non-local modes, keys are tenant-prefixed by default for isolation.
    Returns None if the path is outside DATA_DIR or cannot be mapped.
    """
    try:
        p = Path(path).resolve(strict=False)
        base = Path(paths.DATA_DIR).resolve(strict=False)
        rel = _normalize_key(p.relative_to(base).as_posix())
        if not rel:
            return None
        use_prefix = tenant_prefix
        if use_prefix is None:
            try:
                from . import mode as _mode

                use_prefix = _mode.get_mode() in ("demo", "cloud")
            except Exception:
                use_prefix = False
        if use_prefix:
            tid = _normalize_key(tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID)
            if tid and not rel.startswith(f"tenants/{tid}/"):
                return _normalize_key(f"tenants/{tid}/{rel}")
        return rel
    except Exception:
        return None


def storage_key_for_artifact(kind: str, name: str, *, tenant_prefix: bool | None = None) -> str:
    """Build a storage key for export/invoice artifacts."""
    safe_kind = (
        "exports" if str(kind) == "export" else "invoices" if str(kind) == "invoice" else _normalize_key(str(kind))
    )
    safe_name = _normalize_key(Path(str(name)).name)
    base = _normalize_key(f"{safe_kind}/{safe_name}")
    use_prefix = tenant_prefix
    if use_prefix is None:
        try:
            from . import mode as _mode

            use_prefix = _mode.get_mode() in ("demo", "cloud")
        except Exception:
            use_prefix = False
    if use_prefix:
        tid = _normalize_key(tenant.get_current_tenant_id() or tenant.DEFAULT_TENANT_ID)
        return _normalize_key(f"tenants/{tid}/{base}")
    return base


def mirror_local_file_to_storage(path: str | Path, *, key: str | None = None) -> str | None:
    """Best-effort mirror of a local file to the configured storage backend.

    - Local backend: no-op, returns local path.
    - R2 backend: uploads bytes under key (or derived key) and returns storage ref.
    Failures are non-fatal for local-first flows; callers may log/ignore.
    """
    local = Path(path)
    if not local.exists() or not local.is_file():
        return None
    backend_name = _selected_storage_backend()
    resolved_key = _normalize_key(key) if key else storage_key_for_local_path(local)
    if not resolved_key:
        resolved_key = _normalize_key(local.name)
    if backend_name in ("", "local", "fs", "filesystem", "default"):
        return str(local.resolve(strict=False))
    st = get_storage()
    data = local.read_bytes()
    return st.put_bytes(resolved_key, data)
