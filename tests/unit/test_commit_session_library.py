"""Library-shape tests for ``javdb.storage.sessions.commit``.

Verifies the public contract: dataclass fields, defaults, and error
handling.  Behavioural tests for the underlying DB mutations are in
``test_commit_session_bulk.py`` and ``test_rollback_commit_cli.py``.
"""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

import javdb.storage.sessions.commit as commit_lib
from javdb.ops.sentinel.models import DriftFinding, SentinelVerdict
from javdb.storage.sessions import (
    CommitRequest,
    CommitResult,
    SiteContractDriftError,
    commit_session,
)


def test_request_dataclass_has_expected_fields():
    req = CommitRequest(
        session_id="20260518T000000.000000Z-0001-0001",
        force=True,
        drop_pending=False,
        emit_metrics=True,
        fanout_claims=True,
        shard_date="2026-05-18",
    )
    assert req.session_id == "20260518T000000.000000Z-0001-0001"
    assert req.force is True
    assert req.emit_metrics is True
    assert req.fanout_claims is True
    assert req.shard_date == "2026-05-18"


def test_request_defaults_match_safe_posture():
    req = CommitRequest(session_id="some-id")
    assert req.force is False
    assert req.drop_pending is False
    assert req.emit_metrics is False
    assert req.fanout_claims is False
    assert req.shard_date is None


def test_result_dataclass_has_claim_results():
    result = CommitResult(
        session_id="x",
        new_state="committed",
        claim_results=[{"ok": True}],
    )
    assert result.claim_results == [{"ok": True}]


def test_result_defaults_to_empty_claim_results():
    result = CommitResult(session_id="x", new_state="committed")
    assert result.claim_results == []


def test_commit_raises_lookup_error_for_unknown_session():
    req = CommitRequest(session_id="missing-session-does-not-exist")
    with pytest.raises(LookupError):
        commit_session(req)


@pytest.fixture
def commit_harness(monkeypatch):
    """Patch library commit collaborators around a pending in-progress row."""
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_history_write as history_write
    import javdb.storage.sessions.lifecycle as lifecycle

    state = SimpleNamespace(
        drained=[],
        transitions=[],
        marked=[],
        status="in_progress",
        row_shape="tuple",
    )

    class _Conn:
        def execute(self, sql, params=()):
            assert "FROM ReportSessions" in sql
            assert params == ("S1",)
            return self

        def fetchone(self):
            if state.row_shape == "dict":
                # D1 / dual backends return plain dicts (name access only).
                return {
                    "Id": "S1",
                    "WriteMode": "pending",
                    "Status": state.status,
                }
            return ("S1", "pending", state.status)

    class _DB:
        def __enter__(self):
            return _Conn()

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(storage_db, "get_db", lambda path: _DB())
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", "reports.db", raising=False)

    def _drain(sid):
        state.drained.append(sid)
        return {"residual_cleanup": False, "pending_deleted": 0}

    def _transition(sid, status, **_kwargs):
        state.transitions.append((sid, status))
        return 1

    monkeypatch.setattr(history_write, "db_commit_session_history", _drain)
    monkeypatch.setattr(lifecycle, "transition", _transition)
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_mark_committed",
        lambda sid: state.marked.append(sid),
        raising=False,
    )
    return state


def test_site_drift_gate_blocks_library_commit_before_drain(
    commit_harness,
    monkeypatch,
):
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(
            critical=True,
            findings=[DriftFinding("index", "href", "critical", 0.05, 0.99)],
            evaluated=1,
        ),
        raising=False,
    )

    with pytest.raises(SiteContractDriftError, match="site-contract.*critical.*refusing commit"):
        commit_session(CommitRequest(session_id="S1"))

    assert commit_harness.drained == []
    assert commit_harness.transitions == []
    assert commit_harness.marked == []


def test_site_drift_gate_allows_clean_library_commit_and_marks_committed(
    commit_harness,
    monkeypatch,
):
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(critical=False),
        raising=False,
    )

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert commit_harness.drained == ["S1"]
    assert commit_harness.transitions == [("S1", "committed")]
    assert commit_harness.marked == ["S1"]


