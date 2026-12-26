"""BFR-052 #9 backfill: re-fetched detail pages fill ResolutionType / FileCount."""
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import apps.cli.ops.backfill_torrent_quality as cli
from javdb.spider.runtime import bulk
from javdb.storage.repos.history_repo import HistoryRepo

H1, H2, H3 = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture(autouse=True)
def guard_answers(monkeypatch):
    """What BulkGuard says before each batch, then "go on"; independent of the clock."""
    answers = []

    def check(_self):
        answer = answers.pop(0) if answers else 0
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(bulk.BulkGuard, "check", check)
    return answers


def _magnet(h):
    return f"magnet:?xt=urn:btih:{h}&dn=x"


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        f"""
        CREATE TABLE MovieHistory (Id INTEGER PRIMARY KEY, VideoCode TEXT, Href TEXT,
            HiResIndicator INTEGER, DateTimeUpdated TEXT);
        CREATE TABLE TorrentHistory (Id INTEGER PRIMARY KEY, MovieHistoryId INTEGER,
            MagnetUri TEXT, ResolutionType INTEGER, FileCount INTEGER,
            DateTimeCreated TEXT, DateTimeUpdated TEXT);
        INSERT INTO MovieHistory VALUES
            (1, 'AAA-001', '/v/a', 0, 'keep'),
            (2, 'BBB-002', '/v/b', 0, 'keep'),
            (3, 'CCC-003', '/v/c', 0, 'keep');
        INSERT INTO TorrentHistory VALUES
            (10, 1, '{_magnet(H1)}', NULL, 0, '2026-10-01', '2026-10-01'),
            (11, 1, '{_magnet(H2)}', 1080, 2, '2026-10-01', '2026-10-01'),  -- complete
            (20, 2, '{_magnet(H3)}', NULL, 0, '2026-01-01', '2026-01-01'),  -- before --since
            (30, 3, '{_magnet(H3)}', 3840, 0, '2026-10-02', NULL);  -- FileCount only
        """
    )
    return conn


def _page(*magnets):
    return SimpleNamespace(get_magnets_as_legacy=lambda: list(magnets))


PAGES = {
    "/v/a": _page({"href": _magnet(H1.upper()), "name": "AAA-001-4K.mp4", "tags": [], "file_count": 3}),
    "/v/c": _page({"href": _magnet(H3), "name": "CCC-003.mp4", "tags": ["高清"], "file_count": 5}),
}


def test_lists_rows_missing_quality_by_movie_cursor():
    conn = _db()
    rows = HistoryRepo.list_torrents_missing_quality(conn, since="2026-09-01", limit=1)
    assert [(r["MovieId"], r["TorrentId"]) for r in rows] == [(1, 10)]
    rows = HistoryRepo.list_torrents_missing_quality(conn, since="2026-09-01", after_id=1)
    assert [(r["MovieId"], r["TorrentId"]) for r in rows] == [(3, 30)]
    assert len(HistoryRepo.list_torrents_missing_quality(conn)) == 3  # no --since


def test_since_matches_rows_rewritten_after_creation():
    # An upsert rewrites ResolutionType/FileCount but keeps DateTimeCreated.
    conn = _db()
    conn.execute("UPDATE TorrentHistory SET DateTimeUpdated='2026-10-05' WHERE Id=20")
    rows = HistoryRepo.list_torrents_missing_quality(conn, since="2026-09-01")
    assert [(r["MovieId"], r["TorrentId"]) for r in rows] == [(1, 10), (2, 20), (3, 30)]


def test_plan_updates_fills_only_missing_values_by_info_hash():
    rows = [
        {"TorrentId": 10, "MagnetUri": _magnet(H1), "ResolutionType": None, "FileCount": 0},
        {"TorrentId": 30, "MagnetUri": _magnet(H3), "ResolutionType": 720, "FileCount": 0},
        {"TorrentId": 40, "MagnetUri": _magnet(H2), "ResolutionType": None, "FileCount": 0},
    ]
    page = [
        {"href": _magnet(H1), "name": "x-4K", "tags": [], "file_count": 3},
        {"href": _magnet(H3), "name": "x-1080", "tags": [], "file_count": 0},
    ]
    updates, unresolved = cli.plan_updates(rows, page)
    # Row 30: resolution kept, FileCount still unknown -> nothing to write.
    assert updates == [(10, 3840, 3)]
    assert unresolved == 1  # H2 is no longer on the page


