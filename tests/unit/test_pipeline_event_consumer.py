# tests/unit/test_pipeline_event_consumer.py
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from javdb.pipeline.events import store
from javdb.pipeline.events.consumer import RunEventSummaryConsumer
from javdb.storage.d1_client import D1Connection
from javdb.storage.db._db_migrations import _ensure_event_summary_idempotency
from javdb.storage.dual_connection import DualConnection
from javdb.storage.repos.pipeline_event_repo import PipelineEventRepo, RunEventSummaryRepo

_DDL = """
CREATE TABLE PipelineEvent (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, run_id TEXT,
  run_attempt INTEGER, event_type TEXT NOT NULL, entity_type TEXT NOT NULL,
  entity_id TEXT, payload TEXT, created_at TEXT NOT NULL
);
CREATE TABLE EventConsumerCursor (consumer TEXT PRIMARY KEY, last_seq INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0, updated_at TEXT);
CREATE TABLE RunEventSummary (session_id TEXT NOT NULL, event_type TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (session_id, event_type));
CREATE TABLE RunEventSummaryAppliedEvent (
  consumer TEXT NOT NULL, generation INTEGER NOT NULL, event_seq INTEGER NOT NULL,
  session_id TEXT NOT NULL, event_type TEXT NOT NULL,
  PRIMARY KEY (consumer, generation, event_seq)
);
"""

_OLD_DDL = """
CREATE TABLE PipelineEvent (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, run_id TEXT,
  run_attempt INTEGER, event_type TEXT NOT NULL, entity_type TEXT NOT NULL,
  entity_id TEXT, payload TEXT, created_at TEXT NOT NULL
);
CREATE TABLE EventConsumerCursor (
  consumer TEXT PRIMARY KEY, last_seq INTEGER NOT NULL DEFAULT 0, updated_at TEXT
);
CREATE TABLE RunEventSummary (
  session_id TEXT NOT NULL, event_type TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (session_id, event_type)
);
"""

_IDEMPOTENCY_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "javdb/migrations/d1/2026_09_21_add_run_event_summary_idempotency.sql"
)


def _wire():
    c = sqlite3.connect(":memory:")
    c.executescript(_DDL)
    return PipelineEventRepo(c), RunEventSummaryRepo(c)


class _D1BatchBoundary:
    """SQLite-backed D1 double: each batch chunk commits independently."""

    def __init__(self, conn, *, chunk_size=2):
        self._conn = conn
        self._chunk_size = chunk_size
        self._batch_count = 0
        self.fail_batch = None
        self.fail_statement = None
        self.batches = []

    @property
    def row_factory(self):
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self._conn.row_factory = value

    def execute(self, sql, params=()):
        return self._conn.execute(sql, params)

    def batch_execute(self, statements, *, atomic=False):
        cursors = []
        size = max(len(statements), 1) if atomic else self._chunk_size
        for offset in range(0, len(statements), size):
            chunk = statements[offset:offset + size]
            self._batch_count += 1
            self.batches.append((atomic, chunk))
            if self._batch_count == self.fail_batch:
                raise RuntimeError("simulated D1 request interruption")
            self._conn.execute("BEGIN")
            try:
                for sql, params in chunk:
                    if self.fail_statement is not None and self.fail_statement(sql):
                        raise RuntimeError("simulated D1 statement failure")
                    cursors.append(self._conn.execute(sql, params))
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")
        return cursors


def test_consumer_projects_then_advances():
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=ev)
    n = RunEventSummaryConsumer(sm).run_once(event_repo=ev)
    assert n == 2
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}
    # cursor advanced -> a second run sees nothing
    assert RunEventSummaryConsumer(sm).run_once(event_repo=ev) == 0


def test_consumer_is_idempotent_no_double_count():
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    c = RunEventSummaryConsumer(sm)
    c.run_once(event_repo=ev)
    c.run_once(event_repo=ev)  # nothing new
    assert sm.get("S1")["RunStarted"] == 1


def test_summary_retry_after_cursor_interruption_does_not_double_count():
    """A persisted projection must survive an unacknowledged cursor advance."""
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    advance_cursor = ev.advance_cursor

    def interrupted_cursor(*_args, **_kwargs):
        raise RuntimeError("simulated D1 outage before cursor update")

    ev.advance_cursor = interrupted_cursor
    with pytest.raises(RuntimeError, match="before cursor update"):
        consumer.run_once(event_repo=ev)
    assert ev.get_cursor(consumer.name) == 0

    ev.advance_cursor = advance_cursor
    assert consumer.run_once(event_repo=ev) == 2
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


