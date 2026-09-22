import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from javdb.ops.reconcile.models import AcquisitionOutcomeRecord, ReconcileOptions
from javdb.ops.reconcile import service


def _old_iso(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def repo(acquisition_outcome_repo):
    return acquisition_outcome_repo


class _FakeQb:
    def __init__(self, torrents):
        self._t = torrents
        self.deleted = []

    def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
        return self._t

    def get_torrents(self, category, torrent_filter="downloading"):
        return self._t

    def delete_torrents(self, hashes, delete_files=True):
        self.deleted.extend(hashes)


class _CategoryQb:
    def __init__(self, by_category, fail_categories=()):
        self._by_category = by_category
        self._fail_categories = set(fail_categories)
        self.requests = []

    def get_torrents(self, category, torrent_filter="downloading"):
        self.requests.append((category, torrent_filter))
        if category in self._fail_categories:
            raise RuntimeError(f"{category} down")
        return self._by_category.get(category, [])


class _FailingQb:
    def get_torrents_multiple_categories(self, categories, torrent_filter="downloading"):
        raise RuntimeError("qb down")


class _InstanceQb:
    def __init__(self, torrents=(), error=None):
        self._torrents = list(torrents)
        self._error = error
        self.requests = []

    def get_torrents(self, category, torrent_filter="downloading"):
        self.requests.append((category, torrent_filter))
        if self._error:
            raise self._error
        return self._torrents


def _raising_qb_factory(message):
    def _build():
        raise RuntimeError(message)

    return _build


class _FlakyCleanupRepo:
    def __init__(self, repo):
        self._repo = repo

    def mark_state(
        self, qb_hash, state, *, completed_at=None, last_seen_at=None,
        state_changed_at=None,
    ):
        if qb_hash == "h1":
            raise RuntimeError("bad hash")
        return self._repo.mark_state(
            qb_hash,
            state,
            completed_at=completed_at,
            last_seen_at=last_seen_at,
            state_changed_at=state_changed_at,
        )

    def get(self, qb_hash):
        return self._repo.get(qb_hash)


class _FailingUpsertRepo:
    def __init__(self, repo):
        self._repo = repo

    def list_active(self):
        return self._repo.list_active()

    def upsert(self, record):
        raise RuntimeError("upsert failed")


def test_record_queued_writes_queued_row(repo):
    torrent = {"magnet": "magnet:?xt=urn:btih:" + "a" * 40, "href": "/v/1",
               "video_code": "ABC-123", "type": "subtitle"}
    service.record_queued(torrent, session_id="S1", repo=repo)
    got = repo.get("a" * 40)
    assert got.state == "queued"
    assert got.video_code == "ABC-123"
    assert got.category == "subtitle"
    assert got.session_id == "S1"


def test_record_queued_ignores_unparseable_magnet(repo):
    service.record_queued({"magnet": "not-a-magnet"}, session_id="S1", repo=repo)
    assert repo.list_active() == []


def test_record_queued_honours_monkeypatched_operations_db_path(tmp_path, monkeypatch):
    """Regression (BFR-016): with no injected repo, record_queued must resolve
    OPERATIONS_DB_PATH at call time so a monkeypatched path is honoured.

    Before the fix ``reconcile.persistence`` bound OPERATIONS_DB_PATH at import,
    so the queued row landed in the real operations DB and was invisible to the
    test path — this asserts it now lands in the patched temp DB. Note: no
    ``repo=`` is passed, so the write goes through ``open_outcome_repo`` ->
    ``get_db(OPERATIONS_DB_PATH)`` (the path that used to be import-bound).
    """
    from javdb.storage import db as _db
    from javdb.storage.db import get_db

    ops_db = tmp_path / "ops_runtime.db"
    _db.init_db(str(ops_db))  # full schema incl. AcquisitionOutcome
    monkeypatch.setattr(_db, "OPERATIONS_DB_PATH", str(ops_db))

    qb_hash = "a" * 40
    service.record_queued({"magnet": "magnet:?xt=urn:btih:" + qb_hash}, "sess-1")

    with get_db(str(ops_db)) as conn:
        rows = conn.execute(
            "SELECT qb_hash, state, session_id FROM AcquisitionOutcome"
        ).fetchall()
    assert [(r["qb_hash"], r["state"], r["session_id"]) for r in rows] == [
        (qb_hash, "queued", "sess-1")
    ]


def test_apply_cleanup_completed_marks_hashes(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))
    res = service.apply_cleanup_completed({"hashes": ["h1", "h2"]}, repo=repo)
    assert repo.get("h1").state == "completed"
    assert repo.get("h2").state == "completed"   # minimal-insert for orphan
    assert res.marked_completed == 2


