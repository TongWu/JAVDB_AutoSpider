"""Dedup purge waits for qBittorrent to accept the replacement torrent (BFR-051)."""
import contextlib
from types import SimpleNamespace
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


def _held_row(category="no_subtitle", sensor="有码", subtitle="无字", size=100,
              path="/2026/A/ABC-123 [有码-无字]"):
    return {"VideoCode": "ABC-123", "NewTorrentCategory": category,
            "DateTimeDetected": "2026-11-20 12:00:00", "ExistingSensor": sensor,
            "ExistingSubtitle": subtitle, "ExistingFolderSize": str(size),
            "ExistingGdrivePath": path}


class TestHeldRecordsCanBeSuperseded:
    """A record whose own replacement never arrives is not stuck forever."""

    def test_later_same_family_zhongzi_acceptance_releases_it(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z")
        assert service._replacement_accepted(_held_row(), lambda: repo)

    def test_other_family_zhongzi_does_not(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z")
        row = _held_row(category="hacked_no_subtitle", sensor="无码破解")
        assert not service._replacement_accepted(row, lambda: repo)

    @pytest.mark.parametrize("sensor,subtitle,size,path,expected", [
        ("有码", "中字", 50, "/other", True),            # same-family 中字 landed
        ("无码破解", "中字", 500, "/other", False),       # other family
        ("有码", "无字", 200, "/other", True),            # bigger same-state copy
        ("有码", "无字", 80, "/other", False),            # smaller copy
        ("有码", "中字", 500, "/2026/A/ABC-123 [有码-无字]", False),  # the folder itself
    ])
    def test_inventory_copy_releases_it(self, repo, sensor, subtitle, size, path, expected):
        entry = SimpleNamespace(sensor_category=sensor, subtitle_category=subtitle,
                                folder_size=size, folder_path=path)
        got = service._replacement_accepted(_held_row(), lambda: repo, lambda: {"ABC-123": [entry]})
        assert got is expected


def test_inventory_copy_pending_deletion_does_not_release(repo):
    """Two folders must never license each other's deletion (Codex P1 on #335)."""
    bigger = SimpleNamespace(sensor_category="有码", subtitle_category="中字",
                             folder_size=500, folder_path="/doomed")
    inv = lambda: {"ABC-123": [bigger]}
    assert service._replacement_accepted(_held_row(), lambda: repo, inv)
    assert not service._replacement_accepted(
        _held_row(), lambda: repo, inv, excluded_paths=frozenset({"/doomed"}))


@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_executor_ignores_inventory_copies_that_are_themselves_pending(mock_run, _export, _dn, tmp_path, monkeypatch, repo):
    import csv
    from javdb.spider.services.dedup_types import DedupRecord

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    mock_run.return_value = MagicMock(returncode=0)
    held, other = '/2026/A/ABC-123 [有码-无字]', '/2026/A/ABC-123 [有码-中字]'
    inv = {"ABC-123": [SimpleNamespace(sensor_category="有码", subtitle_category="中字",
                                       folder_size=500, folder_path=other)]}
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory", lambda _p: inv)
    path = str(tmp_path / 'dedup.csv')
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(DedupRecord._fields))
        w.writeheader()
        w.writerow(DedupRecord('ABC-123', '有码', '无字', held, 100, 'no_subtitle', 'r',
                               '2026-11-20 12:00:00', 'False', '')._asdict())
        # the would-be evidence is itself queued for deletion (inventory dedup)
        w.writerow(DedupRecord('ABC-123', '有码', '中字', other, 500, '', 'dup',
                               '2026-11-20 12:00:00', 'False', '')._asdict())
    service.run_execute_from_csv(path, dry_run=False, from_file_only=True)
    purged = " ".join(" ".join(c.args[0]) for c in mock_run.call_args_list)
    assert held.lstrip("/") not in purged
