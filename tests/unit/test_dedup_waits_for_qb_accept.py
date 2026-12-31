"""Dedup purge waits for the replacement torrent to complete (BFR-051).

A merely queued replacement does not count: it can stall with no seeders and
never arrive, and the purge would then leave the library with no copy.
"""
import contextlib
from types import SimpleNamespace
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from javdb.ops.reconcile.models import AcquisitionOutcomeRecord  # noqa: F401  (import order: avoids a package cycle)
from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo
from javdb.integrations.rclone.manager import service

pytestmark = pytest.mark.usefixtures("rclone_root_present")


@pytest.fixture
def repo(acquisition_outcome_conn):
    return AcquisitionOutcomeRepo(acquisition_outcome_conn)


# Defaults to 'completed': only a finished replacement licenses a purge.
def _queue(repo, code, category, queued_at, state="completed", qb_hash="h1"):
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


class TestHasCompletedSince:
    def test_same_second_counts(self, repo):
        _queue(repo, "abc-123", "subtitle", "2026-11-20T12:00:00.250000Z")
        assert repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    # 'in_library' alone is not proof: the landing pass promotes a merely
    # queued row on a video_code match against the old folder itself.
    @pytest.mark.parametrize("state,expected", [
        ("queued", False), ("downloading", False), ("stalled", False),
        ("completed", True), ("in_library", False),
    ])
    def test_only_finished_states_count(self, repo, state, expected):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state=state)
        assert repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00") is expected

    def test_in_library_with_completed_at_counts(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state="in_library")
        repo._conn.execute(
            "UPDATE AcquisitionOutcome SET completed_at = '2026-11-20T14:00:00Z'")
        assert repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    def test_earlier_acquisition_does_not_count(self, repo):
        # e.g. the 无字 torrent that produced the folder being replaced
        _queue(repo, "ABC-123", "no_subtitle", "2026-11-19T12:00:00Z")
        assert not repo.has_completed_since("ABC-123", "no_subtitle", "2026-11-20T12:00:00")

    # BFR-052: a PikPak-only copy is not in the library, whatever completed_at says.
    def test_offloaded_does_not_count(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state="offloaded")
        repo._conn.execute(
            "UPDATE AcquisitionOutcome SET completed_at = '2026-11-20T14:00:00Z'")
        assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    # BFR-052: D1 was down when the bridge dropped the qB copy, so neither the
    # 'offloaded' mark nor the revoke landed and the row still reads completed.
    # The bridge's PikpakHistory row (latest per hash) withholds the purge;
    # a 'failed' row means the torrent was resumed in qB, so it still counts —
    # but not once the hash reached 'success' (its qB copy was deleted, so the
    # completion may be the stale pre-offload one).
    @pytest.mark.parametrize("statuses,expected", [
        ([], True),
        (["submitted"], False),
        (["submitted", "success"], False),
        (["submitted", "failed"], True),
        (["submitted", "failed", "submitted"], False),
        (["submitted", "success", "submitted", "failed"], False),
    ])
    def test_pikpak_takeover_withholds_stale_completion(self, repo, statuses, expected):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z")
        repo._conn.execute(
            "UPDATE AcquisitionOutcome SET completed_at = '2026-11-20T14:00:00Z'")
        for status in statuses:
            repo._conn.execute(
                "INSERT INTO PikpakHistory (TorrentHash, TransferStatus) VALUES ('h1', ?)",
                [status])
        assert repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00") is expected

    # The PikpakHistory lookup must seek by hash, not scan the table per row
    # (D1 bills rows read), on the D1 schema and on a fresh SQLite mirror.
    @pytest.mark.parametrize("schema", ["d1", "sqlite_mirror"])
    def test_pikpak_lookup_uses_hash_index(self, repo, schema):
        import sqlite3
        from pathlib import Path
        from javdb.storage.db._db_migrations import _OPERATIONS_DDL

        if schema == "d1":
            conn = repo._conn
            conn.executescript((Path(__file__).resolve().parents[2] / "javdb" / "migrations" / "d1"
                                / "2026_11_22_add_pikpak_history_hash_index.sql").read_text())
        else:
            conn = sqlite3.connect(":memory:")
            conn.executescript(_OPERATIONS_DDL)
        seen = []
        spy = SimpleNamespace(execute=lambda sql, params: seen.append((sql, params)) or conn.execute(sql, params))
        AcquisitionOutcomeRepo(spy).has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")
        plan = " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + seen[0][0], seen[0][1]))
        assert "idx_pikpak_history_hash" in plan and "SCAN p" not in plan and "SCAN s" not in plan

    def test_failed_does_not_count(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state="failed")
        assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    # A re-queued hash keeps its old completed_at (upsert COALESCE): that
    # belongs to a previous download and must not license a purge.
    @pytest.mark.parametrize("state", ["queued", "failed"])
    def test_stale_completed_at_from_earlier_download_does_not_count(self, repo, state):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T13:00:00Z", state=state)
        repo._conn.execute(
            "UPDATE AcquisitionOutcome SET completed_at = '2026-11-10T09:00:00Z'")
        assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    # Completed after the detect time but before this re-queue: still the old download.
    def test_completed_at_before_requeue_does_not_count(self, repo):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:02:00Z", state="queued")
        repo._conn.execute(
            "UPDATE AcquisitionOutcome SET completed_at = '2026-11-20T12:01:00Z'")
        assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")

    def test_other_category_does_not_count(self, repo):
        _queue(repo, "ABC-123", "hacked_subtitle", "2026-11-20T13:00:00Z")
        assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-20T12:00:00")


