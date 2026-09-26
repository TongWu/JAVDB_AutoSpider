"""Regression coverage for API-saved overrides in launched Python jobs."""

from __future__ import annotations

import io
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import types
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from apps.api.services import config_service, context, spider_jobs, task_service
from javdb.infra.api_config_store import MalformedAPIConfigStoreError, make_store


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _write_qb_url_in_child(store_path: str) -> None:
    """Exercise the real API writer from a forked process."""
    context.STORE_PATH = Path(store_path)
    config_service.update_config_payload(
        {"QB_URL": "https://saved.invalid"}, username="audit-admin"
    )


def _write_cookie_in_child(store_path: str, signal_lock_attempt: bool = False) -> None:
    """Exercise the real direct-cookie writer from a forked process."""
    if signal_lock_attempt:
        os.environ["JAVDB_TEST_SECOND_WRITER"] = "1"
    context.STORE_PATH = Path(store_path)
    config_service.set_javdb_session_cookie("fresh-cookie", username="audit-admin")


def test_cfg_requires_explicit_store_path_for_override_precedence(monkeypatch, tmp_path):
    """Only API-spawned children opt into API-store-over-config precedence."""
    from javdb.infra import config as core_config

    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://saved-qb.invalid"}, {})), encoding="utf-8"
    )
    monkeypatch.delenv("JAVDB_API_CONFIG_STORE_PATH", raising=False)
    monkeypatch.setattr(
        core_config, "_DEFAULT_API_CONFIG_STORE_PATH", store_path, raising=False
    )
    monkeypatch.setattr(
        core_config,
        "_config_module",
        type("Config", (), {"QB_URL": "https://manual-qb.invalid"}),
    )

    core_config._reset_api_override_snapshot_for_tests()
    assert core_config.cfg("QB_URL", "") == "https://manual-qb.invalid"
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    core_config._reset_api_override_snapshot_for_tests()
    assert core_config.cfg("QB_URL", "") == "https://saved-qb.invalid"


def test_api_saved_override_wins_in_real_child_without_rewriting_config_py(
    monkeypatch, tmp_path
):
    """A saved API override reaches a fresh interpreter through ``cfg``.

    The probe is deliberately a real child process.  It has a synthetic
    ``config.py`` plus an API-written sparse store, so it proves the actual
    import-time CLI configuration seam rather than an in-process provider.
    """
    store_path = tmp_path / "api_config_store.json"
    (tmp_path / "config.py").write_text(
        "QB_URL = 'https://old-qb.invalid'\n"
        "QB_USERNAME = 'unchanged-user'\n"
        "CUSTOM_DEPLOYMENT_KEY = 'keep-me'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    assert config_service.update_config_payload(
        {"QB_URL": "https://saved-qb.invalid", "QB_PASSWORD": "********"},
        username="audit-admin",
    ) == {"status": "ok"}
    assert json.loads(store_path.read_text(encoding="utf-8"))["overrides"] == {
        "QB_URL": "https://saved-qb.invalid"
    }

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from javdb.infra.config import cfg; "
                "print(json.dumps({'url': cfg('QB_URL', ''), "
                "'username': cfg('QB_USERNAME', ''), "
                "'custom': cfg('CUSTOM_DEPLOYMENT_KEY', '')}))"
            ),
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert json.loads(completed.stdout) == {
        "url": "https://saved-qb.invalid",
        "username": "unchanged-user",
        "custom": "keep-me",
    }


def test_spawn_job_passes_only_store_path_not_saved_secrets(monkeypatch, tmp_path):
    """The launch contract points at the protected store; it never serializes secrets."""
    class FakeProcess:
        pid = 12345

        def poll(self):
            return None

    popen_calls = []

    def fake_popen(command, **kwargs):
        popen_calls.append((list(command), kwargs))
        return FakeProcess()

    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text('{"QB_PASSWORD": "synthetic-secret"}', encoding="utf-8")
    monkeypatch.setattr(context, "JOB_LOG_DIR", jobs_dir)
    monkeypatch.setattr(context, "RESOLVED_JOB_LOG_DIR", jobs_dir.resolve())
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(task_service.subprocess, "Popen", fake_popen)

    job = task_service._spawn_job(
        "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
    )
    try:
        command, kwargs = popen_calls[0]
        child_env = kwargs["env"]
        assert child_env["JAVDB_API_CONFIG_STORE_PATH"] == str(store_path)
        assert all("synthetic-secret" not in token for token in command)
        assert all("synthetic-secret" not in value for value in child_env.values())
        assert "synthetic-secret" not in (jobs_dir / f"{job['job_id']}.meta.json").read_text(
            encoding="utf-8"
        )
    finally:
        task_service.JOBS.pop(job["job_id"], None)


