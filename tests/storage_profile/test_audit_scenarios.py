"""Real production callers expose B03/B09/B11; fixes belong to linked issues.

Only the final, precisely identified defect raises an xfail-eligible exception.
Setup errors and unrelated assertions are never swallowed by these markers.
"""
import threading
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from javdb.pipeline.events import store
from javdb.pipeline.events.consumer import RunEventSummaryConsumer
from javdb.storage import d1_recovery as recovery
from javdb.storage.d1_client import D1Connection, D1PermanentError, D1RecoveryBlockerError
from javdb.storage.d1_port import recovery_outbox_path
from javdb.storage.repos.pipeline_event_repo import PipelineEventRepo, RunEventSummaryRepo
from javdb.storage.sessions.commit import CommitRequest, commit_session
from tests.storage_profile.controls import InjectedFailure

SID = "20260922T010203.000001Z-test-0001"


class B03LostAppend(AssertionError):
    """#285: rotation loses an appended event and falsely opens the gate."""


class B09WrongDatabase(AssertionError):
    """#291: drop_pending deletes a history table via reports."""


class B11DuplicateProjection(AssertionError):
    """#293: retry counts one persisted event more than once."""


def seed_session(profile, status="in_progress"):
    profile.connect("reports").execute(
        "INSERT INTO ReportSessions (Id, ReportType, ReportDate, CsvFilename, "
        "DateTimeCreated, WriteMode, Status) VALUES (?, 'DailyReport', '2026-09-22', "
        "'synthetic.csv', '2026-09-22T01:02:03Z', 'pending', ?)", [SID, status],
    )
    profile.connect("history").execute(
        "INSERT INTO PendingMovieHistoryWrites (Seq, SessionId, Href, DateTimeVisited, CreatedAt) "
        "VALUES ('seq-1', ?, '/v/synthetic', '2026-09-22T01:02:03Z', '2026-09-22T01:02:03Z')", [SID],
    )


def test_b09_drop_pending_uses_history_database(routed_profile):
    seed_session(routed_profile)
    try:
        result = commit_session(CommitRequest(session_id=SID, drop_pending=True))
    except D1PermanentError as exc:
        if "no such table: PendingMovieHistoryWrites" not in str(exc):
            raise
        assert routed_profile.connect("history").execute(
            "SELECT COUNT(*) AS n FROM PendingMovieHistoryWrites").fetchone()["n"] == 1
        assert routed_profile.connect("reports").execute(
            "SELECT Status FROM ReportSessions WHERE Id=?", [SID]).fetchone()["Status"] == "in_progress"
        raise B09WrongDatabase("#291: history-only PendingMovieHistoryWrites queried through reports") from exc
    assert result.pending_dropped == 1
    assert routed_profile.connect("history").execute(
        "SELECT COUNT(*) AS n FROM PendingMovieHistoryWrites").fetchone()["n"] == 0
    assert routed_profile.connect("reports").execute(
        "SELECT Status FROM ReportSessions WHERE Id=?", [SID]).fetchone()["Status"] == "committed"


def test_b09_correct_routing_control(routed_profile):
    from javdb.storage.db import get_db, HISTORY_DB_PATH
    from javdb.storage.sessions.lifecycle import transition

    seed_session(routed_profile)
    with get_db(HISTORY_DB_PATH) as conn:
        assert conn.execute("DELETE FROM PendingMovieHistoryWrites WHERE SessionId=?", [SID]).rowcount == 1
    assert transition(SID, "committed") == 1
    result = commit_session(CommitRequest(session_id=SID, drop_pending=True))
    assert result.new_state == "committed"
    assert result.pending_dropped == 0


def consumer_setup(profile):
    conn = profile.connect("reports")
    events, summary = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    assert store.emit("RunStarted", session_id=SID, entity_type="session", repo=events) == 1
    return events, summary, RunEventSummaryConsumer(summary)


def fail_cursor(**context):
    raise InjectedFailure("cursor progress failed before execution")


@pytest.mark.xfail(strict=True, raises=B11DuplicateProjection,
                   reason="#293 / B11: persisted projection is incremented again after cursor failure")
