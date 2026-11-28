"""BFR-045: a retried DELETE cannot recover the first attempt's row count."""

from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest
import requests

from javdb.storage.d1_client import D1Connection
from javdb.storage.dual_connection import DualConnection
from javdb.storage.sessions import CommitRequest, commit_session


PENDING_TABLES = ("PendingMovieHistoryWrites", "PendingTorrentHistoryWrites")


@pytest.fixture
def retry_history(tmp_path, monkeypatch):
    """Replace HTTP only; keep D1 retries, dual transactions and lifecycle real."""
    import javdb.storage.db as storage_db
    from javdb.storage.db import _db_reports as reports_db

    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "artifacts"))
    authorities = {}

    def make(initial, mode, fault, batch_limit=50):
        import javdb.storage.d1_client as d1_client

        # D1_BATCH_LIMIT is captured at import time by the production client.
        monkeypatch.setattr(d1_client, "_BATCH_LIMIT", batch_limit)
        monkeypatch.setenv("STRICT_DUAL_WRITE", "1" if mode == "strict" else "0")
        paths = {name: str(tmp_path / f"{name}.db") for name in ("history", "reports")}
        state = SimpleNamespace(counts=[], updates=0, batches=[])
        for name, path in paths.items():
            authority = sqlite3.connect(":memory:")
            authority.row_factory = sqlite3.Row
            authorities[name] = authority
            with sqlite3.connect(path) as mirror:
                for conn in (authority, mirror):
                    if name == "reports":
                        conn.execute(
                            "CREATE TABLE ReportSessions (Id TEXT PRIMARY KEY, "
                            "WriteMode TEXT, Status TEXT, CommittedAt TEXT)"
                        )
                        conn.executemany(
                            "INSERT INTO ReportSessions VALUES (?, 'pending', ?, NULL)",
                            [("S1", initial), ("S2", "in_progress")],
                        )
                    else:
                        for table in PENDING_TABLES:
                            conn.execute(f"CREATE TABLE {table} (Seq TEXT PRIMARY KEY, SessionId TEXT)")
                            conn.executemany(
                                f"INSERT INTO {table} VALUES (?, ?)",
                                [("original", "S1"), ("unrelated", "S2")],
                            )
                        if conn is authority:
                            conn.execute(
                                "INSERT INTO PendingMovieHistoryWrites VALUES ('d1-only', 'S1')"
                            )
                    conn.commit()

        if fault == "second_statement":
            authorities["history"].execute(
                "CREATE TRIGGER reject_torrent_delete BEFORE DELETE ON "
                "PendingTorrentHistoryWrites BEGIN "
                "SELECT RAISE(ABORT, 'injected permanent delete failure'); END"
            )

        def disable_fault():
            authorities["history"].execute("DROP TRIGGER reject_torrent_delete")

        state.disable_fault = disable_fault

        def post(name, *, json, **_kwargs):
            authority = authorities[name]
            batch = json.get("batch")
            if batch is not None:
                # The two history deletes must remain a single scoped atomic batch.
                assert name == "history"
                state.batches.append(batch)
                assert all(statement in [
                    {"sql": f"DELETE FROM {table} WHERE SessionId = ?", "params": ["S1"]}
                    for table in PENDING_TABLES
                ] for statement in batch)
                if not state.counts and fault == "before_commit":
                    state.counts.append(None)
                    raise requests.Timeout("No usable first-attempt response")
            results = []
            try:
                with authority:
                    for statement in batch if batch is not None else [json]:
                        if statement["sql"].startswith("UPDATE"):
                            state.updates += 1
                        cur = authority.execute(statement["sql"], statement.get("params", []))
                        rows = [dict(row) for row in cur.fetchall()] if cur.description else []
                        results.append({"results": rows, "meta": {"changes": max(cur.rowcount, 0)}})
            except sqlite3.Error as exc:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda message=str(exc): {
                        "success": False, "errors": [{"message": message}],
                    },
                )
            if batch is not None:
                state.counts.append([result["meta"]["changes"] for result in results])
                if len(state.counts) == 1 and fault == "lost_response":
                    raise requests.Timeout("Atomic history batch committed; response lost")
            return SimpleNamespace(
                status_code=200, json=lambda: {"success": True, "result": results},
            )

        @contextmanager
        def get_db(path):
            name = next(name for name, expected in paths.items() if str(path) == expected)
            d1 = D1Connection("test", paths[name], "test")
            d1._post_request = lambda _url, **kwargs: post(name, **kwargs)
            d1._port._sleep = lambda _: None
            conn = d1
            if mode != "d1":
                mirror = sqlite3.connect(path)
                mirror.row_factory = sqlite3.Row
                conn = DualConnection(mirror, d1, logical_name=name)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        monkeypatch.setattr(storage_db, "get_db", get_db)
        monkeypatch.setattr(storage_db, "HISTORY_DB_PATH", paths["history"])
        monkeypatch.setattr(storage_db, "REPORTS_DB_PATH", paths["reports"])
        monkeypatch.setattr(reports_db, "_get_db", get_db)
        monkeypatch.setattr(reports_db, "_REPORTS_DB_PATH", paths["reports"])

        def snapshot(name, table, *, mirror=False):
            sql = f"SELECT * FROM {table} ORDER BY 1"
            if mirror:
                with sqlite3.connect(paths[name]) as conn:
                    return conn.execute(sql).fetchall()
            return [tuple(row) for row in authorities[name].execute(sql)]

        def add_late_rows():
            with sqlite3.connect(paths["history"]) as mirror:
                for conn in (authorities["history"], mirror):
                    for table in PENDING_TABLES:
                        conn.execute(f"INSERT INTO {table} VALUES ('late', 'S1')")
                    conn.commit()

        state.snapshot = snapshot
        state.add_late_rows = add_late_rows
        return state

    yield make
    for authority in authorities.values():
        authority.close()