def _write_pre_upgrade_cursor(conn, last_seq):
    """Write the cursor exactly as the pre-generation consumer did."""
    conn.execute(
        "INSERT INTO EventConsumerCursor (consumer, last_seq, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(consumer) DO UPDATE SET last_seq=excluded.last_seq, "
        "updated_at=excluded.updated_at",
        ("run_event_summary", last_seq, "t"),
    )


def test_idempotency_upgrade_backfills_old_cursor_before_ordinary_incremental_apply():
    """A non-replay consumer must retain pre-upgrade counts after migration."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(_OLD_DDL)
    old_events = PipelineEventRepo(conn)
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=old_events)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=old_events)
    _write_pre_upgrade_cursor(conn, 2)
    conn.executemany(
        "INSERT INTO RunEventSummary (session_id, event_type, count) VALUES (?, ?, 1)",
        [("S1", "RunStarted"), ("S1", "SessionCommitted")],
    )

    conn.executescript(_IDEMPOTENCY_MIGRATION.read_text())
    new_events, summary = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    store.emit("TorrentQueued", session_id="S1", entity_type="session", repo=new_events)

    assert RunEventSummaryConsumer(summary).run_once(event_repo=new_events) == 1
    assert summary.get("S1") == {
        "RunStarted": 1,
        "SessionCommitted": 1,
        "TorrentQueued": 1,
    }


def test_sqlite_idempotency_upgrade_matches_d1_cursor_backfill():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(_OLD_DDL)
    old_events = PipelineEventRepo(conn)
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=old_events)
    _write_pre_upgrade_cursor(conn, 1)
    conn.execute(
        "INSERT INTO RunEventSummary (session_id, event_type, count) VALUES (?, ?, 1)",
        ("S1", "RunStarted"),
    )

    _ensure_event_summary_idempotency(conn)
    new_events, summary = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=new_events)

    assert RunEventSummaryConsumer(summary).run_once(event_repo=new_events) == 1
    assert summary.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


def test_summary_retry_recovers_after_d1_boundary_interrupts_mid_page():
    """A retry deduplicates contributions that a prior D1 batch persisted."""
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.executescript(_DDL)
    conn = _D1BatchBoundary(raw)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted", "SessionFailed"):
        store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    conn.fail_batch = 2

    with pytest.raises(RuntimeError, match="D1 request interruption"):
        consumer.run_once(event_repo=ev, batch=3)
    assert ev.get_cursor(consumer.name) == 0
    assert raw.execute("SELECT COUNT(*) FROM RunEventSummaryAppliedEvent").fetchone()[0] == 2

    conn.fail_batch = None
    assert consumer.run_once(event_repo=ev, batch=3) == 3
    assert sm.get("S1") == {
        "RunStarted": 1,
        "SessionCommitted": 1,
        "SessionFailed": 1,
    }


def test_summary_page_rewrites_only_its_own_sessions():
    """A page must not delete and reinsert the summary of every past session."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(_DDL)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for index in range(40):
        store.emit("RunStarted", session_id=f"S{index}", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    assert consumer.run_once(event_repo=ev) == 40
    store.emit("SessionCommitted", session_id="S0", entity_type="session", repo=ev)
    changes_before = conn.total_changes

    assert consumer.run_once(event_repo=ev) == 1

    # One contribution, S0's summary rows (one deleted, two inserted) and the
    # cursor; rebuilding the whole history would rewrite all 41 summary rows.
    assert conn.total_changes - changes_before <= 5
    assert sm.get("S0") == {"RunStarted": 1, "SessionCommitted": 1}
    assert sm.get("S39") == {"RunStarted": 1}


def test_summary_rebuild_chunks_sessions_under_d1_parameter_limit():
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.executescript(_DDL)
    conn = _D1BatchBoundary(raw)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    sessions = [f"S{index:03d}" for index in range(181)]
    for session_id in sessions:
        store.emit("RunStarted", session_id=session_id, entity_type="session", repo=ev)

    assert RunEventSummaryConsumer(sm).run_once(event_repo=ev, batch=181) == 181

    rebuilds = [chunk for atomic, chunk in conn.batches if atomic]
    assert len(rebuilds) == 3
    rebuilt = []
    for delete, insert in rebuilds:
        assert delete[0].startswith("DELETE FROM RunEventSummary WHERE session_id IN")
        assert insert[1] == ["run_event_summary", *delete[1]]
        assert len(insert[1]) <= 100
        rebuilt.extend(delete[1])
    assert rebuilt == sessions
    assert all(sm.get(session_id) == {"RunStarted": 1} for session_id in sessions)


def test_failed_summary_rebuild_keeps_the_previous_rows_at_d1_batch_limit_one():
    """DELETE and INSERT share one D1 request, whatever ``D1_BATCH_LIMIT`` is."""
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.executescript(_DDL)
    conn = _D1BatchBoundary(raw, chunk_size=1)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    consumer = RunEventSummaryConsumer(sm)
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    assert consumer.run_once(event_repo=ev) == 1
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=ev)
    conn.fail_statement = lambda sql: sql.startswith("INSERT INTO RunEventSummary ")

    with pytest.raises(RuntimeError, match="D1 statement failure"):
        consumer.run_once(event_repo=ev)
    assert sm.get("S1") == {"RunStarted": 1}
    assert ev.get_cursor(consumer.name) == 1

    conn.fail_statement = None
    assert consumer.run_once(event_repo=ev) == 1
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


