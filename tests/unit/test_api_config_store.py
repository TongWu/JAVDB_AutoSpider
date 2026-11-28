"""Format compatibility and rejection rules for API override stores."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from apps.api.services import config_service, context
from javdb.infra.api_config_store import (
    MalformedAPIConfigStoreError,
    UnsupportedStoreVersionError,
    split_store,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_missing_store_version_remains_a_quarantined_legacy_snapshot():
    """Only a missing version receives the legacy migration interpretation."""
    legacy = {"QB_URL": "https://dense-legacy.invalid"}

    assert split_store(legacy) == ({}, legacy, False)


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "top-level-string-marker",
        7,
        False,
        {"version": 1, "overrides": None},
        {"version": 1, "overrides": []},
        {"version": 1, "overrides": "override-member-marker"},
        {"version": 1, "legacy": None},
        {"version": 1, "legacy": []},
        {"version": 1, "legacy": "legacy-member-marker"},
    ],
)
def test_structurally_invalid_store_is_rejected_with_a_sanitized_error(data):
    """Only mappings are legacy snapshots or valid version-1 envelope fields."""
    with pytest.raises(
        MalformedAPIConfigStoreError,
        match=r"^Malformed API config override store\.$",
    ) as excinfo:
        split_store(data)

    assert "marker" not in str(excinfo.value)


def test_present_unsupported_store_version_is_rejected_without_exposing_version_value():
    """A future envelope raises a stable error that cannot expose stored values."""
    future_version = "future-version-must-not-appear"

    with pytest.raises(
        UnsupportedStoreVersionError,
        match=r"^Unsupported API config store version\.$",
    ) as excinfo:
        split_store({"version": future_version, "overrides": {}})

    assert future_version not in str(excinfo.value)


@pytest.mark.parametrize("future_version", [True, 1.0])
def test_non_integer_store_version_is_rejected_without_exposing_version_value(
    future_version,
):
    """JSON values equal to one are unsupported unless they are integer version one."""
    with pytest.raises(
        UnsupportedStoreVersionError,
        match=r"^Unsupported API config store version\.$",
    ) as excinfo:
        split_store({"version": future_version, "overrides": {}})

    assert str(future_version) not in str(excinfo.value)


def test_unsupported_store_version_rejects_sparse_write_without_rewriting(
    monkeypatch, tmp_path
):
    """An API write fails before replacing a newer store's original bytes."""
    store_path = tmp_path / "api_config_store.json"
    original = json.dumps(
        {"version": 2, "overrides": {"QB_URL": "https://future.invalid"}},
        indent=2,
    ).encode("utf-8")
    store_path.write_bytes(original)
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    with pytest.raises(HTTPException, match="Unsupported API config store version") as excinfo:
        config_service.update_config_payload(
            {"QB_URL": "https://new.invalid"}, username="audit-admin"
        )

    assert excinfo.value.status_code == 409
    assert store_path.read_bytes() == original


@pytest.mark.parametrize(
    "raw",
    [
        b"null\n",
        b'["top-level-array-marker"]\n',
        b'"top-level-string-marker"\n',
        b"7\n",
        b"false\n",
        b'{"version":1,"overrides":null,"stored":"override-null-marker"}\n',
        b'{"version":1,"overrides":[],"stored":"override-array-marker"}\n',
        b'{"version":1,"overrides":"override-scalar-marker"}\n',
        b'{"version":1,"legacy":null,"stored":"legacy-null-marker"}\n',
        b'{"version":1,"legacy":[],"stored":"legacy-array-marker"}\n',
        b'{"version":1,"legacy":"legacy-scalar-marker"}\n',
    ],
)
def test_structurally_invalid_store_rejects_sparse_write_without_rewriting(
    monkeypatch, tmp_path, raw
):
    """Unrelated API updates must not normalize a selected corrupt envelope."""
    store_path = tmp_path / "api_config_store.json"
    store_path.write_bytes(raw)
    monkeypatch.setattr(context, "STORE_PATH", store_path)

    with pytest.raises(HTTPException, match=r"^409: Malformed API config override store\.$") as excinfo:
        config_service.update_config_payload(
            {"QB_URL": "https://new.invalid"}, username="audit-admin"
        )

    assert excinfo.value.status_code == 409
    assert store_path.read_bytes() == raw


def test_unsupported_store_version_blocks_real_opted_in_child_without_fallback(tmp_path):
    """An opted-in child rejects a future envelope before reading config.py."""
    store_path = tmp_path / "api_config_store.json"
    future_version = "future-version-must-not-appear"
    future_value = "https://future-value-must-not-appear.invalid"
    config_fallback = "https://config-fallback-must-not-appear.invalid"
    original = (
        f'{{"version":{json.dumps(future_version)},"overrides":'
        f'{{"QB_URL":{json.dumps(future_value)}}}}}\n'
    ).encode("utf-8")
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
        check=False,
        capture_output=True,
        text=True,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "Unsupported API config store version." in output
    assert future_version not in output
    assert future_value not in output
    assert config_fallback not in output
    assert store_path.read_bytes() == original
