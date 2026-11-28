"""BFR-052: a failed AcquisitionOutcome 'queued' write is handed to the session commit."""
import contextlib
import json
import os

import pytest

from javdb.ops.reconcile import service
from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo
from javdb.storage.sessions import queued_retry
from javdb.storage.sessions.queued_retry import retry_failed_queued, retry_file_path

HASH = "b" * 40
TORRENT = {"magnet": "magnet:?xt=urn:btih:" + HASH, "type": "subtitle",
           "href": "/v/ABC-1", "video_code": "ABC-1"}


class _FailingRepo:
    def get(self, qb_hash, **kw):
        return None

    def upsert(self, record, **kw):
        raise RuntimeError("D1 down")


class _SwallowingConn:
    d1_failure_count = 0


class _SwallowingRepo:
    """A non-strict dual connection: D1 rejects, the call itself succeeds."""
    _conn = _SwallowingConn()

    def get(self, qb_hash, **kw):
        return None

    def upsert(self, record, **kw):
        self._conn.d1_failure_count += 1
        return True


@pytest.fixture(autouse=True)
def _reports_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    return tmp_path


def _use_repo(monkeypatch, repo):
    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo",
                        contextlib.contextmanager(lambda: (yield repo)))


@pytest.mark.parametrize("repo", [_FailingRepo(), _SwallowingRepo()])
def test_failed_write_is_handed_off_and_commit_retry_lands(monkeypatch, acquisition_outcome_repo, repo):
    assert service.record_queued(TORRENT, "S1", repo=repo) is True
    with open(retry_file_path("S1")) as fh:
        [row] = json.load(fh)
    assert row["qb_hash"] == HASH and row["state"] == "queued"

    # The stale credential the queued row must reset.
    acquisition_outcome_repo.upsert(service.AcquisitionOutcomeRecord(
        qb_hash=HASH, video_code="ABC-1", category="subtitle", state="completed",
        queued_at="2026-11-01T00:00:00Z", completed_at="2026-11-02T00:00:00Z"))
    _use_repo(monkeypatch, acquisition_outcome_repo)

    assert retry_failed_queued("S1") == 1
    got = acquisition_outcome_repo.get(HASH)
    assert got.state == "queued" and got.queued_at == row["queued_at"]
    assert not acquisition_outcome_repo.has_completed_since("ABC-1", "subtitle", "2026-10-01T00:00:00")
    assert not os.path.exists(retry_file_path("S1"))


@pytest.mark.parametrize("repo", [_FailingRepo(), _SwallowingRepo()])
def test_retry_failure_raises_and_keeps_the_file(monkeypatch, repo):
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    _use_repo(monkeypatch, repo)
    with pytest.raises(RuntimeError, match="refusing to commit"):
        retry_failed_queued("S1")
    assert os.path.exists(retry_file_path("S1"))


def test_no_file_retries_nothing():
    assert retry_failed_queued("S1") == 0


def test_successful_write_hands_nothing_off(acquisition_outcome_repo):
    assert service.record_queued(TORRENT, "S1", repo=acquisition_outcome_repo) is True
    assert not os.path.exists(retry_file_path("S1"))


def test_failed_write_without_session_returns_false():
    assert service.record_queued(TORRENT, None, repo=_FailingRepo()) is False


