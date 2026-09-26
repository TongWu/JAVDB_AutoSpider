"""Verifies that apps.api.infra.auth respects the env > config.py > store > default
precedence on its sensitive settings (single config source enabler for
self-hosters who maintain config.py instead of a separate .env.api file).

After the fix to stop regenerating config.py from PUT /api/config, values
written via the Onboarding wizard land in the override store
(reports/api_config_store.json).  The _resolve() function in auth.py now
consults that store as a fallback so that wizard changes are picked up after
a BE restart, without the user having to edit config.py manually.
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from javdb.infra.api_config_store import make_store


@pytest.fixture(autouse=True)
def _restore_auth_module():
    """Preserve the original auth module in sys.modules across tests that
    do del+reimport.  Without this, later test files that reload
    apps.api.services.runtime pick up a stale auth module with a different
    API_SECRET_KEY, causing JWT verification failures."""
    import apps.api.infra as infra_pkg

    original = sys.modules.get("apps.api.infra.auth")
    yield
    # ``from apps.api.infra import auth`` reads the package attribute, which an
    # import rebinds; keep it consistent with sys.modules so a later test never
    # patches a module the application does not use.
    if original is not None:
        sys.modules["apps.api.infra.auth"] = original
        infra_pkg.auth = original
    elif "apps.api.infra.auth" in sys.modules:
        del sys.modules["apps.api.infra.auth"]
        infra_pkg.__dict__.pop("auth", None)


def _reload_auth_module():
    """Force-reimport so module-level constants are re-evaluated against
    the current env + config.py state."""
    if "apps.api.infra.auth" in sys.modules:
        del sys.modules["apps.api.infra.auth"]
    return importlib.import_module("apps.api.infra.auth")


def _redirect_bootstrap_store(monkeypatch, source):
    """Make a re-import read a temporary store at the production path seam."""
    production_path = Path(__file__).resolve().parents[2] / "reports" / "api_config_store.json"
    original_exists = Path.exists
    original_read_text = Path.read_text

    def redirected_exists(path):
        return original_exists(source) if path == production_path else original_exists(path)

    def redirected_read_text(path, *args, **kwargs):
        if path == production_path:
            return original_read_text(source, *args, **kwargs)
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", redirected_exists)
    monkeypatch.setattr(Path, "read_text", redirected_read_text)


def test_env_wins_over_config(monkeypatch):
    """Env var beats config.py for ADMIN_USERNAME."""
    import javdb.infra.config as _cfg
    monkeypatch.setattr(
        _cfg,
        "_config_module",
        type("FakeCfg", (), {"ADMIN_USERNAME": "from-config-py"}),
    )
    monkeypatch.setenv("ADMIN_USERNAME", "from-env")
    # API_SECRET_KEY must be set to >= 32 chars so the module imports cleanly
    monkeypatch.setenv("API_SECRET_KEY", "x" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD", "any")
    auth = _reload_auth_module()
    assert auth.ADMIN_USERNAME == "from-env"


def test_config_used_when_env_unset(monkeypatch):
    """config.py provides ADMIN_USERNAME when env is unset."""
    import javdb.infra.config as _cfg
    monkeypatch.setattr(
        _cfg,
        "_config_module",
        type(
            "FakeCfg",
            (),
            {
                "ADMIN_USERNAME": "from-config-py",
                "API_SECRET_KEY": "y" * 40,
                "ADMIN_PASSWORD": "secret-from-config",
            },
        ),
    )
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("API_SECRET_KEY", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)
    auth = _reload_auth_module()
    assert auth.ADMIN_USERNAME == "from-config-py"


def test_default_used_when_both_unset(monkeypatch):
    """The hardcoded default 'admin' applies when env AND config.py both lack the field."""
    import javdb.infra.config as _cfg
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.setenv("API_SECRET_KEY", "z" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD", "any")
    auth = _reload_auth_module()
    assert auth.ADMIN_USERNAME == "admin"


def test_empty_env_falls_through_to_config(monkeypatch):
    """Empty env var ('') is treated as 'unset' and falls through to config.py."""
    import javdb.infra.config as _cfg
    monkeypatch.setattr(
        _cfg,
        "_config_module",
        type("FakeCfg", (), {"ADMIN_USERNAME": "from-config-py"}),
    )
    monkeypatch.setenv("ADMIN_USERNAME", "")  # empty, not deleted
    monkeypatch.setenv("API_SECRET_KEY", "a" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD", "any")
    auth = _reload_auth_module()
    assert auth.ADMIN_USERNAME == "from-config-py"


def test_resolve_falls_back_to_override_store(monkeypatch, tmp_path):
    """When env and config.py are both empty, _resolve() reads from
    reports/api_config_store.json so values written via PUT /api/config
    are seen by auth.py after BE restart."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"ADMIN_USERNAME": "from-store"}, {})),
        encoding="utf-8",
    )

    import apps.api.infra.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)

    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    import javdb.infra.config as _cfg
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback") == "from-store"