def _inv_row(path="/2026/A/ABC-123/有码-无字"):
    return {**_row(""), "ExistingSensor": "有码", "ExistingSubtitle": "无字",
            "ExistingGdrivePath": path}


def _entry(path, size, sensor="有码", subtitle="中字"):
    return SimpleNamespace(sensor_category=sensor, subtitle_category=subtitle,
                           folder_size=size, folder_path=path)


def _scan_inventory(monkeypatch, inv):
    """Stub the RcloneInventory read (the scan snapshot the keeper guard uses)."""
    for name in ("_legacy_load_rclone_inventory", "_csv_load_rclone_inventory"):
        monkeypatch.setattr(f"javdb.spider.services.dedup_store.{name}", lambda _p: inv)


class TestReplacementAccepted:
    # An inventory record used to pass unconditionally; it now needs a live,
    # non-empty same-family keeper (an empty 中字 dir must not license
    # deleting the only real copy).
    def test_inventory_record_purged_with_live_keeper(self, repo):
        inv = lambda: {"ABC-123": [_entry("/2026/A/ABC-123/有码-中字", 500)]}
        assert service._replacement_accepted(_inv_row(), lambda: repo, inv)

    @pytest.mark.parametrize("entries,excluded", [
        ([], frozenset()),                                          # keeper gone
        ([_entry("/k", 0)], frozenset()),                           # empty keeper
        ([_entry("/k", 500)], frozenset({"/k"})),                   # keeper itself doomed
        ([_entry("/k", 500, sensor="无码破解")], frozenset()),       # other family
        ([_entry("/2026/A/ABC-123/有码-无字", 500)], frozenset()),   # the folder itself
    ])
    def test_inventory_record_held_without_live_keeper(self, repo, entries, excluded):
        inv = lambda: {"ABC-123": entries}
        assert not service._replacement_accepted(_inv_row(), lambda: repo, inv, excluded)

    @pytest.mark.parametrize("new_cat,acq_cat", [
        ("中字", "subtitle"),
        ("中字-破解", "hacked_subtitle"),
        ("no_subtitle", "no_subtitle"),
    ])
    def test_held_until_completed_after_detection(self, repo, new_cat, acq_cat):
        assert not service._replacement_accepted(_row(new_cat), lambda: repo)
        _queue(repo, "ABC-123", acq_cat, "2026-11-20T12:05:00Z")
        assert service._replacement_accepted(_row(new_cat), lambda: repo)

    @pytest.mark.parametrize("state", ["queued", "downloading", "stalled"])
    def test_unfinished_replacement_is_held(self, repo, state):
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z", state=state)
        assert not service._replacement_accepted(_row("中字"), lambda: repo)

    def test_landing_pass_promotion_does_not_release(self, repo):
        # ReconcileLibrary's landing pass sees the OLD folder (same video_code)
        # in the gdrive ledger and promotes the queued replacement to in_library.
        from javdb.ops.reconcile.service import _derive_in_library
        _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z", state="queued")
        ledger = SimpleNamespace(list_present_video_codes=lambda _sources, **_kw: ["ABC-123"])
        assert _derive_in_library(ledger, repo, "2026-11-20T13:00:00Z") == 1
        assert repo.get("h1").state == "in_library"
        assert not service._replacement_accepted(_row("中字"), lambda: repo)

        # qB cleanup later reports the torrent completed: now it may go.
        repo.mark_state("h1", "completed", completed_at="2026-11-21T00:00:00Z")
        assert service._replacement_accepted(_row("中字"), lambda: repo)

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
    _scan_inventory(monkeypatch, {"ABC-123": [_entry("/keeper", 500)]})
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
    rows = [_row("中字"), _row("中字", code="XYZ-999"), _inv_row()]
    assert service._filter_accepted_replacements(rows) == [rows[0], rows[2]]

    @contextlib.contextmanager
    def broken_open():
        raise RuntimeError("db down")
        yield

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", broken_open)
    assert service._filter_accepted_replacements([_row("中字"), _inv_row()]) == [_inv_row()]


