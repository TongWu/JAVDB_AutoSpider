"""The PikPak bridge must never delete a qB torrent (with files) until PikPak
reports the offline task COMPLETE.

Regression: the bridge used to treat ``offline_download`` returning as success
and immediately ``delete_torrents(..., delete_files=True)``. Bridge inputs are
mostly stalled swarms, so the PikPak task often failed later — after the qB
torrent and its partial data were already gone.
"""
import asyncio
import contextlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import javdb.integrations.pikpak.bridge.service as svc

HASH = "a" * 40
_REAL_LOAD_EXPIRED = svc.load_expired_pikpak_hashes  # the ``bridge`` fixture stubs it
TORRENT = {
    "hash": HASH,
    "name": "Stalled torrent",
    "category": "JavDB",
    "magnet_uri": "magnet:?xt=urn:btih:" + HASH,
    "added_on": (datetime.now() - timedelta(days=10)).timestamp(),
}


class FakePikPak:
    """Stand-in for ``pikpakapi.PikPakApi``."""

    submit_phase = "PHASE_TYPE_RUNNING"
    list_pages = [{"tasks": []}]
    instances_downloads = []

    def __init__(self, *args, **kwargs):
        pass

    async def login(self):
        pass

    async def refresh_access_token(self):
        pass

    async def path_to_id(self, path, create=False):
        return [{"id": "folder-id"}]

    async def offline_download(self, magnet, parent_id=None):
        FakePikPak.instances_downloads.append(magnet)
        return {"task": {"id": "task-1", "phase": self.submit_phase, "message": "boom"}}

    async def offline_list(self, size=10000, next_page_token=None, phase=None):
        assert svc.PIKPAK_PHASE_COMPLETE in phase and svc.PIKPAK_PHASE_ERROR in phase
        idx = int(next_page_token or 0)
        return self.list_pages[idx]


class FakeQB:
    def __init__(self, *args, **kwargs):
        self.deleted = []
        self.stopped = []
        self.started = []
        FakeQB.last = self

    def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
        return [dict(TORRENT)]

    def delete_torrents(self, hashes, delete_files=True):
        self.deleted.append((list(hashes), delete_files))

    def stop_torrents(self, hashes):
        self.stopped.append(list(hashes))

    def start_torrents(self, hashes):
        self.started.append(list(hashes))
        if getattr(FakeQB, "start_raises", False):
            raise RuntimeError("qB down")

    def get_torrents_by_hashes(self, hashes):
        FakeQB.looked_up = list(hashes)
        return [dict(TORRENT)] if TORRENT["hash"] in hashes else []


@pytest.fixture
def bridge(monkeypatch):
    history = []
    offloaded = []
    FakeQB.start_raises = False
    FakeQB.looked_up = None
    FakePikPak.instances_downloads = []
    FakePikPak.submit_phase = "PHASE_TYPE_RUNNING"
    FakePikPak.list_pages = [{"tasks": []}]
    monkeypatch.setattr(svc, "PikPakApi", FakePikPak)
    monkeypatch.setattr(svc, "QBittorrentClient", FakeQB)
    monkeypatch.setattr(svc, "QB_URL_ADHOC", "")
    monkeypatch.setattr(svc, "PIKPAK_REQUEST_DELAY", 0)
    monkeypatch.setattr(svc, "PIKPAK_FINISH_WAIT", 0, raising=False)
    monkeypatch.setattr(svc, "initialize_proxy_helper", lambda *a, **k: None)
    monkeypatch.setattr(svc, "should_proxy_module", lambda *a, **k: False)
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda *a, **k: ["http://qb"])
    monkeypatch.setattr(svc, "remove_completed_torrents_keep_files", lambda *a, **k: {})
    monkeypatch.setattr(svc, "_apply_cleanup_completed", lambda *a, **k: None)
    monkeypatch.setattr(svc, "_mark_offloaded", lambda h: offloaded.append(h) or True)
    monkeypatch.setattr(svc, "has_git_credentials", lambda *a, **k: False)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {})
    monkeypatch.setattr(svc, "load_expired_pikpak_hashes", lambda: set())
    monkeypatch.setattr(
        svc, "save_to_pikpak_history",
        lambda t, status, msg=None, session_id=None: history.append((t["hash"], status, msg)) or True,
    )

    def run(batch_mode=True):
        return svc._pikpak_bridge_impl(
            days=3, dry_run=False, batch_mode=batch_mode, use_proxy=None,
        )

    run.history = history
    run.offloaded = offloaded
    return run


@pytest.mark.parametrize("batch_mode", [True, False])
def test_unfinished_task_pauses_and_records_submitted(bridge, batch_mode):
    result = bridge(batch_mode)

    qb = FakeQB.last
    assert qb.deleted == []
    assert qb.stopped == [[HASH]]
    [(h, status, msg)] = bridge.history
    assert (h, status) == (HASH, svc.PIKPAK_STATUS_SUBMITTED)
    assert msg.startswith("task-1" + svc._SUBMITTED_AT_SEP)
    assert result["successful_count"] == 0
    assert result["failed_count"] == 0


@pytest.mark.parametrize("batch_mode", [True, False])
def test_error_phase_on_submit_keeps_qb_torrent(bridge, batch_mode):
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_ERROR

    result = bridge(batch_mode)

    qb = FakeQB.last
    assert qb.deleted == []
    assert qb.stopped == []
    assert [(h, s) for h, s, _ in bridge.history] == [(HASH, "failed")]
    assert result["failed_count"] == 1
    # A per-magnet rejection is not a systemic failure: exit 0.
    assert result["errors"] == []


