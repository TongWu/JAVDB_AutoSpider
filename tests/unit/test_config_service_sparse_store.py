"""Unit tests for sparse store-writes in config_service.

Regression: update_config_payload() previously called load_runtime_config()
(returning the FULL merged config from defaults + config.py + store) and
wrote the entire dict back via save_store(). That made the override store
behave as a config.py snapshot — any single wrong value entered once via
the Onboarding wizard (e.g. typing the ADHOC URL into the QB_URL field)
would land in the store as a permanent override, masking config.py
forever.

Sparse writes load only the existing store, mutate only the requested
keys, and persist back. Unrelated keys never get promoted into the
store, so config.py edits remain visible for fields the user never
touched via the API.
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from types import ModuleType
from typing import Any, Dict


project_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
sys.path.insert(0, project_root)

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from apps.api.services import config_service  # noqa: E402


def _setup_writers(monkeypatch, initial_store: Dict[str, Any]):
    """Stub load_store/save_store to a captured in-memory dict.

    Returns the captured dict — callers assert on its final contents
    after calling update_config_payload / set_javdb_session_cookie.
    """
    captured: Dict[str, Any] = dict(initial_store)

    def _mutate(_path, changes: Dict[str, Any], *, resolve=None) -> None:
        if resolve is not None:
            changes = resolve(changes)
        captured.update(changes)

    monkeypatch.setattr(config_service, "_mutate_store", _mutate)
    return captured


def test_update_writes_only_delta_to_store(monkeypatch):
    """PUT /api/config { QB_URL: ... } must NOT also persist unrelated
    fields from config.py (QB_URL_ADHOC, ADMIN_USERNAME, etc.) into the
    store. Only QB_URL lands."""
    legacy_config = ModuleType("config")
    legacy_config.QB_URL = "http://from-config-py:8080"
    legacy_config.QB_URL_ADHOC = "http://adhoc-from-config-py:9090"
    legacy_config.ADMIN_USERNAME = "admin-from-config-py"
    monkeypatch.setattr(
        config_service.importlib, "import_module", lambda _: legacy_config
    )
    captured = _setup_writers(monkeypatch, initial_store={})

    config_service.update_config_payload(
        {"QB_URL": "http://new-value:1234"}, username="admin"
    )

    # Only the changed key should be in the store. Unrelated keys
    # (QB_URL_ADHOC, ADMIN_USERNAME) MUST NOT be promoted into the store.
    assert captured == {"QB_URL": "http://new-value:1234"}
    assert "QB_URL_ADHOC" not in captured
    assert "ADMIN_USERNAME" not in captured


def test_update_preserves_existing_overrides(monkeypatch):
    """Existing store entries unrelated to the current update stay put."""
    legacy_config = ModuleType("config")
    legacy_config.QB_URL = "http://from-config-py:8080"
    monkeypatch.setattr(
        config_service.importlib, "import_module", lambda _: legacy_config
    )
    captured = _setup_writers(
        monkeypatch,
        initial_store={
            "ADMIN_USERNAME": "explicit-admin-from-wizard",
            "QB_USERNAME": "explicit-qb-user",
        },
    )

    config_service.update_config_payload(
        {"QB_URL": "http://changed:1"}, username="admin"
    )

    assert captured["QB_URL"] == "http://changed:1"
    assert captured["ADMIN_USERNAME"] == "explicit-admin-from-wizard"
    assert captured["QB_USERNAME"] == "explicit-qb-user"


def test_update_unchanged_sentinel_is_skipped(monkeypatch):
    """When the FE submits the masked sensitive placeholder ('********'),
    coerce_value returns '__UNCHANGED__' and that key must NOT be written
    to the store."""
    monkeypatch.setattr(
        config_service.importlib, "import_module", lambda _: ModuleType("config")
    )
    captured = _setup_writers(monkeypatch, initial_store={})

    config_service.update_config_payload(
        {"QB_PASSWORD": "********", "QB_URL": "http://only-me:1"},
        username="admin",
    )

    assert "QB_PASSWORD" not in captured
    assert captured.get("QB_URL") == "http://only-me:1"


def test_update_unchanged_sentinel_preserves_api_signing_key(monkeypatch):
    """The universal masked placeholder must not replace API_SECRET_KEY."""
    monkeypatch.setattr(
        config_service.importlib, "import_module", lambda _: ModuleType("config")
    )
    captured = _setup_writers(
        monkeypatch, initial_store={"API_SECRET_KEY": "existing-signing-key"}
    )

    config_service.update_config_payload(
        {"API_SECRET_KEY": "********"}, username="admin"
    )

    assert captured["API_SECRET_KEY"] == "existing-signing-key"


_SAVED_MEDIA_SERVERS = [{
    "type": "emby",
    "instance": "emby-nas",
    "base_url": "http://emby.example.test:8096",
    "token": "saved-emby-token",
    "libraries": ["JAV"],
}]


def test_update_restores_masked_media_server_tokens(monkeypatch):
    """Saving back a masked MEDIA_SERVERS list keeps each server's saved token."""
    monkeypatch.setattr(
        config_service, "load_runtime_config",
        lambda: {"MEDIA_SERVERS": _SAVED_MEDIA_SERVERS},
    )
    captured = _setup_writers(monkeypatch, initial_store={})
    edited = config_service.mask_config({"MEDIA_SERVERS": _SAVED_MEDIA_SERVERS})["MEDIA_SERVERS"]
    edited[0]["libraries"] = ["JAV", "Uncensored"]

    config_service.update_config_payload({"MEDIA_SERVERS": edited}, username="admin")

    assert captured["MEDIA_SERVERS"] == [
        {**_SAVED_MEDIA_SERVERS[0], "libraries": ["JAV", "Uncensored"]}
    ]