def test_site_drift_gate_fails_open_on_library_sentinel_error(
    commit_harness,
    monkeypatch,
):
    def _boom(sid):
        raise RuntimeError("sentinel boom")

    monkeypatch.setattr(commit_lib, "_sentinel_evaluate", _boom, raising=False)

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert commit_harness.drained == ["S1"]
    assert commit_harness.transitions == [("S1", "committed")]
    assert commit_harness.marked == ["S1"]


def test_already_committed_library_commit_marks_sentinel_idempotently(
    commit_harness,
    monkeypatch,
):
    commit_harness.status = "committed"
    evaluated: list[str] = []
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: evaluated.append(sid) or SentinelVerdict(critical=False),
        raising=False,
    )

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert evaluated == ["S1"]
    assert commit_harness.drained == []
    assert commit_harness.transitions == []
    assert commit_harness.marked == ["S1"]


def test_already_committed_library_commit_blocks_critical_drift_before_mark(
    commit_harness,
    monkeypatch,
):
    commit_harness.status = "committed"
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(
            critical=True,
            findings=[DriftFinding("index", "href", "critical", 0.05, 0.99)],
            evaluated=1,
        ),
        raising=False,
    )

    with pytest.raises(SiteContractDriftError, match="site-contract.*critical.*refusing commit"):
        commit_session(CommitRequest(session_id="S1"))

    assert commit_harness.drained == []
    assert commit_harness.transitions == []
    assert commit_harness.marked == []


def test_sentinel_mark_committed_failure_does_not_fail_library_commit(
    commit_harness,
    monkeypatch,
):
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(critical=False),
        raising=False,
    )

    def _mark_boom(sid):
        raise RuntimeError("mark boom")

    monkeypatch.setattr(commit_lib, "_sentinel_mark_committed", _mark_boom)

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert commit_harness.drained == ["S1"]
    assert commit_harness.transitions == [("S1", "committed")]


def test_dict_row_shape_drains_pending_session(commit_harness, monkeypatch):
    """D1/dual return dict rows — WriteMode must be read by name, not row[1].

    Regression: the row-shape read used ``row[1]``/``row[2]`` behind an
    inverted ``hasattr(row, '__getitem__')`` guard, so a dict row raised
    ``KeyError: 1`` before any status logic ran.
    """
    commit_harness.row_shape = "dict"
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(critical=False),
        raising=False,
    )

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert commit_harness.drained == ["S1"]
    assert commit_harness.transitions == [("S1", "committed")]
    assert commit_harness.marked == ["S1"]


def test_dict_row_shape_reads_committed_status_by_name(
    commit_harness,
    monkeypatch,
):
    """Status must be read by name too: a committed dict row stays idempotent."""
    commit_harness.row_shape = "dict"
    commit_harness.status = "committed"
    monkeypatch.setattr(
        commit_lib,
        "_sentinel_evaluate",
        lambda sid: SentinelVerdict(critical=False),
        raising=False,
    )

    result = commit_session(CommitRequest(session_id="S1"))

    assert result.new_state == "committed"
    assert commit_harness.drained == []
    assert commit_harness.transitions == []
    assert commit_harness.marked == ["S1"]


def test_row_value_supports_dict_tuple_and_sqlite_row():
    """_row_value reads every production row shape for the same column."""
    import sqlite3

    assert commit_lib._row_value({"WriteMode": "pending"}, "WriteMode", 1) == "pending"
    assert commit_lib._row_value(("S1", "pending"), "WriteMode", 1) == "pending"

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT 'S1' AS Id, 'pending' AS WriteMode").fetchone()
        assert commit_lib._row_value(row, "WriteMode", 1) == "pending"
    finally:
        conn.close()