@pytest.mark.parametrize(
    "encrypted_override",
    [
        {"enc": Fernet(Fernet.generate_key()).encrypt(b'[]').decode()},
        {"enc": 42},
    ],
)
def test_api_launcher_rejects_unreadable_explicit_encrypted_override(
    monkeypatch, tmp_path, encrypted_override
):
    """An API child must not launch if an explicit encrypted override is unreadable."""
    from javdb.infra.config import UndecryptableAPIConfigOverrideError

    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"PROXY_POOL": encrypted_override}, {})),
        encoding="utf-8",
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY", raising=False)

    def unexpected_popen(*_args, **_kwargs):
        pytest.fail("unreadable explicit override launched a child process")

    monkeypatch.setattr(task_service.subprocess, "Popen", unexpected_popen)

    with pytest.raises(UndecryptableAPIConfigOverrideError, match="PROXY_POOL"):
        task_service._spawn_job(
            "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
        )


def test_api_launcher_rejects_unsupported_store_version_before_popen(monkeypatch, tmp_path):
    """A future envelope blocks launch without revealing or rewriting its bytes."""
    from javdb.infra.api_config_store import UnsupportedStoreVersionError

    store_path = tmp_path / "api_config_store.json"
    future_version = "future-version-must-not-appear"
    future_value = "future-value-must-not-appear"
    original = (
        f'{{"version":{json.dumps(future_version)},"overrides":'
        f'{{"PROXY_POOL":{json.dumps(future_value)}}}}}\n'
    ).encode("utf-8")
    store_path.write_bytes(original)
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    def unexpected_popen(*_args, **_kwargs):
        pytest.fail("unsupported override store launched a child process")

    monkeypatch.setattr(task_service.subprocess, "Popen", unexpected_popen)

    with pytest.raises(
        UnsupportedStoreVersionError,
        match=r"^Unsupported API config store version\.$",
    ) as excinfo:
        task_service._spawn_job(
            "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
        )

    assert future_version not in str(excinfo.value)
    assert future_value not in str(excinfo.value)
    assert store_path.read_bytes() == original


