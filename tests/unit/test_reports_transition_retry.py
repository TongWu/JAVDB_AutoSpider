"""BFR-045: conditional D1 writes can commit before a response is lost."""

from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest
import requests

from javdb.storage.db import _db_reports as reports_db
from javdb.storage.d1_client import D1Connection
from javdb.storage.dual_connection import DualConnection


@pytest.fixture
def retry_reports(tmp_path, monkeypatch):
    """Replace only HTTP transport; retain real D1 retry and dual transactions."""
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "artifacts"))
    resources = []

    def make(initial, *, fault="lost_response", invalid_read=None, dual=True, timeout_at=1):
        mirror_path = tmp_path / "mirror.db"
        authority = sqlite3.connect(":memory:")
        authority.row_factory = sqlite3.Row
        resources.append(authority)
        for conn in (authority, sqlite3.connect(mirror_path)):
            conn.execute(
                "CREATE TABLE ReportSessions (Id TEXT PRIMARY KEY, "
                "WriteMode TEXT, Status TEXT, CommittedAt TEXT)"
            )
            conn.executemany(
                "INSERT INTO ReportSessions VALUES (?, 'pending', ?, NULL)",
                [("S1", initial), ("S2", "in_progress")],
            )
            conn.commit()
            if conn is not authority:
                conn.close()
        # Force a different authority clock so copying CommittedAt is observable.
        authority.create_function("strftime", 2, lambda *_: "2026-09-22T01:02:03.456Z")
        state = SimpleNamespace(updates=0, counts=[], authority=authority)

        def post(_url, *, json, **_kwargs):
            sql = json["sql"]
            is_update = sql.startswith("UPDATE")
            if is_update:
                state.updates += 1
                if state.updates == 1 and fault in {"race", "race_timeout", "target_race"}:
                    raced_status = "committed" if fault == "target_race" else "failed"
                    authority.execute(
                        "UPDATE ReportSessions SET Status=?, CommittedAt=? WHERE Id='S1'",
                        (raced_status, "2026-09-22T01:02:03.456Z"),
                    )
            cur = authority.execute(sql, json.get("params", []))
            rows = [dict(row) for row in cur.fetchall()] if cur.description else []
            authority.commit()
            if is_update:
                state.counts.append(cur.rowcount)
                if state.updates == timeout_at and fault in {"lost_response", "race_timeout"}:
                    raise requests.Timeout("D1 committed; response lost")
            elif state.updates and invalid_read:
                if invalid_read == "error":
                    raise requests.Timeout("read-back unavailable")
                if invalid_read == "missing":
                    rows = []
                elif invalid_read == "malformed":
                    rows = [{"Status": "committed"}]
                else:
                    field, value = invalid_read
                    rows[0][field] = value
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"success": True, "result": [{
                    "results": rows, "meta": {"changes": max(cur.rowcount, 0)},
                }]},
            )

        @contextmanager
        def get_db(_path):
            d1 = D1Connection("test", str(tmp_path), "test")
            d1._post_request = post
            d1._port._sleep = lambda _: None
            conn = d1
            if dual:
                mirror = sqlite3.connect(mirror_path)
                mirror.row_factory = sqlite3.Row
                conn = DualConnection(mirror, d1, logical_name="reports")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        monkeypatch.setattr(reports_db, "_get_db", get_db)

        def snapshot():
            with sqlite3.connect(mirror_path) as mirror:
                return (
                    mirror.execute("SELECT * FROM ReportSessions ORDER BY Id").fetchall(),
                    [tuple(row) for row in authority.execute(
                        "SELECT * FROM ReportSessions ORDER BY Id"
                    )],
                )

        state.snapshot = snapshot
        state.get_db = get_db
        state.mirror_path = str(mirror_path)
        return state

    yield make
    for resource in resources:
        resource.close()


TRANSITIONS = [
    ("in_progress", "finalizing", reports_db.db_begin_finalize_session),
    ("in_progress", "committed", reports_db.db_mark_session_committed),
    ("finalizing", "committed", reports_db.db_finish_commit_session),
]


@pytest.mark.parametrize("initial,target,transition", TRANSITIONS)
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("fault", ["lost_response", "disabled"])
def test_retried_reports_transition_converges(
    retry_reports, monkeypatch, initial, target, transition, strict, fault,
):
    """Rejecting all zero counts strands the mirror after commit-then-timeout."""
    monkeypatch.setenv("STRICT_DUAL_WRITE", "1" if strict else "0")
    state = retry_reports(initial, fault=fault)

    assert transition("S1", require_authoritative_write=True) == 1

    mirror, authority = state.snapshot()
    assert mirror[0][2] == authority[0][2] == target
    assert mirror[1] == authority[1] == ("S2", "pending", "in_progress", None)
    if fault == "lost_response":
        assert state.counts == [1, 0]
        assert mirror == authority
    else:
        assert state.counts == [1]