@pytest.fixture
def split_drop_pending_harness(tmp_path, monkeypatch):
    """Route the commit library through separate reports and history files."""
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_reports as reports_db

    reports_path = tmp_path / "reports.db"
    history_path = tmp_path / "history.db"

    with sqlite3.connect(reports_path) as conn:
        conn.execute(
            "CREATE TABLE ReportSessions ("
            "Id TEXT PRIMARY KEY, WriteMode TEXT, Status TEXT, CommittedAt TEXT)"
        )
        conn.executemany(
            "INSERT INTO ReportSessions (Id, WriteMode, Status) VALUES (?, ?, ?)",
            [("S1", "pending", "in_progress"), ("S2", "pending", "in_progress")],
        )
    with sqlite3.connect(history_path) as conn:
        conn.execute("CREATE TABLE PendingMovieHistoryWrites (SessionId TEXT)")
        conn.execute("CREATE TABLE PendingTorrentHistoryWrites (SessionId TEXT)")
        conn.executemany(
            "INSERT INTO PendingMovieHistoryWrites (SessionId) VALUES (?)",
            [("S1",), ("S2",)],
        )
        conn.executemany(
            "INSERT INTO PendingTorrentHistoryWrites (SessionId) VALUES (?)",
            [("S1",), ("S2",)],
        )

    @contextmanager
    def split_get_db(path):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    monkeypatch.setattr(storage_db, "get_db", split_get_db)
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", str(reports_path))
    monkeypatch.setattr(storage_db, "HISTORY_DB_PATH", str(history_path))
    monkeypatch.setattr(reports_db, "_get_db", split_get_db)
    monkeypatch.setattr(reports_db, "_REPORTS_DB_PATH", str(reports_path))

    return reports_path, history_path


def test_drop_pending_uses_history_database_before_committing_session(
    split_drop_pending_harness,
):
    """Drop staged writes in history, then update only the target report session."""
    reports_path, history_path = split_drop_pending_harness

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.pending_dropped == 2
    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "committed"
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S2'"
        ).fetchone()[0] == "in_progress"


def test_pending_promotion_refuses_first_reports_d1_transition_failure(
    tmp_path,
    monkeypatch,
):
    """The internal finalizing transition must not leave the reports mirror split.

    This uses the production pending-promotion transition ordering with a real
    ``DualConnection``.  The first reports update succeeds locally but raises on
    D1; non-strict dual mode must still abort and roll the local status back.
    """
    from javdb.storage.dual_connection import DualConnection
    import javdb.storage.db._db_history_write as history_write
    import javdb.storage.db._db_reports as reports_db

    reports_path = tmp_path / "reports.db"
    history_path = tmp_path / "history.db"
    with sqlite3.connect(reports_path) as conn:
        conn.execute(
            "CREATE TABLE ReportSessions ("
            "Id TEXT PRIMARY KEY, WriteMode TEXT, Status TEXT, CommittedAt TEXT)"
        )
        conn.execute(
            "INSERT INTO ReportSessions (Id, WriteMode, Status) "
            "VALUES ('S1', 'pending', 'in_progress')"
        )
    with sqlite3.connect(history_path) as conn:
        for table in ("PendingMovieHistoryWrites", "PendingTorrentHistoryWrites"):
            conn.execute(
                f"CREATE TABLE {table} ("
                "SessionId TEXT, Href TEXT, ApplyState TEXT)"
            )

    monkeypatch.delenv("STRICT_DUAL_WRITE", raising=False)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports-drift"))
    monkeypatch.setenv("COMMIT_SESSION_BULK", "0")

    class _Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

        def fetchall(self):
            return [] if self._row is None else [self._row]

    class _ReportsD1:
        def __init__(self):
            self.status = "in_progress"
            self.update_attempts = 0

        def execute(self, sql, _params=(), **_kwargs):
            if sql.lstrip().upper().startswith("SELECT"):
                return _Cursor(row={
                    "Id": "S1",
                    "WriteMode": "pending",
                    "Status": self.status,
                })
            self.update_attempts += 1
            if self.update_attempts == 1:
                raise RuntimeError("injected first reports D1 transition failure")
            self.status = "committed"
            return _Cursor(rowcount=1)

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    class _HistoryD1:
        def execute(self, _sql, _params=(), **_kwargs):
            return _Cursor()

        def assert_recovery_drained(self, **_kwargs):
            return None

        def drain_recovery_residue(self, **_kwargs):
            return None

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    reports_d1 = _ReportsD1()
    history_d1 = _HistoryD1()

    @contextmanager
    def dual_get_db(path):
        sqlite_conn = sqlite3.connect(path)
        sqlite_conn.row_factory = sqlite3.Row
        is_reports = str(path) == str(reports_path)
        dual = DualConnection(
            sqlite_conn,
            reports_d1 if is_reports else history_d1,
            logical_name="reports" if is_reports else "history",
        )
        try:
            yield dual
            dual.commit()
        except Exception:
            dual.rollback()
            raise
        finally:
            dual.close()

    monkeypatch.setattr(history_write, "_get_db", dual_get_db)
    monkeypatch.setattr(history_write, "_HISTORY_DB_PATH", str(history_path))
    monkeypatch.setattr(history_write, "_REPORTS_DB_PATH", str(reports_path))
    monkeypatch.setattr(reports_db, "_get_db", dual_get_db)
    monkeypatch.setattr(reports_db, "_REPORTS_DB_PATH", str(reports_path))

    with pytest.raises(RuntimeError, match="authoritative D1 reports transition failed"):
        history_write.db_commit_session_history(
            "S1",
            history_db_path=str(history_path),
            reports_db_path=str(reports_path),
        )

    assert reports_d1.status == "in_progress"
    assert reports_d1.update_attempts == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "in_progress"


