"""Pin the fake's observable boundaries; SQLite is only its SQL engine."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from javdb.storage.d1_client import D1PermanentError
from tests.storage_profile.controls import InjectedFailure
from tests.storage_profile.fake_d1 import StorageProfile

INSERT = "INSERT INTO RunEventSummary VALUES (?, 'RunStarted', ?)"
SELECT = "SELECT session_id, count FROM RunEventSummary ORDER BY session_id"


def fail(**context):
    raise InjectedFailure("scheduled request failure")


def test_physical_routing_and_migration_schema(profile):
    assert len({p.resolve() for p in profile.paths.values()}) == 3
    assert all(p.is_file() for p in profile.paths.values())
    history = profile.connect("history")
    reports = profile.connect("reports")
    operations = profile.connect("operations")
    assert history.execute("SELECT * FROM PendingMovieHistoryWrites").fetchall() == []
    assert operations.execute("SELECT * FROM DedupRecords").fetchall() == []
    with pytest.raises(D1PermanentError, match="no such table: PendingMovieHistoryWrites"):
        reports.execute("SELECT * FROM PendingMovieHistoryWrites")
    with pytest.raises(D1PermanentError, match="no such table: ReportSessions"):
        operations.execute("SELECT * FROM ReportSessions")
    cols = history.execute("PRAGMA table_info(PendingMovieHistoryWrites)").fetchall()
    assert {r["name"]: r["type"] for r in cols}["SessionId"] == "TEXT"
    session_cols = reports.execute("PRAGMA table_info(ReportSessions)").fetchall()
    assert {r["name"]: r["type"] for r in session_cols}["Id"] == "TEXT"
    assert "CommittedAt" in {r["name"] for r in session_cols}
    with pytest.raises(ValueError, match="logical database"):
        profile.connect("typo")


def test_independent_requests_survive_rollback_and_close(profile):
    writer = profile.connect("reports")
    cursor = writer.execute(INSERT, ["one", 1])
    assert cursor.rowcount == 1
    assert cursor.lastrowid == 1
    assert cursor.queued is False
    writer.rollback()
    writer.close()
    observer = profile.connect("reports")
    assert observer.execute(SELECT).fetchall() == [{"session_id": "one", "count": 1}]
    assert observer.execute("SELECT * FROM RunEventSummary WHERE 0").fetchone() is None
    assert observer.commit() == []


def test_failure_before_execution_is_one_shot(profile):
    conn = profile.connect("reports")
    profile.controls.once("before_execute", fail, logical_db="reports", sql_contains="INSERT")
    with pytest.raises(InjectedFailure):
        conn.execute(INSERT, ["one", 1])
    assert conn.execute(SELECT).fetchall() == []
    conn.execute(INSERT, ["one", 1])
    assert conn.execute(SELECT).fetchone()["count"] == 1


def test_lost_acknowledgement_preserves_persisted_write(profile):
    conn = profile.connect("reports")
    profile.controls.once("after_persist", fail, logical_db="reports", sql_contains="INSERT")
    with pytest.raises(InjectedFailure):
        conn.execute(INSERT, ["one", 1])
    conn.rollback()
    assert profile.connect("reports").execute(SELECT).fetchall() == [
        {"session_id": "one", "count": 1}
    ]


def test_atomic_batch_rolls_back_only_its_request(profile):
    conn = profile.connect("reports")
    conn.execute(INSERT, ["earlier", 1])
    with pytest.raises(D1PermanentError, match="UNIQUE"):
        conn.batch_execute([(INSERT, ["new", 2]), (INSERT, ["earlier", 3])])
    conn.rollback()
    assert conn.execute(SELECT).fetchall() == [{"session_id": "earlier", "count": 1}]


def test_batch_chunk_survival_and_executemany(tmp_path):
    with StorageProfile(tmp_path, batch_limit=2) as profile:
        conn = profile.connect("reports")
        with pytest.raises(D1PermanentError, match="UNIQUE"):
            conn.executemany(INSERT, [("a", 1), ("b", 2), ("c", 3), ("a", 4)])
        assert conn.execute(SELECT).fetchall() == [
            {"session_id": "a", "count": 1}, {"session_id": "b", "count": 2}
        ]
        assert conn.executemany(INSERT, []) is None
        assert conn.batch_execute([]) == []
        assert conn.executemany(INSERT, [("d", 4)]).rowcount == 1


@pytest.mark.parametrize("sql", ["BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT x",
                                      "ATTACH DATABASE ':memory:' AS other", "PRAGMA foreign_keys=OFF"])
def test_no_caller_transaction_or_attachment(profile, sql):
    with pytest.raises(D1PermanentError, match="unsupported"):
        profile.connect("reports").execute(sql)


@pytest.mark.parametrize("limit", [0, -1, 51])
def test_invalid_batch_bounds(tmp_path, limit):
    with pytest.raises(ValueError, match="batch_limit"):
        StorageProfile(tmp_path, batch_limit=limit)


def test_named_control_allows_bounded_concurrent_observer(profile):
    persisted, observed = Event(), Event()

    def pause(**context):
        persisted.set()
        assert observed.wait(2), "observer did not run"

    def write():
        profile.connect("reports").execute(INSERT, ["one", 1])

    profile.controls.once("after_persist", pause, logical_db="reports", sql_contains="INSERT")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(write)
        try:
            assert persisted.wait(2), "write did not persist"
            assert profile.connect("reports").execute(SELECT).fetchone()["count"] == 1
        finally:
            observed.set()
        future.result(timeout=2)


def test_real_get_db_routes_and_cannot_undo_other_database(routed_profile):
    from javdb.storage.db import get_db, HISTORY_DB_PATH, REPORTS_DB_PATH

    with pytest.raises(InjectedFailure):
        with get_db(HISTORY_DB_PATH) as history:
            history.execute("INSERT INTO MovieHistory (Href, VideoCode) VALUES ('/v/a', 'A-001')")
            with get_db(REPORTS_DB_PATH) as reports:
                reports.execute(INSERT, ["one", 1])
                raise InjectedFailure("later request failed")
    assert routed_profile.connect("history").execute("SELECT VideoCode FROM MovieHistory").fetchone() == {"VideoCode": "A-001"}
    assert routed_profile.connect("reports").execute(SELECT).fetchone()["count"] == 1