@pytest.mark.parametrize(
    "raw,stored_marker",
    [
        (b"null\n", "top-level-null-marker"),
        (b'["top-level-array-marker"]\n', "top-level-array-marker"),
        (b'"top-level-string-marker"\n', "top-level-string-marker"),
        (b"7\n", "top-level-number-marker"),
        (b"false\n", "top-level-boolean-marker"),
        (b'{"version":1,"overrides":null,"stored":"override-null-marker"}\n', "override-null-marker"),
        (b'{"version":1,"overrides":[],"stored":"override-array-marker"}\n', "override-array-marker"),
        (b'{"version":1,"overrides":"override-scalar-marker"}\n', "override-scalar-marker"),
        (b'{"version":1,"legacy":null,"stored":"legacy-null-marker"}\n', "legacy-null-marker"),
        (b'{"version":1,"legacy":[],"stored":"legacy-array-marker"}\n', "legacy-array-marker"),
        (b'{"version":1,"legacy":"legacy-scalar-marker"}\n', "legacy-scalar-marker"),
    ],
)
def test_api_launcher_rejects_structurally_invalid_store_before_popen(
    monkeypatch, tmp_path, raw, stored_marker
):
    """A selected parseable malformed store must never reach ``Popen``."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_bytes(raw)
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    def unexpected_popen(*_args, **_kwargs):
        pytest.fail("structurally invalid override store launched a child process")

    monkeypatch.setattr(task_service.subprocess, "Popen", unexpected_popen)

    with pytest.raises(
        MalformedAPIConfigStoreError,
        match=r"^Malformed API config override store\.$",
    ) as excinfo:
        task_service._spawn_job(
            "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
        )

    assert stored_marker not in str(excinfo.value)
    assert store_path.read_bytes() == raw


@pytest.mark.parametrize(
    "raw,stored_marker",
    [
        (b"null\n", "top-level-null-marker"),
        (b'["top-level-array-marker"]\n', "top-level-array-marker"),
        (b'"top-level-string-marker"\n', "top-level-string-marker"),
        (b"7\n", "top-level-number-marker"),
        (b"false\n", "top-level-boolean-marker"),
        (b'{"version":1,"overrides":null,"stored":"override-null-marker"}\n', "override-null-marker"),
        (b'{"version":1,"overrides":[],"stored":"override-array-marker"}\n', "override-array-marker"),
        (b'{"version":1,"overrides":"override-scalar-marker"}\n', "override-scalar-marker"),
        (b'{"version":1,"legacy":null,"stored":"legacy-null-marker"}\n', "legacy-null-marker"),
        (b'{"version":1,"legacy":[],"stored":"legacy-array-marker"}\n', "legacy-array-marker"),
        (b'{"version":1,"legacy":"legacy-scalar-marker"}\n', "legacy-scalar-marker"),
    ],
)
def test_real_opted_in_child_rejects_structurally_invalid_store_without_fallback(
    tmp_path, raw, stored_marker
):
    """A real child rejects malformed structure before exposing source or fallback."""
    store_path = tmp_path / "api_config_store.json"
    fallback = "config-fallback-must-not-appear"
    store_path.write_bytes(raw)
    (tmp_path / "config.py").write_text(f"QB_URL = {fallback!r}\n", encoding="utf-8")
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('QB_URL', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=False,
        capture_output=True,
        text=True,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "Malformed API config override store." in output
    assert stored_marker not in output
    assert fallback not in output
    assert store_path.read_bytes() == raw


@pytest.mark.parametrize("store_kind", ["truncated-json", "directory-oserror"])
def test_api_launcher_rejects_present_corrupt_store_before_popen(
    monkeypatch, tmp_path, store_kind
):
    """A present unreadable store must block launch without leaking or rewriting it.

    Removing the present-store read/parse boundary in ``config.py`` makes this
    test fail by reaching ``Popen``; a missing file remains covered separately
    as the documented fallback case.
    """
    store_path = tmp_path / "api_config_store.json"
    stored_marker = "stored-value-must-not-appear"
    original = json.dumps(
        {"version": 1, "overrides": {"QB_URL": stored_marker}},
        separators=(",", ":"),
    )[:-1].encode("utf-8")
    if store_kind == "truncated-json":
        store_path.write_bytes(original)
    else:
        store_path.mkdir()

    monkeypatch.setattr(context, "STORE_PATH", store_path)

    def unexpected_popen(*_args, **_kwargs):
        pytest.fail("corrupt explicit override store launched a child process")

    monkeypatch.setattr(task_service.subprocess, "Popen", unexpected_popen)

    with pytest.raises(
        RuntimeError,
        match=r"^Unable to read explicit API config override store\.$",
    ) as excinfo:
        task_service._spawn_job(
            "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
        )

    assert stored_marker not in str(excinfo.value)
    if store_kind == "truncated-json":
        assert store_path.read_bytes() == original


@pytest.mark.parametrize("store_kind", ["truncated-json", "directory-oserror"])
def test_real_opted_in_child_rejects_present_corrupt_store_without_fallback(
    tmp_path, store_kind
):
    """A real child closes corrupt explicit stores instead of using config.py."""
    store_path = tmp_path / "api_config_store.json"
    stored_marker = "stored-value-must-not-appear"
    fallback = "config-fallback-must-not-appear"
    original = json.dumps(
        {"version": 1, "overrides": {"QB_URL": stored_marker}},
        separators=(",", ":"),
    )[:-1].encode("utf-8")
    if store_kind == "truncated-json":
        store_path.write_bytes(original)
    else:
        store_path.mkdir()
    (tmp_path / "config.py").write_text(f"QB_URL = {fallback!r}\n", encoding="utf-8")

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('QB_URL', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=False,
        capture_output=True,
        text=True,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "Unable to read explicit API config override store." in output
    assert stored_marker not in output
    assert fallback not in output
    if store_kind == "truncated-json":
        assert store_path.read_bytes() == original


@pytest.mark.parametrize("store_state", ["absent", "sparse-missing"])
def test_absent_or_sparse_missing_explicit_store_keeps_parent_and_child_fallback(
    monkeypatch, tmp_path, store_state
):
    """Only absent stores and missing sparse keys retain the fallback contract."""
    class FakeProcess:
        pid = 12345

        def poll(self):
            return None

    store_path = tmp_path / "api_config_store.json"
    fallback = "config-fallback-remains-allowed"
    if store_state == "sparse-missing":
        store_path.write_text(
            json.dumps(make_store({"QB_USERNAME": "saved-user"}, {})), encoding="utf-8"
        )
    (tmp_path / "config.py").write_text(f"QB_URL = {fallback!r}\n", encoding="utf-8")
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(context, "JOB_LOG_DIR", jobs_dir)
    monkeypatch.setattr(context, "RESOLVED_JOB_LOG_DIR", jobs_dir.resolve())
    with monkeypatch.context() as launch_patch:
        launch_patch.setattr(
            task_service.subprocess, "Popen", lambda *_args, **_kwargs: FakeProcess()
        )
        job = task_service._spawn_job(
            "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
        )
        task_service.JOBS.pop(job["job_id"], None)

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('QB_URL', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.strip() == fallback


@pytest.mark.parametrize("payload", ["", 0, False, None, []], ids=["empty", "zero", "false", "null", "list"])
def test_unrelated_sparse_save_preserves_falsy_encrypted_entry_and_real_child_fails_closed(
    monkeypatch, tmp_path, payload
):
    """Every present ``enc`` key stays opaque, even when its payload is falsy.

    Changing the writer predicate back to ``item.get('enc')`` makes the
    unrelated save re-encrypt the malformed mapping and lets the real child
    consume it as a plaintext dictionary.
    """
    store_path = tmp_path / "api_config_store.json"
    key = Fernet.generate_key().decode("utf-8")
    original_entry = {"enc": payload}
    encoded_entry = json.dumps(original_entry, ensure_ascii=False, separators=(",", ":"))
    store_path.write_text(
        json.dumps(make_store({"PROXY_POOL": original_entry}, {})), encoding="utf-8"
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", key)
    monkeypatch.setattr(config_service, "FERNET", Fernet(key.encode("utf-8")))

    assert config_service.update_config_payload(
        {"QB_URL": "https://unrelated-save.invalid"}, username="audit-admin"
    ) == {"status": "ok"}
    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert json.dumps(
        persisted["overrides"]["PROXY_POOL"], ensure_ascii=False, separators=(",", ":")
    ) == encoded_entry
    assert persisted["overrides"]["QB_URL"] == "https://unrelated-save.invalid"

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('PROXY_POOL', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=False,
        capture_output=True,
        text=True,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "PROXY_POOL" in output
    assert "https://unrelated-save.invalid" not in output


def test_api_launcher_keeps_sparse_missing_override_fallback(monkeypatch, tmp_path):
    """A sparse store without a key remains launchable and does not fail closed."""
    class FakeProcess:
        pid = 12345

        def poll(self):
            return None

    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://saved.invalid"}, {})),
        encoding="utf-8",
    )
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(context, "JOB_LOG_DIR", jobs_dir)
    monkeypatch.setattr(context, "RESOLVED_JOB_LOG_DIR", jobs_dir.resolve())
    monkeypatch.setattr(task_service.subprocess, "Popen", lambda *_args, **_kwargs: FakeProcess())

    job = task_service._spawn_job(
        "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
    )
    task_service.JOBS.pop(job["job_id"], None)


def test_all_api_python_launchers_pass_only_the_explicit_store_path(
    monkeypatch, tmp_path
):
    """Daily and public Spider launches share the child-store contract."""
    class FakeProcess:
        pid = 12345
        stdout = io.StringIO("")

        def poll(self):
            return None

        def wait(self):
            return 0

    popen_calls = []

    def fake_popen(command, **kwargs):
        popen_calls.append((list(command), kwargs))
        return FakeProcess()

    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text('{"QB_PASSWORD": "synthetic-secret"}', encoding="utf-8")
    monkeypatch.setattr(context, "JOB_LOG_DIR", jobs_dir)
    monkeypatch.setattr(context, "RESOLVED_JOB_LOG_DIR", jobs_dir.resolve())
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(task_service.subprocess, "Popen", fake_popen)

    task_job = task_service._spawn_job(
        "daily", ["python3", "-u", "-m", "apps.cli.pipeline", "--dry-run"]
    )
    assert spider_jobs._spider_job_semaphore.acquire(blocking=False)
    spider_jobs._spider_jobs["direct-spider"] = {}
    try:
        spider_jobs._run_spider_job("direct-spider", ["--dry-run"])
        launched_modules = {
            next(part for part in command if part.startswith("apps.cli.")): (command, kwargs)
            for command, kwargs in popen_calls
        }
        assert set(launched_modules) == {"apps.cli.pipeline", "apps.cli.spider"}
        for command, kwargs in launched_modules.values():
            child_env = kwargs["env"]
            assert child_env["JAVDB_API_CONFIG_STORE_PATH"] == str(store_path)
            assert all("synthetic-secret" not in token for token in command)
            assert all("synthetic-secret" not in value for value in child_env.values())
        # The store path must not displace the ADR-061 snapshot job identity.
        assert launched_modules["apps.cli.pipeline"][1]["env"][
            "JAVDB_CONFIG_SNAPSHOT_JOB_ID"
        ] == task_job["job_id"]
        assert launched_modules["apps.cli.spider"][1]["env"][
            "JAVDB_CONFIG_SNAPSHOT_JOB_ID"
        ] == "direct-spider"
    finally:
        task_service.JOBS.pop(task_job["job_id"], None)
        spider_jobs._spider_jobs.pop("direct-spider", None)


def test_saved_override_store_is_owner_only(monkeypatch, tmp_path):
    """The child-process source is protected at rest rather than copied to argv."""
    store_path = tmp_path / "api_config_store.json"
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    config_service.save_store({"QB_URL": "https://saved-qb.invalid"})

    assert stat.S_IMODE(store_path.stat().st_mode) == 0o600


def test_valid_encrypted_sensitive_save_reaches_real_child(monkeypatch, tmp_path):
    """A valid Fernet key encrypts at rest and remains usable in a fresh child."""
    store_path = tmp_path / "api_config_store.json"
    key = Fernet.generate_key().decode("utf-8")
    saved_secret = "saved-sensitive-child-value"
    (tmp_path / "config.py").write_text(
        "QB_PASSWORD = 'config-fallback-value'\n", encoding="utf-8"
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(config_service, "FERNET", Fernet(key.encode("utf-8")))
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", key)

    assert config_service.update_config_payload(
        {"QB_PASSWORD": saved_secret}, username="audit-admin"
    ) == {"status": "ok"}
    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert "enc" in persisted["overrides"]["QB_PASSWORD"]
    assert saved_secret not in store_path.read_text(encoding="utf-8")

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from hashlib import sha256; from javdb.infra.config import cfg; "
                "print(sha256(str(cfg('QB_PASSWORD', '')).encode()).hexdigest())"
            ),
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.strip() == sha256(saved_secret.encode()).hexdigest()


def test_invalid_encryption_key_rejects_sensitive_api_save(monkeypatch, tmp_path):
    """A bad configured key cannot acknowledge an unreadable sensitive override."""
    store_path = tmp_path / "api_config_store.json"
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setattr(config_service, "FERNET", config_service._build_fernet())

    with pytest.raises(HTTPException, match="SECRETS_ENCRYPTION_KEY"):
        config_service.update_config_payload(
            {"QB_PASSWORD": "sensitive-value"}, username="audit-admin"
        )

    assert not store_path.exists()


def test_non_sensitive_update_preserves_undecryptable_sensitive_ciphertext(
    monkeypatch, tmp_path
):
    """A sparse update must not discard a secret encrypted by another key."""
    store_path = tmp_path / "api_config_store.json"
    original_key = Fernet.generate_key()
    original_ciphertext = Fernet(original_key).encrypt(
        json.dumps("existing-sensitive-value").encode("utf-8")
    ).decode("utf-8")
    original_entry = {"enc": original_ciphertext}
    store_path.write_text(
        json.dumps({"QB_PASSWORD": original_entry}), encoding="utf-8"
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setattr(config_service, "FERNET", config_service._build_fernet())

    assert config_service.update_config_payload(
        {"QB_URL": "https://new-qb.invalid"}, username="audit-admin"
    ) == {"status": "ok"}

    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert persisted["legacy"]["QB_PASSWORD"] == original_entry
    assert persisted["overrides"]["QB_URL"] == "https://new-qb.invalid"


def test_invalid_key_rejects_sensitive_replacement_of_opaque_ciphertext(
    monkeypatch, tmp_path
):
    """A retained ciphertext never permits an invalid-key secret replacement."""
    store_path = tmp_path / "api_config_store.json"
    original_ciphertext = Fernet(Fernet.generate_key()).encrypt(
        json.dumps("existing-sensitive-value").encode("utf-8")
    ).decode("utf-8")
    store_path.write_text(
        json.dumps({"QB_PASSWORD": {"enc": original_ciphertext}}),
        encoding="utf-8",
    )
    original_store = store_path.read_text(encoding="utf-8")
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setattr(config_service, "FERNET", config_service._build_fernet())

    with pytest.raises(HTTPException, match="SECRETS_ENCRYPTION_KEY"):
        config_service.update_config_payload(
            {"QB_PASSWORD": "replacement-sensitive-value"}, username="audit-admin"
        )

    assert store_path.read_text(encoding="utf-8") == original_store


def test_automatic_refresh_replaces_api_saved_cookie_for_next_child(
    monkeypatch, tmp_path
):
    """An opted-in refresh replaces the stale API cookie for the next child."""
    from javdb.spider.auth.login import update_config_file
    from javdb.spider.fetch import session
    from javdb.spider.runtime.context import SpiderRuntime

    store_path = tmp_path / "api_config_store.json"
    encryption_key = Fernet.generate_key().decode("utf-8")
    stale_cookie = "stale-api-cookie"
    refreshed_cookie = "refreshed-api-cookie"
    (tmp_path / "config.py").write_text(
        "JAVDB_SESSION_COOKIE = 'config-stale-cookie'\n", encoding="utf-8"
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(
        config_service, "FERNET", Fernet(encryption_key.encode("utf-8"))
    )
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", encryption_key)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    assert config_service.update_config_payload(
        {"JAVDB_SESSION_COOKIE": stale_cookie}, username="audit-admin"
    ) == {"status": "ok"}
    assert stale_cookie not in store_path.read_text(encoding="utf-8")

    fake_login = types.ModuleType("javdb.spider.auth.login")
    fake_login.login_with_retry = lambda *args, **kwargs: (
        True,
        refreshed_cookie,
        "ok",
    )
    fake_login.update_config_file = update_config_file
    monkeypatch.setitem(sys.modules, "javdb.spider.auth.login", fake_login)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")

    success, cookie, _proxy_name = session.attempt_login_refresh(
        spider_uses_proxy=False,
        publish_to_do=False,
        runtime=SpiderRuntime(),
    )

    assert success is True
    assert cookie == refreshed_cookie
    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert "enc" in persisted["overrides"]["JAVDB_SESSION_COOKIE"]
    assert refreshed_cookie not in store_path.read_text(encoding="utf-8")
    assert stat.S_IMODE(store_path.stat().st_mode) == 0o600

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from hashlib import sha256; from javdb.infra.config import cfg; "
                "print(sha256(str(cfg('JAVDB_SESSION_COOKIE', '')).encode()).hexdigest())"
            ),
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.strip() == sha256(refreshed_cookie.encode()).hexdigest()
    assert refreshed_cookie not in completed.stdout
    assert refreshed_cookie not in completed.stderr


def test_refresh_uses_cookie_when_api_store_sync_fails(
    monkeypatch, caplog, tmp_path
):
    """An unavailable override store cannot invalidate a successful login."""
    from javdb.spider.fetch import session
    from javdb.spider.runtime.context import SpiderRuntime

    refreshed_cookie = "current-run-cookie-that-must-not-leak"
    fake_login = types.ModuleType("javdb.spider.auth.login")
    fake_login.login_with_retry = lambda *args, **kwargs: (
        True,
        refreshed_cookie,
        "ok",
    )
    fake_login.update_config_file = lambda _cookie: False
    monkeypatch.setitem(sys.modules, "javdb.spider.auth.login", fake_login)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(tmp_path / "store.json"))
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")
    monkeypatch.setattr(
        session, "_sync_refreshed_cookie_to_explicit_api_store", lambda _cookie: False
    )
    runtime = SpiderRuntime()

    success, cookie, _proxy_name = session.attempt_login_refresh(
        spider_uses_proxy=False,
        publish_to_do=False,
        runtime=runtime,
    )

    assert success is True
    assert cookie == refreshed_cookie
    assert runtime.login.refreshed_session_cookie == refreshed_cookie
    assert refreshed_cookie not in caplog.text


def test_failed_fixed_page_verification_never_persists_rejected_api_cookie(
    monkeypatch, tmp_path
):
    """A rejected coordinator refresh cannot mask a repaired config.py child."""
    from javdb.spider.fetch import login_coordinator, session
    from javdb.spider.fetch.login_coordinator import LoginCoordinator
    from javdb.spider.runtime.context import SpiderRuntime

    rejected_cookie = "cookie-rejected-by-fixed-page"
    repaired_cookie = "cookie-from-repaired-config"
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://keep.invalid"}, {})),
        encoding="utf-8",
    )
    (tmp_path / "config.py").write_text(
        f"JAVDB_SESSION_COOKIE = {repaired_cookie!r}\n", encoding="utf-8"
    )

    fake_login = types.ModuleType("javdb.spider.auth.login")
    fake_login.login_with_retry = lambda *args, **kwargs: (
        True,
        rejected_cookie,
        "ok",
    )
    fake_login.update_config_file = lambda _cookie: False
    monkeypatch.setitem(sys.modules, "javdb.spider.auth.login", fake_login)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")
    monkeypatch.setattr(
        login_coordinator, "LOGIN_VERIFICATION_URLS", ["https://javdb.test/fixed"]
    )
    monkeypatch.setattr(
        login_coordinator, "verify_login_via_fixed_pages", lambda *args, **kwargs: False
    )

    worker = types.SimpleNamespace(
        worker_id=1,
        proxy_name="P1",
        proxy_config={"http": "http://p1.invalid"},
        _handler=types.SimpleNamespace(
            config=types.SimpleNamespace(javdb_session_cookie="")
        ),
    )
    coordinator = LoginCoordinator(all_workers=[worker], runtime=SpiderRuntime())

    verified, cookie = coordinator._login_and_verify(worker)

    assert verified is False
    assert cookie is None
    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert persisted["overrides"] == {"QB_URL": "https://keep.invalid"}
    assert rejected_cookie not in store_path.read_text(encoding="utf-8")

    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('JAVDB_SESSION_COOKIE', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.strip() == repaired_cookie
    assert rejected_cookie not in completed.stdout
    assert rejected_cookie not in completed.stderr


def test_failed_fixed_page_verification_never_writes_rejected_cookie_to_config_py(
    monkeypatch, tmp_path
):
    """The real config.py writer runs only after fixed-page acceptance."""
    from javdb.spider.auth import login as auth_login
    from javdb.spider.fetch import login_coordinator, session
    from javdb.spider.fetch.login_coordinator import LoginCoordinator
    from javdb.spider.runtime.context import SpiderRuntime

    rejected_cookie = "cookie-rejected-before-config-write"
    repaired_cookie = "cookie-already-in-config"
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://keep.invalid"}, {})),
        encoding="utf-8",
    )
    config_path = tmp_path / "config.py"
    config_path.write_text(
        f"JAVDB_SESSION_COOKIE = {repaired_cookie!r}\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        auth_login,
        "login_with_retry",
        lambda *args, **kwargs: (True, rejected_cookie, "ok"),
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")
    monkeypatch.setattr(
        login_coordinator, "LOGIN_VERIFICATION_URLS", ["https://javdb.test/fixed"]
    )
    monkeypatch.setattr(
        login_coordinator, "verify_login_via_fixed_pages", lambda *args, **kwargs: False
    )

    worker = types.SimpleNamespace(
        worker_id=1,
        proxy_name="P1",
        proxy_config={"http": "http://p1.invalid"},
        _handler=types.SimpleNamespace(
            config=types.SimpleNamespace(javdb_session_cookie="")
        ),
    )
    coordinator = LoginCoordinator(all_workers=[worker], runtime=SpiderRuntime())

    verified, cookie = coordinator._login_and_verify(worker)

    assert (verified, cookie) == (False, None)
    assert rejected_cookie not in config_path.read_text(encoding="utf-8")
    assert repaired_cookie in config_path.read_text(encoding="utf-8")
    assert rejected_cookie not in store_path.read_text(encoding="utf-8")


def test_successful_fixed_page_verification_syncs_cookie_to_all_durable_sinks(
    monkeypatch, tmp_path
):
    """Accepted coordinator cookies still update both config.py and the store."""
    from javdb.spider.auth import login as auth_login
    from javdb.spider.fetch import login_coordinator, session
    from javdb.spider.fetch.login_coordinator import LoginCoordinator
    from javdb.spider.runtime.context import SpiderRuntime

    accepted_cookie = "cookie-accepted-after-fixed-page"
    store_path = tmp_path / "api_config_store.json"
    config_path = tmp_path / "config.py"
    config_path.write_text("JAVDB_SESSION_COOKIE = 'stale-cookie'\n", encoding="utf-8")
    monkeypatch.setattr(
        auth_login,
        "login_with_retry",
        lambda *args, **kwargs: (True, accepted_cookie, "ok"),
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")
    monkeypatch.setattr(
        login_coordinator, "LOGIN_VERIFICATION_URLS", ["https://javdb.test/fixed"]
    )
    monkeypatch.setattr(
        login_coordinator, "verify_login_via_fixed_pages", lambda *args, **kwargs: True
    )

    worker = types.SimpleNamespace(
        worker_id=1,
        proxy_name="P1",
        proxy_config={"http": "http://p1.invalid"},
        _handler=types.SimpleNamespace(
            config=types.SimpleNamespace(javdb_session_cookie="")
        ),
    )
    coordinator = LoginCoordinator(all_workers=[worker], runtime=SpiderRuntime())

    assert coordinator._login_and_verify(worker) == (True, accepted_cookie)
    assert accepted_cookie in config_path.read_text(encoding="utf-8")
    assert (
        json.loads(store_path.read_text(encoding="utf-8"))["overrides"]
        ["JAVDB_SESSION_COOKIE"]
        == accepted_cookie
    )


def test_coordinator_persists_api_cookie_when_fixed_page_checks_are_disabled(
    monkeypatch, tmp_path
):
    """The documented legacy no-fixed-page path still persists an accepted cookie."""
    from javdb.spider.fetch import login_coordinator, session
    from javdb.spider.fetch.login_coordinator import LoginCoordinator
    from javdb.spider.runtime.context import SpiderRuntime

    accepted_cookie = "cookie-accepted-without-fixed-pages"
    store_path = tmp_path / "api_config_store.json"
    fake_login = types.ModuleType("javdb.spider.auth.login")
    fake_login.login_with_retry = lambda *args, **kwargs: (
        True,
        accepted_cookie,
        "ok",
    )
    fake_login.update_config_file = lambda _cookie: False
    monkeypatch.setitem(sys.modules, "javdb.spider.auth.login", fake_login)
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    monkeypatch.setattr(session, "LOGIN_FEATURE_AVAILABLE", True)
    monkeypatch.setattr(session, "JAVDB_USERNAME", "configured-user")
    monkeypatch.setattr(session, "JAVDB_PASSWORD", "configured-password")
    monkeypatch.setattr(login_coordinator, "LOGIN_VERIFICATION_URLS", [])

    worker = types.SimpleNamespace(
        worker_id=1,
        proxy_name="P1",
        proxy_config={"http": "http://p1.invalid"},
        _handler=types.SimpleNamespace(
            config=types.SimpleNamespace(javdb_session_cookie="")
        ),
    )
    coordinator = LoginCoordinator(all_workers=[worker], runtime=SpiderRuntime())

    verified, cookie = coordinator._login_and_verify(worker)

    assert verified is True
    assert cookie == accepted_cookie
    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert persisted["overrides"]["JAVDB_SESSION_COOKIE"] == accepted_cookie


def test_cookie_sync_keeps_child_runtime_config_on_its_launch_snapshot(tmp_path):
    """A real child cookie sync cannot install a later live config provider."""
    old_pool = [{"name": "old", "http": "http://old.invalid"}]
    new_pool = [{"name": "new", "http": "http://new.invalid"}]
    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"PROXY_POOL": old_pool}, {})), encoding="utf-8"
    )
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from pathlib import Path; "
                "from javdb.infra.config import cfg; "
                "from javdb.infra import runtime_config; "
                "from javdb.spider.fetch.session import _sync_refreshed_cookie_to_explicit_api_store; "
                "old = cfg('PROXY_POOL', []); "
                "assert _sync_refreshed_cookie_to_explicit_api_store('accepted-cookie'); "
                f"path = Path({str(store_path)!r}); "
                "payload = json.loads(path.read_text()); "
                f"payload['overrides']['PROXY_POOL'] = {new_pool!r}; "
                "path.write_text(json.dumps(payload)); "
                "print(json.dumps({'cfg': cfg('PROXY_POOL', []), "
                "'runtime': runtime_config.get_runtime_config()['PROXY_POOL'], "
                "'provider_is_none': runtime_config._provider is None}))"
            ),
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    observed = json.loads(completed.stdout)
    assert observed == {
        "cfg": old_pool,
        "runtime": old_pool,
        "provider_is_none": True,
    }
    assert "accepted-cookie" not in completed.stdout
    assert "accepted-cookie" not in completed.stderr


def test_legacy_dense_snapshot_is_quarantined_during_sparse_upgrade(
    monkeypatch, tmp_path
):
    """Only the current request becomes an active override during migration."""
    from javdb.infra import config as core_config

    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps({"QB_URL": "https://legacy.invalid", "QB_USERNAME": "legacy"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setattr(
        core_config, "_config_module", type("Config", (), {"QB_URL": "https://config.invalid"})
    )
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    core_config._reset_api_override_snapshot_for_tests()

    assert core_config.cfg("QB_URL", "") == "https://config.invalid"
    assert config_service.update_config_payload(
        {"QB_URL": "https://explicit.invalid"}, username="audit-admin"
    ) == {"status": "ok"}

    persisted = json.loads(store_path.read_text(encoding="utf-8"))
    assert persisted["version"] == 1
    assert persisted["overrides"] == {"QB_URL": "https://explicit.invalid"}
    assert persisted["legacy"] == {
        "QB_URL": "https://legacy.invalid", "QB_USERNAME": "legacy"
    }


def test_real_opted_in_child_quarantines_unversioned_dense_store(tmp_path):
    """A genuine legacy store remains launchable but cannot override config.py."""
    store_path = tmp_path / "api_config_store.json"
    legacy_value = "https://dense-legacy.invalid"
    config_fallback = "https://config-fallback.invalid"
    original = json.dumps({"QB_URL": legacy_value}).encode("utf-8")
    store_path.write_bytes(original)
    (tmp_path / "config.py").write_text(
        f"QB_URL = {config_fallback!r}\n", encoding="utf-8"
    )
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    child_env["JAVDB_API_CONFIG_STORE_PATH"] = str(store_path)

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from javdb.infra.config import cfg; print(cfg('QB_URL', ''))",
        ],
        cwd=tmp_path,
        env=child_env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert completed.stdout.strip() == config_fallback
    assert legacy_value not in completed.stdout
    assert store_path.read_bytes() == original


def test_invalid_key_allows_unrelated_update_and_preserves_existing_values(
    monkeypatch, tmp_path
):
    """Only a sensitive key changed by this request is rejected with a bad key."""
    store_path = tmp_path / "api_config_store.json"
    opaque = {"enc": Fernet(Fernet.generate_key()).encrypt(b'"opaque"').decode()}
    original = make_store({"QB_PASSWORD": "legacy-plain", "SMTP_PASSWORD": opaque}, {})
    store_path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    monkeypatch.setattr(config_service, "FERNET", config_service._build_fernet())

    assert config_service.update_config_payload(
        {"QB_URL": "https://new-qb.invalid"}, username="audit-admin"
    ) == {"status": "ok"}

    persisted = json.loads(store_path.read_text(encoding="utf-8"))["overrides"]
    assert persisted["QB_PASSWORD"] == "legacy-plain"
    assert persisted["SMTP_PASSWORD"] == opaque
    assert persisted["QB_URL"] == "https://new-qb.invalid"


def test_cfg_uses_one_override_snapshot_until_test_reset(monkeypatch, tmp_path):
    """Correlated cfg calls cannot observe two store generations in one child."""
    from javdb.infra import config as core_config

    store_path = tmp_path / "api_config_store.json"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://first.invalid", "QB_USERNAME": "first"}, {})),
        encoding="utf-8",
    )
    monkeypatch.setenv("JAVDB_API_CONFIG_STORE_PATH", str(store_path))
    monkeypatch.setattr(core_config, "_config_module", type("Config", (), {}))
    core_config._reset_api_override_snapshot_for_tests()

    assert core_config.cfg("QB_URL", "") == "https://first.invalid"
    store_path.write_text(
        json.dumps(make_store({"QB_URL": "https://second.invalid", "QB_USERNAME": "second"}, {})),
        encoding="utf-8",
    )
    assert core_config.cfg("QB_USERNAME", "") == "first"
    core_config._reset_api_override_snapshot_for_tests()
    assert core_config.cfg("QB_USERNAME", "") == "second"


@pytest.mark.skipif(sys.platform == "win32", reason="requires fcntl/fork locking")
def test_lock_serializes_cross_process_updates_without_lost_update(
    monkeypatch, tmp_path
):
    """A second process reads after the first transaction commits, without sleeps."""
    store_path = tmp_path / "api_config_store.json"
    monkeypatch.setattr(context, "STORE_PATH", store_path)
    fork_context = multiprocessing.get_context("fork")
    entered = fork_context.Event()
    second_attempted = fork_context.Event()
    release = fork_context.Event()

    def hold_first_transaction():
        if not entered.is_set():
            entered.set()
            assert release.wait(timeout=2)

    original_store_lock = config_service._store_lock

    @contextmanager
    def signal_lock_attempt(path):
        if os.getenv("JAVDB_TEST_SECOND_WRITER") == "1":
            second_attempted.set()
        with original_store_lock(path):
            yield

    monkeypatch.setattr(config_service, "_STORE_MUTATION_HOOK", hold_first_transaction)
    monkeypatch.setattr(config_service, "_store_lock", signal_lock_attempt)
    first = fork_context.Process(target=_write_qb_url_in_child, args=(str(store_path),))
    second = fork_context.Process(
        target=_write_cookie_in_child,
        args=(str(store_path), True),
    )
    first.start()
    assert entered.wait(timeout=2)
    second.start()
    assert second_attempted.wait(timeout=2)
    assert first.is_alive()
    release.set()
    first.join(timeout=2)
    second.join(timeout=2)
    assert first.exitcode == 0
    assert second.exitcode == 0

    assert json.loads(store_path.read_text(encoding="utf-8"))["overrides"] == {
        "QB_URL": "https://saved.invalid",
        "JAVDB_SESSION_COOKIE": "fresh-cookie",
    }