@pytest.mark.parametrize("initial,target,transition", TRANSITIONS)
@pytest.mark.parametrize("fault", ["race", "race_timeout", "target_race"])
def test_reports_zero_row_race_is_rejected(
    retry_reports, initial, target, transition, fault,
):
    """Retry provenance alone, or a target without provenance, is insufficient."""
    state = retry_reports(initial, fault=fault)
    with pytest.raises(RuntimeError):
        transition("S1", require_authoritative_write=True)
    mirror, authority = state.snapshot()
    assert mirror[0] == ("S1", "pending", initial, None)
    assert authority[0][2] == ("committed" if fault == "target_race" else "failed")
    assert mirror[1] == authority[1] == ("S2", "pending", "in_progress", None)


@pytest.mark.parametrize("invalid_read", [
    "error", "missing", "malformed", ("Id", "S2"), ("WriteMode", "audit"),
    ("Status", "failed"), ("CommittedAt", None), ("CommittedAt", "garbage"),
])
def test_retried_reports_transition_requires_valid_authority(retry_reports, invalid_read):
    """Read-back failures must not fall back to the already-updated SQLite row."""
    state = retry_reports("finalizing", invalid_read=invalid_read)
    with pytest.raises(RuntimeError):
        reports_db.db_finish_commit_session("S1", require_authoritative_write=True)
    mirror, authority = state.snapshot()
    assert mirror[0] == ("S1", "pending", "finalizing", None)
    assert authority[0][2] == "committed"


def test_d1_only_lost_response_recognizes_committed_state(retry_reports):
    state = retry_reports("finalizing", dual=False)
    assert reports_db.db_finish_commit_session("S1", require_authoritative_write=True) == 1
    assert state.snapshot()[1][0][2:] == ("committed", "2026-09-22T01:02:03.456Z")
    assert state.counts == [1, 0]


@pytest.mark.parametrize("initial,drop_pending,timeout_at", [
    ("in_progress", True, 1),
    ("finalizing", True, 1),
    ("in_progress", False, 1),
    ("in_progress", False, 2),
])
def test_commit_session_recovers_and_preserves_late_pending_replay(
    retry_reports, monkeypatch, initial, drop_pending, timeout_at,
):
    """Recovery survives the outer prestate guard and committed replay is inert."""
    import javdb.storage.db as storage_db
    import javdb.storage.db._db_history_write as history_write
    import javdb.storage.sessions.commit as commit_lib
    from javdb.storage.sessions import CommitRequest, commit_session

    state = retry_reports(initial, timeout_at=timeout_at)
    history_path = storage_db.HISTORY_DB_PATH
    original_get_db = storage_db.get_db

    def get_db(path):
        return state.get_db(path) if str(path) == state.mirror_path else original_get_db(path)

    monkeypatch.setattr(storage_db, "get_db", get_db)
    monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", state.mirror_path)
    monkeypatch.setattr(reports_db, "_get_db", get_db)
    monkeypatch.setattr(reports_db, "_REPORTS_DB_PATH", state.mirror_path)
    # Setting the lazy connection hook also bypasses its path refresh. Bind
    # history explicitly so a prior test cannot leave a stale database path.
    monkeypatch.setattr(history_write, "_get_db", get_db)
    monkeypatch.setattr(history_write, "_HISTORY_DB_PATH", history_path)
    monkeypatch.setattr(history_write, "_REPORTS_DB_PATH", state.mirror_path)
    monkeypatch.setenv("COMMIT_SESSION_BULK", "0")
    monkeypatch.setattr(commit_lib, "_sentinel_evaluate", lambda _: None)
    monkeypatch.setattr(commit_lib, "_sentinel_mark_committed", lambda _: None)

    request = CommitRequest(session_id="S1", drop_pending=drop_pending)
    assert commit_session(request).new_state == "committed"
    mirror, authority = state.snapshot()
    assert mirror[0][2] == authority[0][2] == "committed"
    assert 0 in state.counts  # The actual retry missed the conditional update.

    with sqlite3.connect(history_path) as conn:
        conn.execute(
            "INSERT INTO PendingMovieHistoryWrites "
            "(Seq, SessionId, Href, DateTimeVisited, CreatedAt, ApplyState) "
            "VALUES ('late-1', 'S1', '/v/late', '2026-09-22', '2026-09-22', 'pending')"
        )
    before_replay = state.snapshot()
    updates = state.updates
    result = commit_session(request)
    assert result.new_state == "committed"
    assert result.pending_dropped == 0
    assert state.snapshot() == before_replay
    assert state.updates == updates
    with sqlite3.connect(history_path) as conn:
        assert conn.execute(
            "SELECT Href FROM PendingMovieHistoryWrites WHERE SessionId='S1'"
        ).fetchall() == [("/v/late",)]