@pytest.mark.parametrize("initial", ["in_progress", "finalizing"])
@pytest.mark.parametrize("mode", ["d1", "strict", "non_strict"])
@pytest.mark.parametrize("batch_limit", [1, 50])
@pytest.mark.parametrize("fault", ["lost_response", "before_commit", "disabled"])
def test_history_retry_refuses_unknown_count_then_explicit_replay_converges(
    retry_history, initial, mode, fault, batch_limit,
):
    """Ignoring retry provenance falsely succeeds with zero or a partial count."""
    state = retry_history(initial, mode, fault, batch_limit)
    request = CommitRequest(session_id="S1", drop_pending=True)
    reports_before = state.snapshot("reports", "ReportSessions")
    if fault != "disabled":
        with pytest.raises(RuntimeError, match="history delete.*retried"):
            commit_session(request)
        assert state.counts == ([[2, 1], [0, 0]] if fault == "lost_response" else [None, [2, 1]])
        assert state.updates == 0
        assert state.snapshot("reports", "ReportSessions") == reports_before
        assert state.snapshot("reports", "ReportSessions", mirror=True) == reports_before
        for table in PENDING_TABLES:
            assert state.snapshot("history", table) == [("unrelated", "S2")]
            if mode != "d1":
                assert state.snapshot("history", table, mirror=True) == [
                    ("original", "S1"), ("unrelated", "S2"),
                ]
        # A new request has no lost response: zero is now its truthful D1 count.
        result = commit_session(request)
        assert result.pending_dropped == 0
        assert state.counts[-1] == [0, 0]
    else:
        result = commit_session(request)
        assert result.pending_dropped == 3  # D1 has three rows; SQLite has only two.
        assert state.counts == [[2, 1]]

    assert result.new_state == "committed"
    committed = state.snapshot("reports", "ReportSessions")
    assert committed[0][2] == "committed"
    assert committed[0][3] is not None
    assert committed[1] == ("S2", "pending", "in_progress", None)
    mirror_committed = state.snapshot("reports", "ReportSessions", mirror=True)
    if mode != "d1":
        # Ordinary response-bearing writes use each backend's own clock.
        assert [row[:3] for row in mirror_committed] == [row[:3] for row in committed]
        assert mirror_committed[0][3] is not None
    for table in PENDING_TABLES:
        assert state.snapshot("history", table) == [("unrelated", "S2")]
        if mode != "d1":
            assert state.snapshot("history", table, mirror=True) == [("unrelated", "S2")]

    # Once committed, even force replay must leave late rows and timestamps intact.
    state.add_late_rows()
    counts_before, updates_before = list(state.counts), state.updates
    for force in (False, True):
        replay = commit_session(CommitRequest(session_id="S1", drop_pending=True, force=force))
        assert replay.new_state == "committed"
        assert replay.pending_dropped == 0
        assert state.counts == counts_before
        assert state.updates == updates_before
        assert state.snapshot("reports", "ReportSessions") == committed
        assert state.snapshot("reports", "ReportSessions", mirror=True) == mirror_committed
        for table in PENDING_TABLES:
            assert state.snapshot("history", table) == [("late", "S1"), ("unrelated", "S2")]
            if mode != "d1":
                assert state.snapshot("history", table, mirror=True) == [
                    ("late", "S1"), ("unrelated", "S2"),
                ]


@pytest.mark.parametrize("initial", ["in_progress", "finalizing"])
@pytest.mark.parametrize("mode", ["d1", "strict", "non_strict"])
@pytest.mark.parametrize("batch_limit", [1, 50])
def test_pending_deletes_remain_atomic_on_second_statement_failure(
    retry_history, initial, mode, batch_limit,
):
    """A permanent second DELETE failure must roll back the first D1 DELETE."""
    state = retry_history(initial, mode, "second_statement", batch_limit)
    request = CommitRequest(session_id="S1", drop_pending=True)
    reports_before = state.snapshot("reports", "ReportSessions")
    history_before = {table: state.snapshot("history", table) for table in PENDING_TABLES}
    with pytest.raises(RuntimeError, match="drop pending history writes failed"):
        commit_session(request)
    assert state.updates == 0
    assert state.snapshot("reports", "ReportSessions") == reports_before
    assert state.snapshot("reports", "ReportSessions", mirror=True) == reports_before
    if mode != "d1":
        for table in PENDING_TABLES:
            assert state.snapshot("history", table, mirror=True) == [
                ("original", "S1"), ("unrelated", "S2"),
            ]
    # Include persisted response counts in RED evidence: split request one
    # commits two movie deletes while request two aborts, before any UPDATE.
    observed = {table: state.snapshot("history", table) for table in PENDING_TABLES}
    assert observed == history_before, {"persisted_counts": state.counts, "history": observed}
    assert state.counts == []
    assert len(state.batches) == 1
    assert len(state.batches[0]) == 2

    state.disable_fault()
    result = commit_session(request)
    assert result.pending_dropped == 3
    assert result.new_state == "committed"
    assert state.counts == [[2, 1]]
    assert [len(batch) for batch in state.batches] == [2, 2]
    assert state.snapshot("reports", "ReportSessions")[0][2] == "committed"
    for table in PENDING_TABLES:
        assert state.snapshot("history", table) == [("unrelated", "S2")]
        if mode != "d1":
            assert state.snapshot("history", table, mirror=True) == [("unrelated", "S2")]