def test_drop_pending_invalid_pre_state_preserves_pending_rows(
    split_drop_pending_harness,
):
    """Reject an illegal commit edge before opening or deleting history."""
    reports_path, history_path = split_drop_pending_harness
    with sqlite3.connect(reports_path) as conn:
        conn.execute("UPDATE ReportSessions SET Status='failed' WHERE Id='S1'")

    with pytest.raises(RuntimeError, match="failed -> committed is not allowed"):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status, CommittedAt FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone() == ("failed", None)


def test_drop_pending_refuses_dual_authority_read_failure_before_deletes(
    split_drop_pending_harness,
    monkeypatch,
    tmp_path,
):
    """A reports D1 read failure cannot fall back and delete pending rows."""
    from javdb.storage.dual_connection import DualConnection
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_reports as reports_db

    reports_path, history_path = split_drop_pending_harness
    monkeypatch.delenv("STRICT_DUAL_WRITE", raising=False)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "authority-read-drift"))

    class _Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

        def fetchall(self):
            return [] if self._row is None else [self._row]

    class _ReportsD1:
        def __init__(self):
            self.status = "failed"
            self.read_attempts = 0

        def execute(self, sql, _params=(), **_kwargs):
            if sql.lstrip().upper().startswith("SELECT"):
                self.read_attempts += 1
                if self.read_attempts == 1:
                    raise RuntimeError("injected authoritative reports read failure")
                if "SELECT Id" in sql:
                    return _Cursor(row={
                        "Id": "S1",
                        "WriteMode": "pending",
                        "Status": self.status,
                    })
                return _Cursor(row={"Status": self.status})
            return _Cursor(rowcount=0)

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    class _HistoryD1:
        def __init__(self):
            self.rows = {
                "PendingMovieHistoryWrites": {"S1", "S2"},
                "PendingTorrentHistoryWrites": {"S1", "S2"},
            }
            self.batch_calls = 0

        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            self.batch_calls += 1
            cursors = []
            for sql, params in statements:
                table = (
                    "PendingMovieHistoryWrites"
                    if "PendingMovieHistoryWrites" in sql
                    else "PendingTorrentHistoryWrites"
                )
                session_id = params[0]
                rowcount = int(session_id in self.rows[table])
                self.rows[table].discard(session_id)
                cursors.append(_Cursor(rowcount=rowcount))
            return cursors

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    reports_d1 = _ReportsD1()
    history_d1 = _HistoryD1()

    @contextmanager
    def dual_get_db(path):
        sqlite_conn = sqlite3.connect(path)
        sqlite_conn.row_factory = sqlite3.Row
        is_reports = str(path) == str(reports_path)
        dual = DualConnection(
            sqlite_conn,
            reports_d1 if is_reports else history_d1,
            logical_name="reports" if is_reports else "history",
        )
        try:
            yield dual
            dual.commit()
        except Exception:
            dual.rollback()
            raise
        finally:
            dual.close()

    monkeypatch.setattr(storage_db, "get_db", dual_get_db)
    monkeypatch.setattr(reports_db, "_get_db", dual_get_db)

    with pytest.raises(RuntimeError) as exc_info:
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    with sqlite3.connect(history_path) as conn:
        for table in (
            "PendingMovieHistoryWrites",
            "PendingTorrentHistoryWrites",
        ):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE SessionId = 'S1'"
            ).fetchone()[0] == 1
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE SessionId = 'S2'"
            ).fetchone()[0] == 1
    assert history_d1.rows == {
        "PendingMovieHistoryWrites": {"S1", "S2"},
        "PendingTorrentHistoryWrites": {"S1", "S2"},
    }
    assert history_d1.batch_calls == 0
    assert reports_d1.status == "failed"
    assert reports_d1.read_attempts == 1
    assert "authoritative D1 reports state read failed" in str(exc_info.value)