def test_unpersistable_handoff_returns_false(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("REPORTS_DIR", str(blocker))  # makedirs under a file fails
    assert service.record_queued(TORRENT, "S1", repo=_FailingRepo()) is False


def test_later_handoff_for_the_same_hash_replaces_the_earlier_one():
    queued_retry.record_failed_queued("S1", {"qb_hash": HASH, "queued_at": "a"})
    queued_retry.record_failed_queued("S1", {"qb_hash": HASH, "queued_at": "b"})
    with open(retry_file_path("S1")) as fh:
        assert json.load(fh) == [{"qb_hash": HASH, "queued_at": "b"}]




def _blocked_thread(target):
    """Start *target* in a thread; True if it is still blocked shortly after."""
    import threading
    t = threading.Thread(target=target)
    t.start()
    t.join(0.3)
    return t, t.is_alive()


def test_a_handoff_written_during_a_retry_waits_and_survives(monkeypatch, acquisition_outcome_repo):
    """The uploader may hand off another row while the executor retries the file."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    later = dict(TORRENT, magnet="magnet:?xt=urn:btih:" + "d" * 40)
    seen = {}

    class _WriterDuringRetry:
        _conn = None

        def get(self, qb_hash, **kw):
            return acquisition_outcome_repo.get(qb_hash)

        def upsert(self, record, **kw):
            seen["writer"], seen["blocked"] = _blocked_thread(
                lambda: service.record_queued(later, "S1", repo=_FailingRepo()))
            return acquisition_outcome_repo.upsert(record, **kw)

    _use_repo(monkeypatch, _WriterDuringRetry())
    assert retry_failed_queued("S1") == 1
    seen["writer"].join()
    assert seen["blocked"]
    with open(retry_file_path("S1")) as fh:
        assert [r["qb_hash"] for r in json.load(fh)] == ["d" * 40]


def test_a_second_retrier_waits_for_the_first(monkeypatch, acquisition_outcome_repo):
    """The commit retrying while the executor retries must not report done early."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    seen = {}

    class _SecondRetrier:
        _conn = None

        def get(self, qb_hash, **kw):
            return acquisition_outcome_repo.get(qb_hash)

        def upsert(self, record, **kw):
            seen["t"], seen["blocked"] = _blocked_thread(lambda: seen.setdefault("n", retry_failed_queued("S1")))
            return acquisition_outcome_repo.upsert(record, **kw)

    _use_repo(monkeypatch, _SecondRetrier())
    assert retry_failed_queued("S1") == 1
    seen["t"].join()
    assert seen["blocked"] and seen["n"] == 0
    assert acquisition_outcome_repo.get(HASH).state == "queued"


def test_failed_retry_keeps_the_file(monkeypatch):
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    _use_repo(monkeypatch, _FailingRepo())
    with pytest.raises(RuntimeError):
        retry_failed_queued("S1")
    assert queued_retry.has_pending_queued()
    assert queued_retry.retry_all_failed_queued() is False


def test_retry_never_moves_queued_at_back(monkeypatch, acquisition_outcome_repo):
    """A later add of the same hash landed directly: the older hand-off is skipped."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    acquisition_outcome_repo.upsert(service.AcquisitionOutcomeRecord(
        qb_hash=HASH, state="downloading", queued_at="2999-01-01T00:00:00Z"))
    _use_repo(monkeypatch, acquisition_outcome_repo)
    retry_failed_queued("S1")
    got = acquisition_outcome_repo.get(HASH)
    assert got.queued_at == "2999-01-01T00:00:00Z" and got.state == "downloading"
    assert not queued_retry.has_pending_queued()


def test_retry_does_not_overwrite_a_row_moved_after_its_read(monkeypatch, acquisition_outcome_repo):
    """Compare-and-set: the bridge may mark the row offloaded between read and write."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    acquisition_outcome_repo.upsert(service.AcquisitionOutcomeRecord(
        qb_hash=HASH, state="completed", queued_at="2026-01-01T00:00:00Z",
        completed_at="2026-01-02T00:00:00Z"))

    class _MovedAfterRead:
        _conn = None

        def get(self, qb_hash, **kw):
            got = acquisition_outcome_repo.get(qb_hash)
            acquisition_outcome_repo._conn.execute(
                "UPDATE AcquisitionOutcome SET state = 'offloaded', completed_at = NULL")
            return got

        def upsert(self, record, **kw):
            return acquisition_outcome_repo.upsert(record, **kw)

    _use_repo(monkeypatch, _MovedAfterRead())
    with pytest.raises(RuntimeError, match="did not land"):
        retry_failed_queued("S1")
    assert acquisition_outcome_repo.get(HASH).state == "offloaded"
    assert queued_retry.has_pending_queued()


def test_retry_waits_for_a_writer_that_holds_the_lock(monkeypatch, acquisition_outcome_repo):
    """No early 'nothing to retry' while the uploader is still publishing a hand-off."""
    import threading
    import time
    _use_repo(monkeypatch, acquisition_outcome_repo)
    entered = threading.Event()

    def _writer():
        with queued_retry._lock():
            entered.set()
            time.sleep(0.3)
            os.makedirs(os.path.dirname(retry_file_path("S1")), exist_ok=True)
            with open(retry_file_path("S1"), "w") as fh:
                json.dump([{"qb_hash": HASH, "state": "queued", "queued_at": "2026-11-23T00:00:00Z"}], fh)

    w = threading.Thread(target=_writer)
    w.start()
    entered.wait(5)
    assert retry_failed_queued("S1") == 1  # waited for the writer, then retried its file
    w.join()
    assert acquisition_outcome_repo.get(HASH).state == "queued"


