"""Platform contracts for the API override-store interprocess lock."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from apps.api.services import config_service


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_config_service_imports_when_fcntl_is_unavailable():
    """A Windows-style interpreter can import the API service before writes."""
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; sys.modules['fcntl'] = None; "
                "import apps.api.services.config_service; print('imported')"
            ),
        ],
        cwd=PROJECT_ROOT,
        env=child_env,
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "imported"


def test_store_lock_uses_windows_byte_range_backend(monkeypatch, tmp_path):
    """When fcntl is absent, msvcrt locks the same lock-file transaction."""
    calls = []

    class FakeMsvcrt:
        LK_LOCK = 1
        LK_UNLCK = 2

        @staticmethod
        def locking(fd, mode, length):
            calls.append((fd, mode, length))

    store_path = tmp_path / "api_config_store.json"
    monkeypatch.setattr(config_service, "_fcntl", None)
    monkeypatch.setattr(config_service, "_msvcrt", FakeMsvcrt)

    with config_service._store_lock(store_path):
        assert calls[0][1:] == (FakeMsvcrt.LK_LOCK, 1)

    assert [call[1:] for call in calls] == [
        (FakeMsvcrt.LK_LOCK, 1),
        (FakeMsvcrt.LK_UNLCK, 1),
    ]
    assert (tmp_path / ".api_config_store.json.lock").read_bytes() == b"\0"


def test_store_lock_fails_closed_without_a_supported_backend(monkeypatch, tmp_path):
    """A platform without a lock primitive cannot acknowledge unsafe writes."""
    monkeypatch.setattr(config_service, "_fcntl", None)
    monkeypatch.setattr(config_service, "_msvcrt", None)

    with pytest.raises(RuntimeError, match="interprocess lock backend"):
        with config_service._store_lock(tmp_path / "api_config_store.json"):
            pass