@pytest.mark.parametrize("upgrade", ["d1_migration", "sqlite_init"])
def test_idempotency_upgrade_indexes_the_ledger_for_scoped_rebuilds(upgrade):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(_OLD_DDL)
    if upgrade == "d1_migration":
        conn.executescript(_IDEMPOTENCY_MIGRATION.read_text())
    else:
        _ensure_event_summary_idempotency(conn)

    columns = [row[2] for row in conn.execute(
        "PRAGMA index_info(idx_run_event_summary_applied_session)"
    )]
    assert columns == ["consumer", "generation", "session_id", "event_type"]


@pytest.fixture
def dual_reports(tmp_path, monkeypatch):
    """Real DualConnection + D1Connection; only D1's HTTP transport is replaced.

    Each D1 request runs as one transaction on an in-memory SQLite authority, so
    a failed batch chunk leaves the earlier chunks persisted, as on real D1.
    """
    import javdb.storage.d1_client as d1_client

    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "artifacts"))
    # A three-event page becomes two D1 requests: [seq 1, seq 2] and [seq 3].
    monkeypatch.setattr(d1_client, "_BATCH_LIMIT", 2)
    authority = sqlite3.connect(":memory:")
    authority.row_factory = sqlite3.Row
    authority.executescript(_DDL)
    mirror = sqlite3.connect(tmp_path / "mirror.db")
    mirror.executescript(_DDL)
    state = SimpleNamespace(fail=None, lose_response=None, authority=authority, mirror=mirror)

    def post(_url, *, json, **_kwargs):
        results = []
        try:
            with authority:
                for statement in json.get("batch") or [json]:
                    sql, params = statement["sql"], statement.get("params", [])
                    if state.fail is not None and state.fail(sql, params):
                        raise sqlite3.OperationalError("injected D1 request failure")
                    cur = authority.execute(sql, params)
                    rows = [dict(row) for row in cur.fetchall()] if cur.description else []
                    results.append({"results": rows, "meta": {
                        "changes": max(cur.rowcount, 0), "last_row_id": cur.lastrowid,
                    }})
        except sqlite3.Error as exc:
            return SimpleNamespace(status_code=200, json=lambda message=str(exc): {
                "success": False, "errors": [{"message": message}],
            })
        if state.lose_response is not None and state.lose_response(json):
            # D1 committed this request, but its response never arrived.
            state.lose_response = None
            return SimpleNamespace(status_code=503, text="response lost", headers={})
        return SimpleNamespace(
            status_code=200, json=lambda: {"success": True, "result": results},
        )

    d1 = D1Connection("test", "reports", "test")
    d1._post_request = post
    d1._port._sleep = lambda _: None
    state.conn = DualConnection(mirror, d1, logical_name="reports")
    yield state
    state.conn.close()
    authority.close()


def _contribution_for_seq_3(sql, params):
    return sql.startswith("INSERT OR IGNORE INTO RunEventSummaryAppliedEvent") and params[2] == 3


def _cursor_creation(sql, _params):
    return sql.startswith("INSERT OR IGNORE INTO EventConsumerCursor")


