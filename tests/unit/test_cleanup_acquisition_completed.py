import logging

import pytest

from javdb.integrations.pikpak.bridge import service as pikpak_service
from javdb.ops.reconcile import service as reconcile_service
from javdb.ops.reconcile.models import AcquisitionOutcomeRecord


@pytest.fixture
def repo(acquisition_outcome_repo):
    return acquisition_outcome_repo


def test_apply_cleanup_completed_promotes_hashes_and_orphan_minimal_insert(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))

    result = reconcile_service.apply_cleanup_completed(
        {"hashes": ["h1", "h2"]},
        repo=repo,
    )

    got_h1 = repo.get("h1")
    got_h2 = repo.get("h2")

    assert got_h1 is not None
    assert got_h1.state == "completed"
    assert got_h2 is not None
    assert got_h2.state == "completed"
    assert got_h2.href == ""
    assert result.marked_completed == 2
    # queued -> completed is a real transition, so it is dated.
    assert got_h1.state_changed_at is not None
    assert got_h1.state_changed_at == got_h1.completed_at


def test_cleanup_of_already_completed_row_keeps_original_transition_time(repo):
    """Regression: the hourly acquisition pass can mark a hash 'completed' before
    the daily PikPak cleanup hands the same hash to apply_cleanup_completed().
    That second call is not a transition, so it must not drag state_changed_at
    (and the completed trend point) from the real completion to the cleanup time.
    """
    repo.upsert(AcquisitionOutcomeRecord(
        qb_hash="h1",
        href="/v/1",
        state="completed",
        completed_at="2026-06-01T00:00:00Z",
        state_changed_at="2026-06-01T00:00:00Z",
    ))

    reconcile_service.apply_cleanup_completed({"hashes": ["h1"]}, repo=repo)

    got = repo.get("h1")
    assert got.state == "completed"
    assert got.state_changed_at == "2026-06-01T00:00:00Z"
    assert got.completed_at == "2026-06-01T00:00:00Z"


def test_cleanup_backfills_transition_time_when_missing(repo):
    """A row predating the column has state_changed_at=NULL; the no-transition
    branch still COALESCEs one in rather than leaving it null forever."""
    repo.upsert(AcquisitionOutcomeRecord(
        qb_hash="h1", href="/v/1", state="completed", state_changed_at=None,
    ))

    reconcile_service.apply_cleanup_completed({"hashes": ["h1"]}, repo=repo)

    assert repo.get("h1").state_changed_at is not None


class _FakeQBClient:
    def __init__(self, base_urls, username, password, use_proxy):
        self.base_urls = list(base_urls)
        self.username = username
        self.password = password
        self.use_proxy = use_proxy
        self.completed_requests = []
        self.delete_calls = []

    def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
        self.completed_requests.append((tuple(categories), torrent_filter))
        if torrent_filter != "completed":
            return []
        if list(categories) == list(pikpak_service.CATEGORIES):
            return [{"hash": "primary-hash", "name": "primary done"}]
        if list(categories) == [pikpak_service.TORRENT_CATEGORY_ADHOC, "顶级"]:
            return [{"hash": "adhoc-hash", "name": "adhoc done"}]
        return []

    def delete_torrents(self, hashes, delete_files=True):
        self.delete_calls.append((list(hashes), delete_files))
        return True


@pytest.mark.parametrize(
    "dry_run, expected_calls",
    [
        (False, [
            {"scanned": 1, "deleted": 1, "hashes": ["primary-hash"]},
            {"scanned": 1, "deleted": 1, "hashes": ["adhoc-hash"]},
        ]),
        (True, []),
    ],
)
def test_pikpak_bridge_only_pushes_cleanup_outcomes_when_not_dry_run(
    monkeypatch,
    dry_run,
    expected_calls,
):
    apply_calls = []

    monkeypatch.setattr(pikpak_service, "QBittorrentClient", _FakeQBClient)
    monkeypatch.setattr(pikpak_service, "initialize_proxy_helper", lambda *args, **kwargs: None)
    monkeypatch.setattr(pikpak_service, "should_proxy_module", lambda *args, **kwargs: False)
    monkeypatch.setattr(pikpak_service, "qb_base_url_candidates", lambda *args, **kwargs: ["http://qb.local"])
    monkeypatch.setattr(pikpak_service, "QB_URL_ADHOC", "http://adhoc.local")
    monkeypatch.setattr(pikpak_service, "QB_USERNAME_ADHOC", "adhoc-user")
    monkeypatch.setattr(pikpak_service, "QB_PASSWORD_ADHOC", "adhoc-pass")
    monkeypatch.setattr(pikpak_service, "_apply_cleanup_completed", lambda stats, repo=None: apply_calls.append(stats))

    result = pikpak_service._pikpak_bridge_impl(
        days=7,
        dry_run=dry_run,
        batch_mode=True,
        use_proxy=None,
        from_pipeline=False,
    )

    assert result["total_torrents"] == 0
    assert all(call.pop("observed_at") for call in apply_calls)
    assert apply_calls == expected_calls


