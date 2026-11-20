"""Dedup purge waits for qBittorrent to accept the replacement torrent (BFR-051)."""
import contextlib
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from javdb.ops.reconcile.models import AcquisitionOutcomeRecord  # noqa: F401  (import order: avoids a package cycle)
from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo
from javdb.integrations.rclone.manager import service


@pytest.fixture
def repo(acquisition_outcome_conn):
    return AcquisitionOutcomeRepo(acquisition_outcome_conn)


def _queue(repo, code, category, queued_at, state="queued", qb_hash="h1"):
    repo._conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, video_code, category, state, queued_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [qb_hash, code, category, state, queued_at],
    )


def _row(category, detected="2026-11-20 12:00:00", code="ABC-123"):
    return {"VideoCode": code, "NewTorrentCategory": category, "DateTimeDetected": detected}


@pytest.fixture(autouse=True)
def utc_local():
    # Detect times are naive local times; pin local to UTC for stable tests,
    # then restore both TZ and the process's tzset() state.
    saved = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = saved
        time.tzset()


class TestHasAcceptedSince:
    def test_same_second_counts(self, repo):
        _queue(repo, "abc-123", "subtitle", "2026-11-20T12:00:00.250000Z")
        assert repo.has_accepted_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    def test_earlier_acquisition_does_not_count(self, repo):
        # e.g. the 无字 torrent that produced the folder being replaced
        _queue(repo, "ABC-123", "no_subtitle", "2026-11-19T12:00:00Z")
        assert not repo.has_accepted_since("ABC-123", "no_subtitle", "2026-11-20T12:00:00")

    def test_failed_does_not_count(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state="failed")
        assert not repo.has_accepted_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    def test_other_category_does_not_count(self, repo):
        _queue(repo, "ABC-123", "hacked_subtitle", "2026-11-20T13:00:00Z")
        assert not repo.has_accepted_since("ABC-123", "subtitle", "2026-11-20T12:00:00")


class TestReplacementAccepted:
    def test_inventory_record_needs_no_replacement(self, repo):
        assert service._replacement_accepted(_row(""), lambda: repo)

    @pytest.mark.parametrize("new_cat,acq_cat", [
        ("中字", "subtitle"),
        ("中字-破解", "hacked_subtitle"),
        ("no_subtitle", "no_subtitle"),
    ])
    def test_held_until_queued_after_detection(self, repo, new_cat, acq_cat):
        assert not service._replacement_accepted(_row(new_cat), lambda: repo)
        _queue(repo, "ABC-123", acq_cat, "2026-11-20T12:05:00Z")
        assert service._replacement_accepted(_row(new_cat), lambda: repo)

    def test_unknown_category_is_held(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
        assert not service._replacement_accepted(_row("有码"), lambda: repo)

    def test_unparseable_detect_time_is_held(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
        assert not service._replacement_accepted(_row("中字", detected="t"), lambda: repo)


def test_filter_keeps_ready_rows_and_holds_on_lookup_error(monkeypatch, repo):
    import contextlib

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
    rows = [_row("中字"), _row("中字", code="XYZ-999"), _row("")]
    assert service._filter_accepted_replacements(rows) == [rows[0], rows[2]]

    @contextlib.contextmanager
    def broken_open():
        raise RuntimeError("db down")
        yield

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", broken_open)
    assert service._filter_accepted_replacements([_row("中字"), _row("")]) == [_row("")]


@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_executor_holds_until_replacement_accepted(mock_run, _export, _dn, tmp_path, monkeypatch, repo):
    """End to end through run_execute_from_csv: no purge until qB accepted the replacement."""
    from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
    from javdb.spider.services.dedup_types import DedupRecord

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    mock_run.return_value = MagicMock(returncode=0)
    path = str(tmp_path / 'dedup.csv')
    append_dedup_record(path, DedupRecord(
        'ABC-123', '有码', '无字', '/2026/A/ABC-123 [有码-无字]', 100,
        '中字', 'Subtitle upgrade', '2026-11-20 12:00:00', 'False', ''))

    assert service.run_execute_from_csv(path, dry_run=False) == 0
    mock_run.assert_not_called()
    assert load_dedup_csv(path)[0]['is_deleted'] == 'False'

    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
    assert service.run_execute_from_csv(path, dry_run=False) == 0
    mock_run.assert_called()
    assert load_dedup_csv(path)[0]['is_deleted'] == 'True'


@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_executor_holds_path_until_every_row_accepted(mock_run, _export, _dn, tmp_path, monkeypatch, repo):
    """Two pending rows for one folder: one accepted replacement is not enough."""
    import csv
    from javdb.spider.services.dedup_types import DedupRecord

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    mock_run.return_value = MagicMock(returncode=0)
    folder = '/2026/A/ABC-123 [有码-无字]'
    path = str(tmp_path / 'dedup.csv')
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(DedupRecord._fields))
        writer.writeheader()
        for detected in ('2026-11-20 12:00:00', '2026-11-20 13:00:00'):
            writer.writerow(DedupRecord(
                'ABC-123', '有码', '无字', folder, 100, '中字', 'Subtitle upgrade',
                detected, 'False', '')._asdict())

    # Accepted after the 12:00 detection only; the 13:00 row is not covered.
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:30:00Z")
    service.run_execute_from_csv(path, dry_run=False, from_file_only=True)
    mock_run.assert_not_called()

    _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:30:00Z", qb_hash="h2")
    service.run_execute_from_csv(path, dry_run=False, from_file_only=True)
    mock_run.assert_called()