# An older ordinary upgrade left the folder pending, then an LTX torrent was
# queued for the same movie. AI-generated footage never releases the purge,
# neither by completing nor through the larger copy it lands on GDrive. Nothing
# is in history here: the pick may be uncommitted or rolled back.
@pytest.mark.parametrize("names,released", [
    (["ABC-123-UC"], True),
    (["ABC-123-LTX-C"], False),
    (["ABC-123-%4C%54%58-C"], False),
    (["ABC-123-LTX-C", "ABC-123-UC"], True),  # the ordinary one still counts
])
@pytest.mark.parametrize("landed", [False, True])
def test_ltx_replacement_never_releases_a_purge(monkeypatch, repo, names, released, landed):
    from javdb.ops.reconcile.service import record_queued

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory", lambda _p: {
        "ABC-123": [_entry("/new", 900, sensor="无码破解")] if landed else []})
    for i, name in enumerate(names):
        qb_hash = str(i) * 40
        record_queued({"magnet": f"magnet:?xt=urn:btih:{qb_hash}&dn={name}", "href": "/v/a",
                       "video_code": "ABC-123", "type": "hacked_subtitle"}, "S1", repo=repo)
        repo.mark_state(qb_hash, "completed", completed_at="2099-01-01T00:00:00Z")
    row = {**_row("hacked_subtitle"), "ExistingSensor": "无码破解", "ExistingSubtitle": "中字",
           "ExistingGdrivePath": "/old", "ExistingFolderSize": 500}
    assert service._filter_accepted_replacements([row]) == ([row] if released else [])


# BFR-052: the uploader handed off a 'queued' write that resets an older
# completion. The dedup executor runs before the commit, so it retries the
# hand-off first, and trusts no completion while one is still pending.
@pytest.mark.parametrize("retry_lands", [True, False])
def test_pending_queued_handoff_holds_completion_releases(monkeypatch, repo, tmp_path, retry_lands):
    import contextlib
    from javdb.storage.sessions import queued_retry

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")  # a real completion
    queued_retry.record_failed_queued("S1", {
        "qb_hash": "h2", "video_code": "XYZ-1", "category": "subtitle", "state": "queued",
        "queued_at": "2026-11-21T00:00:00Z", "last_seen_at": "2026-11-21T00:00:00Z"})
    if not retry_lands:
        def _boom(sid):
            raise RuntimeError("D1 down")
        monkeypatch.setattr(queued_retry, "_retry_locked", _boom)

    released = service._filter_accepted_replacements([_row("中字")])

    assert released == ([_row("中字")] if retry_lands else [])
    assert os.path.exists(queued_retry.retry_file_path("S1")) is not retry_lands


# The unwritten hand-off may be the LTX torrent that landed as the larger copy,
# so a landed copy releases only 有码 folders until it is written.
@pytest.mark.parametrize("sensor,category,released", [
    ("无码破解", "hacked_subtitle", False), ("有码", "subtitle", True),
])
def test_pending_ltx_handoff_holds_landed_release(monkeypatch, repo, tmp_path, sensor, category, released):
    from javdb.storage.sessions import queued_retry

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory", lambda _p: {
        "ABC-123": [_entry("/new", 900, sensor=sensor)]})
    queued_retry.record_failed_queued("S1", {
        "qb_hash": "h2", "video_code": "ABC-123", "category": "hacked_subtitle_ltx", "state": "queued",
        "queued_at": "2026-11-21T00:00:00Z", "last_seen_at": "2026-11-21T00:00:00Z"})

    def _boom(sid):
        raise RuntimeError("D1 down")
    monkeypatch.setattr(queued_retry, "_retry_locked", _boom)
    row = {**_row(category), "ExistingSensor": sensor, "ExistingSubtitle": "中字",
           "ExistingGdrivePath": "/old", "ExistingFolderSize": 500}
    assert service._filter_accepted_replacements([row]) == ([row] if released else [])