@pytest.mark.parametrize(
    "adhoc_category, expected_scan",
    [("Ad Hoc", ("Ad Hoc", "顶级")), ("顶级", ("顶级",))],
)
def test_pikpak_bridge_still_scans_adhoc_when_cleanup_outcome_apply_fails(
    monkeypatch,
    caplog,
    adhoc_category,
    expected_scan,
):
    monkeypatch.setattr(pikpak_service, "TORRENT_CATEGORY_ADHOC", adhoc_category)
    scan_requests = []

    class RecordingQBClient:
        def __init__(self, base_urls, username, password, use_proxy):
            self.base_urls = list(base_urls)
            self.username = username
            self.password = password
            self.use_proxy = use_proxy

        def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
            scan_requests.append((tuple(categories), torrent_filter))
            return []

    def fake_cleanup(_qb, _categories, dry_run=False, qb_label=""):
        return {
            "scanned": 0,
            "deleted": 0,
            "hashes": [],
            "kind": "adhoc" if qb_label == "Adhoc QB" else "primary",
        }

    def fake_apply(stats, repo=None):
        if stats.get("kind") == "adhoc":
            raise RuntimeError("reconcile apply unavailable")

    monkeypatch.setattr(pikpak_service, "QBittorrentClient", RecordingQBClient)
    monkeypatch.setattr(pikpak_service, "initialize_proxy_helper", lambda *args, **kwargs: None)
    monkeypatch.setattr(pikpak_service, "should_proxy_module", lambda *args, **kwargs: False)
    monkeypatch.setattr(pikpak_service, "qb_base_url_candidates", lambda *args, **kwargs: ["http://qb.local"])
    monkeypatch.setattr(pikpak_service, "QB_URL_ADHOC", "http://adhoc.local")
    monkeypatch.setattr(pikpak_service, "QB_USERNAME_ADHOC", "adhoc-user")
    monkeypatch.setattr(pikpak_service, "QB_PASSWORD_ADHOC", "adhoc-pass")
    monkeypatch.setattr(pikpak_service, "remove_completed_torrents_keep_files", fake_cleanup)
    monkeypatch.setattr(pikpak_service, "_apply_cleanup_completed", fake_apply)

    with caplog.at_level(logging.WARNING):
        result = pikpak_service._pikpak_bridge_impl(
            days=7,
            dry_run=False,
            batch_mode=True,
            use_proxy=None,
            from_pipeline=False,
        )

    assert result["total_torrents"] == 0
    assert (expected_scan, "downloading") in scan_requests
    assert "Failed to apply adhoc cleanup outcomes" in caplog.text


def test_cleanup_receipt_does_not_complete_a_hash_requeued_after_the_scan(repo):
    """The removed qB entry is older than the re-queue, so its completion must
    not license a dedup purge for the download that is still running."""
    for qb_hash, queued_at in (("old", "2026-12-24T11:00:00Z"), ("requeued", "2026-12-24T13:00:00Z")):
        repo.upsert(AcquisitionOutcomeRecord(
            qb_hash=qb_hash, href="/v/1", state="queued", queued_at=queued_at,
        ))

    result = reconcile_service.apply_cleanup_completed(
        {"hashes": ["old", "requeued"], "observed_at": "2026-12-24T12:00:00Z"}, repo=repo,
    )

    assert repo.get("old").state == "completed"
    assert repo.get("requeued").state == "queued"
    assert repo.get("requeued").completed_at is None
    assert result.marked_completed == 1


@pytest.mark.parametrize("queued_at, observed_at, state", [
    ("2026-12-24T12:00:00Z", "2026-12-24T12:00:00.500000Z", "completed"),
    ("2026-12-24T12:00:00.500000Z", "2026-12-24T12:00:00Z", "queued"),
])
def test_cleanup_receipt_orders_whole_and_fractional_seconds(repo, queued_at, observed_at, state):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h", href="/v/1", state="queued", queued_at=queued_at))
    reconcile_service.apply_cleanup_completed({"hashes": ["h"], "observed_at": observed_at}, repo=repo)
    assert repo.get("h").state == state
