"""Configuration store and runtime config services."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict
from urllib.parse import urlsplit, urlunsplit

try:  # POSIX advisory file locks.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - exercised by Windows import control.
    _fcntl = None

try:  # Windows byte-range file locks.
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - exercised by POSIX hosts.
    _msvcrt = None

from cryptography.fernet import Fernet
from fastapi import HTTPException

from apps.api.services import context
from javdb.infra.masking import mask_full, mask_proxy_url
from javdb.infra.api_config_store import (
    MalformedAPIConfigStoreError,
    UnsupportedStoreVersionError,
    decrypt_encrypted_store_value,
    locked_store,
    make_store,
    split_store,
)
from javdb.infra.config_generator import (
    get_env_bool,
    get_env_float,
    get_env_int,
    get_env_json,
)
from javdb.integrations.qb.config import build_qb_base_url


def _build_fernet() -> Fernet | None:
    raw = os.getenv("SECRETS_ENCRYPTION_KEY", "").strip()
    if not raw:
        return None
    try:
        return Fernet(raw.encode("utf-8"))
    except Exception:
        context.logger.error("Invalid SECRETS_ENCRYPTION_KEY; sensitive saves are disabled.")
        return None


FERNET = _build_fernet()
_STORE_MUTATION_HOOK = None  # Test-only deterministic interleaving seam.


class _OpaqueEncryptedValue:
    """A stored ciphertext retained when this process cannot decrypt it."""

    def __init__(self, persisted: Dict[str, Any]) -> None:
        self.persisted = persisted


@contextmanager
def _store_lock(path: Path):
    """Serialize every cross-process read-modify-write of one store."""
    with locked_store(path, fcntl_backend=_fcntl, msvcrt_backend=_msvcrt):
        yield


def _read_store(path: Path) -> tuple[Dict[str, Any], Dict[str, Any]]:
    if not path.exists():
        return {}, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        overrides, legacy, _versioned = split_store(data)
    except UnsupportedStoreVersionError as exc:
        raise HTTPException(
            status_code=409,
            detail="Unsupported API config store version; refusing to rewrite it.",
        ) from exc
    except MalformedAPIConfigStoreError as exc:
        raise HTTPException(
            status_code=409,
            detail="Malformed API config override store.",
        ) from exc
    return overrides, legacy


def _decode_store(
    values: Dict[str, Any], *, preserve_opaque: bool
) -> Dict[str, Any]:
    decoded: Dict[str, Any] = {}
    for key, item in values.items():
        if isinstance(item, dict) and "enc" in item:
            decrypted, value = decrypt_encrypted_store_value(item, fernet=FERNET)
            if decrypted:
                decoded[key] = value
            else:
                context.logger.warning("Unable to decrypt key from store: %s", key)
                if preserve_opaque:
                    decoded[key] = _OpaqueEncryptedValue(dict(item))
        else:
            decoded[key] = item
    return decoded


def load_store(
    *, preserve_opaque: bool = False, store_path: Path | None = None
) -> Dict[str, Any]:
    path = store_path if store_path is not None else context.STORE_PATH
    overrides, _legacy = _read_store(path)
    return _decode_store(overrides, preserve_opaque=preserve_opaque)


def _save_store_unlocked(
    values: Dict[str, Any],
    *,
    legacy: Dict[str, Any],
    changed_keys: set[str],
    path: Path,
) -> None:
    configured_key = os.getenv("SECRETS_ENCRYPTION_KEY", "").strip()
    if configured_key and FERNET is None and any(context.is_sensitive_config_key(key) for key in changed_keys):
        raise HTTPException(
            status_code=500,
            detail="A valid SECRETS_ENCRYPTION_KEY is required to save sensitive configuration.",
        )
    persisted: Dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, _OpaqueEncryptedValue):
            persisted[key] = value.persisted
        elif context.is_sensitive_config_key(key) and FERNET:
            plaintext = json.dumps(value, ensure_ascii=False).encode("utf-8")
            persisted[key] = {
                "enc": FERNET.encrypt(plaintext).decode("utf-8")
            }
        else:
            persisted[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            else:  # Windows: retain the best local permission restriction available.
                os.chmod(temp_path, 0o600)
            json.dump(make_store(persisted, legacy), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def save_store(
    values: Dict[str, Any],
    *,
    store_path: Path | None = None,
    changed_keys: set[str] | None = None,
) -> None:
    """Persist explicitly supplied overrides as a versioned store envelope."""
    path = store_path if store_path is not None else context.STORE_PATH
    with _store_lock(path):
        _overrides, legacy = _read_store(path)
        _save_store_unlocked(
            values,
            legacy=legacy,
            changed_keys=set(values) if changed_keys is None else changed_keys,
            path=path,
        )


def _mutate_store(
    path: Path,
    changes: Dict[str, Any],
    *,
    resolve: Callable[[Dict[str, Any]], Dict[str, Any]] | None = None,
) -> None:
    """Apply one sparse change set under the shared lock.

    ``resolve`` rewrites the change set inside the lock, so anything it reads
    from the saved config cannot be replaced by a concurrent save first.
    """
    with _store_lock(path):
        overrides, legacy = _read_store(path)
        values = _decode_store(overrides, preserve_opaque=True)
        if _STORE_MUTATION_HOOK is not None:
            _STORE_MUTATION_HOOK()
        if resolve is not None:
            changes = resolve(changes)
        values.update(changes)
        _save_store_unlocked(
            values,
            legacy=legacy,
            changed_keys=set(changes),
            path=path,
        )


def load_runtime_config() -> Dict[str, Any]:
    return load_runtime_config_with_sources()[0]


def load_runtime_config_with_sources() -> tuple[Dict[str, Any], Dict[str, str]]:
    cfg: Dict[str, Any] = {}
    sources: Dict[str, str] = {}
    try:
        config_module = importlib.import_module("config")
    except Exception:
        config_module = None
    store_values = load_store()
    explicit_qb_url = False
    for key, meta in context.CONFIG_SCHEMA.items():
        default = meta["default"]
        if config_module and hasattr(config_module, key):
            cfg[key] = getattr(config_module, key)
            sources[key] = 'config_module'
            if key == "QB_URL" and str(cfg[key] or "").strip():
                explicit_qb_url = True
        else:
            cfg[key] = default
            sources[key] = 'default'
    for key, value in store_values.items():
        if key in context.CONFIG_SCHEMA:
            cfg[key] = value
            sources[key] = 'override_store'
            if key == "QB_URL" and str(value or "").strip():
                explicit_qb_url = True
    if not explicit_qb_url:
        legacy_host = store_values.get(
            "QB_HOST",
            getattr(config_module, "QB_HOST", ""),
        ) if config_module else store_values.get("QB_HOST", "")
        legacy_port = store_values.get(
            "QB_PORT",
            getattr(config_module, "QB_PORT", ""),
        ) if config_module else store_values.get("QB_PORT", "")
        legacy_scheme = store_values.get(
            "QB_SCHEME",
            getattr(config_module, "QB_SCHEME", "https"),
        ) if config_module else store_values.get("QB_SCHEME", "https")
        legacy_allow_insecure_http = store_values.get(
            "QB_ALLOW_INSECURE_HTTP",
            getattr(config_module, "QB_ALLOW_INSECURE_HTTP", False),
        ) if config_module else store_values.get("QB_ALLOW_INSECURE_HTTP", False)
        if str(legacy_host or "").strip() and str(legacy_port or "").strip():
            cfg["QB_URL"] = build_qb_base_url(
                legacy_host,
                legacy_port,
                scheme=legacy_scheme,
                allow_insecure_http=legacy_allow_insecure_http,
            )
            sources['QB_URL'] = 'derived'
    return cfg, sources


_MASK = "********"


def _mask_url_userinfo(url: Any) -> Any:
    """Hide a URL's userinfo and keep its scheme, host, port and path."""
    if not isinstance(url, str) or "@" not in url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:  # Unparseable, so its credentials cannot be isolated.
        return _MASK
    userinfo, at, hostport = parts.netloc.rpartition("@")
    if not at or not userinfo:
        return url
    return urlunsplit(parts._replace(netloc=f"{_MASK}@{hostport}"))