@pytest.mark.parametrize(
    ("authority_row", "mirror_row", "error_type", "message"),
    [
        (
            {"Id": "S1", "WriteMode": "pending", "Status": "finalizing"},
            {"Id": "S1", "WriteMode": "pending", "Status": "in_progress"},
            RuntimeError,
            "disagrees with SQLite mirror",
        ),
        (
            None,
            {"Id": "S1", "WriteMode": "pending", "Status": "in_progress"},
            LookupError,
            "Session not found",
        ),
        (
            {"Id": "S1", "WriteMode": "pending", "Status": None},
            {"Id": "S1", "WriteMode": "pending", "Status": None},
            RuntimeError,
            "authoritative D1 reports state is invalid",
        ),
    ],
    ids=("mirror-disagrees", "authority-missing", "authority-invalid"),
)
def test_drop_pending_refuses_invalid_dual_reports_prestate_before_deletes(
    monkeypatch,
    authority_row,
    mirror_row,
    error_type,
    message,
):
    """Every untrusted dual pre-state fails closed before pending deletion."""
    from javdb.storage.dual_connection import DualCursor
    import javdb.storage.db as storage_db
    import javdb.storage.sessions.lifecycle as lifecycle

    state = SimpleNamespace(history_batches=0, transitions=[])

    class _Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

    class _Authority:
        def execute(self, _sql, _params=()):
            return _Cursor(row=authority_row)

    class _Mirror:
        def execute(self, _sql, _params=()):
            return _Cursor(row=mirror_row)

    class _ReportsConn:
        _d1 = _Authority()
        _sqlite = _Mirror()

    class _HistoryConn:
        _d1 = object()
        d1_failure_count = 0

        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            state.history_batches += 1
            return [
                DualCursor(_Cursor(rowcount=1), _Cursor(rowcount=1))
                for _statement in statements
            ]

    @contextmanager
    def split_get_db(path):
        if path == "reports.db":
            yield _ReportsConn()
        elif path == "history.db":
            yield _HistoryConn()
        else:
            raise AssertionError(f"unexpected database path: {path}")

    monkeypatch.setattr(storage_db, "get_db", split_get_db)
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", "reports.db")
    monkeypatch.setattr(storage_db, "HISTORY_DB_PATH", "history.db")
    monkeypatch.setattr(
        lifecycle,
        "transition",
        lambda session_id, state_name, **_kwargs: state.transitions.append(
            (session_id, state_name)
        ) or 1,
    )

    with pytest.raises(error_type, match=message):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert state.history_batches == 0
    assert state.transitions == []


def test_drop_pending_failure_keeps_session_retryable(
    split_drop_pending_harness,
):
    """A history-delete failure cannot mark the report session committed."""
    reports_path, history_path = split_drop_pending_harness
    with sqlite3.connect(history_path) as conn:
        conn.execute(
            "CREATE TRIGGER fail_s1_torrent_drop "
            "BEFORE DELETE ON PendingTorrentHistoryWrites "
            "WHEN OLD.SessionId = 'S1' "
            "BEGIN SELECT RAISE(ABORT, 'injected drop failure'); END"
        )

    with pytest.raises(RuntimeError, match="drop pending history writes failed"):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
        conn.execute("DROP TRIGGER fail_s1_torrent_drop")
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "in_progress"

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.pending_dropped == 2
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "committed"