def test_apply_cleanup_completed_keeps_processing_after_one_failure(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="h1", href="/v/1", state="queued"))
    wrapped = _FlakyCleanupRepo(repo)

    res = service.apply_cleanup_completed({"hashes": ["h1", "h2"]}, repo=wrapped)

    assert repo.get("h1").state == "queued"
    assert repo.get("h2").state == "completed"
    assert res.errors
    assert res.marked_completed == 1


def test_run_marks_downloading_from_observation(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="d1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(0)))
    qb = _FakeQb([{"hash": "d1", "progress": 0.5, "state": "downloading"}])
    res = service.run(ReconcileOptions(), repo=repo, qb_client=qb)
    assert repo.get("d1").state == "downloading"
    assert res.marked_downloading == 1


def test_run_refreshes_last_seen_when_observed_state_is_unchanged(repo):
    old_ts = _old_iso(10)
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="d1",
            href="/v/1",
            state="downloading",
            last_seen_at=old_ts,
        )
    )
    qb = _FakeQb([{"hash": "d1", "progress": 0.5, "state": "downloading"}])

    res = service.run(ReconcileOptions(), repo=repo, qb_client=qb)

    got = repo.get("d1")
    assert got.state == "downloading"
    assert got.last_seen_at != old_ts
    assert res.outcomes_updated == 1
    assert res.marked_downloading == 0


def test_run_marks_stalled_when_absent_and_old(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(10)))
    qb = _FakeQb([])  # no longer in qB, and not completed
    res = service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=qb)
    assert repo.get("s1").state == "stalled"
    assert res.marked_stalled == 1


def test_absent_transition_stamps_state_changed_at_today_not_last_seen_at(repo, monkeypatch):
    """Regression: the acquisition trend groups stalled/failed by the transition.

    last_seen_at stays at the last successful qB observation (10 days ago here),
    so a failure detected today used to be plotted 10 days in the past — and
    could fall out of a 7-day window entirely.
    """
    seen = _old_iso(10)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="queued",
                                         last_seen_at=seen))
    # Freeze the clock: reading "today" back after the write is flaky across a
    # UTC midnight that lands between the two calls.
    frozen = "2026-08-10T12:00:00Z"
    monkeypatch.setattr(service, "utc_now_iso", lambda: frozen)

    service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=_FakeQb([]))

    got = repo.get("s1")
    assert got.state == "stalled"
    assert got.last_seen_at == seen                       # untouched: still absent
    assert got.state_changed_at == frozen


def test_repeat_pass_does_not_walk_state_changed_at_forward(repo):
    """A still-absent 'stalled' row keeps its original transition date: the
    absent branch re-derives 'stalled' every pass, so stamping unconditionally
    would move the point one day forward per run."""
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(10)))
    service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=_FakeQb([]))
    first = repo.get("s1").state_changed_at

    service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=_FakeQb([]))

    assert repo.get("s1").state_changed_at == first


def test_stalled_row_restamps_when_it_crosses_into_failed(repo, monkeypatch):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="stalled",
                                         last_seen_at=_old_iso(20),
                                         state_changed_at=_old_iso(6)))
    frozen = "2026-08-10T12:00:00Z"
    monkeypatch.setattr(service, "utc_now_iso", lambda: frozen)

    service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=_FakeQb([]))

    got = repo.get("s1")
    assert got.state == "failed"
    assert got.state_changed_at == frozen


def test_observed_unchanged_state_keeps_state_changed_at(repo):
    """Refreshing last_seen_at for a torrent still visible in qB is not a
    transition, so the recorded transition date must survive the upsert."""
    stamped = _old_iso(3)
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="d1", href="/v/1", state="downloading",
                                         last_seen_at=_old_iso(3),
                                         state_changed_at=stamped))
    qb = _FakeQb([{"hash": "d1", "state": "downloading", "progress": 0.5}])

    service.run(ReconcileOptions(), repo=repo, qb_client=qb)

    assert repo.get("d1").state_changed_at == stamped