def _mask_media_servers(servers: list) -> list:
    """Keep MEDIA_SERVERS a list of servers and hide only their credentials."""
    masked: list = []
    for server in servers:
        if not isinstance(server, dict):
            masked.append(_MASK)
            continue
        server = dict(server)
        if server.get("token"):
            server["token"] = _MASK
        if "base_url" in server:
            server["base_url"] = _mask_url_userinfo(server["base_url"])
        masked.append(server)
    return masked


def _media_server_instance(server: Dict[str, Any]) -> str:
    # Normalized like javdb.ops.reconcile.media_config.parse_media_servers.
    return str(server.get("instance", "")).strip()


def _restore_media_server_credentials(servers: list, saved: Any) -> list:
    """Replace masked credentials with the saved values of the same instance.

    A readonly-shaped MEDIA_SERVERS response masks each token and base_url
    userinfo in place, so an editor that saves it back must not persist the
    placeholders.  Instances identify servers, so a duplicate submitted
    instance is rejected, and a saved instance that is not unique cannot
    supply a masked value.
    """
    saved_by_instance: Dict[str, Any] = {}
    ambiguous: set[str] = set()
    for server in saved if isinstance(saved, list) else []:
        if isinstance(server, dict):
            instance = _media_server_instance(server)
            if instance in saved_by_instance:
                ambiguous.add(instance)
            saved_by_instance[instance] = server
    restored: list = []
    seen: set[str] = set()
    for index, server in enumerate(servers):
        if not isinstance(server, dict):
            if server == _MASK:
                raise HTTPException(
                    status_code=422,
                    detail=f"MEDIA_SERVERS[{index}] is masked and has no saved value",
                )
            restored.append(server)
            continue
        instance = _media_server_instance(server)
        if instance in seen:
            raise HTTPException(
                status_code=422,
                detail=f"MEDIA_SERVERS[{index}] duplicates instance {instance!r}",
            )
        seen.add(instance)
        original = None if instance in ambiguous else saved_by_instance.get(instance)
        server = dict(server)
        if server.get("token") == _MASK:
            token = original.get("token") if original else None
            if not token:
                raise HTTPException(
                    status_code=422,
                    detail=f"MEDIA_SERVERS[{index}] token is masked and has no saved value",
                )
            server["token"] = token
        base_url = server.get("base_url")
        if isinstance(base_url, str) and _MASK in base_url:
            saved_url = original.get("base_url") if original else None
            # Restore only an unchanged URL; an edited one needs its credentials.
            if _mask_url_userinfo(saved_url) != base_url:
                raise HTTPException(
                    status_code=422,
                    detail=f"MEDIA_SERVERS[{index}] base_url is masked and has no saved value",
                )
            server["base_url"] = saved_url
        restored.append(server)
    return restored