@pytest.mark.parametrize("batch_mode", [True, False])
def test_instantly_complete_task_deletes_with_files(bridge, batch_mode, monkeypatch):
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE
    history_at_delete = []
    orig_delete = FakeQB.delete_torrents

    def delete(self, hashes, delete_files=True):
        history_at_delete.append([s for _, s, _ in bridge.history])
        orig_delete(self, hashes, delete_files)

    monkeypatch.setattr(FakeQB, "delete_torrents", delete)

    result = bridge(batch_mode)

    assert FakeQB.last.deleted == [([HASH], True)]
    # The task id is recorded before the qB copy is deleted with its files.
    assert history_at_delete == [[svc.PIKPAK_STATUS_SUBMITTED]]
    assert [(h, s) for h, s, _ in bridge.history] == [
        (HASH, svc.PIKPAK_STATUS_SUBMITTED), (HASH, "success"),
    ]
    assert bridge.history[0][2].startswith("task-1" + svc._SUBMITTED_AT_SEP)
    assert result["successful_count"] == 1
    assert result["errors"] == []


@pytest.mark.parametrize("batch_mode", [True, False])
def test_task_finished_within_the_run_is_finalized_at_once(bridge, batch_mode):
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    result = bridge(batch_mode)

    assert FakeQB.last.deleted == [([HASH], True)]
    assert [(h, s) for h, s, _ in bridge.history] == [
        (HASH, svc.PIKPAK_STATUS_SUBMITTED), (HASH, "success"),
    ]
    assert bridge.offloaded == [HASH]
    assert result["successful_count"] == 1
    assert result["errors"] == []


@pytest.mark.parametrize("phase", [svc.PIKPAK_PHASE_ERROR, "list unreadable"])
def test_unconfirmed_new_task_waits_for_the_next_run(bridge, monkeypatch, phase):
    if phase == svc.PIKPAK_PHASE_ERROR:
        FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": phase}]}]
    else:
        async def broken(*a):
            raise RuntimeError("PikPak down")
        monkeypatch.setattr(svc, "fetch_pikpak_task_phases", broken)

    result = bridge()

    qb = FakeQB.last
    assert (qb.deleted, qb.started, qb.stopped) == ([], [], [[HASH]])
    assert [s for _, s, _ in bridge.history] == [svc.PIKPAK_STATUS_SUBMITTED]
    assert result["errors"] == []


def test_submitted_then_complete_deletes_and_marks_success(bridge, monkeypatch):
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [
        {"tasks": [{"id": "other", "phase": "PHASE_TYPE_RUNNING"}], "next_page_token": "1"},
        {"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]},
    ]

    result = bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert bridge.history == [(HASH, "success", None)]
    assert FakePikPak.instances_downloads == []  # not re-submitted
    assert result["successful_count"] == 1


def test_submitted_then_error_resumes_and_marks_failed(bridge, monkeypatch):
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_ERROR}]}]

    result = bridge()

    qb = FakeQB.last
    assert qb.deleted == []
    assert qb.started == [[HASH]]
    assert [(h, s) for h, s, _ in bridge.history] == [(HASH, "failed")]
    assert FakePikPak.instances_downloads == []
    assert result["failed_count"] == 1


def test_submitted_still_running_is_left_alone(bridge, monkeypatch):
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": "PHASE_TYPE_RUNNING"}]}]

    result = bridge()

    qb = FakeQB.last
    # Re-paused (idempotent) in case the pause at submission failed.
    assert (qb.deleted, qb.started, qb.stopped) == ([], [], [[HASH]])
    assert bridge.history == []
    assert FakePikPak.instances_downloads == []
    assert result["errors"] == []


def test_process_batch_reports_error_phase_as_failure(monkeypatch):
    FakePikPak.instances_downloads = []
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_ERROR
    monkeypatch.setattr(svc, "PikPakApi", FakePikPak)

    success, failed = asyncio.run(
        svc.process_pikpak_batch([TORRENT["magnet_uri"]], "e", "p", delay_between_requests=0)
    )

    assert success == []
    assert [m for m, _ in failed] == [TORRENT["magnet_uri"]]


def test_load_submitted_uses_latest_row_per_hash(monkeypatch):
    rows = [
        {"Id": 3, "TorrentHash": "h2", "TransferStatus": "submitted",
         "ErrorMessage": "t2 submitted_at=2026-11-01 08:30:00"},
        {"Id": 4, "TorrentHash": "h3", "TransferStatus": "submitted", "ErrorMessage": "t3"},
        {"Id": 1, "TorrentHash": "h1", "TransferStatus": "submitted", "ErrorMessage": "t1"},
        {"Id": 2, "TorrentHash": "h1", "TransferStatus": "success", "ErrorMessage": ""},
    ]

    class FakeRepo:
        def load_pikpak_history(self):
            return rows

    import javdb.infra.config as config
    import javdb.storage.repos.operations_repo as ops_repo
    monkeypatch.setattr(config, "use_sqlite", lambda: True)
    monkeypatch.setattr(ops_repo, "OperationsRepo", FakeRepo)

    assert svc.load_submitted_pikpak_tasks() == {
        "h2": ("t2", datetime(2026, 11, 1, 8, 30)),
        "h3": ("t3", None),  # bare task id: no known submission time
    }


