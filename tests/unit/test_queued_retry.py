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
    def upsert(self, record):
        raise RuntimeError("D1 down")


class _SwallowingConn:
    d1_failure_count = 0


class _SwallowingRepo:
    """A non-strict dual connection: D1 rejects, the call itself succeeds."""
    _conn = _SwallowingConn()

    def upsert(self, record):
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