def test_update_rejects_masked_media_token_without_saved_server(monkeypatch):
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: {"MEDIA_SERVERS": []})
    captured = _setup_writers(monkeypatch, initial_store={})
    new_server = {**_SAVED_MEDIA_SERVERS[0], "instance": "plex-home", "token": "********"}

    with pytest.raises(HTTPException) as excinfo:
        config_service.update_config_payload({"MEDIA_SERVERS": [new_server]}, username="admin")

    assert excinfo.value.status_code == 422
    assert "MEDIA_SERVERS" not in captured


def test_update_restores_an_unchanged_masked_media_base_url(monkeypatch):
    """A base_url whose userinfo was masked saves back with its credentials."""
    saved = [{**_SAVED_MEDIA_SERVERS[0],
              "base_url": "http://emby-user:emby-pass@emby.example.test:8096"}]
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: {"MEDIA_SERVERS": saved})
    captured = _setup_writers(monkeypatch, initial_store={})
    edited = config_service.mask_config({"MEDIA_SERVERS": saved})["MEDIA_SERVERS"]
    assert edited[0]["base_url"] == "http://********@emby.example.test:8096"

    config_service.update_config_payload({"MEDIA_SERVERS": edited}, username="admin")

    assert captured["MEDIA_SERVERS"] == saved


@pytest.mark.parametrize("base_url", [
    # The host changed, so the saved credentials no longer apply.
    "http://********@other.example.test:8096",
    # The saved URL has no credentials to restore.
    "http://********@emby.example.test:8096",
])
def test_update_rejects_a_masked_media_base_url_it_cannot_restore(monkeypatch, base_url):
    monkeypatch.setattr(
        config_service, "load_runtime_config",
        lambda: {"MEDIA_SERVERS": [{**_SAVED_MEDIA_SERVERS[0],
                                    "base_url": "http://emby.example.test:8096"}]},
    )
    captured = _setup_writers(monkeypatch, initial_store={})
    server = {**_SAVED_MEDIA_SERVERS[0], "base_url": base_url}

    with pytest.raises(HTTPException) as excinfo:
        config_service.update_config_payload({"MEDIA_SERVERS": [server]}, username="admin")

    assert excinfo.value.status_code == 422
    assert "MEDIA_SERVERS" not in captured