def test_retry_does_not_overwrite_a_row_inserted_after_its_read(monkeypatch, acquisition_outcome_repo):
    """The row was missing at the read, then a direct record_queued landed it."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())

    class _InsertedAfterRead:
        _conn = None

        def get(self, qb_hash, **kw):
            acquisition_outcome_repo.upsert(service.AcquisitionOutcomeRecord(
                qb_hash=qb_hash, state="downloading", queued_at="2999-01-01T00:00:00Z"))
            return None  # read before that write landed

        def upsert(self, record, **kw):
            return acquisition_outcome_repo.upsert(record, **kw)

    _use_repo(monkeypatch, _InsertedAfterRead())
    with pytest.raises(RuntimeError, match="did not land"):
        retry_failed_queued("S1")
    got = acquisition_outcome_repo.get(HASH)
    assert got.state == "downloading" and got.queued_at == "2999-01-01T00:00:00Z"
    assert queued_retry.has_pending_queued()


def test_retry_keeps_the_file_when_d1_does_not_show_the_write(monkeypatch, acquisition_outcome_repo):
    """Dual mode: the SQLite rowcount reports a write that D1 (the read side) did not take."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())

    class _DualConflict:
        _conn = None
        reads = 0

        def get(self, qb_hash, **kw):
            self.reads += 1
            if self.reads == 1:
                return None  # missing at the read
            return service.AcquisitionOutcomeRecord(  # D1 kept another writer's row
                qb_hash=qb_hash, state="downloading", queued_at="2999-01-01T00:00:00Z")

        def upsert(self, record, **kw):
            return True  # SQLite inserted

    _use_repo(monkeypatch, _DualConflict())
    with pytest.raises(RuntimeError, match="did not land"):
        retry_failed_queued("S1")
    assert queued_retry.has_pending_queued()


def test_retry_keeps_the_file_when_d1_cannot_be_read(monkeypatch, acquisition_outcome_conn):
    """Dual mode: a failed D1 read must not be answered from the SQLite mirror."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    # The lagging mirror already holds a newer queued_at, which would skip the write.
    AcquisitionOutcomeRepo(acquisition_outcome_conn).upsert(service.AcquisitionOutcomeRecord(
        qb_hash=HASH, state="queued", queued_at="2999-01-01T00:00:00Z"))

    class _D1Down:
        """A DualConnection whose D1 is unreachable: plain reads fall back to SQLite."""
        d1_failure_count = 0

        def execute(self, sql, params=()):
            return acquisition_outcome_conn.execute(sql, params)

        def execute_authoritative(self, sql, params=()):
            raise RuntimeError("D1 unreachable")

    _use_repo(monkeypatch, AcquisitionOutcomeRepo(_D1Down()))
    with pytest.raises(RuntimeError, match="D1 unreachable"):
        retry_failed_queued("S1")
    assert queued_retry.has_pending_queued()


def test_retry_trusts_d1_over_a_drifted_sqlite_rowcount(monkeypatch):
    """Dual mode: the SQLite compare-and-set misses on a drifted mirror, D1 takes the write."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())
    with open(retry_file_path("S1")) as fh:
        [row] = json.load(fh)

    class _DriftedMirror:
        _conn = None
        landed = None

        def get(self, qb_hash, **kw):
            return self.landed or service.AcquisitionOutcomeRecord(
                qb_hash=qb_hash, state="completed", completed_at="2020-01-01T00:00:00Z")

        def upsert(self, record, **kw):
            self.landed = record  # D1 took it
            return False  # SQLite rowcount: the mirror did not match the guard

    _use_repo(monkeypatch, _DriftedMirror())
    assert retry_failed_queued("S1") == 1
    assert not queued_retry.has_pending_queued()


def test_retry_keeps_the_file_when_the_read_back_cannot_reach_d1(monkeypatch):
    """Dual mode: SQLite reports the insert, D1 conflicted, then the D1 read-back fails."""
    service.record_queued(TORRENT, "S1", repo=_FailingRepo())

    class _ReadBackFails:
        _conn = None
        reads = 0

        def get(self, qb_hash, *, authoritative=False):
            assert authoritative  # never answered from the SQLite mirror
            self.reads += 1
            if self.reads == 1:
                return None
            raise RuntimeError("D1 unreachable")

        def upsert(self, record, **kw):
            return True  # SQLite inserted; D1 kept another writer's row

    _use_repo(monkeypatch, _ReadBackFails())
    with pytest.raises(RuntimeError, match="D1 unreachable"):
        retry_failed_queued("S1")
    assert queued_retry.has_pending_queued()