def test_load_submitted_reads_csv_history_in_csv_mode(monkeypatch, tmp_path):
    hist = tmp_path / "pikpak_history.csv"
    import csv as _csv
    with open(hist, "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.DictWriter(f, fieldnames=["torrent_hash", "transfer_status", "error_message"])
        w.writeheader()
        w.writerow({"torrent_hash": "h1", "transfer_status": "submitted",
                    "error_message": "t1 submitted_at=2026-11-01 08:30:00"})
        w.writerow({"torrent_hash": "h2", "transfer_status": "submitted", "error_message": "t2"})
        w.writerow({"torrent_hash": "h2", "transfer_status": "success", "error_message": ""})

    import javdb.infra.config as config
    monkeypatch.setattr(config, "use_sqlite", lambda: False)
    monkeypatch.setattr(svc, "PIKPAK_HISTORY_FILE", str(hist))

    assert svc.load_submitted_pikpak_tasks() == {"h1": ("t1", datetime(2026, 11, 1, 8, 30))}


_EXPIRED_MSG = "PikPak offline task t1 not complete after 7 days (phase=PHASE_TYPE_RUNNING)"


def test_load_expired_uses_latest_row_per_hash(monkeypatch):
    rows = [
        {"Id": 1, "TorrentHash": "h1", "TransferStatus": "submitted",
         "ErrorMessage": "t1 submitted_at=2026-11-01 08:30:00"},
        {"Id": 2, "TorrentHash": "h1", "TransferStatus": "failed", "ErrorMessage": _EXPIRED_MSG},
        {"Id": 3, "TorrentHash": "h2", "TransferStatus": "failed",
         "ErrorMessage": "PikPak offline task t2 failed"},
        {"Id": 5, "TorrentHash": "h3", "TransferStatus": "submitted", "ErrorMessage": "t3"},
        {"Id": 4, "TorrentHash": "h3", "TransferStatus": "failed", "ErrorMessage": _EXPIRED_MSG},
        # Task list unreadable at the deadline: not a confirmed expiry.
        {"Id": 6, "TorrentHash": "h4", "TransferStatus": "failed",
         "ErrorMessage": "PikPak offline task t4 not complete after 7 days (phase=unknown)"},
        # Task listed without a phase: not confirmed unfinished either.
        {"Id": 7, "TorrentHash": "h5", "TransferStatus": "failed",
         "ErrorMessage": "PikPak offline task t5 not complete after 7 days (phase=)"},
    ]

    class FakeRepo:
        def load_pikpak_history(self):
            return rows

    import javdb.infra.config as config
    import javdb.storage.repos.operations_repo as ops_repo
    monkeypatch.setattr(config, "use_sqlite", lambda: True)
    monkeypatch.setattr(ops_repo, "OperationsRepo", FakeRepo)

    assert svc.load_expired_pikpak_hashes() == {"h1"}


def test_load_expired_reads_csv_history_in_csv_mode(monkeypatch, tmp_path):
    hist = tmp_path / "pikpak_history.csv"
    import csv as _csv
    with open(hist, "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.DictWriter(f, fieldnames=["torrent_hash", "transfer_status", "error_message"])
        w.writeheader()
        w.writerow({"torrent_hash": "h1", "transfer_status": "failed", "error_message": _EXPIRED_MSG})
        w.writerow({"torrent_hash": "h2", "transfer_status": "failed", "error_message": _EXPIRED_MSG})
        w.writerow({"torrent_hash": "h2", "transfer_status": "submitted", "error_message": "t2"})

    import javdb.infra.config as config
    monkeypatch.setattr(config, "use_sqlite", lambda: False)
    monkeypatch.setattr(svc, "PIKPAK_HISTORY_FILE", str(hist))

    assert svc.load_expired_pikpak_hashes() == {"h1"}


def test_load_expired_reports_unreadable_history(monkeypatch):
    class BrokenRepo:
        def load_pikpak_history(self):
            raise RuntimeError("d1 down")

    import javdb.infra.config as config
    import javdb.storage.repos.operations_repo as ops_repo
    monkeypatch.setattr(config, "use_sqlite", lambda: True)
    monkeypatch.setattr(ops_repo, "OperationsRepo", BrokenRepo)

    assert svc.load_expired_pikpak_hashes() is None  # not "nothing is blocked"
    assert svc.load_submitted_pikpak_tasks() == {}


# Without the history the bridge cannot tell which torrents must not go to
# PikPak again, so it submits nothing new and reports the run as failed.
@pytest.mark.parametrize("batch_mode", [True, False])
def test_unreadable_history_submits_nothing(bridge, monkeypatch, batch_mode):
    monkeypatch.setattr(svc, "load_expired_pikpak_hashes", lambda: None)

    result = bridge(batch_mode)

    assert FakePikPak.instances_downloads == []
    qb = FakeQB.last
    assert (qb.deleted, qb.stopped, qb.started) == ([], [], [])
    assert bridge.history == []
    assert len(result["errors"]) == 1


# A file removed on PikPak would only fill the drive a second time, and PikPak
# cannot reach a timed-out torrent (ADR-068; CSV mode keeps resubmitting it).
@pytest.mark.parametrize("message, db_mode, skipped", [
    ("File deleted", True, True),
    ("Task connection timeout, unable to be added", True, True),
    ("Task connection timeout, unable to be added", False, False),
    (None, True, False),
])
def test_final_pikpak_failures_block_resubmission(bridge, monkeypatch, message, db_mode, skipped):
    monkeypatch.setattr("javdb.infra.config.use_sqlite", lambda: db_mode)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [
        {"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_ERROR, "message": message}]},
    ]

    bridge()

    # Handed back to qB and recorded, never deleted.
    qb = FakeQB.last
    assert (qb.deleted, qb.started) == ([], [[HASH]])
    [(_, status, error_msg)] = bridge.history
    assert status == "failed"

    # The next run reads that row back.
    monkeypatch.setattr(svc, "_latest_pikpak_history_rows", lambda: {
        HASH: {"TorrentHash": HASH, "TransferStatus": status, "ErrorMessage": error_msg},
    })
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {})
    monkeypatch.setattr(svc, "load_expired_pikpak_hashes", _REAL_LOAD_EXPIRED)

    bridge()

    assert FakePikPak.instances_downloads == ([] if skipped else [TORRENT["magnet_uri"]])


# ADR-068 D7: the dead torrent goes only once a later torrent is on PikPak.
@pytest.mark.parametrize("case, deleted", [
    ("partial data", [([HASH], True)]),
    ("no data", [([HASH], False)]),
    ("not replaced", []),
    ("added after the replacement", []),
    ("younger copy on this instance", []),
    ("finished itself", []),
    ("only finished or in library", []),
    ("dry run", []),
    ("finished after the scan", []),
    ("added again after the scan", []),
])
def test_replaced_dead_torrent_is_deleted(bridge, monkeypatch, case, deleted):
    copy = dict(TORRENT, progress=0.4, completed=1000)
    finished = {"ABC-001": (datetime.now() - timedelta(days=2)).isoformat() + "Z"}
    if case == "no data":
        copy["completed"] = 0
    elif case == "not replaced":
        finished = {}
    elif case == "added after the replacement":
        copy["added_on"] = datetime.now().timestamp()
    elif case == "younger copy on this instance":
        # The hash is dead because of an older copy on the other qB instance.
        copy["added_on"] = (datetime.now() - timedelta(days=7)).timestamp()
    elif case == "finished itself":
        copy["progress"] = 1
    elif case == "only finished or in library":
        finished = {"ABC-001": ""}
    repo = SimpleNamespace(list_dead_torrents=lambda: {HASH: "ABC-001"},
                           obtained_by_video_code=lambda codes: finished)
    monkeypatch.setattr(svc, "open_outcome_repo", lambda: contextlib.nullcontext(repo))
    monkeypatch.setattr("javdb.infra.config.use_sqlite", lambda: True)

    # qB is asked again right before the delete: the scan may be stale.
    current = dict(copy)
    if case == "finished after the scan":
        current["progress"] = 1
    elif case == "added again after the scan":
        current["added_on"] = datetime.now().timestamp()
    client = FakeQB()
    client.get_torrents_by_hashes = lambda hashes: [current]
    svc._delete_replaced_dead_torrents([(client, copy)], dry_run=case == "dry run")
    assert client.deleted == deleted


def test_bridge_cleans_up_before_it_submits(bridge, monkeypatch):
    seen = []
    monkeypatch.setattr(svc, "_delete_replaced_dead_torrents",
                        lambda copies, dry_run: seen.append((len(copies), dry_run)))
    bridge()
    assert seen == [(1, False)]


# A hash whose PikPak task expired is handed back to qB for good: re-submitting
# it would pause the torrent again and oscillate every ~8 days.
@pytest.mark.parametrize("batch_mode", [True, False])
def test_expired_hash_is_not_resubmitted(bridge, monkeypatch, batch_mode):
    monkeypatch.setattr(svc, "load_expired_pikpak_hashes", lambda: {HASH})

    result = bridge(batch_mode)

    assert FakePikPak.instances_downloads == []
    assert FakeQB.last.stopped == []
    assert bridge.history == []
    assert result["filtered_old"] == 0


def test_expired_filter_is_per_hash(bridge, monkeypatch):
    other = dict(TORRENT, hash="b" * 40, name="Other", magnet_uri="magnet:?xt=urn:btih:" + "b" * 40)
    monkeypatch.setattr(
        FakeQB, "get_torrents_multiple_categories",
        lambda self, categories, torrent_filter="downloading": [dict(TORRENT), dict(other)],
    )
    monkeypatch.setattr(svc, "load_expired_pikpak_hashes", lambda: {HASH})

    bridge()

    assert FakePikPak.instances_downloads == [other["magnet_uri"]]
    assert FakeQB.last.stopped == [[other["hash"]]]
    assert [h for h, _, _ in bridge.history] == [other["hash"]]


# A PikPak-only copy is not in the library: the bridge must not mark the
# AcquisitionOutcome completed, or dedup purges the old GDrive folder early.
# It marks it 'offloaded' instead, once the qB copy is gone.
@pytest.mark.parametrize("deferred", [False, True])
def test_complete_marks_acquisition_outcome_offloaded(bridge, monkeypatch, deferred):
    calls = []
    monkeypatch.setattr(svc, "_apply_cleanup_completed", lambda stats: calls.append(stats))
    if deferred:
        monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
        FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]
    else:
        FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    bridge()

    assert not any(HASH in (s or {}).get("hashes", []) for s in calls)
    assert FakeQB.last.deleted == [([HASH], True)]
    assert bridge.history[-1] == (HASH, "success", None)
    assert bridge.offloaded == [HASH]


# End to end: a PikPak COMPLETE leaves a pending dedup purge held; it is only
# released once the replacement lands in the rclone inventory (and the remote).
@pytest.mark.usefixtures("rclone_root_present")
@patch('javdb.integrations.rclone.manager.service.get_configured_drive_name', return_value='gdrive')
@patch('javdb.integrations.rclone.manager.service.export_dedup_history')
@patch('javdb.integrations.rclone.dedup.subprocess.run')
def test_pikpak_complete_does_not_release_dedup_purge(
        mock_run, _export, _dn, bridge, monkeypatch, tmp_path, acquisition_outcome_conn):
    from javdb.integrations.rclone.manager import service as rclone_svc
    from javdb.ops.reconcile.service import apply_cleanup_completed, mark_offloaded
    from javdb.spider.services.dedup_store import append_dedup_record, load_dedup_csv
    from javdb.spider.services.dedup_types import DedupRecord
    from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo

    repo = AcquisitionOutcomeRepo(acquisition_outcome_conn)

    @contextlib.contextmanager
    def fake_open():
        yield repo

    monkeypatch.setattr("javdb.ops.reconcile.persistence.open_outcome_repo", fake_open)
    monkeypatch.setattr(svc, "_apply_cleanup_completed", lambda stats: apply_cleanup_completed(stats, repo=repo))
    monkeypatch.setattr(svc, "_mark_offloaded", lambda h: mark_offloaded(h, repo=repo))
    inventory = {}
    monkeypatch.setattr("javdb.spider.services.dedup_store.load_rclone_inventory", lambda _p: inventory)
    stat_paths = []
    monkeypatch.setattr("javdb.integrations.rclone.dedup._get_folder_stats",
                        lambda p: stat_paths.append(p) or (700, 3))
    mock_run.return_value = MagicMock(returncode=0)

    # The 中字 replacement was queued in qB after the dedup record was detected.
    acquisition_outcome_conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, video_code, category, state, queued_at) "
        "VALUES (?, 'ABC-123', 'subtitle', 'queued', '2026-11-20T12:05:00Z')", [HASH])
    loser = '2026/A/ABC-123/有码-无字'
    path = str(tmp_path / 'dedup.csv')
    # Detected well before queued_at in any local time zone.
    append_dedup_record(path, DedupRecord(
        'ABC-123', '有码', '无字', loser, 100, '中字', 'Subtitle upgrade',
        '2026-11-19 00:00:00', 'False', ''))

    # PikPak finished the replacement; the bridge drops the qB copy.
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]
    bridge()
    assert FakeQB.last.deleted == [([HASH], True)]
    assert repo.get(HASH).state == "offloaded"

    assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-19T00:00:00")
    row = load_dedup_csv(path)[0]
    assert rclone_svc._filter_accepted_replacements([row]) == []
    assert rclone_svc.run_execute_from_csv(path, dry_run=False) == 0
    mock_run.assert_not_called()
    assert load_dedup_csv(path)[0]['is_deleted'] == 'False'

    # The replacement lands on GDrive (non-empty 中字 copy): released via the landed path.
    inventory["ABC-123"] = [SimpleNamespace(
        sensor_category="有码", subtitle_category="中字", folder_size=700,
        folder_path='2026/A/ABC-123/有码-中字')]
    assert rclone_svc.run_execute_from_csv(path, dry_run=False) == 0
    # The remote check targets the 中字 keeper; the purge targets only the loser.
    assert stat_paths and all(p.endswith('有码-中字') for p in stat_paths)
    purged = [' '.join(map(str, c.args[0])) for c in mock_run.call_args_list]
    assert purged and all(loser in cmd and '有码-中字' not in cmd for cmd in purged)
    assert load_dedup_csv(path)[0]['is_deleted'] == 'True'