def test_run_handles_naive_last_seen_timestamp_when_absent_and_old(repo):
    old_ts = (datetime.now() - timedelta(days=10)).isoformat()
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="s1",
            href="/v/1",
            state="queued",
            last_seen_at=old_ts,
        )
    )
    qb = _FakeQb([])

    res = service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=qb)

    assert repo.get("s1").state == "stalled"
    assert res.errors == []
    assert res.marked_stalled == 1


def test_run_skips_absent_transitions_when_category_scan_is_partial(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(10)))
    qb = _CategoryQb({"Movies": []})

    res = service.run(
        ReconcileOptions(
            categories=("Movies",),
            stalled_after_days=7,
            infer_absent=False,
        ),
        repo=repo,
        qb_client=qb,
    )

    assert repo.get("s1").state == "queued"
    assert res.marked_stalled == 0
    assert res.errors == []


def test_run_skips_transitions_when_one_qb_category_fails(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="s1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(10)))
    qb = _CategoryQb({"Movies": []}, fail_categories={"One Off"})

    res = service.run(
        ReconcileOptions(
            categories=("Movies", "One Off"),
            stalled_after_days=7,
        ),
        repo=repo,
        qb_client=qb,
    )

    assert repo.get("s1").state == "queued"
    assert res.observed == 0
    assert res.marked_stalled == 0
    assert res.errors == ["One Off down"]


def test_run_marks_failed_when_long_overdue(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="f1", href="/v/1", state="downloading",
                                         last_seen_at=_old_iso(20)))
    qb = _FakeQb([])
    res = service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=qb)
    assert repo.get("f1").state == "failed"   # > 2x threshold
    assert res.marked_failed == 1


def test_run_reconciles_a_primary_only_instance_and_can_infer_absence(repo):
    """A complete primary-only deployment retains the historical absence path.

    Removing mapping-aware instance reads would make this fail: the primary
    snapshot would not be consumed and this row would remain queued.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="primary", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))

    result = service.run(
        ReconcileOptions(stalled_after_days=7),
        repo=repo,
        qb_client={"primary": _InstanceQb()},
    )

    assert result.errors == []
    assert result.observed == 0
    assert repo.get("primary").state == "failed"


def test_run_reconciles_an_adhoc_only_instance_before_absence_inference(repo):
    """A dedicated adhoc snapshot is an authoritative live observation.

    Omitting the adhoc instance would make this old row falsely transition to
    failed instead of refreshing its downloading state.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="adhoc", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))

    result = service.run(
        ReconcileOptions(stalled_after_days=7),
        repo=repo,
        qb_client={"adhoc": _InstanceQb([{
            "hash": "adhoc", "progress": 0.5, "state": "downloading",
        }])},
    )

    assert result.errors == []
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert repo.get("adhoc").state == "downloading"


def test_run_deduplicates_same_hash_seen_on_primary_and_adhoc(repo):
    """A completed observation wins when one hash is present on both instances.

    Replacing the merge with last-write-wins would make this outcome regress to
    downloading when the adhoc response is processed after the primary one.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="shared", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(1)))

    result = service.run(
        ReconcileOptions(),
        repo=repo,
        qb_client={
            "primary": _InstanceQb([{
                "hash": "shared", "progress": 1.0, "state": "uploading",
            }]),
            "adhoc": _InstanceQb([{
                "hash": "shared", "progress": 0.5, "state": "downloading",
            }]),
        },
    )

    assert result.errors == []
    assert result.observed == 1
    assert result.marked_completed == 1
    assert repo.get("shared").state == "completed"


def test_run_never_inferrs_absence_when_an_instance_read_fails(repo):
    """A partial snapshot can advance positive observations but not absence.

    Re-enabling the absent branch after any per-instance read error would make
    the unseen old row become failed even though adhoc coverage is unknown.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="unseen", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="seen", href="/v/2", state="queued",
                                         last_seen_at=_old_iso(20)))

    result = service.run(
        ReconcileOptions(stalled_after_days=7),
        repo=repo,
        qb_client={
            "primary": _InstanceQb([{
                "hash": "seen", "progress": 0.5, "state": "downloading",
            }]),
            "adhoc": _InstanceQb(error=RuntimeError("adhoc down")),
        },
    )

    assert result.errors == ["adhoc qB read failed: adhoc down"]
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert result.marked_failed == 0
    assert repo.get("seen").state == "downloading"
    assert repo.get("unseen").state == "queued"