def _run(conn, monkeypatch, argv):
    @contextmanager
    def fake_get_db(_path):
        yield conn

    def fake_fetch(movies, *, use_proxy, dry_run=True):
        for movie in movies:
            yield movie, PAGES.get(movie["Href"])

    monkeypatch.setattr(cli, "get_db", fake_get_db)
    return cli.run(cli._build_parser().parse_args(argv), fetch=fake_fetch)


def test_dry_run_writes_nothing(monkeypatch):
    conn = _db()
    stats = _run(conn, monkeypatch, ["--since", "2026-09-01"])
    assert stats["rows_updated"] == 2 and stats["next_after_id"] == 3
    assert conn.execute("SELECT ResolutionType, FileCount FROM TorrentHistory WHERE Id=10").fetchone()[:] == (None, 0)


def test_apply_updates_only_derived_columns_and_hires(monkeypatch):
    conn = _db()
    stats = _run(conn, monkeypatch, ["--since", "2026-09-01", "--apply", "--batch-size", "1"])
    assert (stats["count"], stats["rows_updated"], stats["fetch_failed"]) == (2, 2, 0)
    got = conn.execute(
        "SELECT Id, ResolutionType, FileCount, DateTimeUpdated FROM TorrentHistory ORDER BY Id"
    ).fetchall()
    assert [tuple(r) for r in got] == [
        (10, 3840, 3, "2026-10-01"), (11, 1080, 2, "2026-10-01"), (20, None, 0, "2026-01-01"),
        (30, 3840, 5, None),
    ]
    hires = conn.execute("SELECT Id, HiResIndicator FROM MovieHistory ORDER BY Id").fetchall()
    assert [tuple(r) for r in hires] == [(1, 1), (2, 0), (3, 1)]
    # Resumable: nothing left after the cursor.
    assert _run(conn, monkeypatch, ["--since", "2026-09-01", "--after-id", "3"])["count"] == 0


def test_fetch_failure_is_counted_and_cursor_advances(monkeypatch):
    conn = _db()
    conn.execute("UPDATE MovieHistory SET Href='/v/gone' WHERE Id=1")
    stats = _run(conn, monkeypatch, ["--since", "2026-09-01", "--apply"])
    assert stats["fetch_failed"] == 1 and stats["next_after_id"] == 3
    assert stats["failed_ids"] == [1]


def test_bulk_stop_keeps_the_cursor_and_is_not_an_error(monkeypatch, guard_answers, tmp_path):
    guard_answers += [0, bulk.BulkStop("proxy banned: a")]
    stats = _run(_db(), monkeypatch, ["--use-proxy", "--batch-size", "1", "--requests-so-far", "40"])
    assert (stats["count"], stats["next_after_id"]) == (1, 1)
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli, "run", lambda _a: stats)
    out = tmp_path / "out"
    assert cli.main(["--github-output", str(out)]) == 0
    assert out.read_text().splitlines() == [
        "count=1", "next_after_id=1", "requests_per_proxy=40", "stop_reason=proxy banned: a"]


def test_a_ban_in_the_last_batch_is_reported_too(monkeypatch, guard_answers):
    """The workflow starts a new process per --limit; that one cannot see this ban."""
    guard_answers += [0, bulk.BulkStop("proxy banned: a")]
    stats = _run(_db(), monkeypatch, ["--use-proxy", "--limit", "1"])
    assert stats["count"] == 1 and stats["stop_reason"] == "proxy banned: a"


def test_bulk_pause_waits_and_goes_on(monkeypatch, guard_answers):
    guard_answers += [1800.0]
    slept = []
    monkeypatch.setattr(cli.time, "sleep", slept.append)
    assert _run(_db(), monkeypatch, ["--use-proxy"])["count"] == 3
    assert slept == [1800.0]


def test_bulk_rules_do_not_apply_without_a_proxy(monkeypatch, guard_answers):
    guard_answers += [bulk.BulkStop("never asked")]
    stats = _run(_db(), monkeypatch, ["--no-proxy"])
    assert stats["count"] == 3 and "requests_per_proxy" not in stats


def test_main_prints_failed_movie_ids(monkeypatch, capsys):
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli, "run", lambda _a: {
        "count": 2, "fetch_failed": 2, "rows_updated": 0, "rows_unresolved": 0,
        "next_after_id": 9, "failed_ids": [4, 9]})
    assert cli.main(["--github-output", ""]) == 0
    assert "fetch_failed_ids=4,9" in capsys.readouterr().out