def test_b11_retry_after_cursor_failure_counts_once(profile):
    events, summary, consumer = consumer_setup(profile)
    profile.controls.once("before_execute", fail_cursor, logical_db="reports",
                          sql_contains="INSERT INTO EventConsumerCursor")
    with pytest.raises(InjectedFailure, match="cursor progress"):
        consumer.run_once(event_repo=events)
    assert RunEventSummaryRepo(profile.connect("reports")).get(SID) == {"RunStarted": 1}
    assert events.get_cursor(consumer.name) == 0
    assert consumer.run_once(event_repo=events) == 1
    assert events.get_cursor(consumer.name) == 1
    count = summary.get(SID)["RunStarted"]
    if count != 1:
        raise B11DuplicateProjection(f"#293: one event counted {count} times after cursor failure")


def test_b11_fault_disabled_control(profile):
    events, summary, consumer = consumer_setup(profile)
    assert consumer.run_once(event_repo=events) == 1
    assert consumer.run_once(event_repo=events) == 0
    assert summary.get(SID) == {"RunStarted": 1}
    assert events.get_cursor(consumer.name) == 1


def recovery_setup():
    active = recovery_outbox_path()
    processed = active.with_name("processed.jsonl")
    old_policy = recovery.RecoveryPolicy("history", "pending_stage", "old", f"history:{SID}", True, 3)
    new_policy = recovery.RecoveryPolicy("history", "pending_stage", "new", f"history:{SID}", True, 3)
    recovery.append_event(active, recovery.RecoveryEvent.replayed(old_policy, attempt=1))
    event = recovery.RecoveryEvent.queued(new_policy, "INSERT INTO x VALUES (?)", ["synthetic"], "timeout")
    return active, processed, event


def test_b03_append_during_rotation_keeps_recovery_gate_closed(profile, monkeypatch):
    active, processed, event = recovery_setup()
    original_replace = Path.replace
    real_lock = recovery._outbox_lock
    producers = []
    producer_waiting = threading.Event()
    producer_done = threading.Event()
    producer_errors = []

    @contextmanager
    def observed_lock(path, *, blocking=True):
        if threading.current_thread() in producers:
            producer_waiting.set()
        with real_lock(path, blocking=blocking):
            yield

    def produce():
        try:
            recovery.append_event(active, event)
        except BaseException as exc:  # surfaced by the assertions below
            producer_errors.append(exc)
        finally:
            producer_done.set()

    with closing(D1Connection("offline", "history", "synthetic")) as gate:
        def append_at_rotation(**context):
            try:
                with real_lock(active, blocking=False):
                    lock_held = False
            except BlockingIOError:
                lock_held = True
            if not lock_held:
                # Unserialized seam: the append completes between the
                # compactor's snapshot and its replacement.
                recovery.append_event(active, event)
                return
            # The #285 fix serializes producers with compaction: a real append
            # from another thread waits for the compactor's outbox lock.
            producer = threading.Thread(target=produce)
            producers.append(producer)
            producer.start()
            assert producer_waiting.wait(timeout=5)
            assert not producer_done.is_set()

        def rotate(path, target):
            if Path(target) == active:
                profile.controls.hit("before_rotation", logical_db="history")
            return original_replace(path, target)

        # An explicit interleaving, independent of OS timing: snapshot -> a real
        # append at the rotation seam -> replacement.
        profile.controls.once("before_rotation", append_at_rotation, logical_db="history")
        monkeypatch.setattr(Path, "replace", rotate)
        monkeypatch.setattr(recovery, "_outbox_lock", observed_lock)
        recovery.compact_replayed(active, processed)
        for producer in producers:
            producer.join(timeout=5)
            assert producer_done.is_set() and not producer_errors
        assert profile.controls.hits["before_rotation"] == 1
        assert "old" in recovery.load_latest_events(processed)
        retained = "new" in recovery.load_latest_events(active)
        try:
            gate.assert_recovery_drained(ordering_key=f"history:{SID}")
            blocked = False
        except D1RecoveryBlockerError:
            blocked = True
        if not retained and not blocked:
            raise B03LostAppend("#285: completed append lost and real recovery gate falsely passed")
        assert retained and blocked


def test_b03_append_before_snapshot_control():
    active, processed, event = recovery_setup()
    recovery.append_event(active, event)
    recovery.compact_replayed(active, processed)
    assert set(recovery.load_latest_events(active)) == {"new"}
    assert set(recovery.load_latest_events(processed)) == {"old"}
    with closing(D1Connection("offline", "history", "synthetic")) as gate:
        with pytest.raises(D1RecoveryBlockerError, match="unresolved D1 recovery"):
            gate.assert_recovery_drained(ordering_key=f"history:{SID}")