def test_submitted_running_past_deadline_resumes_and_fails(bridge, monkeypatch):
    old = datetime.now() - svc.PIKPAK_SUBMITTED_DEADLINE - timedelta(hours=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", old)})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": "PHASE_TYPE_RUNNING"}]}]

    result = bridge()

    qb = FakeQB.last
    assert qb.deleted == []
    assert qb.started == [[HASH]]
    assert [(h, s) for h, s, _ in bridge.history] == [(HASH, "failed")]
    assert "not complete after 7 days" in bridge.history[0][2]
    assert result["failed_count"] == 1


def test_submitted_past_deadline_when_phase_query_fails(bridge, monkeypatch):
    old = datetime.now() - svc.PIKPAK_SUBMITTED_DEADLINE - timedelta(hours=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", old)})

    async def broken(*a, **k):
        raise RuntimeError("pikpak down")

    monkeypatch.setattr(svc, "fetch_pikpak_task_phases", broken)

    result = bridge()

    assert FakeQB.last.started == [[HASH]]
    assert [(h, s) for h, s, _ in bridge.history] == [(HASH, "failed")]
    # An unreadable PikPak task list is a systemic failure.
    assert any("task list unreadable" in e for e in result["errors"])


# The copy was added again, or qB stopped answering, while the bridge waited for
# the task it had just submitted: the next run decides.
@pytest.mark.parametrize("lookup", ["added again", "fails"])
def test_new_task_is_not_finalized_on_an_unconfirmed_copy(bridge, monkeypatch, lookup):
    def by_hash(self, hashes):
        if lookup == "fails":
            raise RuntimeError("qB down")
        return [dict(TORRENT, added_on=(datetime.now() + timedelta(seconds=1)).timestamp())]

    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", by_hash)
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    assert FakeQB.last.deleted == []
    assert [s for _, s, _ in bridge.history] == ["submitted"]


@pytest.mark.parametrize("batch_mode", [True, False])
def test_failed_resubmission_resumes_torrent(bridge, batch_mode):
    # Submitted-task lookup unavailable -> a torrent paused by an earlier run
    # is re-submitted; if that fails it must not stay paused.
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_ERROR

    bridge(batch_mode)

    qb = FakeQB.last
    assert qb.deleted == []
    assert qb.started == [[HASH]]
    assert [(h, s) for h, s, _ in bridge.history] == [(HASH, "failed")]


# A paused torrent may drop out of qB's 'downloading' filter: submitted tasks
# are looked up by hash so they still reach the completion check.
def test_submitted_torrent_missing_from_scan_is_polled_by_hash(bridge, monkeypatch):
    monkeypatch.setattr(FakeQB, "get_torrents_multiple_categories", lambda self, c, torrent_filter="downloading": [])
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    assert FakeQB.looked_up == [HASH]
    assert FakeQB.last.deleted == [([HASH], True)]


# A failed resume must not end the retry path with a terminal 'failed' row.
def test_failed_resume_keeps_submitted_row_for_retry(bridge, monkeypatch):
    FakeQB.start_raises = True
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_ERROR}]}]

    bridge()

    assert FakeQB.last.started == [[HASH]]
    assert bridge.history == []



