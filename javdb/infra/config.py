"""Centralised config accessor with per-variable fallback.

Every consumer imports the single :func:`cfg` helper instead of scattering
``try: from config import … except ImportError: …`` blocks across the
codebase.  Each variable is resolved independently so that a missing *new*
variable never causes an already-configured variable to silently fall back
to its hardcoded default.
"""

import json
import os
from pathlib import Path
from typing import Any, Optional

from javdb.infra.api_config_store import (
    decrypt_encrypted_store_value,
    split_store,
)


try:
    import config as _config_module
except ModuleNotFoundError as exc:
    if exc.name == 'config':
        _config_module = None
    else:
        raise


# Store only redacted observations, including distinct caller defaults.
from threading import Lock
from javdb.infra.config_snapshot import canonical_json, redact_field

_observations = {}
_observation_lock = Lock()


def observed_config_fields():
    import copy
    with _observation_lock:
        return copy.deepcopy(list(_observations.values()))


_API_CONFIG_STORE_PATH_ENV = "JAVDB_API_CONFIG_STORE_PATH"
_api_override_snapshot: dict[str, Any] | None = None


class UndecryptableAPIConfigOverrideError(RuntimeError):
    """An explicit encrypted API override cannot be read safely."""


class UnreadableAPIConfigOverrideError(RuntimeError):
    """An explicit API override store cannot be safely read."""


def _api_config_store_path() -> Path | None:
    """Return the explicitly selected API override store for this process."""
    configured = os.environ.get(_API_CONFIG_STORE_PATH_ENV, "").strip()
    return Path(configured) if configured else None


def _read_api_overrides(store_path: Path) -> dict[str, Any]:
    """Read a sparse API override store without accepting present corruption."""
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise UnreadableAPIConfigOverrideError(
            "Unable to read explicit API config override store."
        ) from exc
    active, _legacy, versioned = split_store(raw)
    if not versioned:
        return {}

    values: dict[str, Any] = {}
    for key, item in active.items():
        if not isinstance(key, str):
            continue
        if isinstance(item, dict) and "enc" in item:
            decrypted, value = decrypt_encrypted_store_value(item)
            if not decrypted:
                raise UndecryptableAPIConfigOverrideError(
                    f"Unable to decrypt explicit API config override: {key}"
                )
            values[key] = value
        else:
            values[key] = item
    return values


def validate_api_child_override_store(store_path: Path) -> None:
    """Fail before launch when an explicit API child override is unreadable."""
    _read_api_overrides(store_path)


def _load_api_overrides() -> dict[str, Any]:
    """Load sparse API overrides without emitting configuration values.

    Only API-spawned children receive ``JAVDB_API_CONFIG_STORE_PATH``; API
    processes and manually launched CLIs therefore continue to read
    ``config.py`` unless they explicitly opt in. The API writer encrypts
    sensitive entries when ``SECRETS_ENCRYPTION_KEY`` is valid.
    """
    global _api_override_snapshot
    if _api_override_snapshot is not None:
        return _api_override_snapshot
    store_path = _api_config_store_path()
    if store_path is None:
        _api_override_snapshot = {}
        return _api_override_snapshot
    _api_override_snapshot = _read_api_overrides(store_path)
    return _api_override_snapshot


def _reset_api_override_snapshot_for_tests() -> None:
    """Clear the process snapshot; tests use this to model a fresh child."""
    global _api_override_snapshot
    _api_override_snapshot = None


def child_runtime_config_snapshot() -> dict[str, Any]:
    """Return the API-child runtime map from the immutable ``cfg`` snapshot."""
    from javdb.infra.config_generator import get_config_map

    return {
        name: cfg(name, default)
        for name, _env_name, _type_func, default, _section in get_config_map(
            github_actions_mode=False
        )
    }


def cfg(name, default):
    """Return an explicit saved override, then *config.<name>*, then *default*.

    API saves are sparse, and only an explicitly opted-in child reads them
    before ``config.py``. Unregistered and custom ``config.py`` fields remain
    available through this accessor without rewriting ``config.py``.
    """
    return cfg_with_source(name, default)[0]


