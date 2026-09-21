"""This directory deliberately replaces the shared single-file SQLite fixture."""
import socket

import pytest

from tests.storage_profile.fake_d1 import StorageProfile


@pytest.fixture(autouse=True)
def _isolate_sqlite():
    """Do not create or initialize the inherited all-tables SQLite database."""
    yield


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("Storage profile forbids network access")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("D1_STARTUP_REPLAY_ENABLED", "0")


@pytest.fixture
def profile(tmp_path):
    instance = StorageProfile(tmp_path)
    yield instance
    instance.close()


@pytest.fixture
def routed_profile(profile, monkeypatch):
    """Keep real get_db routing/context handling, replace only D1 construction."""
    import sys
    import threading

    import javdb.infra.config as config
    import javdb.storage.db as db
    import javdb.storage.db._db_connection as connection
    import javdb.storage.d1_client as d1

    monkeypatch.setenv("STORAGE_BACKEND", "d1")
    monkeypatch.delenv("_STORAGE_BACKEND_INIT_OVERRIDE", raising=False)
    monkeypatch.setattr(config, "_storage_mode_override", "db")
    monkeypatch.setattr(connection, "_local", threading.local())
    monkeypatch.setattr(d1, "make_d1_connection", profile.connect)
    paths = {f"{name.upper()}_DB_PATH": str(path) for name, path in profile.paths.items()}
    monkeypatch.setattr(connection, "_DB_PATH_TO_LOGICAL_NAME", {
        str(path): name for name, path in profile.paths.items()
    })
    for module in [db, connection]:
        for name, path in paths.items():
            monkeypatch.setattr(module, name, path)
        monkeypatch.setattr(module, "DB_PATH", str(profile.paths["history"]))
    # Preserve lazy path aliases even when a production helper initializes them.
    for name, module in list(sys.modules.items()):
        if name.startswith("javdb.storage.db._db_"):
            for attr, path in paths.items():
                if hasattr(module, "_" + attr):
                    monkeypatch.setattr(module, "_" + attr, path)
    yield profile
    connection.close_db()