@pytest.mark.parametrize("saved, submitted", [
    # Two submitted servers name the same instance.
    (_SAVED_MEDIA_SERVERS, [
        {**_SAVED_MEDIA_SERVERS[0], "token": "********"},
        {**_SAVED_MEDIA_SERVERS[0], "instance": " emby-nas ", "token": "********"},
    ]),
    # The saved list names the instance twice, so its token is ambiguous.
    ([_SAVED_MEDIA_SERVERS[0], {**_SAVED_MEDIA_SERVERS[0], "token": "other-token"}],
     [{**_SAVED_MEDIA_SERVERS[0], "token": "********"}]),
])
def test_update_rejects_duplicate_media_server_instances(monkeypatch, saved, submitted):
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: {"MEDIA_SERVERS": saved})
    captured = _setup_writers(monkeypatch, initial_store={})

    with pytest.raises(HTTPException) as excinfo:
        config_service.update_config_payload({"MEDIA_SERVERS": submitted}, username="admin")

    assert excinfo.value.status_code == 422
    assert "MEDIA_SERVERS" not in captured


def test_masked_media_token_restores_the_token_saved_under_the_store_lock(
    monkeypatch, tmp_path,
):
    """A token rotated after this request was built but before its store lock
    is kept, not reverted to the token the editor saw."""
    monkeypatch.setattr(config_service.context, "STORE_PATH", tmp_path / "api_config_store.json")
    monkeypatch.setattr(config_service, "FERNET", None)
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY", raising=False)
    config_service.update_config_payload({"MEDIA_SERVERS": _SAVED_MEDIA_SERVERS}, username="admin")
    edited = config_service.mask_config({"MEDIA_SERVERS": _SAVED_MEDIA_SERVERS})["MEDIA_SERVERS"]
    edited[0]["libraries"] = ["JAV", "Uncensored"]
    rotated = [{**_SAVED_MEDIA_SERVERS[0], "token": "rotated-emby-token"}]
    original_lock = config_service._store_lock
    interleaved = []

    @contextmanager
    def rotate_before_first_lock(path):
        if not interleaved:
            interleaved.append(True)
            config_service.update_config_payload({"MEDIA_SERVERS": rotated}, username="other")
        with original_lock(path):
            yield

    monkeypatch.setattr(config_service, "_store_lock", rotate_before_first_lock)
    config_service.update_config_payload({"MEDIA_SERVERS": edited}, username="admin")

    assert config_service.load_store()["MEDIA_SERVERS"] == [
        {**rotated[0], "libraries": ["JAV", "Uncensored"]}
    ]


def test_set_javdb_cookie_writes_only_cookie(monkeypatch):
    """set_javdb_session_cookie must persist only the cookie, not the
    full merged config."""
    legacy_config = ModuleType("config")
    legacy_config.QB_URL = "http://from-config-py:8080"
    legacy_config.ADMIN_USERNAME = "admin-from-config-py"
    monkeypatch.setattr(
        config_service.importlib, "import_module", lambda _: legacy_config
    )
    captured = _setup_writers(
        monkeypatch, initial_store={"ADMIN_USERNAME": "explicit-from-wizard"}
    )

    config_service.set_javdb_session_cookie(
        "session_cookie_abc123", username="admin"
    )

    assert captured["JAVDB_SESSION_COOKIE"] == "session_cookie_abc123"
    # Pre-existing override is preserved.
    assert captured["ADMIN_USERNAME"] == "explicit-from-wizard"
    # config.py value MUST NOT have been promoted into the store.
    assert "QB_URL" not in captured