# Both instances are asked for every submitted hash; if one lookup fails, no
# submitted task is finalized as 'failed' (a paused copy may be left there).
def test_submitted_lookup_failure_blocks_terminal_failed(bridge, monkeypatch):
    def boom(self, hashes):
        raise RuntimeError("qB lookup down")

    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", boom)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_ERROR}]}]

    bridge()

    assert FakeQB.last.started == [[HASH]]
    assert bridge.history == []


# Without a persisted 'submitted' row no later run could find the task, so
# the torrent is handed back to qB instead of staying paused.
@pytest.mark.parametrize("phase", ["PHASE_TYPE_RUNNING", svc.PIKPAK_PHASE_COMPLETE])
def test_unrecorded_submission_resumes_torrent(bridge, monkeypatch, phase):
    FakePikPak.submit_phase = phase
    monkeypatch.setattr(svc, "save_to_pikpak_history", lambda *a, **k: False)

    result = bridge()

    qb = FakeQB.last
    # Recorded first: a failed write leaves nothing paused and nothing deleted.
    assert qb.stopped == [] and qb.started == [[HASH]]
    assert qb.deleted == []
    assert result["failed_count"] == 1
    assert result["errors"]



# PikPak finished but a qB delete failed: no terminal row, so the next run
# finds the 'submitted' task again and retries the delete.
def test_qb_delete_failure_keeps_task_submitted(bridge, monkeypatch):
    def boom(self, hashes, delete_files=True):
        raise RuntimeError("qB delete down")

    monkeypatch.setattr(FakeQB, "delete_torrents", boom)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    result = bridge()

    assert bridge.history == []
    assert result["delete_failed_count"] == 1
    assert bridge.offloaded == []



