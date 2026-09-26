"""Stable format helpers for API-managed configuration overrides."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

try:  # POSIX advisory file locks.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - exercised by Windows import control.
    _fcntl = None

try:  # Windows byte-range file locks.
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - exercised by POSIX hosts.
    _msvcrt = None


STORE_VERSION = 1
VERSION_KEY = "version"
OVERRIDES_KEY = "overrides"
LEGACY_KEY = "legacy"
_FERNET_UNSET = object()


class UnsupportedStoreVersionError(ValueError):
    """The store has a version that this process must not rewrite."""


class MalformedAPIConfigStoreError(ValueError):
    """The selected store does not satisfy the supported JSON envelope."""


@contextmanager
def locked_store(
    path: Path,
    *,
    fcntl_backend: Any = _fcntl,
    msvcrt_backend: Any = _msvcrt,
):
    """Serialize a complete cross-process store transaction on one sidecar."""
    lock_path = path.with_name(f".{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as handle:
        os.chmod(lock_path, 0o600)
        if fcntl_backend is not None:
            fcntl_backend.flock(handle.fileno(), fcntl_backend.LOCK_EX)

            def release() -> None:
                fcntl_backend.flock(handle.fileno(), fcntl_backend.LOCK_UN)

        elif msvcrt_backend is not None:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt_backend.locking(handle.fileno(), msvcrt_backend.LK_LOCK, 1)

            def release() -> None:
                handle.seek(0)
                msvcrt_backend.locking(handle.fileno(), msvcrt_backend.LK_UNLCK, 1)

        else:
            raise RuntimeError(
                "No interprocess lock backend is available; refusing override-store write."
            )
        try:
            yield
        finally:
            release()


def synchronize_explicit_session_cookie(cookie: str, store_path: Path) -> None:
    """Atomically persist one accepted cookie without importing ``apps.*``.

    The direct child writer uses the same versioned envelope, sidecar lock,
    Fernet format, owner-only permissions, and opaque-value preservation as
    API configuration writes. A malformed store or invalid configured key
    raises before replacement, allowing login to retain its nonfatal fallback.
    """
    with locked_store(store_path):
        raw: Any = {}
        if store_path.exists():
            raw = json.loads(store_path.read_text(encoding="utf-8"))
        overrides, legacy, _versioned = split_store(raw)
        persisted = dict(overrides)
        raw_key = os.getenv("SECRETS_ENCRYPTION_KEY", "").strip()
        if raw_key:
            fernet = Fernet(raw_key.encode("utf-8"))
            persisted["JAVDB_SESSION_COOKIE"] = {
                "enc": fernet.encrypt(json.dumps(cookie.strip()).encode("utf-8")).decode("utf-8")
            }
        else:
            persisted["JAVDB_SESSION_COOKIE"] = cookie.strip()
        store_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_path = tempfile.mkstemp(
            prefix=f".{store_path.name}.", suffix=".tmp", dir=store_path.parent, text=True
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
                else:  # Windows: retain the best local permission restriction available.
                    os.chmod(temporary_path, 0o600)
                json.dump(make_store(persisted, legacy), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(temporary_path, store_path)
        finally:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)


def decrypt_encrypted_store_value(
    value: Any,
    *,
    fernet: Fernet | None | object = _FERNET_UNSET,
) -> tuple[bool, Any]:
    """Decrypt one encrypted store value without exposing a secret on failure.

    Passing a Fernet instance preserves a caller's already-validated key
    lifetime; omitting it resolves the current ``SECRETS_ENCRYPTION_KEY``.
    Invalid keys, malformed ciphertext, and non-JSON plaintext fail closed.
    """
    if not isinstance(value, dict) or not isinstance(value.get("enc"), str):
        return False, None
    if fernet is _FERNET_UNSET:
        raw_key = os.getenv("SECRETS_ENCRYPTION_KEY", "").strip()
        if not raw_key:
            return False, None
        try:
            fernet = Fernet(raw_key.encode("utf-8"))
        except Exception:
            return False, None
    if fernet is None:
        return False, None
    try:
        decrypted = fernet.decrypt(value["enc"].encode("utf-8"))
        return True, json.loads(decrypted.decode("utf-8"))
    except (
        AttributeError,
        InvalidToken,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return False, None


def split_store(data: Any) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Return active overrides, quarantined legacy values, and format status.

    Unversioned mappings are legacy dense snapshots.  They are deliberately
    not returned as active overrides: the original writer did not record which
    values were explicit, so applying them would mask current ``config.py``.
    """
    if not isinstance(data, dict):
        raise MalformedAPIConfigStoreError("Malformed API config override store.")
    if VERSION_KEY not in data:
        return {}, dict(data), False
    version = data[VERSION_KEY]
    if type(version) is not int or version != STORE_VERSION:
        raise UnsupportedStoreVersionError("Unsupported API config store version.")
    overrides = data.get(OVERRIDES_KEY, {})
    legacy = data.get(LEGACY_KEY, {})
    if not isinstance(overrides, dict) or not isinstance(legacy, dict):
        raise MalformedAPIConfigStoreError("Malformed API config override store.")
    return (
        dict(overrides),
        dict(legacy),
        True,
    )


def make_store(overrides: dict[str, Any], legacy: dict[str, Any]) -> dict[str, Any]:
    """Build the versioned envelope without promoting ambiguous legacy keys."""
    payload: dict[str, Any] = {
        VERSION_KEY: STORE_VERSION,
        OVERRIDES_KEY: overrides,
    }
    if legacy:
        payload[LEGACY_KEY] = legacy
    return payload
