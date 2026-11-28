"""A torrent qBittorrent rejects must not be committed to TorrentHistory (BFR-051)."""
import sqlite3
import sys
from unittest.mock import MagicMock

import pytest

from tests.unit.test_uploader_acquisition_queued import _build_mock_config

MAG_OK = 'magnet:?xt=urn:btih:' + 'a' * 40
MAG_BAD = 'magnet:?xt=urn:btih:' + 'b' * 40


@pytest.fixture(autouse=True)
def _mock_config(monkeypatch):
    mock_config = _build_mock_config()
    monkeypatch.setitem(sys.modules, "config", mock_config)
    import javdb.infra.config as config_module
    monkeypatch.setattr(config_module, "_config_module", mock_config)


@pytest.fixture
def pending_conn():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE PendingTorrentHistoryWrites (Seq TEXT PRIMARY KEY, SessionId TEXT, "
        "Category TEXT, MagnetUri TEXT, ApplyState TEXT)")
    rows = [
        ('1', 'S1', 'subtitle', MAG_OK, 'pending'),
        ('2', 'S1', 'no_subtitle', MAG_BAD, 'pending'),
        ('3', 'S2', 'no_subtitle', MAG_BAD, 'pending'),   # other session
        ('4', 'S1', 'no_subtitle', MAG_BAD, 'applied'),   # already drained
    ]
    conn.executemany("INSERT INTO PendingTorrentHistoryWrites VALUES (?,?,?,?,?)", rows)
    return conn


def test_drop_removes_only_the_rejected_pending_row(pending_conn):
    from javdb.storage.repos.history_repo import HistoryRepo
    assert HistoryRepo.drop_pending_torrent_write(pending_conn, 'S1', 'no_subtitle', MAG_BAD) == 1
    left = [r[0] for r in pending_conn.execute(
        "SELECT Seq FROM PendingTorrentHistoryWrites ORDER BY Seq")]
    assert left == ['1', '3', '4']