@pytest.mark.parametrize("strict", ["0", "1"], ids=["non_strict", "strict"])
@pytest.mark.parametrize("fault, d1_cursor, d1_ledger", [
    # Second contribution chunk fails after the first chunk persisted on D1.
    pytest.param(_contribution_for_seq_3, [(0, 0)], [1, 2], id="mid_batch_chunk"),
    # The D1 cursor row is never created, so D1 fences out every contribution.
    pytest.param(_cursor_creation, [], [], id="cursor_creation"),
])
def test_dual_d1_write_failure_aborts_before_cursor_advance(
    dual_reports, monkeypatch, strict, fault, d1_cursor, d1_ledger,
):
    """A D1 failure that DualConnection swallows must not let the authoritative
    D1 cursor pass contributions that D1 does not hold (PR #310 review)."""
    monkeypatch.setenv("STRICT_DUAL_WRITE", strict)
    state, conn = dual_reports, dual_reports.conn
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted", "SessionFailed"):
        assert store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    conn.commit()
    consumer = RunEventSummaryConsumer(sm)

    def d1_rows(sql):
        return [tuple(row) for row in state.authority.execute(sql)]

    state.fail = fault
    with pytest.raises(RuntimeError, match="authoritative D1"):
        consumer.run_once(event_repo=ev, batch=3)
    conn.rollback()  # what get_db() does when the consumer raises
    assert d1_rows("SELECT last_seq, generation FROM EventConsumerCursor") == d1_cursor
    assert [seq for (seq,) in d1_rows(
        "SELECT event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq"
    )] == d1_ledger
    assert d1_rows("SELECT * FROM RunEventSummary") == []

    state.fail = None
    assert consumer.run_once(event_repo=ev, batch=3) == 3
    assert consumer.run_once(event_repo=ev, batch=3) == 0
    conn.commit()
    expected = {"RunStarted": 1, "SessionCommitted": 1, "SessionFailed": 1}
    assert sm.get("S1") == expected
    assert d1_rows("SELECT last_seq, generation FROM EventConsumerCursor") == [(3, 0)]
    assert d1_rows(
        "SELECT event_seq, COUNT(*) FROM RunEventSummaryAppliedEvent GROUP BY event_seq"
    ) == [(1, 1), (2, 1), (3, 1)]
    assert dict(state.mirror.execute(
        "SELECT event_type, count FROM RunEventSummary WHERE session_id='S1'"
    ).fetchall()) == expected


def _replay_cursor_batch(body):
    return any(
        statement["sql"].startswith("INSERT INTO EventConsumerCursor")
        for statement in body.get("batch") or [body]
    )


def test_dual_replay_retry_after_lost_d1_response_keeps_the_mirror(dual_reports):
    """A re-sent replay batch must not bump D1's generation twice (PR #310 review)."""
    state, conn = dual_reports, dual_reports.conn
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted"):
        assert store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    conn.commit()
    consumer = RunEventSummaryConsumer(sm)
    assert consumer.run_once(event_repo=ev) == 2
    conn.commit()

    state.lose_response = _replay_cursor_batch
    sm.reset_for_replay(consumer.name)
    assert state.lose_response is None, "the replay batch was re-sent"
    assert consumer.run_once(event_repo=ev) == 2
    conn.commit()

    cursor_sql = "SELECT last_seq, generation FROM EventConsumerCursor"
    ledger_sql = "SELECT generation, event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq"
    summary_sql = "SELECT event_type, count FROM RunEventSummary WHERE session_id='S1'"
    for database in (state.authority, state.mirror):
        assert [tuple(row) for row in database.execute(cursor_sql)] == [(2, 1)]
        assert [tuple(row) for row in database.execute(ledger_sql)] == [(1, 1), (1, 2)]
        assert dict(tuple(row) for row in database.execute(summary_sql)) == {
            "RunStarted": 1, "SessionCommitted": 1,
        }


def _run_events_cli(monkeypatch, conn, *argv):
    """Run the events CLI through the real get_db() on the given connection."""
    from apps.cli.ops import events as events_cli
    from javdb.storage.db import _db_connection

    monkeypatch.setattr(_db_connection, "_get_connection", lambda _path: conn)
    monkeypatch.setattr(events_cli, "setup_logging", lambda **_kwargs: None)
    return events_cli.main(list(argv))


