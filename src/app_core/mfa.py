"""Optional TOTP second factor for admin/sensitive operations (stdlib only).

Enrollment and state live in ``app_metadata`` (per tenant DB):

- ``mfa_pending_secret``: secret while enrollment is being confirmed.
- ``mfa_totp_secret``: active shared secret (base32) once enabled.
- ``mfa_enabled``: ``"1"`` when the second factor is required at unlock.
- ``mfa_backup_codes``: JSON list of SHA-256 hashes of one-time backup codes.
- ``mfa_last_counter``: last accepted TOTP time-step (replay protection).

Codes are verified with a +/-1 time-step window and constant-time compare.
Backup codes are single-use and consumed on success. No third-party
dependency: RFC 6238 over ``hmac``/``hashlib``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from typing import Any

TOTP_DIGITS = 6
TOTP_PERIOD = 30
TOTP_ISSUER = "SPMS"

_META_KEYS = (
    "mfa_pending_secret",
    "mfa_totp_secret",
    "mfa_enabled",
    "mfa_backup_codes",
    "mfa_last_counter",
)


# ── Pure crypto helpers ───────────────────────────────────────────────────


def generate_secret(byte_length: int = 20) -> str:
    return base64.b32encode(secrets.token_bytes(byte_length)).decode("ascii").rstrip("=")


def _normalize_secret(secret: str) -> str:
    value = str(secret or "").strip().upper().replace(" ", "").replace("-", "")
    return value.rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    normalized = _normalize_secret(secret)
    if not normalized:
        raise ValueError("TOTP secret is required.")
    padding = "=" * (-len(normalized) % 8)
    key = base64.b32decode(normalized + padding)
    digest = hmac.new(key, struct.pack(">Q", int(counter)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)


def totp_at(secret: str, at: float | None = None) -> str:
    """Current (or at-time) TOTP code; exposed for tests and display tools."""
    return _hotp(secret, int((at if at is not None else time.time()) // TOTP_PERIOD))


def verify_totp(secret: str, code: str, *, at: float | None = None, window: int = 1) -> int | None:
    """Return the matched time-step (for replay tracking) or None."""
    candidate = str(code or "").strip().replace(" ", "")
    if not candidate.isdigit() or len(candidate) != TOTP_DIGITS:
        return None
    now = int((at if at is not None else time.time()) // TOTP_PERIOD)
    for offset in range(-int(window), int(window) + 1):
        counter = now + offset
        try:
            expected = totp_at(secret, at=counter * TOTP_PERIOD)
        except Exception:
            return None
        if hmac.compare_digest(expected, candidate):
            return counter
    return None


def provisioning_uri(secret: str, label: str = "admin", issuer: str = TOTP_ISSUER) -> str:
    from urllib.parse import quote

    normalized = _normalize_secret(secret)
    issuer_q = quote(str(issuer), safe="")
    label_q = quote(f"{issuer}:{label}", safe="")
    return (
        f"otpauth://totp/{label_q}?secret={normalized}"
        f"&issuer={issuer_q}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_PERIOD}"
    )


def _hash_backup_code(code: str) -> str:
    normalized = str(code or "").strip().upper().replace(" ", "").replace("-", "")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generate_backup_codes(count: int = 8) -> list[str]:
    codes = []
    for _ in range(max(1, int(count))):
        raw = secrets.token_hex(5).upper()
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


# ── DB-backed state ──────────────────────────────────────────────────────


def _read_meta(conn=None) -> dict[str, str]:
    from . import db

    target = conn if conn is not None else db.connect()
    meta_select_sql = "SELECT key, value FROM app_metadata WHERE key IN (%s)" % ",".join("?" * len(_META_KEYS))
    rows = target.execute(meta_select_sql, _META_KEYS).fetchall()
    return {str(r["key"]): str(r["value"] or "") for r in rows}


def _backup_hashes(meta: dict[str, str]) -> list[str]:
    try:
        parsed = json.loads(meta.get("mfa_backup_codes") or "[]")
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


def is_enabled() -> bool:
    # P0-1: DB/metadata read failures must NOT be reported as "MFA disabled"
    # (fail open). Let the exception propagate so callers (e.g. deps.unlock)
    # can fail closed and deny access when MFA status cannot be determined.
    meta = _read_meta()
    return meta.get("mfa_enabled") == "1" and bool(meta.get("mfa_totp_secret"))


def status() -> dict[str, Any]:
    try:
        meta = _read_meta()
    except Exception:
        return {"enabled": False, "pending": False, "backup_codes_remaining": 0}
    return {
        "enabled": meta.get("mfa_enabled") == "1" and bool(meta.get("mfa_totp_secret")),
        "pending": bool(meta.get("mfa_pending_secret")),
        "backup_codes_remaining": len(_backup_hashes(meta)),
    }


def start_enrollment(label: str = "admin") -> dict[str, Any]:
    from . import db

    meta = _read_meta()
    if meta.get("mfa_enabled") == "1":
        raise ValueError("MFA is already enabled; disable it first to re-enroll.")
    secret = generate_secret()
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_pending_secret', ?)", (secret,)
        )
    return {"secret": secret, "uri": provisioning_uri(secret, label=label)}


def confirm_enrollment(code: str) -> dict[str, Any]:
    from . import db

    meta = _read_meta()
    pending = meta.get("mfa_pending_secret") or ""
    if not pending:
        raise ValueError("No enrollment in progress; start enrollment first.")
    counter = verify_totp(pending, code)
    if counter is None:
        raise ValueError("Invalid authenticator code.")
    codes = generate_backup_codes()
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_totp_secret', ?)", (pending,))
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_enabled', '1')")
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_pending_secret', '')")
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_backup_codes', ?)",
            (json.dumps([_hash_backup_code(c) for c in codes]),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_last_counter', ?)", (str(counter),)
        )
    return {"ok": True, "backup_codes": codes}


def verify_code(code: str) -> bool:
    """Verify a TOTP code (replay-protected) or consume a backup code.

    The state read and the consumption write happen inside a single
    ``BEGIN IMMEDIATE`` transaction, so concurrent TOTP/backup-code attempts
    cannot both succeed or lose a backup code.
    """
    from . import db

    candidate = str(code or "").strip()
    if not candidate:
        return False
    try:
        with db.transaction() as conn:
            meta = _read_meta(conn)
            if meta.get("mfa_enabled") != "1" or not meta.get("mfa_totp_secret"):
                return True
            secret = meta.get("mfa_totp_secret") or ""
            counter = verify_totp(secret, candidate)
            if counter is not None:
                try:
                    last = int(meta.get("mfa_last_counter") or 0)
                except ValueError:
                    last = 0
                if counter <= last:
                    return False  # replayed/older code
                conn.execute(
                    "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_last_counter', ?)",
                    (str(counter),),
                )
                return True
            # Backup code (single use).
            hashes = _backup_hashes(meta)
            candidate_hash = _hash_backup_code(candidate)
            for idx, stored in enumerate(hashes):
                if hmac.compare_digest(stored, candidate_hash):
                    remaining = hashes[:idx] + hashes[idx + 1 :]
                    conn.execute(
                        "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_backup_codes', ?)",
                        (json.dumps(remaining),),
                    )
                    return True
            return False
    except Exception:
        return False


def disable(password: str) -> dict[str, Any]:
    from . import db, services

    if not services.verify_password(password):
        raise ValueError("Invalid super password.")
    with db.transaction() as conn:
        for key in ("mfa_totp_secret", "mfa_pending_secret", "mfa_backup_codes", "mfa_last_counter"):
            conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES (?, '')", (key,))
        conn.execute("INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('mfa_enabled', '0')")
    return {"ok": True, "enabled": False}