def test_run_uploader_unstages_only_failed_adds(monkeypatch):
    from javdb.integrations.qb.uploader import service as svc
    from javdb.integrations.qb.uploader.options import QbUploaderOptions

    torrents = [
        {'magnet': MAG_OK, 'title': 'A-1 [Subtitle]', 'type': 'subtitle', 'href': '/v/a', 'video_code': 'A-1'},
        {'magnet': MAG_BAD, 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'},
    ]
    dropped = []
    sink = MagicMock(saved=False, error=None, backend='mock')
    monkeypatch.setattr(svc, 'global_proxy_helper', None)
    monkeypatch.setattr(svc, 'initialize_proxy_helper', lambda *a, **k: None)
    monkeypatch.setattr(svc, 'test_qbittorrent_connection', lambda *a, **k: True)
    monkeypatch.setattr(svc, 'resolve_qb_uploader_csv_path',
                        lambda **k: MagicMock(source='manual', path='fake.csv'))
    monkeypatch.setattr(svc, 'read_csv_file', lambda _p: (torrents, True))
    monkeypatch.setattr(svc, 'login_to_qbittorrent', lambda *a, **k: True)
    monkeypatch.setattr(svc, 'get_existing_torrents', lambda *a, **k: set())
    monkeypatch.setattr(svc, 'add_torrent_to_qbittorrent', lambda s, magnet, *a, **k: magnet == MAG_OK)
    monkeypatch.setattr(svc, 'time', MagicMock(sleep=lambda *a, **k: None))
    monkeypatch.setattr(svc, 'save_uploader_stats', lambda *a, **k: sink)
    monkeypatch.setattr(svc, 'commit_workflow_outputs', lambda *a, **k: MagicMock(committed=False, skipped_reason='x', error=None))
    monkeypatch.setattr(svc, '_record_acquisition_queued', lambda *a, **k: None)
    monkeypatch.setattr(svc, '_drop_rejected_history', lambda t, sid: dropped.append((t['magnet'], sid)) or True)

    svc.run_uploader(QbUploaderOptions(mode='daily', session_id='S1'))

    assert dropped == [(MAG_BAD, 'S1')]


def test_drop_without_session_is_a_noop(monkeypatch):
    from javdb.integrations.qb.uploader import service as svc
    import javdb.storage.db as db
    monkeypatch.setattr(db, 'get_db', lambda *a, **k: pytest.fail("must not open the DB"))
    assert svc._drop_rejected_history({'magnet': MAG_BAD, 'type': 'no_subtitle', 'title': 'B-1'}, None) is True


def _run_with_adds(monkeypatch, torrents, results):
    from javdb.integrations.qb.uploader import service as svc
    from javdb.integrations.qb.uploader.options import QbUploaderOptions
    dropped = []
    outcomes = iter(results)
    sink = MagicMock(saved=False, error=None, backend='mock')
    monkeypatch.setattr(svc, 'global_proxy_helper', None)
    monkeypatch.setattr(svc, 'initialize_proxy_helper', lambda *a, **k: None)
    monkeypatch.setattr(svc, 'test_qbittorrent_connection', lambda *a, **k: True)
    monkeypatch.setattr(svc, 'resolve_qb_uploader_csv_path',
                        lambda **k: MagicMock(source='manual', path='fake.csv'))
    monkeypatch.setattr(svc, 'read_csv_file', lambda _p: (torrents, True))
    monkeypatch.setattr(svc, 'login_to_qbittorrent', lambda *a, **k: True)
    monkeypatch.setattr(svc, 'get_existing_torrents', lambda *a, **k: set())
    monkeypatch.setattr(svc, 'is_torrent_exists', lambda *a, **k: False)
    monkeypatch.setattr(svc, 'add_torrent_to_qbittorrent', lambda *a, **k: next(outcomes))
    monkeypatch.setattr(svc, 'time', MagicMock(sleep=lambda *a, **k: None))
    monkeypatch.setattr(svc, 'save_uploader_stats', lambda *a, **k: sink)
    monkeypatch.setattr(svc, 'commit_workflow_outputs', lambda *a, **k: MagicMock(committed=False, skipped_reason='x', error=None))
    monkeypatch.setattr(svc, '_record_acquisition_queued', lambda *a, **k: None)
    monkeypatch.setattr(svc, '_drop_rejected_history', lambda t, sid: dropped.append(t['magnet']) or True)
    svc.run_uploader(QbUploaderOptions(mode='daily', session_id='S1'))
    return dropped


def test_transient_failure_then_success_keeps_history(monkeypatch):
    t = {'magnet': MAG_BAD, 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}
    assert _run_with_adds(monkeypatch, [dict(t), dict(t)], [False, True]) == []


def test_repeated_failure_unstages_once(monkeypatch):
    t = {'magnet': MAG_BAD, 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}
    assert _run_with_adds(monkeypatch, [dict(t), dict(t)], [False, False]) == [MAG_BAD]


def _committed_magnets(session_id, adds, monkeypatch):
    """Stage one pick, run the uploader with real unstaging, then commit."""
    from javdb.integrations.qb.uploader import service as svc
    from javdb.integrations.qb.uploader.options import QbUploaderOptions
    from javdb.storage.db import get_db
    from javdb.storage.db._db_reports import db_create_report_session
    from javdb.storage.db._db_history_write import db_stage_history_write, db_commit_session_history

    sid = db_create_report_session(report_type="DailyReport", report_date="2026-11-21",
                                   csv_filename=f"{session_id}.csv", write_mode="pending")
    db_stage_history_write(sid, "movie", {"Href": "/v/b", "VideoCode": "B-1",
                                          "DateTimeVisited": "2026-11-21 12:00:00"})
    db_stage_history_write(sid, "torrent", {"Href": "/v/b", "VideoCode": "B-1", "Category": "no_subtitle",
                                            "MagnetUri": MAG_BAD, "Size": "1GB", "FileCount": 1,
                                            "DateTimeVisited": "2026-11-21 12:00:00"})
    t = {'magnet': MAG_BAD, 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}
    outcomes = iter(adds)
    sink = MagicMock(saved=False, error=None, backend='mock')
    for name, val in [('global_proxy_helper', None),
                      ('initialize_proxy_helper', lambda *a, **k: None),
                      ('test_qbittorrent_connection', lambda *a, **k: True),
                      ('resolve_qb_uploader_csv_path', lambda **k: MagicMock(source='manual', path='f.csv')),
                      ('read_csv_file', lambda _p: ([dict(t) for _ in adds], True)),
                      ('login_to_qbittorrent', lambda *a, **k: True),
                      ('get_existing_torrents', lambda *a, **k: set()),
                      ('is_torrent_exists', lambda *a, **k: False),
                      ('add_torrent_to_qbittorrent', lambda *a, **k: next(outcomes)),
                      ('time', MagicMock(sleep=lambda *a, **k: None)),
                      ('save_uploader_stats', lambda *a, **k: sink),
                      ('commit_workflow_outputs', lambda *a, **k: MagicMock(committed=False, skipped_reason='x', error=None)),
                      ('_record_acquisition_queued', lambda *a, **k: None)]:
        monkeypatch.setattr(svc, name, val)
    svc.run_uploader(QbUploaderOptions(mode='daily', session_id=str(sid)))
    db_commit_session_history(sid)
    with get_db() as conn:
        return [r[0] for r in conn.execute("SELECT MagnetUri FROM TorrentHistory")]


def test_fail_then_succeed_is_committed_to_torrent_history(monkeypatch):
    assert MAG_BAD in _committed_magnets("retry-ok", [False, True], monkeypatch)


def test_never_accepted_is_not_committed(monkeypatch):
    assert MAG_BAD not in _committed_magnets("rejected", [False, False], monkeypatch)


def test_same_hash_other_uri_accepted_keeps_history(monkeypatch):
    """Two movies share an info-hash under different dn params; one add wins."""
    a = {'magnet': MAG_BAD + '&dn=B-1', 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}
    b = {'magnet': MAG_BAD + '&dn=C-1', 'title': 'C-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/c', 'video_code': 'C-1'}
    assert _run_with_adds(monkeypatch, [a, b], [False, True]) == []


def test_same_hash_other_uris_all_rejected_unstages_each_uri(monkeypatch):
    a = {'magnet': MAG_BAD + '&dn=B-1', 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}
    b = {'magnet': MAG_BAD + '&dn=C-1', 'title': 'C-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/c', 'video_code': 'C-1'}
    assert _run_with_adds(monkeypatch, [a, b], [False, False]) == [a['magnet'], b['magnet']]


# ── BFR-052 #12: a failed unstage is handed to the session commit ───────────

BAD = {'magnet': MAG_BAD, 'title': 'B-1 [NoSubtitle]', 'type': 'no_subtitle', 'href': '/v/b', 'video_code': 'B-1'}


def test_drop_reports_failure(monkeypatch):
    from javdb.integrations.qb.uploader import service as svc
    import javdb.storage.db as db

    def _boom(*a, **k):
        raise RuntimeError("D1 down")
    monkeypatch.setattr(db, 'get_db', _boom)
    assert svc._drop_rejected_history(dict(BAD), 'S1') is False


def _run_rejected(monkeypatch, drop_ok, add=lambda s, magnet, *a, **k: magnet == MAG_OK, queued_ok=True):
    from javdb.integrations.qb.uploader import service as svc
    from javdb.integrations.qb.uploader.options import QbUploaderOptions
    ok = {'magnet': MAG_OK, 'title': 'A-1 [Subtitle]', 'type': 'subtitle', 'href': '/v/a', 'video_code': 'A-1'}
    sink = MagicMock(saved=False, error=None, backend='mock')
    for name, val in [('global_proxy_helper', None),
                      ('initialize_proxy_helper', lambda *a, **k: None),
                      ('test_qbittorrent_connection', lambda *a, **k: True),
                      ('resolve_qb_uploader_csv_path', lambda **k: MagicMock(source='manual', path='f.csv')),
                      ('read_csv_file', lambda _p: ([ok, dict(BAD)], True)),
                      ('login_to_qbittorrent', lambda *a, **k: True),
                      ('get_existing_torrents', lambda *a, **k: set()),
                      ('add_torrent_to_qbittorrent', add),
                      ('time', MagicMock(sleep=lambda *a, **k: None)),
                      ('save_uploader_stats', lambda *a, **k: sink),
                      ('commit_workflow_outputs', lambda *a, **k: MagicMock(committed=False, skipped_reason='x', error=None)),
                      ('_record_acquisition_queued', lambda *a, **k: None if queued_ok else False),
                      ('_drop_rejected_history', lambda t, sid: drop_ok)]:
        monkeypatch.setattr(svc, name, val)
    return svc.run_uploader(QbUploaderOptions(mode='daily', session_id='S1'))


def test_failed_unstage_is_persisted_and_run_stays_green(monkeypatch, tmp_path):
    import json
    from javdb.storage.sessions.unstage_retry import retry_file_path
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    result = _run_rejected(monkeypatch, drop_ok=False)
    assert result.exit_code == 0
    with open(retry_file_path('S1')) as fh:
        assert json.load(fh) == [['no_subtitle', MAG_BAD]]


def test_successful_unstage_writes_no_retry_file(monkeypatch, tmp_path):
    import os
    from javdb.storage.sessions.unstage_retry import retry_file_path
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    assert _run_rejected(monkeypatch, drop_ok=True).exit_code == 0
    assert not os.path.exists(retry_file_path('S1'))


def test_unpersistable_unstage_fails_the_run(monkeypatch, tmp_path):
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    monkeypatch.setenv('REPORTS_DIR', str(blocker))  # makedirs under a file fails
    result = _run_rejected(monkeypatch, drop_ok=False)
    assert result.exit_code == 1
    assert result.error_reason == 'history-unstage-handoff-failed'


def test_unpersistable_queued_row_fails_the_run(monkeypatch):
    """BFR-052: a 'queued' row that was neither written nor handed off fails the run."""
    result = _run_rejected(monkeypatch, drop_ok=True, queued_ok=False)
    assert result.exit_code == 1
    assert result.error_reason == 'acquisition-queued-handoff-failed'


def test_csv_only_mode_skips_the_queued_row(monkeypatch):
    """CSV-only mode has no AcquisitionOutcome table; a successful upload stays green."""
    from javdb.integrations.qb.uploader import service as svc
    calls = []
    monkeypatch.setattr('javdb.infra.config.use_db_storage', lambda: False)
    monkeypatch.setattr(svc, '_record_acquisition_queued', lambda *a: calls.append(a) or False)
    assert svc._record_queued_acquisition({'magnet': MAG_OK}, None) is True
    assert calls == []


def _stage_rejected_session(name):
    from javdb.storage.db._db_reports import db_create_report_session
    from javdb.storage.db._db_history_write import db_stage_history_write
    sid = db_create_report_session(report_type="DailyReport", report_date="2026-11-21",
                                   csv_filename=f"{name}.csv", write_mode="pending")
    db_stage_history_write(sid, "movie", {"Href": "/v/b", "VideoCode": "B-1",
                                          "DateTimeVisited": "2026-11-21 12:00:00"})
    db_stage_history_write(sid, "torrent", {"Href": "/v/b", "VideoCode": "B-1", "Category": "no_subtitle",
                                            "MagnetUri": MAG_BAD, "Size": "1GB", "FileCount": 1,
                                            "DateTimeVisited": "2026-11-21 12:00:00"})
    return str(sid)


def _torrent_history_magnets():
    from javdb.storage.db import get_db
    with get_db() as conn:
        return [r[0] for r in conn.execute("SELECT MagnetUri FROM TorrentHistory")]


def test_commit_retries_handed_off_unstage_before_draining(monkeypatch, tmp_path):
    import os
    from javdb.storage.sessions.commit import CommitRequest, commit_session
    from javdb.storage.sessions.unstage_retry import record_failed_unstages, retry_file_path
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    sid = _stage_rejected_session("handoff-ok")
    record_failed_unstages(sid, [('no_subtitle', MAG_BAD)])

    assert commit_session(CommitRequest(session_id=sid)).new_state == 'committed'
    assert MAG_BAD not in _torrent_history_magnets()
    assert not os.path.exists(retry_file_path(sid))


def test_commit_refuses_when_retry_fails(monkeypatch, tmp_path):
    import os
    from javdb.storage.repos.history_repo import HistoryRepo
    from javdb.storage.sessions.commit import CommitRequest, commit_session
    from javdb.storage.sessions.unstage_retry import record_failed_unstages, retry_file_path
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    sid = _stage_rejected_session("handoff-fail")
    record_failed_unstages(sid, [('no_subtitle', MAG_BAD)])

    def _boom(*a, **k):
        raise RuntimeError("D1 down")
    monkeypatch.setattr(HistoryRepo, 'drop_pending_torrent_write', staticmethod(_boom))

    with pytest.raises(RuntimeError, match="unstage"):
        commit_session(CommitRequest(session_id=sid))
    assert MAG_BAD not in _torrent_history_magnets()
    assert os.path.exists(retry_file_path(sid))  # kept for the next attempt


def test_commit_refuses_when_queued_retry_fails(monkeypatch, tmp_path):
    """BFR-052: an AcquisitionOutcome 'queued' row the commit cannot write blocks the drain."""
    import os
    from javdb.storage.sessions import queued_retry
    from javdb.storage.sessions.commit import CommitRequest, commit_session
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    sid = _stage_rejected_session("queued-handoff-fail")
    queued_retry.record_failed_queued(sid, {"qb_hash": "c" * 40, "state": "queued"})

    def _boom(*a, **k):
        raise RuntimeError("D1 down")
    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", _boom)

    with pytest.raises(RuntimeError, match="queued"):
        commit_session(CommitRequest(session_id=sid))
    assert MAG_BAD not in _torrent_history_magnets()
    assert os.path.exists(queued_retry.retry_file_path(sid))


def test_drop_pending_commit_retries_queued_rows_best_effort(monkeypatch, tmp_path):
    """A drop-pending commit still writes handed-off 'queued' rows: the torrents
    sit in qB either way. A failed retry does not block the drop."""
    from javdb.storage.sessions import queued_retry
    from javdb.storage.sessions.commit import CommitRequest, commit_session
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    sid = _stage_rejected_session("drop-pending")
    retried = []

    def _retry(s):
        retried.append(s)
        raise RuntimeError("D1 down")
    monkeypatch.setattr(queued_retry, 'retry_failed_queued', _retry)

    assert commit_session(CommitRequest(session_id=sid, drop_pending=True)).new_state == 'committed'
    assert retried == [sid]
    assert MAG_BAD not in _torrent_history_magnets()


def test_rerun_prunes_retry_entry_for_a_now_accepted_torrent(monkeypatch, tmp_path):
    # A same-session re-run that gets B into qB must not leave the commit
    # an earlier run's order to unstage B's history row.
    import json
    from javdb.storage.sessions.unstage_retry import record_failed_unstages, retry_file_path
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    other = 'magnet:?xt=urn:btih:' + 'c' * 40
    record_failed_unstages('S1', [('no_subtitle', MAG_BAD + '&dn=B-1'), ('no_subtitle', other)])
    assert _run_rejected(monkeypatch, drop_ok=True, add=lambda *a, **k: True).exit_code == 0
    with open(retry_file_path('S1')) as fh:
        assert json.load(fh) == [['no_subtitle', other]]


class _SwallowingDualConn:
    """Mimics a non-strict DualConnection: D1 failure is counted, not raised."""

    def __init__(self, inner):
        self._inner = inner
        self.d1_failure_count = 0

    def execute(self, sql, params=()):
        self.d1_failure_count += 1
        return self._inner.execute(sql, params)


def test_drop_raises_when_dual_connection_swallowed_d1_failure(pending_conn):
    from javdb.storage.repos.history_repo import HistoryRepo
    with pytest.raises(RuntimeError, match="D1 DELETE"):
        HistoryRepo.drop_pending_torrent_write(
            _SwallowingDualConn(pending_conn), 'S1', 'no_subtitle', MAG_BAD)


def test_commit_retry_keeps_file_when_d1_delete_is_swallowed(monkeypatch, tmp_path):
    import os
    from contextlib import contextmanager
    import javdb.storage.db as db
    from javdb.storage.sessions.unstage_retry import (
        record_failed_unstages, retry_failed_unstages, retry_file_path)
    monkeypatch.setenv('REPORTS_DIR', str(tmp_path))
    record_failed_unstages('S1', [('no_subtitle', MAG_BAD)])
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE PendingTorrentHistoryWrites (SessionId TEXT, Category TEXT, "
                 "MagnetUri TEXT, ApplyState TEXT)")

    @contextmanager
    def _fake_get_db(*a, **k):
        yield _SwallowingDualConn(conn)
    monkeypatch.setattr(db, 'get_db', _fake_get_db)
    with pytest.raises(RuntimeError, match="refusing to commit"):
        retry_failed_unstages('S1')
    assert os.path.exists(retry_file_path('S1'))