def test_fetch_movie_details_uses_the_spider_detail_backend(monkeypatch):
    import javdb.spider.app.run_service as run_service
    import javdb.spider.runtime.state as state
    from javdb.spider.fetch.fetch_engine import EngineResult

    acks = []

    class _Backend:
        def __init__(self):
            self.tasks = []
            self.shut = False

        def submit_task(self, task):
            self.tasks.append(task)

        def start(self):
            pass

        def mark_done(self):
            pass

        def results(self):
            for task in self.tasks:
                ok = task.url.endswith("/v/a")
                yield EngineResult(task=task, success=ok,
                                   data={"movie_detail": "DETAIL"} if ok else None,
                                   _ack_callback=lambda status, _c: acks.append(status))

        def shutdown(self, *, timeout=10):
            self.shut = True
            return []

    backend = _Backend()
    monkeypatch.setattr(run_service, "create_detail_backend", lambda **_k: backend)
    monkeypatch.setattr(state, "setup_proxy_pool", lambda _u: None)
    monkeypatch.setattr(state, "initialize_request_handler", lambda: None)

    movies = [{"Href": "/v/a"}, {"Href": "/v/b"}]
    seen = {}

    def _create(**kwargs):
        seen["dry_run"] = kwargs["runtime"].login.dry_run
        return backend

    monkeypatch.setattr(run_service, "create_detail_backend", _create)
    got = list(cli.fetch_movie_details(movies, use_proxy=False, dry_run=True))
    assert seen["dry_run"] is True  # ADR-063 D9: a dry run never sends the all-blocked email

    assert got == [(movies[0], "DETAIL"), (movies[1], None)]
    assert acks == ["reported", "failed"] and backend.shut
    assert state.get_active_runtime() is None


def test_plan_updates_never_matches_magnets_without_info_hash():
    # A NULL MagnetUri and a page magnet without xt=urn:btih both hash to None.
    rows = [{"TorrentId": 10, "MagnetUri": None, "ResolutionType": None, "FileCount": 0}]
    page = [{"href": "magnet:?dn=no-hash", "name": "x-4K", "tags": [], "file_count": 3}]
    assert cli.plan_updates(rows, page) == ([], 1)


def test_backfill_keeps_values_a_concurrent_writer_already_filled():
    conn = _db()
    conn.execute("UPDATE TorrentHistory SET ResolutionType=1080, FileCount=2 WHERE Id=10")
    HistoryRepo.backfill_torrent_quality(conn, 1, [(10, 3840, 3)])
    got = conn.execute("SELECT ResolutionType, FileCount FROM TorrentHistory WHERE Id=10").fetchone()
    assert tuple(got) == (1080, 2)
    # the planned 3840 was not stored, so the flag must not claim HiRes
    assert conn.execute("SELECT HiResIndicator FROM MovieHistory WHERE Id=1").fetchone()[0] == 0
    HistoryRepo.backfill_torrent_quality(conn, 3, [(30, 720, 7)])
    got = conn.execute("SELECT ResolutionType, FileCount FROM TorrentHistory WHERE Id=30").fetchone()
    assert tuple(got) == (3840, 7)  # missing FileCount filled, existing resolution kept


def test_apply_recomputes_hires_even_when_no_torrent_row_changes(monkeypatch):
    # Movie 3 already has ResolutionType 3840 but HiResIndicator 0, and the page
    # still reports 0 files: no row update, but the flag must still be fixed.
    conn = _db()
    monkeypatch.setitem(PAGES, "/v/c", _page(
        {"href": _magnet(H3), "name": "CCC-003.mp4", "tags": [], "file_count": 0}))
    stats = _run(conn, monkeypatch, ["--since", "2026-09-01", "--apply", "--after-id", "2"])
    assert (stats["count"], stats["rows_updated"]) == (1, 0)
    assert conn.execute("SELECT HiResIndicator FROM MovieHistory WHERE Id=3").fetchone()[0] == 1


class _FailOnce:
    """Autocommit-per-statement connection (like D1) whose first statement
    containing ``needle`` raises."""

    def __init__(self, conn, needle):
        self.conn, self.needle = conn, needle

    def execute(self, sql, params=()):
        if self.needle and self.needle in sql:
            self.needle = None
            raise RuntimeError("D1 request failed")
        return self.conn.execute(sql, params)