def cfg_with_source(name, default):
    """Resolve the value and its source together, reading each source once."""
    overrides = _load_api_overrides()
    if name in overrides:
        value, source = overrides[name], 'override_store'
    else:
        missing = object()
        value = getattr(_config_module, name, missing)
        if value is missing:
            value, source = default, 'default'
        else:
            source = 'config_module'
    try:
        field = redact_field(name, value, source)
        with _observation_lock:
            _observations[canonical_json(field)] = field
    except Exception:
        # Observation must never change config resolution or leak raw values.
        pass
    return value, source


# ── Storage-mode helpers ──────────────────────────────────────────────────

_storage_mode_override: Optional[str] = None


# ── DB-write kill switch ──────────────────────────────────────────────────
#
# ``JAVDB_FORBID_DB_WRITES=1`` is a one-way override intended for
# TestIngestion / smoke-test workflows that exercise the spider on every
# code change but **must not** mutate D1 or any persisted SQLite database.
# When set:
#   * :func:`storage_backend` is forced to ``'sqlite'`` (never returns
#     ``d1`` / ``dual``), so no D1 client is ever constructed.
#   * :func:`storage_mode` is forced to ``'csv'`` so ``use_db_storage()``
#     returns ``False`` and the spider skips ``db_create_report_session``
#     entirely.  CSV writes still happen so the test can verify spider
#     output.
#   * Lower-level entry points (``init_db``, ``db_create_report_session``,
#     ``DualConnection``) raise ``RuntimeError`` defensively if anything
#     ever tries to take the DB-write path while the switch is engaged.
#
# Returning a bool (rather than reading the env var ad hoc) gives callers
# a single, testable contract.
def db_writes_forbidden() -> bool:
    """True when the ``JAVDB_FORBID_DB_WRITES`` kill switch is engaged."""
    import os
    val = os.environ.get('JAVDB_FORBID_DB_WRITES', '')
    if isinstance(val, str):
        val = val.strip().lower()
    return val in ('1', 'true', 'yes', 'on')


def force_storage_mode(mode: str) -> None:
    """Override storage mode for the rest of the process lifetime.

    Called automatically when the SQLite database file is detected as
    invalid (e.g. a Git LFS pointer that wasn't pulled).  Subsequent
    calls to :func:`use_sqlite` / :func:`use_csv` reflect the override.
    """
    global _storage_mode_override
    _storage_mode_override = mode


def storage_mode() -> str:
    """Return the active storage mode: ``'db'``, ``'csv'``, or ``'duo'``.

    Resolution order: runtime override → config module →
    ``VAR_STORAGE_MODE`` env var → ``'duo'``.
    The env-var fallback allows workflows that skip ``config_generator.py``
    (e.g. RcloneManager) to still control the mode.  Defaults to ``'duo'``
    so that both SQLite and CSV outputs are produced — the uploader path
    requires the spider CSV as input.
    """
    if db_writes_forbidden():
        # Kill switch overrides everything — TestIngestion must produce
        # CSVs only, never DB rows.
        return 'csv'
    if _storage_mode_override is not None:
        return _storage_mode_override
    import os
    mode = cfg('STORAGE_MODE', None)
    if mode is None:
        mode = os.environ.get('VAR_STORAGE_MODE', 'duo')
    if isinstance(mode, str):
        mode = mode.strip().lower()
    if mode not in ('db', 'csv', 'duo'):
        mode = 'duo'
    return mode


def use_sqlite() -> bool:
    """True when SQLite writes/reads are needed (``db`` or ``duo``)."""
    return storage_mode() in ('db', 'duo')


def use_csv() -> bool:
    """True when CSV writes/reads are needed (``csv`` or ``duo``)."""
    return storage_mode() in ('csv', 'duo')


def storage_backend() -> str:
    """Return the DB backend configured for platform DB connections."""
    if db_writes_forbidden():
        # Kill switch — never construct a D1 client, regardless of vars.
        return 'sqlite'
    import os
    backend = (
        os.environ.get('_STORAGE_BACKEND_INIT_OVERRIDE')
        or os.environ.get('STORAGE_BACKEND')
        or cfg('STORAGE_BACKEND', None)
    )
    if isinstance(backend, str):
        backend = backend.strip().lower()
    if backend in ('d1', 'dual'):
        return backend
    return 'sqlite'


def use_db_storage() -> bool:
    """True when any DB-backed storage path is enabled."""
    return use_sqlite() or storage_backend() in ('d1', 'dual')