def test_drop_pending_batches_history_deletes_when_supported(monkeypatch):
    """D1-capable history connections receive both deletes in one batch."""
    import javdb.storage.db as storage_db
    import javdb.storage.sessions.lifecycle as lifecycle

    state = SimpleNamespace(history_batches=[], transitions=[])

    class _Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount

        def fetchone(self):
            return self._row

    class _ReportsConn:
        def execute(self, sql, params=()):
            assert "FROM ReportSessions" in sql
            assert params == ("S1",)
            return _Cursor(row=("S1", "pending", "in_progress"))

    class _HistoryConn:
        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            state.history_batches.append(statements)
            return [_Cursor(rowcount=3), _Cursor(rowcount=4)]

    @contextmanager
    def split_get_db(path):
        if path == "reports.db":
            yield _ReportsConn()
        elif path == "history.db":
            yield _HistoryConn()
        else:
            raise AssertionError(f"unexpected database path: {path}")

    monkeypatch.setattr(storage_db, "get_db", split_get_db)
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", "reports.db")
    monkeypatch.setattr(storage_db, "HISTORY_DB_PATH", "history.db")
    monkeypatch.setattr(
        lifecycle,
        "transition",
        lambda session_id, state_name, **_kwargs: state.transitions.append(
            (session_id, state_name)
        ) or 1,
    )

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.pending_dropped == 7
    assert state.history_batches == [[
        ("DELETE FROM PendingMovieHistoryWrites WHERE SessionId = ?", ("S1",)),
        ("DELETE FROM PendingTorrentHistoryWrites WHERE SessionId = ?", ("S1",)),
    ]]
    assert state.transitions == [("S1", "committed")]


def test_drop_pending_reports_dual_d1_rowcounts_when_mirrors_drift(monkeypatch):
    """The returned delete count follows authoritative D1, not SQLite."""
    from javdb.storage.dual_connection import DualCursor
    import javdb.storage.db as storage_db
    import javdb.storage.sessions.lifecycle as lifecycle

    state = SimpleNamespace(transitions=[])

    class _Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

    class _ReportsConn:
        def execute(self, sql, params=()):
            assert "FROM ReportSessions" in sql
            assert params == ("S1",)
            return _Cursor(row=("S1", "pending", "in_progress"))

    class _DualHistoryConn:
        _d1 = object()
        d1_failure_count = 0

        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            assert len(statements) == 2
            return [
                DualCursor(_Cursor(rowcount=1), _Cursor(rowcount=3)),
                DualCursor(_Cursor(rowcount=1), _Cursor(rowcount=4)),
            ]

    @contextmanager
    def split_get_db(path):
        if path == "reports.db":
            yield _ReportsConn()
        elif path == "history.db":
            yield _DualHistoryConn()
        else:
            raise AssertionError(f"unexpected database path: {path}")

    monkeypatch.setattr(storage_db, "get_db", split_get_db)
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", "reports.db")
    monkeypatch.setattr(storage_db, "HISTORY_DB_PATH", "history.db")
    monkeypatch.setattr(
        lifecycle,
        "transition",
        lambda session_id, state_name, **_kwargs: state.transitions.append(
            (session_id, state_name)
        ) or 1,
    )

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.pending_dropped == 7
    assert state.transitions == [("S1", "committed")]