def test_failed_write_leaves_movie_a_candidate_so_a_rerun_fixes_hires(monkeypatch, caplog):
    for needle in ("UPDATE MovieHistory", "UPDATE TorrentHistory"):
        conn = _db()
        conn.isolation_level = None  # every statement commits on its own
        caplog.clear()
        stats = _run(_FailOnce(conn, needle), monkeypatch, ["--since", "2026-09-01", "--apply", "--limit", "1"])
        assert stats["write_failed_ids"] == [1], needle
        # The cursor moved past the movie, so the log must name the exact rerun.
        assert "--movie-ids 1 --apply" in caplog.text, needle
        assert "--recompute-hires --movie-ids 1 --apply" in caplog.text, needle
        rerun = _run(conn, monkeypatch, ["--since", "2026-09-01", "--apply", "--movie-ids", "1"])
        assert (rerun["count"], rerun["write_failed_ids"]) == (1, []), needle
        assert conn.execute("SELECT HiResIndicator FROM MovieHistory WHERE Id=1").fetchone()[0] == 1, needle
        got = conn.execute("SELECT ResolutionType, FileCount FROM TorrentHistory WHERE Id=10").fetchone()
        assert tuple(got) == (3840, 3), needle


class _RaceThenFailRecompute:
    """D1-like autocommit connection: a concurrent writer fills row 10 with
    1080 / 2 files just before the backfill's row update, and the final
    HiResIndicator recompute statement then fails once."""

    def __init__(self, conn):
        self.conn, self.raced, self.failed = conn, False, False

    def execute(self, sql, params=()):
        if "UPDATE TorrentHistory" in sql and not self.raced:
            self.raced = True
            self.conn.execute("UPDATE TorrentHistory SET ResolutionType=1080, FileCount=2 WHERE Id=10")
        if "HiResIndicator = EXISTS" in sql and not self.failed:
            self.failed = True
            raise RuntimeError("D1 request failed")
        return self.conn.execute(sql, params)


def test_recompute_hires_mode_repairs_flag_after_race_and_failed_final_recompute(monkeypatch):
    conn = _db()
    conn.isolation_level = None
    stats = _run(_RaceThenFailRecompute(conn), monkeypatch, ["--since", "2026-09-01", "--apply", "--limit", "1"])
    # The planned 3840 set the flag first, the concurrent 1080 was kept, then the
    # final recompute failed: the tool must report the movie, not hide it.
    assert stats["write_failed_ids"] == [1]
    assert conn.execute("SELECT HiResIndicator FROM MovieHistory WHERE Id=1").fetchone()[0] == 1
    # Every row of movie 1 is filled, so the main mode can no longer select it.
    assert all(r["MovieId"] != 1 for r in HistoryRepo.list_torrents_missing_quality(conn, since="2026-09-01"))

    dry = _run(conn, monkeypatch, ["--recompute-hires", "--since", "2026-09-01"])
    assert (dry["count"], dry["flags_fixed"]) == (2, 2)  # movies 1 and 3 (3840 row, flag 0)
    assert conn.execute("SELECT HiResIndicator FROM MovieHistory WHERE Id=1").fetchone()[0] == 1

    fixed = _run(conn, monkeypatch, ["--recompute-hires", "--since", "2026-09-01", "--apply", "--batch-size", "1"])
    assert (fixed["count"], fixed["flags_fixed"], fixed["write_failed_ids"]) == (2, 2, [])
    assert fixed["next_after_id"] == 3
    hires = conn.execute("SELECT Id, HiResIndicator FROM MovieHistory ORDER BY Id").fetchall()
    assert [tuple(r) for r in hires] == [(1, 0), (2, 0), (3, 1)]  # movie 2 is before --since
    assert _run(conn, monkeypatch, ["--recompute-hires", "--since", "2026-09-01", "--apply"])["flags_fixed"] == 0


