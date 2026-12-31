"""db_append_pikpak_history must not report a D1 write that was swallowed."""

import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from javdb.integrations.pikpak.bridge.service import save_to_pikpak_history
from javdb.storage.db import _db_operations

_TORRENT = {
    "hash": "h1", "name": "n1", "magnet_uri": "magnet:?xt=urn:btih:h1",
    "added_on": 1_700_000_000,
}


class _Cur:
    lastrowid = 7


class _Conn:
    """Stands in for a DualConnection; ``d1_fails`` simulates a swallowed D1 write."""

    def __init__(self, d1_fails):
        self.d1_failure_count = 0
        self._d1_fails = d1_fails

    def execute(self, sql, params=()):
        if self._d1_fails:
            self.d1_failure_count += 1
        return _Cur()


def _patch_db(conn):
    @contextmanager
    def fake_get_db(_path):
        yield conn

    return patch.object(_db_operations, "_get_db", fake_get_db)


def test_swallowed_d1_write_raises():
    with _patch_db(_Conn(d1_fails=True)):
        with pytest.raises(RuntimeError, match="D1 PikpakHistory write failed"):
            _db_operations.db_append_pikpak_history({}, "x.db", session_id=None)


def test_successful_write_returns_rowid():
    with _patch_db(_Conn(d1_fails=False)):
        assert _db_operations.db_append_pikpak_history({}, "x.db", session_id=None) == 7


def test_save_reports_failure_when_d1_write_swallowed():
    with _patch_db(_Conn(d1_fails=True)), \
         patch("javdb.infra.config.use_sqlite", return_value=True), \
         patch("javdb.infra.config.use_csv", return_value=False), \
         patch("javdb.storage.db.init_db"):
        assert save_to_pikpak_history(_TORRENT, "submitted") is False


def test_close_submitted_adds_success_only_after_a_latest_submitted_row():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE PikpakHistory (Id INTEGER PRIMARY KEY, TorrentHash, TorrentName, Category, "
        "MagnetUri, DateTimeAddedToQb, DateTimeDeletedFromQb, DateTimeUploadedToPikpak, "
        "TransferStatus, ErrorMessage, SessionId)"
    )
    sent = "task submitted_at=2026-11-24 20:30:00"
    conn.executemany(
        "INSERT INTO PikpakHistory (TorrentHash, TorrentName, Category, MagnetUri, "
        "DateTimeAddedToQb, TransferStatus, ErrorMessage) VALUES (?, 'n', 'c', 'm', 'added', ?, ?)",
        # More than one chunk of bound parameters, plus rows that must not change.
        [(f"h{i}", "submitted", sent) for i in range(120)]
        + [("resumed", "submitted", sent), ("resumed", "failed", "x"), ("other", "submitted", sent)]
        # Submitted again by another run after the first task was read.
        + [("newer", "submitted", sent), ("newer", "submitted", "task-2 submitted_at=2026-12-26 20:30:00")],
    )
    submissions = [(f"h{i}", sent) for i in range(120)] + [("resumed", sent), ("newer", sent)]

    with _patch_db(conn):
        assert _db_operations.db_close_submitted_pikpak_history(submissions, "x.db", session_id="s1") == 120
        assert _db_operations.db_close_submitted_pikpak_history(submissions, "x.db", session_id="s1") == 0

    rows = conn.execute(
        "SELECT TorrentName, Category, MagnetUri, DateTimeAddedToQb, DateTimeDeletedFromQb, "
        "DateTimeUploadedToPikpak, ErrorMessage, SessionId, COUNT(*) FROM PikpakHistory "
        "WHERE TransferStatus = 'success' GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"
    ).fetchall()
    assert rows == [("n", "c", "m", "added", "", "2026-11-24 20:30:00", "", "s1", 120)]


def test_close_submitted_raises_on_swallowed_d1_write():
    class Conn(_Conn):
        def execute(self, sql, params=()):
            cur = super().execute(sql, params)
            cur.rowcount = 1
            return cur

    with _patch_db(Conn(d1_fails=True)):
        with pytest.raises(RuntimeError, match="D1 PikpakHistory write failed"):
            _db_operations.db_close_submitted_pikpak_history([("h1", "m")], "x.db", session_id=None)