def test_drop_pending_refuses_non_strict_dual_d1_failure_and_retries(
    split_drop_pending_harness,
    monkeypatch,
    tmp_path,
):
    """An authoritative D1 history failure cannot commit the report session."""
    from javdb.storage.dual_connection import DualConnection
    import javdb.storage.db as storage_db

    reports_path, history_path = split_drop_pending_harness
    monkeypatch.delenv("STRICT_DUAL_WRITE", raising=False)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "drift"))

    class _D1Cursor:
        rowcount = 1
        lastrowid = None

    class _HistoryD1:
        def __init__(self, fail_batch=False):
            self.fail_batch = fail_batch
            self.batch_calls = 0

        def batch_execute(self, _statements, *, atomic=False):
            assert atomic is True
            self.batch_calls += 1
            if self.fail_batch:
                raise RuntimeError("injected D1 history batch failure")
            return [_D1Cursor(), _D1Cursor()]

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    d1_attempts = [_HistoryD1(fail_batch=True), _HistoryD1()]

    @contextmanager
    def dual_history_get_db(path):
        if path != str(history_path):
            with sqlite3.connect(path) as conn:
                conn.row_factory = sqlite3.Row
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return

        sqlite_conn = sqlite3.connect(history_path)
        sqlite_conn.row_factory = sqlite3.Row
        dual = DualConnection(sqlite_conn, d1_attempts.pop(0), logical_name="history")
        try:
            yield dual
            dual.commit()
        except Exception:
            dual.rollback()
            raise
        finally:
            dual.close()

    monkeypatch.setattr(storage_db, "get_db", dual_history_get_db)
    import javdb.storage.db._db_reports as reports_db
    monkeypatch.setattr(reports_db, "_get_db", dual_history_get_db)

    with pytest.raises(RuntimeError, match="authoritative D1 history delete failed"):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "in_progress"

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.pending_dropped == 2
    assert d1_attempts == []
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone()[0] == "committed"


@pytest.mark.parametrize("initial_status", ["in_progress", "finalizing"])
def test_drop_pending_refuses_non_strict_dual_reports_failure_and_retries(
    split_drop_pending_harness,
    monkeypatch,
    tmp_path,
    initial_status,
):
    """A swallowed D1 reports failure cannot produce a committed result."""
    from javdb.storage.dual_connection import DualConnection
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_reports as reports_db

    reports_path, history_path = split_drop_pending_harness
    monkeypatch.delenv("STRICT_DUAL_WRITE", raising=False)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports-drift"))
    with sqlite3.connect(reports_path) as conn:
        conn.execute(
            "UPDATE ReportSessions SET Status = ? WHERE Id = 'S1'",
            (initial_status,),
        )

    class _D1Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

        def fetchall(self):
            return [] if self._row is None else [self._row]

    class _ReportsD1:
        def __init__(self):
            self.status = initial_status
            self.fail_next_update = True
            self.update_attempts = 0

        def execute(self, sql, _params=(), **_kwargs):
            if sql.lstrip().upper().startswith("SELECT"):
                if "SELECT Id" in sql:
                    return _D1Cursor(row={
                        "Id": "S1",
                        "WriteMode": "pending",
                        "Status": self.status,
                    })
                return _D1Cursor(row={
                    "WriteMode": "pending",
                    "Status": self.status,
                })

            self.update_attempts += 1
            if self.fail_next_update:
                self.fail_next_update = False
                raise RuntimeError("injected reports D1 transition failure")
            self.status = "committed"
            return _D1Cursor(rowcount=1)

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    class _HistoryD1:
        def __init__(self):
            self.batch_calls = 0

        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            self.batch_calls += 1
            rowcount = 1 if self.batch_calls == 1 else 0
            return [_D1Cursor(rowcount=rowcount) for _ in statements]

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    reports_d1 = _ReportsD1()
    history_d1 = _HistoryD1()

    @contextmanager
    def dual_get_db(path):
        sqlite_conn = sqlite3.connect(path)
        sqlite_conn.row_factory = sqlite3.Row
        is_reports = str(path) == str(reports_path)
        dual = DualConnection(
            sqlite_conn,
            reports_d1 if is_reports else history_d1,
            logical_name="reports" if is_reports else "history",
        )
        try:
            yield dual
            dual.commit()
        except Exception:
            dual.rollback()
            raise
        finally:
            dual.close()

    monkeypatch.setattr(storage_db, "get_db", dual_get_db)
    monkeypatch.setattr(reports_db, "_get_db", dual_get_db)

    with pytest.raises(RuntimeError, match="authoritative D1 reports transition failed"):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert reports_d1.status == initial_status
    assert reports_d1.update_attempts == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status, CommittedAt FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone() == (initial_status, None)
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S2'"
        ).fetchone()[0] == "in_progress"
    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.new_state == "committed"
    assert result.pending_dropped == 0
    assert reports_d1.status == "committed"
    assert reports_d1.update_attempts == 2
    assert history_d1.batch_calls == 2
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status, CommittedAt IS NOT NULL "
            "FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone() == ("committed", 1)
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S2'"
        ).fetchone()[0] == "in_progress"