def test_dry_run_holds_on_a_pending_handoff_without_replaying_it(monkeypatch, repo, tmp_path):
    import contextlib
    from javdb.storage.sessions import queued_retry

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z")
    queued_retry.record_failed_queued("S1", {
        "qb_hash": "h1", "video_code": "ABC-123", "category": "subtitle", "state": "queued",
        "queued_at": "2026-11-21T00:00:00Z", "last_seen_at": "2026-11-21T00:00:00Z"})

    assert service._filter_accepted_replacements([_row("中字")], dry_run=True) == []
    assert repo.get("h1").state == "completed"  # nothing replayed
    assert os.path.exists(queued_retry.retry_file_path("S1"))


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

    # Queued in qB but not finished (e.g. no seeders): still held, still pending.
    _queue(repo, "ABC-123", "subtitle", "2026-11-20T12:05:00Z", state="queued")
    assert service.run_execute_from_csv(path, dry_run=False) == 0
    mock_run.assert_not_called()
    assert load_dedup_csv(path)[0]['is_deleted'] == 'False'

    # A later run re-evaluates the held row once the replacement completed.
    repo._conn.execute("UPDATE AcquisitionOutcome SET state = 'completed' WHERE qb_hash = 'h1'")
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
    _scan_inventory(monkeypatch, inv)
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


# The keeper is judged by the fresh RcloneInventory scan, not the Ledger: the
# Ledger lags until the hourly reconcile, so a keeper emptied since then still
# shows size 500 there (first case) while the scan the report used says 0.
@pytest.mark.parametrize("ledger_size,scan_size,purged", [(500, 0, False), (0, 500, True)])
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_executor_purges_inventory_record_only_with_nonempty_keeper(
        mock_run, _export, _dn, tmp_path, monkeypatch, ledger_size, scan_size, purged):
    """Inventory dedup kept an empty 中字 dir: its real 无字 loser must survive."""
    from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
    from javdb.spider.services.dedup_types import DedupRecord

    mock_run.return_value = MagicMock(returncode=0)
    loser, keeper = '2026/A/ABC-123/有码-无字', '2026/A/ABC-123/有码-中字'
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory",
                        lambda _p: {"ABC-123": [_entry(keeper, ledger_size), _entry(loser, 4000, subtitle="无字")]})
    _scan_inventory(monkeypatch, {"ABC-123": [_entry(keeper, scan_size), _entry(loser, 4000, subtitle="无字")]})
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats", lambda _p: (scan_size, 1))
    path = str(tmp_path / 'dedup.csv')
    append_dedup_record(path, DedupRecord(
        'ABC-123', '有码', '无字', loser, 4000, '', 'Rule2', '2026-11-20 12:00:00', 'False', ''))

    assert service.run_execute_from_csv(path, dry_run=False) == 0
    assert mock_run.called is purged
    assert load_dedup_csv(path)[0]['is_deleted'] == str(purged)


# The scan can be stale: a keeper deleted (or emptied) on the remote since then
# must not license purging what may now be the only copy.
@pytest.mark.parametrize("remote_stats", [None, (0, 0)])
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_executor_holds_inventory_record_when_keeper_gone_on_remote(
        mock_run, _export, _dn, tmp_path, monkeypatch, remote_stats):
    from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
    from javdb.spider.services.dedup_types import DedupRecord

    mock_run.return_value = MagicMock(returncode=0)
    loser, keeper = '2026/A/ABC-123/有码-无字', '2026/A/ABC-123/有码-中字'
    inv = {"ABC-123": [_entry(keeper, 500), _entry(loser, 4000, subtitle="无字")]}
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory", lambda _p: inv)
    _scan_inventory(monkeypatch, inv)
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats", lambda _p: remote_stats)
    path = str(tmp_path / 'dedup.csv')
    append_dedup_record(path, DedupRecord(
        'ABC-123', '有码', '无字', loser, 4000, '', 'Rule2', '2026-11-20 12:00:00', 'False', ''))

    assert service.run_execute_from_csv(path, dry_run=False) == 0
    assert not mock_run.called
    assert load_dedup_csv(path)[0]['is_deleted'] == 'False'