def test_run_preserves_adhoc_observation_when_primary_construction_fails(repo, monkeypatch):
    """A failed primary login must not prevent a configured adhoc read.

    Eager factory construction would make this valid adhoc observation vanish
    and would escape run() instead of becoming a labelled result error.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="adhoc-seen", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="unseen", href="/v/2", state="queued",
                                         last_seen_at=_old_iso(20)))
    monkeypatch.setattr(
        service,
        "_build_qb_clients",
        lambda: {
            "primary": _raising_qb_factory("primary login failed"),
            "adhoc": lambda: _InstanceQb([{
                "hash": "adhoc-seen", "progress": 0.5, "state": "downloading",
            }]),
        },
    )

    result = service.run(ReconcileOptions(stalled_after_days=7), repo=repo)

    assert result.errors == ["primary qB read failed: primary login failed"]
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert result.marked_failed == 0
    assert repo.get("adhoc-seen").state == "downloading"
    assert repo.get("unseen").state == "queued"


def test_run_preserves_primary_observation_when_adhoc_construction_fails(repo, monkeypatch):
    """A failed optional adhoc login must retain primary positive evidence.

    Building both clients before reading either would make this primary row stay
    queued and prevent the labelled incomplete-snapshot result.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="primary-seen", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="unseen", href="/v/2", state="queued",
                                         last_seen_at=_old_iso(20)))
    monkeypatch.setattr(
        service,
        "_build_qb_clients",
        lambda: {
            "primary": lambda: _InstanceQb([{
                "hash": "primary-seen", "progress": 0.5, "state": "downloading",
            }]),
            "adhoc": _raising_qb_factory("adhoc login failed"),
        },
    )

    result = service.run(ReconcileOptions(stalled_after_days=7), repo=repo)

    assert result.errors == ["adhoc qB read failed: adhoc login failed"]
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert result.marked_failed == 0
    assert repo.get("primary-seen").state == "downloading"
    assert repo.get("unseen").state == "queued"