@pytest.mark.parametrize("initial_status", ["in_progress", "finalizing"])
def test_drop_pending_refuses_dual_reports_zero_row_race_and_retries(
    split_drop_pending_harness,
    monkeypatch,
    tmp_path,
    initial_status,
):
    """A zero-row authoritative transition rolls back SQLite and can retry."""
    from javdb.storage.dual_connection import DualConnection
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_reports as reports_db

    reports_path, history_path = split_drop_pending_harness
    monkeypatch.delenv("STRICT_DUAL_WRITE", raising=False)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports-zero-row-drift"))
    with sqlite3.connect(reports_path) as conn:
        conn.execute(
            "UPDATE ReportSessions SET Status = ? WHERE Id = 'S1'",
            (initial_status,),
        )

    class _D1Cursor:
        def __init__(self, *, row=None, rowcount=0):
            self._row = row
            self.rowcount = rowcount
            self.lastrowid = None

        def fetchone(self):
            return self._row

        def fetchall(self):
            return [] if self._row is None else [self._row]

    class _ReportsD1:
        def __init__(self):
            self.status = initial_status
            self.zero_next_update = True
            self.update_attempts = 0

        def execute(self, sql, _params=(), **_kwargs):
            if sql.lstrip().upper().startswith("SELECT"):
                if "SELECT Id" in sql:
                    return _D1Cursor(row={
                        "Id": "S1",
                        "WriteMode": "pending",
                        "Status": self.status,
                    })
                return _D1Cursor(row={
                    "WriteMode": "pending",
                    "Status": self.status,
                })

            self.update_attempts += 1
            if self.zero_next_update:
                self.zero_next_update = False
                return _D1Cursor(rowcount=0)
            self.status = "committed"
            return _D1Cursor(rowcount=1)

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    class _HistoryD1:
        def __init__(self):
            self.batch_calls = 0

        def batch_execute(self, statements, *, atomic=False):
            assert atomic is True
            self.batch_calls += 1
            rowcount = 1 if self.batch_calls == 1 else 0
            return [_D1Cursor(rowcount=rowcount) for _ in statements]

        def commit(self):
            return []

        def rollback(self):
            return None

        def close(self):
            return None

    reports_d1 = _ReportsD1()
    history_d1 = _HistoryD1()

    @contextmanager
    def dual_get_db(path):
        sqlite_conn = sqlite3.connect(path)
        sqlite_conn.row_factory = sqlite3.Row
        is_reports = str(path) == str(reports_path)
        dual = DualConnection(
            sqlite_conn,
            reports_d1 if is_reports else history_d1,
            logical_name="reports" if is_reports else "history",
        )
        try:
            yield dual
            dual.commit()
        except Exception:
            dual.rollback()
            raise
        finally:
            dual.close()

    monkeypatch.setattr(storage_db, "get_db", dual_get_db)
    monkeypatch.setattr(reports_db, "_get_db", dual_get_db)

    with pytest.raises(
        RuntimeError,
        match="authoritative D1 reports transition affected 0 rows",
    ):
        commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert reports_d1.status == initial_status
    assert reports_d1.update_attempts == 1
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status, CommittedAt FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone() == (initial_status, None)
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S2'"
        ).fetchone()[0] == "in_progress"
    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S1'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingMovieHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM PendingTorrentHistoryWrites WHERE SessionId = 'S2'"
        ).fetchone()[0] == 1

    result = commit_session(CommitRequest(session_id="S1", drop_pending=True))

    assert result.new_state == "committed"
    assert result.pending_dropped == 0
    assert reports_d1.status == "committed"
    assert reports_d1.update_attempts == 2
    assert history_d1.batch_calls == 2
    with sqlite3.connect(reports_path) as conn:
        assert conn.execute(
            "SELECT Status, CommittedAt IS NOT NULL "
            "FROM ReportSessions WHERE Id = 'S1'"
        ).fetchone() == ("committed", 1)
        assert conn.execute(
            "SELECT Status FROM ReportSessions WHERE Id = 'S2'"
        ).fetchone()[0] == "in_progress"