def test_versioned_legacy_keeps_only_authentication_fallbacks(monkeypatch, tmp_path):
    """A dense upgrade retains API auth without reviving unrelated defaults."""
    store_path = tmp_path / "api_config_store.json"
    api_secret = "s" * 40
    store_path.write_text(
        json.dumps(
            make_store(
                {},
                {
                    "API_SECRET_KEY": api_secret,
                    "ADMIN_USERNAME": "legacy-admin",
                    "ADMIN_PASSWORD": "legacy-admin-password",
                    "ADMIN_PASSWORD_HASH": "legacy-admin-hash",
                    "QB_URL": "https://dense-default.invalid",
                },
            )
        ),
        encoding="utf-8",
    )
    import apps.api.infra.auth as auth_mod
    import javdb.infra.config as core_config

    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)
    monkeypatch.setattr(core_config, "_config_module", type("Config", (), {}))
    monkeypatch.delenv("API_SECRET_KEY", raising=False)
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD_HASH", raising=False)

    assert auth_mod._resolve("API_SECRET_KEY") == api_secret
    assert auth_mod._resolve("ADMIN_USERNAME") == "legacy-admin"
    assert auth_mod._resolve("ADMIN_PASSWORD") == "legacy-admin-password"
    assert auth_mod._resolve("ADMIN_PASSWORD_HASH") == "legacy-admin-hash"
    assert auth_mod._read_store_value("QB_URL") is None