# A completed task whose qB lookup was incomplete stays 'submitted': an
# instance that could not be checked may still hold a paused copy.
def test_complete_with_failed_lookup_stays_submitted(bridge, monkeypatch):
    def boom(self, hashes):
        raise RuntimeError("qB lookup down")

    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", boom)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    assert FakeQB.last.deleted == [([HASH], True)]  # the known copy is cleaned
    assert bridge.history == []  # no terminal 'success' yet



# A configured adhoc qB that failed to connect may hold a paused copy too.
def test_complete_with_unreachable_adhoc_stays_submitted(bridge, monkeypatch):
    class AdhocDown(FakeQB):
        def __init__(self, candidates, *a, **k):
            if candidates == ["http://adhoc"]:
                raise RuntimeError("adhoc login failed")
            super().__init__(candidates, *a, **k)

    monkeypatch.setattr(svc, "QBittorrentClient", AdhocDown)
    monkeypatch.setattr(svc, "QB_URL_ADHOC", "http://adhoc")
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda url=None, **k: ["http://adhoc"] if url else ["http://qb"])
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", datetime.now())})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    assert bridge.history == []  # no terminal 'success' while adhoc is unchecked


# A CSV history write that raises is a failed write (False), so the caller
# resumes the torrent instead of the exception aborting the whole batch.
def test_csv_history_write_failure_returns_false(monkeypatch, tmp_path):
    import javdb.infra.config as config
    monkeypatch.setattr(config, "use_sqlite", lambda: False)
    monkeypatch.setattr(config, "use_csv", lambda: True)
    monkeypatch.setattr(svc, "PIKPAK_HISTORY_FILE", str(tmp_path))  # a directory: open() fails

    assert svc.save_to_pikpak_history(dict(TORRENT), svc.PIKPAK_STATUS_SUBMITTED, "t1") is False


# Batch: B's 'submitted' row cannot be written. B is resumed; A keeps its
# 'submitted' row and stays paused for the next run.
def test_batch_unrecorded_submission_resumes_only_that_torrent(bridge, monkeypatch):
    other = {**TORRENT, "hash": "b" * 40, "name": "Other", "magnet_uri": "magnet:?xt=urn:btih:" + "b" * 40}
    monkeypatch.setattr(FakeQB, "get_torrents_multiple_categories",
                        lambda self, c, torrent_filter="downloading": [dict(TORRENT), dict(other)])
    history = bridge.history
    monkeypatch.setattr(
        svc, "save_to_pikpak_history",
        lambda t, status, msg=None, session_id=None:
            t["hash"] != other["hash"] and (history.append((t["hash"], status, msg)) or True),
    )

    result = bridge(batch_mode=True)

    qb = FakeQB.last
    assert qb.started == [[other["hash"]]]
    assert [(h, s) for h, s, _ in history] == [(HASH, svc.PIKPAK_STATUS_SUBMITTED)]
    assert qb.deleted == []
    assert result["failed_count"] == 1


# A session rollback must not delete the 'submitted' row: it tracks a live
# PikPak task and a paused torrent no later qB scan would find again.
def test_submitted_row_is_not_session_tagged(bridge, monkeypatch):
    sessions = []
    monkeypatch.setattr(
        svc, "save_to_pikpak_history",
        lambda t, status, msg=None, session_id=None: sessions.append((status, session_id)) or True,
    )
    monkeypatch.setattr(svc, "save_pikpak_stats",
                        lambda *a, **k: type("Sink", (), {"saved": False, "error": None})())

    svc._pikpak_bridge_impl(days=3, dry_run=False, session_id="20261122T000000.000000Z-0001-0001")

    assert sessions == [(svc.PIKPAK_STATUS_SUBMITTED, None)]


# ── Exit code: systemic failures only (BFR-052 #14) ──────────────────────


@pytest.mark.parametrize("batch_mode", [True, False])
def test_pikpak_login_failure_exits_nonzero(bridge, monkeypatch, caplog, batch_mode):
    async def login_fails(self):
        raise RuntimeError("captcha required")

    monkeypatch.setattr(FakePikPak, "login", login_fails)

    with caplog.at_level("ERROR"):
        result = svc.run_bridge(svc.PikPakBridgeOptions(batch_mode=batch_mode))

    assert result.exit_code == 1
    assert FakeQB.last.started == [[HASH]]  # handed back to qB
    assert FakeQB.last.deleted == []
    assert "PikPak bridge failed: 1 error(s)" in caplog.text


def test_nothing_to_process_exits_zero(bridge, monkeypatch):
    monkeypatch.setattr(FakeQB, "get_torrents_multiple_categories",
                        lambda self, c, torrent_filter="downloading": [])

    assert svc.run_bridge(svc.PikPakBridgeOptions()).exit_code == 0


# PikPak finished and qB was cleaned, but the 'success' row could not be
# written: the transfer still counts, and the run fails loudly.
def test_success_history_write_failure_fails_run(bridge, monkeypatch):
    history = bridge.history
    monkeypatch.setattr(
        svc, "save_to_pikpak_history",
        lambda t, status, msg=None, session_id=None:
            status != "success" and (history.append((t["hash"], status, msg)) or True),
    )
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    result = bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert [s for _, s, _ in history] == [svc.PIKPAK_STATUS_SUBMITTED]
    assert result["successful_count"] == 1
    assert any("'success' write failed" in e for e in result["errors"])


# The qB copy is gone and the history row is terminal: when not even the
# completion credential could be revoked, an old completion of this hash would
# license a dedup purge, so the run must fail (a mark rejected by the pre-
# migration CHECK is absorbed by mark_offloaded's revoke fallback).
def test_offload_credential_revoke_failure_is_systemic(bridge, monkeypatch):
    monkeypatch.setattr(svc, "_mark_offloaded", lambda h: False)
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    result = bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert result["successful_count"] == 1
    assert any("completion revoke failed" in e for e in result["errors"])


