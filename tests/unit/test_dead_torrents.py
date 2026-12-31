"""ADR-068: replace torrents that PikPak cannot reach."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import javdb.spider.services.dead_torrents as svc
from javdb.ops.reconcile.models import AcquisitionOutcomeRecord
from javdb.pipeline.models import ParsedMovie
from javdb.pipeline.planner import build_spider_ingestion_plan

TIMEOUT = "PikPak offline task t failed: Task connection timeout, unable to be added"


def _hash(n):
    return f"{n:040x}"


def _magnet(n):
    return f"magnet:?xt=urn:btih:{_hash(n)}&dn=x"


def _days_ago(days):
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def repo(acquisition_outcome_repo, monkeypatch):
    @contextmanager
    def fake_open():
        yield acquisition_outcome_repo

    monkeypatch.setattr(svc, "open_outcome_repo", fake_open)
    monkeypatch.setattr(svc, "use_sqlite", lambda: True)
    return acquisition_outcome_repo


def _pikpak(repo, n, *rows):
    for status, message in rows:
        repo._conn.execute(
            "INSERT INTO PikpakHistory (TorrentHash, TransferStatus, ErrorMessage) VALUES (?, ?, ?)",
            (_hash(n), status, message),
        )


def _outcome(repo, n, code, state="stalled", **kw):
    repo.upsert(AcquisitionOutcomeRecord(
        qb_hash=_hash(n), href="", video_code=code, state=state,
        queued_at=kw.pop("queued_at", "2026-12-01T00:00:00Z"), **kw))


def _dead(repo, n, code="", **kw):
    _pikpak(repo, n, ("submitted", f"t submitted_at={_days_ago(9)}"), ("failed", TIMEOUT))
    if code:
        _outcome(repo, n, code, **kw)


# --- repo: which torrents are dead ------------------------------------------

def test_repo_timeout_of_eight_days_ago_is_dead(repo):
    _dead(repo, 1, "abc-001")
    _dead(repo, 2)  # no AcquisitionOutcome row
    assert repo.list_dead_torrents() == {_hash(1): "ABC-001", _hash(2): ""}


@pytest.mark.parametrize("rows", [
    [("submitted", f"t submitted_at={_days_ago(7)}"), ("failed", TIMEOUT)],
    [("submitted", f"t submitted_at={_days_ago(9)}"), ("failed", "PikPak offline task t failed: File deleted")],
    [("submitted", f"t submitted_at={_days_ago(9)}"), ("failed", TIMEOUT), ("failed", "manual retry")],
    [("submitted", f"t submitted_at={_days_ago(9)}"), ("failed", TIMEOUT), ("submitted", "t2 submitted_at=x")],
    [("success", ""), ("submitted", f"t submitted_at={_days_ago(9)}"), ("failed", TIMEOUT)],
])
def test_repo_other_histories_are_not_dead(repo, rows):
    _pikpak(repo, 1, *rows)
    assert repo.list_dead_torrents() == {}


@pytest.mark.parametrize("submitted", [[], [("submitted", "bare-task-id")]])
@pytest.mark.parametrize("days, dead", [(9, True), (7, False)])
def test_repo_without_a_submission_time_the_age_counts_from_qb(repo, submitted, days, dead):
    """PikPak can refuse at once, before any 'submitted' row is written."""
    _pikpak(repo, 1, *submitted, ("failed", TIMEOUT))
    repo._conn.execute("UPDATE PikpakHistory SET DateTimeAddedToQb = ?", (_days_ago(days),))
    assert repo.list_dead_torrents() == ({_hash(1): ""} if dead else {})


def test_repo_finished_torrent_is_not_dead(repo):
    _dead(repo, 1, "A-1", state="completed")
    _dead(repo, 2, "A-2", state="offloaded")
    _dead(repo, 3, "A-3", state="in_library", completed_at="2026-12-20T00:00:00Z")
    # Promoted by video code only: the copy in the library is another torrent's.
    _dead(repo, 4, "A-4", state="in_library")
    assert repo.list_dead_torrents() == {_hash(4): "A-4"}


def test_repo_obtained_by_video_code(repo):
    _outcome(repo, 1, "A-1", state="completed", queued_at="2026-12-01T00:00:00Z")
    _outcome(repo, 2, "A-1", state="offloaded", queued_at="2026-12-05T00:00:00Z")
    _outcome(repo, 3, "A-1", state="downloading", queued_at="2026-12-09T00:00:00Z")
    _outcome(repo, 4, "A-4", state="in_library")
    # Landed by video code while queued again: the success is the earlier download's.
    _outcome(repo, 5, "A-5", state="in_library", queued_at="2026-12-06T00:00:00Z")
    _pikpak(repo, 5, ("success", ""))
    # A completion older than the re-queue belongs to the previous download.
    _outcome(repo, 6, "A-6", completed_at="2026-11-01T00:00:00Z")
    # Queued again after an old PikPak success: we have the movie, but this
    # download has not finished, so nothing may be deleted for it.
    _outcome(repo, 7, "A-7", state="downloading", queued_at="2026-12-07T00:00:00Z")
    _pikpak(repo, 7, ("success", ""))
    # Finished, but its files may still be on qB's disk under the dead torrent's path.
    _outcome(repo, 8, "A-8", state="completed", completed_at="2026-12-08T00:00:00Z")
    # The same, for a movie that was in the library before: landing matches the video code.
    _outcome(repo, 9, "A-9", state="in_library", completed_at="2026-12-08T00:00:00Z")
    _outcome(repo, 10, "A-10", state="offloaded", queued_at="2026-12-02T00:00:00Z")
    _outcome(repo, 11, "A-10", state="offloaded", queued_at="2026-12-05T00:00:00Z")
    _outcome(repo, 12, "A-10", state="downloading", queued_at="2026-12-09T00:00:00Z")
    codes = ["A-1", "A-4", "A-5", "A-6", "A-7", "A-8", "A-9", "A-10"] + [f"B-{i}" for i in range(200)]
    assert repo.obtained_by_video_code(codes) == {
        # One torrent is on PikPak, but the files of the finished one may be on qB's disk.
        "A-1": "", "A-10": "2026-12-05T00:00:00Z", "A-4": "", "A-5": "", "A-7": "",
        "A-8": "", "A-9": "",
    }


# --- spider: history and entries --------------------------------------------

def _movie(code, torrents, visited=8):
    from javdb.spider.contracts import category_to_indicators, indicators_to_category
    keyed = {category_to_indicators(c): {"MagnetUri": _magnet(n), "Size": "5GB"}
             for c, n in torrents.items()}
    return {"VideoCode": code, "DateTimeVisited": _days_ago(visited),
            "torrent_types": [indicators_to_category(*k) for k in keyed], "torrents": keyed}


INVENTORY = {"OTHER-1": [object()]}


def test_dead_category_counts_as_missing_and_movie_is_due(repo):
    history = {"/v/a": _movie("A-1", {"no_subtitle": 1, "hacked_no_subtitle": 2})}
    entries = svc.release_dead_torrents(history, {_hash(1): "A-1"}, INVENTORY)

    assert history["/v/a"]["torrent_types"] == ["hacked_no_subtitle"]
    assert [t["MagnetUri"] for t in history["/v/a"]["torrents"].values()] == [_magnet(2)]
    assert [(e["href"], e["video_code"]) for e in entries] == [("/v/a", "A-1")]


@pytest.mark.parametrize("case", ["library", "finished", "gave_up", "no_inventory", "no_code"])
def test_movies_that_need_no_replacement_keep_their_history(repo, case):
    history = {"/v/a": _movie("" if case == "no_code" else "A-1", {"no_subtitle": 1})}
    dead = {_hash(1): "A-1"}
    inventory = INVENTORY
    if case == "library":
        inventory = {"A-1": [object()]}
    elif case == "finished":
        _outcome(repo, 9, "A-1", state="offloaded")
    elif case == "gave_up":
        dead.update({_hash(n): "A-1" for n in (2, 3, 4)})
    elif case == "no_inventory":
        inventory = {}
    assert svc.release_dead_torrents(history, dead, inventory) == []
    assert history["/v/a"]["torrent_types"] == ["no_subtitle"]


def test_third_dead_torrent_is_still_replaced(repo):
    history = {"/v/a": _movie("A-1", {"no_subtitle": 1})}
    dead = {_hash(n): "A-1" for n in (1, 2, 3)}
    assert len(svc.release_dead_torrents(history, dead, INVENTORY)) == 1


def test_only_movies_not_visited_for_seven_days_are_due_oldest_first(repo):
    history = {
        "/v/new": _movie("A-1", {"no_subtitle": 1}, visited=6),
        "/v/b": _movie("A-2", {"no_subtitle": 2}, visited=8),
        "/v/c": _movie("A-3", {"no_subtitle": 3}, visited=30),
    }
    dead = {_hash(1): "A-1", _hash(2): "A-2", _hash(3): "A-3"}
    entries = svc.release_dead_torrents(history, dead, INVENTORY)
    assert [e["href"] for e in entries] == ["/v/c", "/v/b"]
    assert history["/v/new"]["torrent_types"] == []  # released, just not fetched now


def test_unreadable_database_changes_nothing(repo, monkeypatch):
    @contextmanager
    def broken():
        raise RuntimeError("D1 down")
        yield

    history = {"/v/a": _movie("A-1", {"no_subtitle": 1})}
    monkeypatch.setattr(svc, "open_outcome_repo", broken)
    assert svc.load_dead_torrents() == {}
    assert svc.release_dead_torrents(history, {_hash(1): "A-1"}, INVENTORY) == []
    assert history["/v/a"]["torrent_types"] == ["no_subtitle"]


# --- spider: magnets on the page --------------------------------------------

def _page(*magnets):
    return SimpleNamespace(get_magnets_as_legacy=lambda: [
        {"href": _magnet(n), "name": "ABC-001", "tags": [], "size": size,
         "timestamp": "2026-01-01", "file_count": 1} for n, size in magnets])


def test_next_candidate_replaces_the_dead_one(repo):
    history = {"/v/a": _movie("ABC-001", {"no_subtitle": 1})}
    dead = {_hash(1): "ABC-001"}
    [entry] = svc.release_dead_torrents(history, dead, INVENTORY)
    links = svc.drop_dead_magnets({}, _page((1, "8GB"), (2, "5GB"), (3, "2GB")), dead, "1/1")
    assert links["no_subtitle"] == _magnet(2)

    plan = build_spider_ingestion_plan(
        ParsedMovie(href="/v/a", video_code="ABC-001", page_num=0, actor_name="",
                    actor_gender="", actor_link="", supporting_actors="",
                    magnet_links=links, entry=entry),
        history_data=history, phase=1, enable_redownload=True)
    assert plan.new_magnet_links == {"no_subtitle": _magnet(2)}


def test_page_without_dead_magnets_keeps_its_links():
    links = {"no_subtitle": "as parsed"}
    assert svc.drop_dead_magnets(links, _page((2, "5GB")), {_hash(1): ""}, "1/1") is links
    assert svc.drop_dead_magnets(links, None, {_hash(1): ""}, "1/1") is links