# A superseding 中字 copy only counts if it holds data: the scan registers bare dirs.
@pytest.mark.parametrize("size,expected", [(0, False), (700, True)])
def test_landed_zhongzi_copy_must_be_nonempty(size, expected):
    row = {**_row("subtitle"), "ExistingSensor": "有码", "ExistingSubtitle": "无字",
           "ExistingGdrivePath": "/2026/A/ABC-123/有码-无字", "ExistingFolderSize": "4000"}
    inv = {"ABC-123": [_entry("/2026/A/ABC-123/有码-中字", size)]}
    assert service._landed_replacement(row, inv) is expected


# A spider record released only by a superseding copy in the (cached) inventory
# must see that copy on the remote before its folder is purged.
@pytest.mark.parametrize("remote_stats,purged", [(None, False), ((0, 0), False), ((700, 3), True)])
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_landed_release_confirms_copy_on_remote(
        mock_run, _export, _dn, tmp_path, monkeypatch, repo, remote_stats, purged):
    from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
    from javdb.spider.services.dedup_types import DedupRecord

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    loser, landed = '2026/A/ABC-123/有码-无字', '2026/A/ABC-123/有码-中字'
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory",
                        lambda _p: {"ABC-123": [_entry(landed, 700)]})
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats", lambda _p: remote_stats)
    mock_run.return_value = MagicMock(returncode=0)
    path = str(tmp_path / 'dedup.csv')
    append_dedup_record(path, DedupRecord(
        'ABC-123', '有码', '无字', loser, 100, '中字', 'Subtitle upgrade',
        '2026-11-20 12:00:00', 'False', ''))

    assert service.run_execute_from_csv(path, dry_run=False) == 0
    assert mock_run.called is purged
    assert load_dedup_csv(path)[0]['is_deleted'] == str(purged)



# Any one superseding copy confirmed on the remote is enough: a vanished
# first candidate must not hide a valid second one.
def test_landed_release_needs_only_one_remote_copy(tmp_path, monkeypatch):
    stats = {"gdrive:2026/A/ABC-123/有码-中字": None, "gdrive:2026/A/ABC-123/有码-无字-big": (9000, 2)}
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats",
                        lambda p: next((v for k, v in stats.items() if p.endswith(k.split(":", 1)[1])), None))
    assert service._any_nonempty_on_remote(
        ["2026/A/ABC-123/有码-中字", "2026/A/ABC-123/有码-无字-big"], "gdrive", "")
    assert not service._any_nonempty_on_remote(["2026/A/ABC-123/有码-中字"], "gdrive", "")
    row = {**_row("subtitle"), "ExistingSensor": "有码", "ExistingSubtitle": "无字",
           "ExistingGdrivePath": "/x/有码-无字", "ExistingFolderSize": "4000"}
    out = []
    inv = {"ABC-123": [_entry("/a/有码-中字", 700), _entry("/b/有码-中字", 800)]}
    assert service._landed_replacement(row, inv, landed_out=out)
    assert out == ["/a/有码-中字", "/b/有码-中字"]


# Two records for one folder, each released by a superseding copy: each needs
# one of its own copies on the remote. The small record's larger 无字 copy is
# not a candidate for the large record, so it must not vouch for it.
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_landed_release_checks_each_record_own_copy(mock_run, _export, _dn, tmp_path, monkeypatch, repo):
    import csv
    from javdb.spider.services.dedup_types import DedupRecord

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    loser, zh, big = '2026/A/ABC-123/有码-无字', '2026/A/ABC-123/有码-中字', '2026/A/ABC-123/有码-无字-big'
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory",
                        lambda _p: {"ABC-123": [_entry(zh, 700), _entry(big, 2000, subtitle="无字")]})
    stats = {zh: None, big: (2000, 1)}
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats",
                        lambda p: next((v for k, v in stats.items() if p.endswith(k)), None))
    mock_run.return_value = MagicMock(returncode=0)
    path = str(tmp_path / 'dedup.csv')
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(DedupRecord._fields))
        writer.writeheader()
        for size in (3000, 100):
            writer.writerow(DedupRecord(
                'ABC-123', '有码', '无字', loser, size, '中字', 'Subtitle upgrade',
                '2026-11-20 12:00:00', 'False', '')._asdict())

    service.run_execute_from_csv(path, dry_run=False, from_file_only=True)
    mock_run.assert_not_called()

    stats[zh] = (700, 3)  # the large record's own copy is back: purge
    service.run_execute_from_csv(path, dry_run=False, from_file_only=True)
    mock_run.assert_called()