def test_resolve_config_py_wins_over_store(monkeypatch, tmp_path):
    """config.py takes precedence over the override store (env > config.py > store > default)."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps({"ADMIN_USERNAME": "from-store"}), encoding="utf-8"
    )

    import apps.api.infra.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)

    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    import javdb.infra.config as _cfg
    monkeypatch.delenv("JAVDB_API_CONFIG_STORE_PATH", raising=False)
    monkeypatch.setattr(
        _cfg, "_DEFAULT_API_CONFIG_STORE_PATH", store_path, raising=False
    )
    monkeypatch.setattr(
        _cfg,
        "_config_module",
        type("FakeCfg", (), {"ADMIN_USERNAME": "from-config-py"}),
    )

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback") == "from-config-py"


def test_resolve_store_absent_returns_default(monkeypatch, tmp_path):
    """When env, config.py, and store are all absent, _resolve() returns default."""
    store_path = tmp_path / "nonexistent_store.json"  # file does not exist

    import apps.api.infra.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)

    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    import javdb.infra.config as _cfg
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback-default") == "fallback-default"


def test_resolve_decrypts_encrypted_auth_override(monkeypatch, tmp_path):
    """Auth bootstrap decrypts an explicit encrypted API override."""
    store_path = tmp_path / "api_config_store.json"
    encryption_key = Fernet.generate_key().decode("utf-8")
    store_path.write_text(
        json.dumps(
            make_store(
                {
                    "ADMIN_USERNAME": {
                        "enc": Fernet(encryption_key.encode("utf-8")).encrypt(
                            json.dumps("encrypted-admin").encode("utf-8")
                        ).decode("utf-8")
                    }
                },
                {},
            )
        ),
        encoding="utf-8",
    )

    import apps.api.infra.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", encryption_key)

    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    import javdb.infra.config as _cfg
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback") == "encrypted-admin"


def test_restart_bootstrap_decrypts_encrypted_auth_overrides(monkeypatch, tmp_path):
    """A fresh API import can authenticate from encrypted sparse overrides."""
    encryption_key = Fernet.generate_key().decode("utf-8")
    cipher = Fernet(encryption_key.encode("utf-8"))
    store_path = tmp_path / "api_config_store.json"
    api_secret = "encrypted-api-secret-" + "s" * 32
    store_path.write_text(
        json.dumps(
            make_store(
                {
                    "API_SECRET_KEY": {"enc": cipher.encrypt(json.dumps(api_secret).encode()).decode()},
                    "ADMIN_USERNAME": {"enc": cipher.encrypt(json.dumps("encrypted-admin").encode()).decode()},
                    "ADMIN_PASSWORD": {"enc": cipher.encrypt(json.dumps("encrypted-password").encode()).decode()},
                },
                {},
            )
        ),
        encoding="utf-8",
    )
    import javdb.infra.config as core_config

    core_config._reset_api_override_snapshot_for_tests()
    monkeypatch.setattr(core_config, "_config_module", type("Config", (), {}))
    for name in ("API_SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD", "ADMIN_PASSWORD_HASH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("JAVDB_API_CONFIG_STORE_PATH", raising=False)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", encryption_key)
    monkeypatch.setenv("ENVIRONMENT", "production")
    _redirect_bootstrap_store(monkeypatch, store_path)

    auth = _reload_auth_module()

    assert auth.API_SECRET_KEY == api_secret
    assert auth.ADMIN_USERNAME == "encrypted-admin"
    assert auth.PASSWORD_CTX.verify("encrypted-password", auth.ADMIN_PASSWORD_HASH)


def test_restart_bootstrap_fails_closed_for_invalid_encrypted_auth_key(monkeypatch, tmp_path):
    """Bad encryption material cannot turn an encrypted API secret into a fallback."""
    encryption_key = Fernet.generate_key().decode("utf-8")
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(
            make_store(
                {
                    "API_SECRET_KEY": {
                        "enc": Fernet(encryption_key.encode("utf-8")).encrypt(
                            json.dumps("valid-but-unreadable-" + "s" * 32).encode()
                        ).decode()
                    }
                },
                {},
            )
        ),
        encoding="utf-8",
    )
    import javdb.infra.config as core_config

    core_config._reset_api_override_snapshot_for_tests()
    monkeypatch.setattr(core_config, "_config_module", type("Config", (), {}))
    for name in ("API_SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD", "ADMIN_PASSWORD_HASH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("JAVDB_API_CONFIG_STORE_PATH", raising=False)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setenv("ENVIRONMENT", "production")
    _redirect_bootstrap_store(monkeypatch, store_path)

    with pytest.raises(RuntimeError, match="API_SECRET_KEY is required"):
        _reload_auth_module()


def test_resolve_rejects_malformed_encrypted_auth_ciphertext(monkeypatch, tmp_path):
    """Malformed encrypted bootstrap data cannot become an auth value."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"ADMIN_USERNAME": {"enc": "not-a-fernet-token"}}, {})),
        encoding="utf-8",
    )
    import apps.api.infra.auth as auth_mod
    import javdb.infra.config as core_config

    core_config._reset_api_override_snapshot_for_tests()
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)
    monkeypatch.setattr(core_config, "_config_module", type("Config", (), {}))
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback") == "fallback"