def test_dual_replay_page_failure_keeps_the_mirror_on_the_d1_generation(
    dual_reports, monkeypatch,
):
    """A failed rebuild after the replay reset must not roll the SQLite mirror
    back behind D1's generation, which would fence out every later mirror write
    (PR #310 review)."""
    state, conn = dual_reports, dual_reports.conn
    ev = PipelineEventRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted", "SessionFailed"):
        assert store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    conn.commit()
    assert _run_events_cli(monkeypatch, conn, "--batch", "3") == 0

    state.fail = _contribution_for_seq_3
    with pytest.raises(RuntimeError, match="authoritative D1"):
        _run_events_cli(monkeypatch, conn, "--replay", "--batch", "3")
    generation_sql = "SELECT generation FROM EventConsumerCursor"
    for database in (state.authority, state.mirror):
        assert [tuple(row) for row in database.execute(generation_sql)] == [(1,)]

    state.fail = None
    assert _run_events_cli(monkeypatch, conn, "--batch", "3") == 0
    cursor_sql = "SELECT last_seq, generation FROM EventConsumerCursor"
    ledger_sql = "SELECT generation, event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq"
    summary_sql = "SELECT event_type, count FROM RunEventSummary WHERE session_id='S1'"
    for database in (state.authority, state.mirror):
        assert [tuple(row) for row in database.execute(cursor_sql)] == [(3, 1)]
        assert [tuple(row) for row in database.execute(ledger_sql)] == [(1, 1), (1, 2), (1, 3)]
        assert dict(tuple(row) for row in database.execute(summary_sql)) == {
            "RunStarted": 1, "SessionCommitted": 1, "SessionFailed": 1,
        }


def test_replay_moves_a_lagging_dual_mirror_up_to_the_d1_target(dual_reports):
    """A mirror already a generation behind D1 rejoins on the next replay."""
    state, conn = dual_reports, dual_reports.conn
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted"):
        assert store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    conn.commit()
    consumer = RunEventSummaryConsumer(sm)
    assert consumer.run_once(event_repo=ev) == 2
    conn.commit()
    # D1 kept a reset that SQLite rolled back, as when every response to the
    # replay batch was lost and get_db() then rolled back the mirror.
    RunEventSummaryRepo(state.authority).reset_for_replay(consumer.name)
    state.authority.commit()

    sm.reset_for_replay(consumer.name)
    assert consumer.run_once(event_repo=ev) == 2
    conn.commit()

    cursor_sql = "SELECT last_seq, generation FROM EventConsumerCursor"
    ledger_sql = "SELECT generation, event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq"
    summary_sql = "SELECT event_type, count FROM RunEventSummary WHERE session_id='S1'"
    for database in (state.authority, state.mirror):
        assert [tuple(row) for row in database.execute(cursor_sql)] == [(2, 2)]
        assert [tuple(row) for row in database.execute(ledger_sql)] == [(2, 1), (2, 2)]
        assert dict(tuple(row) for row in database.execute(summary_sql)) == {
            "RunStarted": 1, "SessionCommitted": 1,
        }


def _d1_cursor_read(sql, _params):
    return sql.startswith("SELECT") and "FROM EventConsumerCursor" in sql


def _d1_event_page_read(sql, _params):
    return sql.startswith("SELECT") and "FROM PipelineEvent" in sql


@pytest.mark.parametrize("action, fault", [
    ("replay", _d1_cursor_read),
    ("consume", _d1_cursor_read),
    # D1 and the mirror number events independently, so a mirror page could
    # key D1 contributions to other events.
    ("consume", _d1_event_page_read),
], ids=["replay-generation", "consume-cursor", "consume-page"])
def test_failed_d1_state_read_raises_instead_of_reading_a_lagging_mirror(
    dual_reports, action, fault,
):
    """DualConnection answers a failed D1 read from SQLite. A mirror a
    generation behind would then reset or fence the wrong rows on D1, so the
    consumer's state reads must fail instead (PR #310 review)."""
    from javdb.storage.d1_client import D1Error

    state, conn = dual_reports, dual_reports.conn
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted"):
        assert store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    conn.commit()
    consumer = RunEventSummaryConsumer(sm)
    assert consumer.run_once(event_repo=ev) == 2
    conn.commit()
    # D1 kept a reset that SQLite rolled back, so the mirror lags a generation.
    RunEventSummaryRepo(state.authority).reset_for_replay(consumer.name)
    state.authority.commit()
    assert consumer.run_once(event_repo=ev) == 2
    assert store.emit("SessionFailed", session_id="S1", entity_type="session", repo=ev)
    conn.commit()

    def snapshot(database):
        return [
            [tuple(row) for row in database.execute(sql)]
            for sql in (
                "SELECT last_seq, generation FROM EventConsumerCursor",
                "SELECT generation, event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq",
                "SELECT event_type, count FROM RunEventSummary ORDER BY event_type",
            )
        ]

    before = [snapshot(state.authority), snapshot(state.mirror)]
    state.fail = fault
    with pytest.raises(D1Error):
        if action == "replay":
            sm.reset_for_replay(consumer.name)
        else:
            consumer.run_once(event_repo=ev)
    conn.rollback()  # what get_db() does when the consumer raises

    assert [snapshot(state.authority), snapshot(state.mirror)] == before


