"""LTX releases JavDB lists only as ed2k links: selection, queueing, submission (ADR-066)."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import javdb.integrations.amule.service as amule
import javdb.integrations.pikpak.bridge.service as svc
from javdb.integrations.amule.client import AmuleApiError
from javdb.integrations.pikpak import ltx_ed2k
from javdb.parsing.models import MagnetInfo, MovieDetail
from javdb.storage.repos.operations_repo import OperationsRepo

SESSION = "20261225T000000.000000Z-0000-0000"


def _link(name="ABC-123-LTX.mp4", ed2k_hash="A" * 32, size=1000):
    return f"ed2k://|file|{name}|{size}|{ed2k_hash}|/"


def _ed2k(name="ABC-123-LTX.mp4", *, size="5GB", ed2k_hash="A" * 32, href=None, tags=()):
    return MagnetInfo(href=href or _link(name, ed2k_hash), name=name, size=size, tags=list(tags))


def _detail(ed2k=(), magnets=()):
    return MovieDetail(
        ed2k_links=list(ed2k),
        magnets=[MagnetInfo(href="magnet:?xt=urn:btih:x", name=n) for n in magnets],
    )


def _rows():
    return OperationsRepo().load_ed2k_history()


def _add_row(status, *, ed2k_hash="a" * 32, code="ABC-123", days_ago=0, error="",
             category=ltx_ed2k.CATEGORY):
    when = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    OperationsRepo(session_id=SESSION).append_pikpak_history({
        "torrent_hash": ed2k_hash, "torrent_name": code, "category": category,
        "magnet_uri": _link(f"{code}-LTX.mp4", ed2k_hash.upper()), "added_to_qb_date": when,
        "deleted_from_qb_date": "", "uploaded_to_pikpak_date": "",
        "transfer_status": status, "error_message": error,
    })


# ── selection ───────────────────────────────────────────────────────────────


def test_picks_the_ltx_ed2k_when_no_ltx_magnet_exists():
    detail = _detail([_ed2k("ABC-123.mp4", ed2k_hash="B" * 32), _ed2k()], magnets=["ABC-123-U"])
    assert ltx_ed2k.pick_ltx_ed2k(detail) == _link()


def test_picks_nothing_when_an_ltx_magnet_exists():
    assert ltx_ed2k.pick_ltx_ed2k(_detail([_ed2k()], magnets=["ABC-123-LTX"])) is None


@pytest.mark.parametrize("row", [
    _ed2k("ABC-123-LTX.srt"),
    _ed2k("ABC-123-LTX.ASS"),
    _ed2k("ABC-123-LTX.srt", href=_link("ABC-123-LTX%2Esrt", "A" * 32)),
    _ed2k("ABC-123.mp4"),
    _ed2k(href="ed2k://|server|1.2.3.4|4661|/"),
    _ed2k(href="ed2k://|file|ABC-123-LTX.mp4|1000|tooshort|/"),
])
def test_rejects_subtitles_other_releases_and_broken_links(row):
    assert ltx_ed2k.pick_ltx_ed2k(_detail([row])) is None


def test_prefers_subtitles_then_resolution_then_size():
    small = _ed2k("ABC-123-LTX.mp4", size="3GB", ed2k_hash="1" * 32)
    big = _ed2k("ABC-123-LTX-b.mp4", size="9GB", ed2k_hash="2" * 32)
    uhd = _ed2k("ABC-123-4K-LTX.mp4", size="4GB", ed2k_hash="3" * 32)
    subs = _ed2k("ABC-123-LTX-c.mp4", size="2GB", ed2k_hash="4" * 32, tags=["字幕"])
    assert ltx_ed2k.pick_ltx_ed2k(_detail([small, big])) == big.href
    assert ltx_ed2k.pick_ltx_ed2k(_detail([small, big, uhd])) == uhd.href
    assert ltx_ed2k.pick_ltx_ed2k(_detail([small, big, uhd, subs])) == subs.href


# ── queueing ────────────────────────────────────────────────────────────────


def test_queue_writes_one_row_keyed_by_the_lower_case_hash():
    detail = _detail([_ed2k()])
    assert ltx_ed2k.queue_ltx_ed2k(detail, "ABC-123", SESSION) is True
    assert ltx_ed2k.queue_ltx_ed2k(detail, "ABC-123", SESSION) is False
    [row] = _rows()
    assert row["TorrentHash"] == "a" * 32
    assert row["TorrentName"] == "ABC-123"
    assert row["Category"] == ltx_ed2k.CATEGORY
    assert row["MagnetUri"] == _link()
    assert row["TransferStatus"] == "queued"
    assert row["SessionId"] == SESSION
    assert not row["DateTimeUploadedToPikpak"]


@pytest.mark.parametrize("status,queued", [
    ("queued", False), ("submitted", False), ("success", False),
    ("amule_submitted", False), ("amule_success", False),
    ("failed", True), ("amule_failed", True),
])
def test_second_release_of_a_movie_is_queued_only_after_the_first_failed(status, queued):
    _add_row(status, ed2k_hash="b" * 32, code="abc-123")
    assert ltx_ed2k.queue_ltx_ed2k(_detail([_ed2k()]), "ABC-123", SESSION) is queued


def test_queue_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("D1 down")
    monkeypatch.setattr(OperationsRepo, "load_ed2k_history", boom)
    assert ltx_ed2k.queue_ltx_ed2k(_detail([_ed2k()]), "ABC-123", SESSION) is False


# ── submission ──────────────────────────────────────────────────────────────


@pytest.fixture
def pikpak(monkeypatch):
    """Fake PikPak account; ``answers`` maps a link to its task or an exception."""
    fake = SimpleNamespace(sent=[], paths=[], answers={}, tasks=[], login_error=None)

    class Api:
        def __init__(self, *a, **k):
            pass

        async def login(self):
            if fake.login_error:
                raise fake.login_error

        async def refresh_access_token(self):
            pass

        async def path_to_id(self, path, create=False):
            fake.paths.append(path)
            return [{"id": "folder"}]

        async def offline_download(self, link, parent_id=None):
            fake.sent.append(link)
            answer = fake.answers.get(link, {"id": f"task-{len(fake.sent)}", "phase": "PHASE_TYPE_RUNNING"})
            if isinstance(answer, Exception):
                raise answer
            return {"task": answer}

        async def offline_list(self, size=10000, next_page_token=None, phase=None):
            return {"tasks": fake.tasks}

        async def get_quota_info(self):
            return {}

    monkeypatch.setattr(amule, "is_configured", lambda: False)  # never the real one
    monkeypatch.setattr(svc, "PikPakApi", Api)
    monkeypatch.setattr(svc, "PIKPAK_EMAIL", "me@example.com")
    monkeypatch.setattr(svc, "PIKPAK_PASSWORD", "x")
    monkeypatch.setattr(svc, "PIKPAK_REQUEST_DELAY", 0)
    return fake


def _statuses(ed2k_hash="a" * 32):
    return [r["TransferStatus"] for r in _rows() if r["TorrentHash"] == ed2k_hash]


def test_queued_link_goes_to_its_own_folder(pikpak):
    _add_row("queued")
    assert ltx_ed2k.submit_queued(session_id=SESSION) == 0
    assert len(pikpak.sent) == 1
    assert pikpak.paths == ["/Javdb_AutoSpider/LTX ed2k"]
    assert _statuses() == ["queued", "submitted"]
    assert _rows()[-1]["ErrorMessage"].startswith("task-1 submitted_at=")


def test_dry_run_sends_and_writes_nothing(pikpak):
    _add_row("queued")
    assert ltx_ed2k.submit_queued(dry_run=True) == 0
    assert pikpak.sent == [] and _statuses() == ["queued"]


@pytest.mark.parametrize("task,days_ago,expected", [
    ({"id": "t", "phase": "PHASE_TYPE_COMPLETE"}, 1, "success"),
    ({"id": "t", "phase": "PHASE_TYPE_ERROR", "message": "timeout"}, 1, "failed"),
    ({"id": "t", "phase": "PHASE_TYPE_RUNNING"}, 1, "submitted"),
    ({"id": "t", "phase": "PHASE_TYPE_RUNNING"}, 8, "failed"),
    ({"id": "other", "phase": "PHASE_TYPE_RUNNING"}, 1, "failed"),
])
def test_submitted_task_is_finalized_from_its_phase(pikpak, task, days_ago, expected):
    since = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    _add_row("submitted", days_ago=days_ago, error=f"t submitted_at={since}")
    pikpak.tasks = [task]
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses()[-1] == expected
    assert pikpak.sent == []  # a fresh failure is not retried in the same run
    if expected == "success":
        assert _rows()[-1]["DateTimeUploadedToPikpak"]


@pytest.mark.parametrize("failures,sent", [
    ([(8, "timeout")], 1),
    ([(6, "timeout")], 0),
    ([(30, "timeout"), (20, "timeout"), (10, "timeout")], 0),
    ([(30, "PikPak offline task t failed: File deleted")], 0),
])
def test_retry_rules(pikpak, failures, sent):
    _add_row("queued", days_ago=40)
    for days_ago, error in failures:
        _add_row("failed", days_ago=days_ago, error=error)
    assert ltx_ed2k.submit_queued() == 0
    assert len(pikpak.sent) == sent


@pytest.mark.parametrize("status,sent", [
    ("amule_submitted", 0), ("amule_success", 0), ("amule_failed", 1),
])
def test_pikpak_takes_over_only_what_amule_rejected(pikpak, status, sent):
    _add_row("queued")
    _add_row(status, category="aMule")
    ltx_ed2k.submit_queued()
    assert len(pikpak.sent) == sent


@pytest.mark.parametrize("newer", ["queued", "submitted", "success", "failed"])
def test_failed_link_is_not_retried_once_the_movie_has_a_newer_link(pikpak, newer):
    _add_row("failed", ed2k_hash="1" * 32, code="ABC-123", days_ago=10, error="timeout")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _add_row(newer, ed2k_hash="2" * 32, code="abc-123", error=f"t submitted_at={now}")
    pikpak.tasks = [{"id": "t", "phase": "PHASE_TYPE_RUNNING"}]
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses("1" * 32) == ["failed"]
    assert len(pikpak.sent) == (1 if newer == "queued" else 0)


def test_full_drive_leaves_links_queued(pikpak):
    _add_row("queued")
    pikpak.answers[_link("ABC-123-LTX.mp4")] = RuntimeError("Storage space is not enough")
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses() == ["queued"]


def test_one_rejected_link_does_not_stop_the_others(pikpak):
    _add_row("queued", ed2k_hash="1" * 32, code="AAA-1")
    _add_row("queued", ed2k_hash="2" * 32, code="BBB-2")
    pikpak.answers[_link("AAA-1-LTX.mp4", "1" * 32)] = RuntimeError("bad link")
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses("1" * 32) == ["queued", "failed"]
    assert _statuses("2" * 32) == ["queued", "submitted"]


def test_oldest_twenty_per_run(pikpak):
    for i in range(22):
        _add_row("queued", ed2k_hash=f"{i:032x}", code=f"AAA-{i}")
    ltx_ed2k.submit_queued()
    assert len(pikpak.sent) == 20
    assert "AAA-0-LTX" in pikpak.sent[0] and "AAA-19-LTX" in pikpak.sent[-1]


def test_nothing_is_sent_when_history_is_unreadable(pikpak, monkeypatch):
    _add_row("queued")
    monkeypatch.setattr(OperationsRepo, "load_ed2k_history",
                        lambda self: (_ for _ in ()).throw(RuntimeError("D1 down")))
    assert ltx_ed2k.submit_queued() == 1
    assert pikpak.sent == []


def test_login_failure_is_an_error_and_keeps_the_queue(pikpak):
    _add_row("queued")
    pikpak.login_error = RuntimeError("bad password")
    assert ltx_ed2k.submit_queued() == 1
    assert _statuses() == ["queued"]


def test_a_lost_history_row_is_an_error_but_the_others_are_kept(pikpak, monkeypatch):
    """A row lost for one accepted task must not make the others go out twice."""
    _add_row("queued", ed2k_hash="1" * 32, code="AAA-1")
    _add_row("queued", ed2k_hash="2" * 32, code="BBB-2")
    real = OperationsRepo.append_pikpak_history

    def flaky(self, record, **kwargs):
        if record["torrent_name"] == "AAA-1":
            raise RuntimeError("D1 down")
        return real(self, record, **kwargs)

    monkeypatch.setattr(OperationsRepo, "append_pikpak_history", flaky)
    assert ltx_ed2k.submit_queued() == 1
    assert _statuses("2" * 32) == ["queued", "submitted"]


# ── aMule first, PikPak second ──────────────────────────────────────────────


@pytest.fixture
def fake_amule(pikpak, monkeypatch):
    """Fake aMule daemon; ``files`` maps a hash to its entry, ``error`` fails add_link."""
    fake = SimpleNamespace(sent=[], files={}, error=None, error_for=None, down=False)

    class Client:
        def status(self):
            return {}

        def downloads(self):
            if fake.down:
                raise AmuleApiError("aMule API unreachable")
            return [{"hash": h, **f} for h, f in fake.files.items()]

        def find(self, ed2k_hash):
            if fake.down:
                raise AmuleApiError("aMule API unreachable")
            return fake.files.get(ed2k_hash)

        def category_index(self, name):
            return 0

        def add_link(self, link, category_index):
            fake.sent.append(link)
            if fake.error:
                raise fake.error
            if fake.error_for and fake.error_for in link:
                raise AmuleApiError("HTTP 500")

    monkeypatch.setattr(amule, "is_configured", lambda: True)
    monkeypatch.setattr(amule, "_client", Client)
    return fake


def test_amule_gets_a_queued_link_first(pikpak, fake_amule):
    _add_row("queued")
    assert ltx_ed2k.submit_queued(session_id=SESSION) == 0
    assert len(fake_amule.sent) == 1 and pikpak.sent == []
    assert _statuses() == ["queued", "amule_submitted"]


def test_amule_rows_carry_the_session(pikpak, fake_amule):
    _add_row("queued", ed2k_hash="1" * 32, code="AAA-1")
    _add_row("amule_submitted", ed2k_hash="2" * 32, code="BBB-2", category="aMule")
    fake_amule.files["2" * 32] = {"status": "completed"}
    assert ltx_ed2k.submit_queued(session_id="this-run") == 0
    assert {r["TransferStatus"]: r["SessionId"] for r in _rows()[2:]} == {
        "amule_success": "this-run", "amule_submitted": "this-run",
    }


def test_pikpak_gets_what_amule_rejects_in_the_same_run(pikpak, fake_amule):
    _add_row("queued")
    fake_amule.error = AmuleApiError("no", code="amuled_rejected")
    assert ltx_ed2k.submit_queued() == 0
    assert len(pikpak.sent) == 1
    assert _statuses() == ["queued", "amule_failed", "submitted"]


def test_unreachable_amule_keeps_links_queued_and_is_not_asked_for_each(pikpak, fake_amule):
    for i in range(1, 6):
        _add_row("queued", ed2k_hash=str(i) * 32, code=f"AAA-{i}")
    _add_row("queued", ed2k_hash="a" * 32, code="CCC-3")
    _add_row("amule_failed", ed2k_hash="a" * 32, code="CCC-3", category="aMule")
    fake_amule.error = AmuleApiError("aMule API unreachable")
    assert ltx_ed2k.submit_queued() == 1
    assert len(fake_amule.sent) == 3
    assert all(_statuses(str(i) * 32) == ["queued"] for i in range(1, 6))
    assert ["CCC-3" in link for link in pikpak.sent] == [True]  # PikPak's own work goes on


def test_one_link_amule_fails_on_does_not_block_the_queue(pikpak, fake_amule):
    _add_row("queued", ed2k_hash="1" * 32, code="AAA-1")
    _add_row("queued", ed2k_hash="2" * 32, code="BBB-2")
    fake_amule.error_for = "AAA-1"
    assert ltx_ed2k.submit_queued() == 1
    assert _statuses("1" * 32) == ["queued"]
    assert _statuses("2" * 32) == ["queued", "amule_submitted"]


@pytest.mark.parametrize("idle_days,taken_over", [(15, True), (3, False)])
def test_pikpak_takes_over_a_stalled_amule_download(pikpak, fake_amule, idle_days, taken_over):
    _add_row("queued", days_ago=21)
    _add_row("amule_submitted", days_ago=20, category="aMule")
    last = (datetime.now() - timedelta(days=idle_days)).timestamp()
    fake_amule.files["a" * 32] = {"status": "downloading", "last_received_at": last}
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses() == ["queued", "amule_submitted"] + ["submitted"] * taken_over
    assert fake_amule.sent == []


def test_finished_amule_download_is_recorded(pikpak, fake_amule):
    _add_row("amule_submitted", days_ago=20, category="aMule")
    fake_amule.files["a" * 32] = {"status": "completed"}
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses() == ["amule_submitted", "amule_success"]
    assert pikpak.sent == []


def test_amule_success_is_not_recorded_over_a_pikpak_takeover(pikpak, fake_amule, monkeypatch):
    """PikPak takes the link after the history was read, before the row is written."""
    _add_row("amule_submitted", days_ago=20, category="aMule")
    fake_amule.files["a" * 32] = {"status": "completed"}
    real = amule._is_complete

    def takeover(entry):
        _add_row("submitted")
        return real(entry)

    monkeypatch.setattr(amule, "_is_complete", takeover)
    amule.read_status(save=True)
    assert _statuses() == ["amule_submitted", "submitted"]


def test_unreadable_amule_does_not_stop_pikpak(pikpak, fake_amule):
    _add_row("amule_submitted", days_ago=20, category="aMule")
    _add_row("queued", ed2k_hash="3" * 32, code="CCC-3")
    _add_row("amule_failed", ed2k_hash="3" * 32, code="CCC-3", category="aMule")
    fake_amule.down = True
    assert ltx_ed2k.submit_queued() == 1
    assert _statuses() == ["amule_submitted"]
    assert _statuses("3" * 32) == ["queued", "amule_failed", "submitted"]


@pytest.mark.parametrize("status", ["amule_failed", "amule_submitted"])
def test_links_sent_to_amule_by_hand_are_left_to_amule(pikpak, fake_amule, status):
    """``apps.cli.amule.submit`` writes no ``queued`` row and takes any ed2k link."""
    _add_row(status, days_ago=20, category="aMule")
    fake_amule.files["a" * 32] = {"status": "downloading", "last_received_at": 1}
    assert ltx_ed2k.submit_queued() == 0
    assert pikpak.sent == [] and _statuses() == [status]


def test_failed_manual_link_does_not_stop_the_movies_queued_one(pikpak):
    _add_row("queued", ed2k_hash="1" * 32)
    _add_row("amule_failed", ed2k_hash="2" * 32, category="aMule")
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses("1" * 32) == ["queued", "submitted"]
    assert _statuses("2" * 32) == ["amule_failed"]


def test_waiting_links_do_not_block_pikpak_while_amule_is_down(pikpak, fake_amule, monkeypatch):
    monkeypatch.setattr(ltx_ed2k, "MAX_PER_RUN", 5)
    for i in range(1, 7):
        _add_row("queued", ed2k_hash=str(i) * 32, code=f"AAA-{i}")
    for h in "abc":
        _add_row("queued", ed2k_hash=h * 32, code=f"BBB-{h}")
        _add_row("amule_failed", ed2k_hash=h * 32, code=f"BBB-{h}", category="aMule")
    fake_amule.error = AmuleApiError("aMule API unreachable")
    assert ltx_ed2k.submit_queued() == 1
    # 3 tries on aMule, then PikPak gets the 2 places left.
    assert len(fake_amule.sent) == 3
    assert ["BBB-a" in pikpak.sent[0], "BBB-b" in pikpak.sent[1], len(pikpak.sent)] == [True, True, 2]


def test_stalled_link_another_run_gave_to_pikpak_is_not_sent_again(pikpak, fake_amule, monkeypatch):
    _add_row("queued", days_ago=21)
    _add_row("amule_submitted", days_ago=20, category="aMule")
    fake_amule.files["a" * 32] = {"status": "downloading", "last_received_at": 1}
    pikpak.tasks = [{"id": "t", "phase": "PHASE_TYPE_RUNNING"}]
    real = amule.read_status

    def other_run_is_faster(**kwargs):
        result = real(**kwargs)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _add_row("submitted", error=f"t submitted_at={now}")
        return result

    monkeypatch.setattr(amule, "read_status", other_run_is_faster)
    assert ltx_ed2k.submit_queued() == 0
    assert pikpak.sent == []


def test_file_deleted_on_pikpak_is_not_sent_again_after_amule_rejects_it(pikpak, fake_amule):
    _add_row("queued", days_ago=30)
    _add_row("failed", days_ago=20, error="PikPak offline task t failed: File deleted")
    _add_row("amule_failed", category="aMule")  # someone tried aMule by hand
    assert ltx_ed2k.submit_queued() == 0
    assert pikpak.sent == []


@pytest.mark.parametrize("failed_days_ago,sent", [([3], 0), ([30, 20, 10], 0), ([10], 1)])
def test_manual_amule_try_does_not_reset_the_pikpak_retry_rules(pikpak, failed_days_ago, sent):
    _add_row("queued", days_ago=40)
    for days_ago in failed_days_ago:
        _add_row("failed", days_ago=days_ago, error="timeout")
    _add_row("amule_failed", category="aMule")
    assert ltx_ed2k.submit_queued() == 0
    assert len(pikpak.sent) == sent


def test_queued_link_keeps_its_movie_when_sent_by_hand_under_another_code(pikpak):
    _add_row("queued", code="ABC-123")
    _add_row("amule_failed", code="WRONG-1", category="aMule")
    assert ltx_ed2k.submit_queued() == 0
    assert "ABC-123" in pikpak.sent[0]
    assert _rows()[-1]["TorrentName"] == "ABC-123"


def test_two_runs_record_the_same_failure_once(pikpak, monkeypatch):
    _add_row("submitted", days_ago=8, error="gone submitted_at=2026-01-01 00:00:00")
    real = svc.fetch_pikpak_task_phases

    async def other_run_is_faster(*args, **kwargs):
        phases = await real(*args, **kwargs)
        _add_row("failed", error="recorded by the other run")
        return phases

    monkeypatch.setattr(svc, "fetch_pikpak_task_phases", other_run_is_faster)
    assert ltx_ed2k.submit_queued() == 0
    assert _statuses() == ["submitted", "failed"]


def test_failed_pikpak_try_does_not_go_back_to_amule(pikpak, fake_amule):
    _add_row("failed", days_ago=10, error="timeout")
    ltx_ed2k.submit_queued()
    assert fake_amule.sent == [] and len(pikpak.sent) == 1


# ── the qBittorrent bridge must never see these rows ────────────────────────


def test_bridge_ignores_ed2k_rows():
    _add_row("submitted", error="t submitted_at=2026-12-01 00:00:00")
    _add_row("failed", ed2k_hash="b" * 32, error="x failed: File deleted")
    assert svc.load_submitted_pikpak_tasks() == {}
    assert svc.load_expired_pikpak_hashes() == set()


# ── spider wiring ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("enabled,dry_run,queued", [
    (True, False, 1), (False, False, 0), (True, True, 0),
])
def test_spider_queues_only_when_enabled_and_not_a_dry_run(monkeypatch, enabled, dry_run, queued):
    from javdb.spider.detail import runner
    from tests.unit.test_content_filter_wiring import _Backend, _entry

    real_cfg = runner.cfg
    monkeypatch.setattr(
        runner, "cfg", lambda key, default=None: enabled if key == "LTX_ED2K_ENABLED" else real_cfg(key, default))
    monkeypatch.setattr(runner.state, "global_movie_claim_client", None, raising=False)
    monkeypatch.setattr(runner.state, "global_work_distributor_client", None, raising=False)
    persisted = []

    def persist(**kwargs):
        persisted.append(kwargs["magnet_links"])
        return runner.DetailPersistOutcome(status="skipped", skipped_history=1)

    monkeypatch.setattr(runner, "persist_parsed_detail_result", persist)

    runner.process_detail_entries(
        backend=_Backend(_detail([_ed2k("ABC-123-LTX.mp4")])),
        # own href per case: the runner skips a page it already parsed in this process
        entries=[_entry(href=f"/v/ltx-{enabled}-{dry_run}")], phase=1, history_data={}, history_file="history.csv",
        csv_path="report.csv", fieldnames=["href"], dry_run=dry_run,
        use_history_for_saving=False, is_adhoc_mode=False, content_filter_rules=[],
        session_id=SESSION,
    )
    assert len(_rows()) == queued
    assert persisted == [{"subtitle": "magnet-1"}]  # nothing for qB or TorrentHistory