def test_resolve_encrypted_blob_without_usable_key_treated_as_absent(monkeypatch, tmp_path):
    """Unreadable or unavailable-key ciphertext must fail closed to the default."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps({"ADMIN_USERNAME": {"enc": "unreadable-ciphertext"}}),
        encoding="utf-8",
    )

    import apps.api.infra.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_STORE_PATH", store_path)

    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    import javdb.infra.config as _cfg
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))

    assert auth_mod._resolve("ADMIN_USERNAME", "fallback") == "fallback"


def test_encrypted_auth_overrides_resolve_after_fresh_auth_bootstrap(monkeypatch, tmp_path):
    """A restart must decrypt auth material saved by the encrypted API store."""
    from apps.api.services import config_service, context
    import javdb.infra.config as _cfg

    store_path = tmp_path / "api_config_store.json"
    encryption_key = Fernet.generate_key().decode("utf-8")
    stored_values = {
        "API_SECRET_KEY": "issue-283-restart-signing-key-0123456789abcdef",
        "ADMIN_PASSWORD": "issue-283-restart-admin-password",
        "ADMIN_PASSWORD_HASH": "issue-283-restart-admin-password-hash",
        "READONLY_PASSWORD": "issue-283-restart-readonly-password",
        "READONLY_PASSWORD_HASH": "issue-283-restart-readonly-password-hash",
    }
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(config_service, "FERNET", Fernet(encryption_key.encode("utf-8")))
    config_service.save_store(stored_values)

    persisted = json.loads(store_path.read_text(encoding="utf-8"))["overrides"]
    assert set(persisted) == set(stored_values)
    assert all(isinstance(value, dict) and value.get("enc") for value in persisted.values())

    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", encryption_key)
    monkeypatch.setenv("ENVIRONMENT", "production")
    for key in stored_values:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("JAVDB_API_CONFIG_STORE_PATH", raising=False)
    _cfg._reset_api_override_snapshot_for_tests()
    monkeypatch.setattr(_cfg, "_config_module", type("FakeCfg", (), {}))

    auth = _reload_auth_module()

    assert auth.API_SECRET_KEY == stored_values["API_SECRET_KEY"]
    assert auth.ADMIN_PASSWORD_HASH == stored_values["ADMIN_PASSWORD_HASH"]
    assert auth.READONLY_PASSWORD_HASH == stored_values["READONLY_PASSWORD_HASH"]
    for key, value in stored_values.items():
        assert auth._resolve(key) == value


@pytest.mark.parametrize(
    "key", ["API_SECRET_KEY", "ADMIN_PASSWORD_HASH", "READONLY_PASSWORD_HASH"]
)
def test_invalid_encryption_key_rejects_auth_material_saves(monkeypatch, tmp_path, key):
    """An invalid key must not persist auth material a restart cannot read."""
    from fastapi import HTTPException

    from apps.api.services import config_service, context

    store_path = tmp_path / "api_config_store.json"
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setattr(config_service, "FERNET", config_service._build_fernet())

    # Both PUT /api/config and the change-password endpoint persist through here.
    with pytest.raises(HTTPException, match="SECRETS_ENCRYPTION_KEY"):
        config_service.update_config_payload(
            {key: "issue-283-auth-material"}, username="admin"
        )

    assert not store_path.exists()


def test_context_does_not_auto_load_dotenv():
    """Regression: apps/api/services/context.py must not auto-load .env files.

    A previous version called ``load_dotenv(REPO_ROOT / ".env")`` at module
    import time. That had two surprising side-effects:

    1. Values in the repo-root .env file silently entered ``os.environ`` —
       overriding config.py via the env>config precedence in _resolve().
    2. Stale .env entries (from earlier debugging sessions) confused
       self-hosters editing config.py to set, e.g., ADMIN_PASSWORD: their
       new value would be ignored in favor of the leaked .env value.

    .env is now strictly for tools that read it directly (docker-compose
    env_file:, the cron-bash entrypoint). The Python API process never
    reads it.
    """
    import inspect
    import apps.api.services.context as ctx
    source = inspect.getsource(ctx)
    assert "load_dotenv" not in source, (
        "context.py is calling load_dotenv() — that auto-leaks .env values "
        "into os.environ at import time and silently overrides config.py."
    )
    assert "from dotenv" not in source, "Drop the dotenv import too."