def test_replay_batch_rerun_after_progress_keeps_target_generation_work():
    """A late re-execution of the replay batch keeps the new generation's work."""
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.executescript(_DDL)
    conn = _D1BatchBoundary(raw)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)
    for event_type in ("RunStarted", "SessionCommitted"):
        store.emit(event_type, session_id="S1", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    assert consumer.run_once(event_repo=ev) == 2
    sm.reset_for_replay(consumer.name)
    replay_batch = conn.batches[-1][1]
    assert consumer.run_once(event_repo=ev) == 2

    raw.execute("BEGIN")
    for sql, params in replay_batch:  # D1 re-sends a batch whose response was lost
        raw.execute(sql, params)
    raw.execute("COMMIT")

    assert ev.get_cursor_state(consumer.name) == (2, 1)
    assert [tuple(row) for row in raw.execute(
        "SELECT generation, event_seq FROM RunEventSummaryAppliedEvent ORDER BY event_seq"
    )] == [(1, 1), (1, 2)]
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


def test_replay_on_a_fresh_database_starts_generation_one_once():
    raw = sqlite3.connect(":memory:", isolation_level=None)
    raw.executescript(_DDL)
    conn = _D1BatchBoundary(raw)
    ev, sm = PipelineEventRepo(conn), RunEventSummaryRepo(conn)

    sm.reset_for_replay("run_event_summary")
    for sql, params in conn.batches[-1][1]:
        raw.execute(sql, params)

    assert ev.get_cursor_state("run_event_summary") == (0, 1)


def test_stale_concurrent_summary_consumer_cannot_regress_cursor_or_duplicate():
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    last, generation = ev.ensure_cursor_state(consumer.name)
    stale_page = ev.read_since(last, limit=1)

    assert consumer.run_once(event_repo=ev, batch=2) == 2
    sm.apply(stale_page, consumer=consumer.name, generation=generation)
    ev.advance_cursor(consumer.name, stale_page[-1].seq, generation=generation)

    assert ev.get_cursor(consumer.name) == 2
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


def test_replay_fences_a_consumer_that_read_before_the_reset():
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    store.emit("SessionCommitted", session_id="S1", entity_type="session", repo=ev)
    consumer = RunEventSummaryConsumer(sm)
    last, generation = ev.ensure_cursor_state(consumer.name)
    stale_page = ev.read_since(last, limit=2)

    sm.reset_for_replay(consumer.name)
    sm.apply(stale_page, consumer=consumer.name, generation=generation)
    ev.advance_cursor(consumer.name, stale_page[-1].seq, generation=generation)

    assert ev.get_cursor(consumer.name) == 0
    assert sm.get("S1") == {}
    assert consumer.run_once(event_repo=ev, batch=2) == 2
    assert sm.get("S1") == {"RunStarted": 1, "SessionCommitted": 1}


def test_replay_rebuilds_projection():
    ev, sm = _wire()
    store.emit("RunStarted", session_id="S1", entity_type="session", repo=ev)
    store.emit("SessionFailed", session_id="S1", entity_type="session", repo=ev)
    c = RunEventSummaryConsumer(sm)
    c.run_once(event_repo=ev)
    # replay: reset cursor + projection, re-run -> identical result
    sm.reset_for_replay(c.name)
    c.run_once(event_repo=ev)
    assert sm.get("S1") == {"RunStarted": 1, "SessionFailed": 1}
