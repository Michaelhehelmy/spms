from __future__ import annotations

import mimetypes
import re as _re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from app_core import paths, storage
from ui.web import deps

router = APIRouter()


def _safe_download_name(kind: str, name: str) -> str:
    # Confined relative subpaths allowed (e.g. analytics/<file>); each segment
    # is strictly validated and resolved through paths.safe_child_path so the
    # candidate can never escape the kind base directory (exports/invoices).
    if kind not in ("export", "invoice"):
        raise HTTPException(status_code=400, detail="Invalid file")
    raw_name = str(name or "")
    if not raw_name or "\\" in raw_name or "\x00" in raw_name or raw_name.startswith("/"):
        raise HTTPException(status_code=400, detail="Invalid file")
    parts = raw_name.split("/")
    if len(parts) > 1 and not (kind == "export" and len(parts) == 2 and parts[0] == "analytics"):
        raise HTTPException(status_code=400, detail="Invalid file")
    base = paths.EXPORT_DIR if kind == "export" else paths.INVOICE_DIR
    confined = Path(base)
    try:
        for part in parts:
            if part in ("", ".", "..") or not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", part):
                raise ValueError(part)
            candidate = paths.safe_child_path(confined, part)
            if candidate != (confined / part).resolve():
                # safe_child_path normalizes some names (e.g. trailing dots);
                # refuse rather than silently serving a different file.
                raise ValueError(part)
            confined = candidate
    except (ValueError, FileNotFoundError, OSError, RuntimeError):
        raise HTTPException(status_code=400, detail="Invalid file")
    return raw_name


@router.get("/files/{kind}/{name:path}")
def download(kind: str, name: str, request: Request):
    deps.require_unlock(request)
    safe_name = _safe_download_name(kind, name)
    base_name = Path(safe_name).name
    quoted = quote(base_name, safe="")
    disposition = f"attachment; filename=\"{base_name}\"; filename*=UTF-8''{quoted}"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": disposition,
    }

    backend = storage._selected_storage_backend()
    if backend == "r2":
        keys = []
        try:
            keys.append(storage.storage_key_for_artifact(kind, safe_name, tenant_prefix=True))
        except Exception:
            pass
        keys.append(f"{kind}s/{safe_name}")
        # de-dupe preserving order
        seen = set()
        keys = [k for k in keys if k and not (k in seen or seen.add(k))]
        data = None
        for key in keys:
            try:
                data = storage.get_storage().get_bytes(key)
                if data is not None:
                    break
            except FileNotFoundError:
                continue
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"Storage read failed: {e}")
        if data is None:
            # Fallback to local if present (migration/compat).
            safe_file = deps.safe_download_path(kind, safe_name)
            return FileResponse(path=str(safe_file), filename=base_name, headers=headers)
        media_type, _ = mimetypes.guess_type(safe_name)
        return Response(content=data, media_type=media_type or "application/octet-stream", headers=headers)

    safe_file = deps.safe_download_path(kind, safe_name)
    # Confined path validated by deps.safe_download_path; serve with safe headers.
    return FileResponse(
        path=str(safe_file),  # codeql[py/path-injection] path confined and validated by safe_download_path
        filename=safe_file.name,
        headers=headers,
    )