# Pre-migration D1: the old CHECK rejects 'offloaded'. A hash reconcile already
# saw complete (then rechecked back into the downloading filter) must still lose
# its completion credential, without failing every transfer (BFR-052 #14).
def test_offload_pre_migration_revokes_old_completion(bridge, monkeypatch):
    import sqlite3

    from javdb.ops.reconcile.service import mark_offloaded
    from javdb.storage.repos.acquisition_outcome_repo import AcquisitionOutcomeRepo

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE AcquisitionOutcome (qb_hash TEXT PRIMARY KEY NOT NULL, "
        "href TEXT NOT NULL DEFAULT '', video_code TEXT, category TEXT, "
        "state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN "
        "('queued','downloading','completed','in_library','stalled','failed')), "
        "queued_at TEXT, completed_at TEXT, landed_at TEXT, last_seen_at TEXT, "
        "session_id TEXT, state_changed_at TEXT)"
    )
    conn.execute("CREATE TABLE PikpakHistory (Id INTEGER PRIMARY KEY, TorrentHash TEXT, "
                 "TransferStatus TEXT)")
    conn.execute(
        "INSERT INTO AcquisitionOutcome (qb_hash, video_code, category, state, queued_at, "
        "completed_at) VALUES (?, 'ABC-123', 'subtitle', 'completed', "
        "'2026-11-20T12:05:00Z', '2026-11-21T00:00:00Z')", [HASH])
    repo = AcquisitionOutcomeRepo(conn)
    monkeypatch.setattr(svc, "_mark_offloaded", lambda h: mark_offloaded(h, repo=repo))
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    result = bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert not repo.has_completed_since("ABC-123", "subtitle", "2026-11-19T00:00:00")
    assert result["errors"] == []


def test_run_bridge_crash_logs_failure_marker_and_exits_1(monkeypatch, caplog):
    """A crash escaping the bridge (primary qB login) must still emit the
    'PikPak bridge failed' marker the email keys on, and exit 1."""
    from javdb.integrations.pikpak.bridge.options import PikPakBridgeOptions

    def boom(*a, **k):
        raise Exception("Failed to login qBittorrent: 403")

    monkeypatch.setattr(svc, "initialize_proxy_helper", lambda *a, **k: None)
    monkeypatch.setattr(svc, "should_proxy_module", lambda *a, **k: False)
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda *a, **k: ["http://qb"])
    monkeypatch.setattr(svc, "QBittorrentClient", boom)

    with caplog.at_level("ERROR"):
        result = svc.run_bridge(PikPakBridgeOptions(days=3, dry_run=False))

    assert result.exit_code == 1
    assert any("PikPak bridge failed" in r.getMessage() for r in caplog.records)


# CSV-only storage has no AcquisitionOutcome table: a completed transfer must
# neither touch it nor be reported as a systemic failure.
def test_csv_only_mode_skips_offloaded_mark(bridge, monkeypatch):
    import javdb.infra.config as config
    monkeypatch.setattr(config, "use_sqlite", lambda: False)
    monkeypatch.setattr(svc, "_mark_offloaded", lambda h: pytest.fail("touched AcquisitionOutcome"))
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    result = bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert result["successful_count"] == 1
    assert not result["errors"]