def _restore_masked_media_servers(changes: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve masked MEDIA_SERVERS credentials against the saved config."""
    if "MEDIA_SERVERS" not in changes:
        return changes
    saved = load_runtime_config().get("MEDIA_SERVERS")
    return {
        **changes,
        "MEDIA_SERVERS": _restore_media_server_credentials(changes["MEDIA_SERVERS"], saved),
    }


def mask_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in payload.items():
        if key == "MEDIA_SERVERS" and isinstance(value, list):
            result[key] = _mask_media_servers(value)
        elif key == "PROXY_POOL":
            if isinstance(value, list):
                masked_pool = []
                for item in value:
                    if not isinstance(item, dict):
                        continue
                    masked_item = dict(item)
                    if "http" in masked_item and masked_item["http"]:
                        masked_item["http"] = mask_proxy_url(str(masked_item["http"]))
                    if "https" in masked_item and masked_item["https"]:
                        masked_item["https"] = mask_proxy_url(str(masked_item["https"]))
                    masked_pool.append(masked_item)
                result[key] = masked_pool
            else:
                result[key] = mask_full(str(value))
        elif context.is_sensitive_config_key(key):
            result[key] = "********" if value else ""
        else:
            result[key] = value
    return result


def coerce_value(key: str, value: Any) -> Any:
    if key not in context.CONFIG_SCHEMA:
        raise HTTPException(status_code=422, detail=f"Unknown config key: {key}")
    if context.is_sensitive_config_key(key) and value == "********":
        return "__UNCHANGED__"
    if isinstance(value, str) and key == "JAVDB_SESSION_COOKIE" and len(value) > 4096:
        raise HTTPException(status_code=422, detail=f"{key} exceeds max length")
    if isinstance(value, str) and len(value) > 2048 and key != "PROXY_POOL":
        raise HTTPException(status_code=422, detail=f"{key} exceeds max length")
    meta = context.CONFIG_SCHEMA[key]
    default = meta["default"]
    type_func = meta["type_func"]
    if type_func is get_env_bool:
        if not isinstance(value, bool):
            raise HTTPException(status_code=422, detail=f"{key} must be boolean")
    elif type_func is get_env_int:
        if not isinstance(value, int):
            raise HTTPException(status_code=422, detail=f"{key} must be integer")
    elif type_func is get_env_float:
        if not isinstance(value, (int, float)):
            raise HTTPException(status_code=422, detail=f"{key} must be number")
        value = float(value)
    elif type_func is get_env_json:
        if isinstance(value, str):
            if len(value) > 65536:
                raise HTTPException(status_code=422, detail=f"{key} exceeds max length")
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=422, detail=f"{key} invalid JSON") from exc
        if not isinstance(value, type(default)):
            if key == "PROXY_POOL" and isinstance(value, list):
                return value
            raise HTTPException(status_code=422, detail=f"{key} type mismatch")
    return value


def run_config_generator(config_values: Dict[str, Any]) -> None:
    env = dict(os.environ)
    movie_sleep_min = config_values.get("MOVIE_SLEEP_MIN")
    movie_sleep_max = config_values.get("MOVIE_SLEEP_MAX")
    for key, meta in context.CONFIG_SCHEMA.items():
        env_name = meta["env_name"]
        if not env_name:
            continue
        value = config_values.get(key, meta["default"])
        if env_name == "MOVIE_SLEEP":
            continue
        if isinstance(value, (list, dict)):
            env[env_name] = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bool):
            env[env_name] = "true" if value else "false"
        elif value is None:
            env[env_name] = ""
        else:
            env[env_name] = str(value)
    if movie_sleep_min is not None and movie_sleep_max is not None:
        env["MOVIE_SLEEP"] = f"{movie_sleep_min},{movie_sleep_max}"
    cmd = [
        "python3",
        "-m",
        "apps.cli.ops.config_generator",
        "--output",
        "config.py",
        "--quiet",
    ]
    subprocess.run(cmd, cwd=context.REPO_ROOT, env=env, check=True)
    os.chmod(context.REPO_ROOT / "config.py", 0o600)


def get_config_payload(username: str, *, include_secrets: bool = False) -> Dict[str, Any]:
    payload = load_runtime_config()
    context.audit_logger.info(
        "config_read username=%s include_secrets=%s", username, include_secrets
    )
    if include_secrets:
        return payload
    return mask_config(payload)


def get_config_meta_payload() -> Dict[str, Any]:
    return {"fields": context.CONFIG_META_FIELDS}


def update_config_payload(config_updates: Dict[str, Any], username: str) -> Dict[str, str]:
    # Sparse store-write: only the keys the caller asked to change land in
    # the override store. Reading uses load_runtime_config() which merges
    # config.py + store, so callers still see a complete config. Writing
    # the full merged dict back (previous behaviour) made the store a
    # config.py snapshot and amplified any single bad value into a
    # permanent override — e.g. an accidental "QB_URL = <ADHOC_URL>"
    # entered once in the wizard would then mask config.py forever.
    changes: Dict[str, Any] = {}
    changed_keys: list[str] = []
    for key, value in config_updates.items():
        coerced = coerce_value(key, value)
        if coerced == "__UNCHANGED__":
            continue
        changes[key] = coerced
        changed_keys.append(key)
    # Masked MEDIA_SERVERS credentials resolve under the store lock, so a
    # concurrent save cannot swap the saved value this restore reads.
    _mutate_store(context.STORE_PATH, changes, resolve=_restore_masked_media_servers)
    # NOTE: do NOT call run_config_generator() here. It rewrites config.py
    # from CONFIG_MAP only, dropping every field not registered there —
    # including ADMIN_*, API_SECRET_KEY, READONLY_*, QB_URL_ADHOC, and any
    # user-added custom field. The override store + load_runtime_config()
    # merge is sufficient — config.py stays as the user wrote it.
    # If a future need arises (e.g. operator wants config.py regenerated
    # for some deploy workflow), expose a separate endpoint for it; do
    # not mix it with the read-write API path.
    context.audit_logger.info(
        "config_update username=%s changed=%s",
        username,
        ",".join(sorted(changed_keys)),
    )
    return {"status": "ok"}


def set_javdb_session_cookie(cookie: str, username: str) -> Dict[str, str]:
    # Sparse store-write: only the cookie key is persisted. See the note
    # on update_config_payload above for why we don't write the full
    # merged config back to the store.
    _mutate_store(context.STORE_PATH, {"JAVDB_SESSION_COOKIE": cookie.strip()})
    # NOTE: do NOT call run_config_generator() here — same data-loss reason
    # as update_config_payload above. The session cookie is stored in the
    # override store and picked up by load_runtime_config() on the next read.
    context.audit_logger.info("explore_sync_cookie username=%s", username)
    return {"status": "ok"}


__all__ = [
    "coerce_value",
    "get_config_meta_payload",
    "get_config_payload",
    "load_runtime_config",
    "load_store",
    "mask_config",
    "run_config_generator",
    "save_store",
    "set_javdb_session_cookie",
    "update_config_payload",
]


# Register this module's loader as the canonical runtime-config provider for
# core (javdb.*) code (issue #228). The indexer source plugins read config via
# javdb.infra.runtime_config.get_runtime_config() instead of importing apps.*
# directly; this registration wires the app-owned implementation behind that
# accessor. config_service is always imported in the API process (routers depend
# on it), so the provider is registered before any indexer search runs.
from javdb.infra import runtime_config as _runtime_config  # noqa: E402

_runtime_config.register_provider(load_runtime_config)