def test_run_keeps_observation_before_later_category_failure(repo):
    """Rows from completed categories remain usable after a later category fails.

    Returning category data only after all requests succeed would discard the
    first row and leave this tracked outcome queued.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="seen", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="unseen", href="/v/2", state="queued",
                                         last_seen_at=_old_iso(20)))
    qb = _CategoryQb(
        {"Movies": [{"hash": "seen", "progress": 0.5, "state": "downloading"}]},
        fail_categories={"Ad Hoc"},
    )

    result = service.run(
        ReconcileOptions(categories=("Movies", "Ad Hoc"), stalled_after_days=7),
        repo=repo,
        qb_client={"primary": qb},
    )

    assert result.errors == ["primary qB read failed: Ad Hoc down"]
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert result.marked_failed == 0
    assert repo.get("seen").state == "downloading"
    assert repo.get("unseen").state == "queued"


def test_run_keeps_observation_before_later_malformed_item(repo):
    """A malformed later item cannot erase a preceding valid qB observation.

    Collecting a whole response before merging would drop the valid first row
    when the second item does not implement the qB torrent mapping contract.
    """
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="seen", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(20)))
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="unseen", href="/v/2", state="queued",
                                         last_seen_at=_old_iso(20)))

    result = service.run(
        ReconcileOptions(categories=("Movies",), stalled_after_days=7),
        repo=repo,
        qb_client={"primary": _InstanceQb([
            {"hash": "seen", "progress": 0.5, "state": "downloading"},
            "not-a-torrent",
        ])},
    )

    assert result.errors == ["primary qB read failed: 'str' object has no attribute 'get'"]
    assert result.observed == 1
    assert result.marked_downloading == 1
    assert result.marked_failed == 0
    assert repo.get("seen").state == "downloading"
    assert repo.get("unseen").state == "queued"


def test_build_qb_clients_adds_adhoc_with_primary_credential_fallback_and_timeout(monkeypatch):
    """Configured adhoc coverage must reach the service without live I/O.

    Removing the optional client or its credential fallback would leave the
    adhoc instance unobserved in the production reconciliation path.
    """
    import javdb.infra.config as config_module
    import javdb.integrations.qb.client as qb_client_module
    import javdb.integrations.qb.config as qb_config_module

    values = {
        "QB_URL_ADHOC": "https://adhoc.example",
        "QB_USERNAME": "primary-user",
        "QB_PASSWORD": "primary-pass",
        "QB_USERNAME_ADHOC": "",
        "QB_PASSWORD_ADHOC": "",
        "REQUEST_TIMEOUT": 17.5,
    }
    calls = []

    class _RecordingClient:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(config_module, "cfg", lambda name, default="": values.get(name, default))
    monkeypatch.setattr(qb_client_module, "QBittorrentClient", _RecordingClient)
    monkeypatch.setattr(
        qb_config_module,
        "qb_base_url_candidates",
        lambda url=None: [url or "https://primary.example"],
    )

    clients = service._build_qb_clients()

    assert list(clients) == ["primary", "adhoc"]
    clients["primary"]()
    clients["adhoc"]()
    assert calls == [
        (
            (["https://primary.example"], "primary-user", "primary-pass", False),
            {"request_timeout": 17.5},
        ),
        (
            (["https://adhoc.example"], "primary-user", "primary-pass", False),
            {"request_timeout": 17.5},
        ),
    ]


def test_build_qb_clients_accepts_generated_mixed_protocol_adhoc_config(monkeypatch):
    """The scheduled generated config must reach the HTTP adhoc factory intact.

    This follows the production boundary from ReconcileLibrary's two URL inputs
    through config generation to the real qB URL validator; no qB client is
    contacted.
    """
    from javdb.infra.config_generator import generate_config_content
    import javdb.infra.config as config_module
    import javdb.integrations.qb.client as qb_client_module
    import javdb.integrations.qb.config as qb_config_module

    env = {
        "VAR_QB_URL": "https://primary.example:8080",
        "VAR_QB_URL_ADHOC": "http://adhoc.example:8080",
    }
    with patch.dict(os.environ, env, clear=True):
        generated = generate_config_content(github_actions_mode=True)

    values = {
        "QB_URL": env["VAR_QB_URL"],
        "QB_URL_ADHOC": env["VAR_QB_URL_ADHOC"],
        "QB_ALLOW_INSECURE_HTTP": "QB_ALLOW_INSECURE_HTTP = True" in generated,
        "QB_USERNAME": "primary-user",
        "QB_PASSWORD": "primary-pass",
    }
    calls = []

    class _RecordingClient:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

    def cfg(name, default=""):
        return values.get(name, default)

    monkeypatch.setattr(config_module, "cfg", cfg)
    monkeypatch.setattr(qb_config_module, "cfg", cfg)
    monkeypatch.setattr(qb_client_module, "QBittorrentClient", _RecordingClient)

    clients = service._build_qb_clients()
    clients["primary"]()
    clients["adhoc"]()

    assert calls == [
        (
            (
                ["https://primary.example:8080", "http://primary.example:8080"],
                "primary-user", "primary-pass", False,
            ),
            {"request_timeout": 30},
        ),
        (
            (["http://adhoc.example:8080"], "primary-user", "primary-pass", False),
            {"request_timeout": 30},
        ),
    ]


def test_build_qb_clients_rejects_http_adhoc_when_generated_config_is_explicitly_secure(monkeypatch):
    """The mixed-protocol fix must not override an explicit secure-only choice."""
    from javdb.infra.config_generator import generate_config_content
    import javdb.infra.config as config_module
    import javdb.integrations.qb.config as qb_config_module

    env = {
        "VAR_QB_URL": "https://primary.example:8080",
        "VAR_QB_URL_ADHOC": "http://adhoc.example:8080",
        "VAR_QB_ALLOW_INSECURE_HTTP": "false",
    }
    with patch.dict(os.environ, env, clear=True):
        generated = generate_config_content(github_actions_mode=True)

    values = {
        "QB_URL": env["VAR_QB_URL"],
        "QB_URL_ADHOC": env["VAR_QB_URL_ADHOC"],
        "QB_ALLOW_INSECURE_HTTP": "QB_ALLOW_INSECURE_HTTP = True" in generated,
    }
    def cfg(name, default=""):
        return values.get(name, default)

    monkeypatch.setattr(config_module, "cfg", cfg)
    monkeypatch.setattr(qb_config_module, "cfg", cfg)

    with pytest.raises(ValueError, match="QB_ALLOW_INSECURE_HTTP=true"):
        service._build_qb_clients()["adhoc"]()


def test_run_dry_run_writes_nothing(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="d1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(0)))
    qb = _FakeQb([{"hash": "d1", "progress": 0.5, "state": "downloading"}])
    res = service.run(ReconcileOptions(dry_run=True), repo=repo, qb_client=qb)
    assert repo.get("d1").state == "queued"  # unchanged
    assert res.outcomes_updated == 0
    assert res.marked_downloading == 0


def test_run_returns_error_and_leaves_rows_unchanged_when_qb_fails(repo):
    old_ts = _old_iso(10)
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="d1",
            href="/v/1",
            state="queued",
            last_seen_at=old_ts,
        )
    )

    res = service.run(ReconcileOptions(stalled_after_days=7), repo=repo, qb_client=_FailingQb())

    got = repo.get("d1")
    assert got.state == "queued"
    assert got.last_seen_at == old_ts
    assert res.errors


def test_run_rejects_unknown_sources_without_absent_state_transitions(repo):
    old_ts = _old_iso(10)
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="s1",
            href="/v/1",
            state="queued",
            last_seen_at=old_ts,
        )
    )

    res = service.run(
        ReconcileOptions(sources=("qbb",), stalled_after_days=7),
        repo=repo,
        qb_client=_FakeQb([]),
    )

    got = repo.get("s1")
    assert got.state == "queued"
    assert got.last_seen_at == old_ts
    assert res.errors == ["unsupported source: qbb"]


def test_run_rejects_nonpositive_stalled_threshold_without_transitions(repo):
    old_ts = _old_iso(10)
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="s1",
            href="/v/1",
            state="queued",
            last_seen_at=old_ts,
        )
    )

    res = service.run(
        ReconcileOptions(stalled_after_days=0),
        repo=repo,
        qb_client=_FakeQb([]),
    )

    got = repo.get("s1")
    assert got.state == "queued"
    assert got.last_seen_at == old_ts
    assert res.errors == ["stalled_after_days must be >= 1"]


def test_run_treats_missing_files_as_completed_without_deleting_from_qb(repo):
    # The state transition stays (missingFiles is in _QB_COMPLETED_STATES), but
    # this pass must never delete: `missingFiles` cannot distinguish "files
    # gone" from "disk temporarily unavailable", so deleting on a snapshot can
    # destroy content still on disk. purge_missing_files owns deletion, behind
    # a stop + recheck + per-file verification it does not have here.
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="m1", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(0)))
    qb = _FakeQb([{"hash": "m1", "progress": 0.0, "state": "missingFiles"}])
    res = service.run(ReconcileOptions(), repo=repo, qb_client=qb)
    assert repo.get("m1").state == "completed"
    assert res.marked_completed == 1
    assert qb.deleted == []


def test_run_missing_files_does_not_delete_when_dry_run(repo):
    repo.upsert(AcquisitionOutcomeRecord(qb_hash="m2", href="/v/1", state="queued",
                                         last_seen_at=_old_iso(0)))
    qb = _FakeQb([{"hash": "m2", "progress": 0.0, "state": "missingFiles"}])
    service.run(ReconcileOptions(dry_run=True), repo=repo, qb_client=qb)
    assert repo.get("m2").state == "queued"  # no write in dry_run
    assert qb.deleted == []


def test_run_never_deletes_untracked_missing_files_hashes(repo):
    # "m3" has missingFiles in qB but no AcquisitionOutcome row. Nothing here
    # deletes from qB at all, tracked or not.
    qb = _FakeQb([{"hash": "m3", "progress": 0.0, "state": "missingFiles"}])
    service.run(ReconcileOptions(), repo=repo, qb_client=qb)
    assert qb.deleted == []


def test_run_counts_marked_only_after_successful_upsert(repo):
    repo.upsert(
        AcquisitionOutcomeRecord(
            qb_hash="d1",
            href="/v/1",
            state="queued",
            last_seen_at=_old_iso(0),
        )
    )
    wrapped = _FailingUpsertRepo(repo)
    qb = _FakeQb([{"hash": "d1", "progress": 0.5, "state": "downloading"}])

    res = service.run(ReconcileOptions(), repo=wrapped, qb_client=qb)

    assert repo.get("d1").state == "queued"
    assert res.outcomes_updated == 0
    assert res.marked_downloading == 0
    assert res.errors == ["upsert failed"]