# The run was interrupted between the qB delete and the 'success' row, then the
# same hash was added again: the old PikPak task must not delete the new copy.
@pytest.mark.parametrize("in_scan", [True, False])
def test_old_submission_does_not_own_a_re_added_torrent(bridge, monkeypatch, in_scan):
    re_added = dict(TORRENT, added_on=datetime.now().timestamp())
    monkeypatch.setattr(
        FakeQB, "get_torrents_multiple_categories",
        lambda self, c, torrent_filter="downloading": [dict(re_added)] if in_scan else [],
    )
    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", lambda self, hashes: [dict(re_added)])
    submitted_at = datetime.now() - timedelta(days=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", submitted_at)})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    qb = FakeQB.last
    assert (qb.deleted, qb.stopped, qb.started) == ([], [], [])
    assert bridge.history == []
    assert FakePikPak.instances_downloads == []  # younger than the --days cutoff


# The paused copy on one instance is still finalized; the newer copy that was
# added to the other instance after the submission is left alone.
def test_old_submission_finalizes_only_its_own_copy(bridge, monkeypatch):
    clients = {}

    class TwoQB(FakeQB):
        def __init__(self, candidates, *a, **k):
            super().__init__()
            clients[candidates[0]] = self
            self.torrent = dict(TORRENT)
            if candidates == ["http://adhoc"]:
                self.torrent["added_on"] = datetime.now().timestamp()

        def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
            return [dict(self.torrent)]

        def get_torrents_by_hashes(self, hashes):
            return [dict(self.torrent)]

    monkeypatch.setattr(svc, "QBittorrentClient", TwoQB)
    monkeypatch.setattr(svc, "QB_URL_ADHOC", "http://adhoc")
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda url=None, **k: [url or "http://qb"])
    submitted_at = datetime.now() - timedelta(days=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", submitted_at)})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    assert clients["http://qb"].deleted == [([HASH], True)]
    assert clients["http://adhoc"].deleted == []
    assert bridge.history == [(HASH, "success", None)]
    assert bridge.offloaded == []  # the outcome row now tracks the newer copy


# The unchecked instance may still hold the paused copy: neither drop the old
# task nor let it act on the newer copy.
def test_re_added_torrent_waits_while_another_instance_is_unchecked(bridge, monkeypatch):
    clients = {}

    class TwoQB(FakeQB):
        def __init__(self, candidates, *a, **k):
            super().__init__()
            clients[candidates[0]] = self
            self.adhoc = candidates == ["http://adhoc"]

        def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
            return [] if self.adhoc else [dict(TORRENT)]

        def get_torrents_by_hashes(self, hashes):
            if self.adhoc:
                raise RuntimeError("qB lookup down")
            return [dict(TORRENT)]

    monkeypatch.setattr(svc, "QBittorrentClient", TwoQB)
    monkeypatch.setattr(svc, "QB_URL_ADHOC", "http://adhoc")
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda url=None, **k: [url or "http://qb"])
    submitted_at = datetime.fromtimestamp(TORRENT["added_on"]) - timedelta(days=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", submitted_at)})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    qb = clients["http://qb"]
    assert (qb.deleted, qb.stopped, qb.started) == ([], [], [])
    assert FakePikPak.instances_downloads == []
    assert bridge.history == []


# Once the old task is dropped, the newer copy follows the ordinary path: its
# own finished transfer marks the outcome offloaded.
def test_re_added_torrent_is_offloaded_by_its_own_task(bridge, monkeypatch):
    submitted_at = datetime.fromtimestamp(TORRENT["added_on"]) - timedelta(days=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-0", submitted_at)})
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    bridge()

    assert FakeQB.last.deleted == [([HASH], True)]
    assert bridge.offloaded == [HASH]


# The paused copy was replaced between the category scan and the hash lookup.
# qB reports whole seconds, so an equal timestamp also counts as newer.
@pytest.mark.parametrize("added_after", [timedelta(0), timedelta(hours=1)])
def test_copy_replaced_after_the_scan_is_left_alone(bridge, monkeypatch, added_after):
    submitted_at = (datetime.now() - timedelta(days=1)).replace(microsecond=0)
    replaced = dict(TORRENT, added_on=(submitted_at + added_after).timestamp())
    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", lambda self, hashes: [dict(replaced)])
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-1", submitted_at)})
    FakePikPak.list_pages = [{"tasks": [{"id": "task-1", "phase": svc.PIKPAK_PHASE_COMPLETE}]}]

    bridge()

    qb = FakeQB.last
    assert (qb.deleted, qb.stopped, qb.started) == ([], [], [])
    assert FakePikPak.instances_downloads == []
    assert bridge.history == []


# A newer copy the category scan does not cover survives the transfer, so the
# outcome row stays with it.
def test_re_added_copy_outside_the_scan_keeps_its_outcome(bridge, monkeypatch):
    clients = {}

    class TwoQB(FakeQB):
        def __init__(self, candidates, *a, **k):
            super().__init__()
            clients[candidates[0]] = self
            self.adhoc = candidates == ["http://adhoc"]

        def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
            return [] if self.adhoc else [dict(TORRENT)]

        def get_torrents_by_hashes(self, hashes):
            return [dict(TORRENT)]

    monkeypatch.setattr(svc, "QBittorrentClient", TwoQB)
    monkeypatch.setattr(svc, "QB_URL_ADHOC", "http://adhoc")
    monkeypatch.setattr(svc, "qb_base_url_candidates", lambda url=None, **k: [url or "http://qb"])
    submitted_at = datetime.fromtimestamp(TORRENT["added_on"]) - timedelta(days=1)
    monkeypatch.setattr(svc, "load_submitted_pikpak_tasks", lambda: {HASH: ("task-0", submitted_at)})
    FakePikPak.submit_phase = svc.PIKPAK_PHASE_COMPLETE

    bridge()

    assert clients["http://qb"].deleted == [([HASH], True)]
    assert clients["http://adhoc"].deleted == []
    assert bridge.offloaded == []


# Regression: while the hash lookup failed (HTTP 414), completed tasks lost
# their qB copy but stayed 'submitted', and no later run looked at them again.
GONE = "b" * 40
GONE_AT = datetime(2026, 11, 24, 20, 30)
GONE_ROW = (GONE, "task-gone submitted_at=2026-11-24 20:30:00")


@pytest.fixture
def closed(bridge, monkeypatch):
    calls = []
    monkeypatch.setattr(
        svc, "_close_submitted_history",
        lambda submissions, session_id: calls.append(list(submissions)) or len(submissions),
    )
    monkeypatch.setattr(
        svc, "load_submitted_pikpak_tasks", lambda: {GONE: ("task-gone", GONE_AT)},
    )
    return calls


def _gone_task(phase):
    FakePikPak.list_pages = [{"tasks": [{"id": "task-gone", "phase": phase}]}]


def test_completed_task_without_a_qb_copy_is_closed(bridge, closed):
    _gone_task(svc.PIKPAK_PHASE_COMPLETE)

    result = bridge()

    assert closed == [[GONE_ROW]]
    assert FakeQB.last.deleted == []
    assert result["errors"] == []


def test_completed_task_is_closed_when_qb_has_nothing_to_process(bridge, closed, monkeypatch):
    monkeypatch.setattr(FakeQB, "get_torrents_multiple_categories", lambda self, c, torrent_filter="downloading": [])
    _gone_task(svc.PIKPAK_PHASE_COMPLETE)

    result = bridge()

    assert closed == [[GONE_ROW]]
    assert result["errors"] == []


@pytest.mark.parametrize("phase", ["PHASE_TYPE_RUNNING", svc.PIKPAK_PHASE_ERROR, None])
def test_unconfirmed_task_without_a_qb_copy_stays_submitted(bridge, closed, phase):
    if phase:
        _gone_task(phase)

    bridge()

    assert closed == []


def test_missing_qb_copy_is_not_trusted_after_a_failed_lookup(bridge, closed, monkeypatch):
    def boom(self, hashes):
        raise RuntimeError("qB lookup down")

    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", boom)
    _gone_task(svc.PIKPAK_PHASE_COMPLETE)

    bridge()

    assert closed == []


def test_task_with_a_newer_qb_copy_is_not_closed(bridge, closed, monkeypatch):
    newer = {**TORRENT, "hash": GONE, "added_on": (datetime.now() + timedelta(hours=1)).timestamp()}
    monkeypatch.setattr(FakeQB, "get_torrents_by_hashes", lambda self, hashes: [newer])
    _gone_task(svc.PIKPAK_PHASE_COMPLETE)

    bridge()

    assert closed == []


def test_failed_close_is_reported(bridge, closed, monkeypatch):
    def boom(submissions, session_id):
        raise RuntimeError("D1 down")

    monkeypatch.setattr(svc, "_close_submitted_history", boom)
    _gone_task(svc.PIKPAK_PHASE_COMPLETE)

    assert len(bridge()["errors"]) == 1