def test_movie_ids_recovery_targets_the_failed_movie_not_the_next_candidate(monkeypatch):
    # Same race as above: movie 1 ends up fully filled with a stale flag while
    # movie 3 is still a missing-quality candidate.
    conn = _db()
    conn.isolation_level = None
    stats = _run(_RaceThenFailRecompute(conn), monkeypatch, ["--since", "2026-09-01", "--apply", "--limit", "1"])
    assert stats["write_failed_ids"] == [1]

    # The old "--after-id <id - 1> --limit 1" rerun selects the NEXT candidate,
    # movie 3, and reports count=1, so a count-based check would skip movie 1.
    old = _run(conn, monkeypatch, ["--since", "2026-09-01", "--after-id", "0", "--limit", "1"])
    assert (old["count"], old["next_after_id"]) == (1, 3)

    # --movie-ids selects exactly movie 1 in both modes.
    assert HistoryRepo.list_torrents_missing_quality(conn, since="2026-09-01", movie_ids=[1]) == []
    rerun = _run(conn, monkeypatch, ["--since", "2026-09-01", "--movie-ids", "1", "--apply"])
    assert (rerun["count"], rerun["write_failed_ids"]) == (0, [])
    fixed = _run(conn, monkeypatch, ["--recompute-hires", "--since", "2026-09-01", "--movie-ids", "1", "--apply"])
    assert (fixed["count"], fixed["flags_fixed"], fixed["write_failed_ids"]) == (1, 1, [])
    hires = conn.execute("SELECT Id, HiResIndicator FROM MovieHistory ORDER BY Id").fetchall()
    assert [tuple(r) for r in hires] == [(1, 0), (2, 0), (3, 0)]  # movie 3 untouched
    # Idempotent: always running it again is safe.
    again = _run(conn, monkeypatch, ["--recompute-hires", "--since", "2026-09-01", "--movie-ids", "1", "--apply"])
    assert again["flags_fixed"] == 0


def test_movie_ids_parse_comma_and_repeat_and_exclude_after_id(monkeypatch):
    args = cli._build_parser().parse_args(["--movie-ids", "1,3", "--movie-ids", "7"])
    assert args.movie_ids == [1, 3, 7]
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    try:
        cli.main(["--movie-ids", "1", "--after-id", "5"])
    except SystemExit as e:
        assert "--movie-ids" in str(e)
    else:
        raise AssertionError("--movie-ids with --after-id must be rejected")


@pytest.mark.parametrize("value", ["", ",", "0", "-3"])
def test_movie_ids_rejects_empty_or_non_positive_values(monkeypatch, value):
    # An empty "$IDS" must not silently drop the filter and touch every candidate.
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli, "run", lambda _a: pytest.fail("run() must not start"))
    with pytest.raises(SystemExit, match="--movie-ids"):
        cli.main(["--movie-ids", value, "--apply"])


def test_movie_ids_raise_the_limit_so_no_listed_id_is_cut_off(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli, "run", lambda a: seen.update(limit=a.limit) or {
        "count": 0, "fetch_failed": 0, "rows_updated": 0, "rows_unresolved": 0,
        "next_after_id": 0, "failed_ids": [], "write_failed_ids": []})
    cli.main(["--movie-ids", "1,2,3", "--limit", "2", "--github-output", ""])
    assert seen["limit"] == 3


def test_main_exits_non_zero_on_write_failures(monkeypatch, capsys):
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli, "run", lambda _a: {
        "count": 1, "fetch_failed": 0, "rows_updated": 0, "rows_unresolved": 0,
        "next_after_id": 1, "failed_ids": [], "write_failed_ids": [1]})
    assert cli.main(["--github-output", ""]) == 1
    assert "write_failed_ids=1" in capsys.readouterr().out


class _DualSwallows:
    """Non-strict DualConnection stand-in: the D1 side of the first statement
    containing ``needle`` fails, which only bumps ``d1_failure_count``."""

    def __init__(self, conn, needle):
        self.conn, self.needle, self.d1_failure_count = conn, needle, 0

    def execute(self, sql, params=()):
        if self.needle and self.needle in sql:
            self.needle = None
            self.d1_failure_count += 1
        return self.conn.execute(sql, params)


@pytest.mark.parametrize("argv, needle", [
    (["--apply", "--limit", "1"], "UPDATE TorrentHistory"),
    (["--apply", "--limit", "1"], "HiResIndicator = EXISTS"),
    (["--recompute-hires", "--apply", "--limit", "1", "--after-id", "2"], "HiResIndicator = EXISTS"),
])
def test_swallowed_dual_d1_write_failure_is_reported(monkeypatch, argv, needle):
    conn = _db()
    stats = _run(_DualSwallows(conn, needle), monkeypatch, ["--since", "2026-09-01", *argv])
    assert stats["write_failed_ids"] == [stats["next_after_id"]]
    assert stats.get("flags_fixed", 0) == 0
