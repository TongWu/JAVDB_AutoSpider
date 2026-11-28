"""Backfill path: zero-torrent movie export + spider --href-file entries."""
import sqlite3
import sys
from contextlib import contextmanager

import pytest

from javdb.spider.fetch.index import href_file_index_result, load_href_file_entries
from javdb.storage.repos.history_repo import HistoryRepo


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE MovieHistory (Id INTEGER PRIMARY KEY, VideoCode TEXT, Href TEXT,
            DateTimeCreated TEXT, DateTimeUpdated TEXT);
        CREATE TABLE TorrentHistory (Id INTEGER PRIMARY KEY, MovieHistoryId INTEGER);
        INSERT INTO MovieHistory VALUES
            (1, 'OLD-001', '/v/old',   '2026-08-01 10:00:00', '2026-08-01 10:00:00'),
            (2, 'HAS-002', '/v/has',   '2026-09-10 10:00:00', '2026-09-10 10:00:00'),
            (3, 'ZER-003', '/v/zero3', '2026-09-08 10:00:00', '2026-09-08 10:00:00'),
            (4, 'ZER-004', '/v/zero4', '2026-06-01 10:00:00', '2026-10-01 10:00:00'),
            (5, 'ZER-005', '/v/zero5', '2026-11-01 10:00:00', NULL);
        INSERT INTO TorrentHistory VALUES (1, 2);
        """
    )
    return conn


def test_lists_zero_torrent_movies_since_in_id_order():
    rows = HistoryRepo.list_zero_torrent_movies(_db(), since="2026-09-07")
    # 1: before since; 2: owns a torrent; 4: created earlier but updated after.
    assert [r["Id"] for r in rows] == [3, 4, 5]


def test_after_id_and_limit_page_through():
    conn = _db()
    first = HistoryRepo.list_zero_torrent_movies(conn, since="2026-09-07", limit=2)
    rest = HistoryRepo.list_zero_torrent_movies(
        conn, since="2026-09-07", after_id=first[-1]["Id"], limit=2,
    )
    assert [r["Id"] for r in first] == [3, 4]
    assert [r["Id"] for r in rest] == [5]


def test_cli_writes_href_file_and_cursor(tmp_path, monkeypatch):
    import apps.cli.ops.backfill_hrefs as cli

    conn = _db()

    @contextmanager
    def fake_get_db(_path):
        yield conn

    monkeypatch.setattr(cli, "get_db", fake_get_db)
    out, gh = tmp_path / "hrefs.tsv", tmp_path / "gh_out"
    assert cli.main(["--output", str(out), "--limit", "2", "--github-output", str(gh)]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["/v/zero3\tZER-003", "/v/zero4\tZER-004"]
    assert gh.read_text(encoding="utf-8").splitlines() == ["count=2", "next_after_id=4"]

    gh.write_text("")
    cli.main(["--output", str(out), "--after-id", "5", "--github-output", str(gh)])
    assert out.read_text(encoding="utf-8") == ""
    assert gh.read_text(encoding="utf-8").splitlines() == ["count=0", "next_after_id=5"]


def test_href_file_entries(tmp_path):
    f = tmp_path / "hrefs.tsv"
    f.write_text(
        "# comment\n\n/v/aaa\tABC-001\nhttps://javdb.com/v/bbb\tABC-002\n/v/aaa\tDUP\n"
        "/v/nocode\n/actors/x\tX-1\n",
        encoding="utf-8",
    )
    entries = load_href_file_entries(str(f))
    # /v/nocode is kept with an empty code; the detail runner fills it from the page.
    assert [(e["href"], e["video_code"]) for e in entries] == [
        ("/v/aaa", "ABC-001"), ("/v/bbb", "ABC-002"), ("/v/nocode", "")]
    assert all(not e["is_yesterday_release"] and not e["is_today_release"] for e in entries)


def test_href_file_index_result_is_phase1_only(tmp_path):
    f = tmp_path / "hrefs.tsv"
    f.write_text("/v/aaa\tABC-001\n", encoding="utf-8")
    result = href_file_index_result(str(f), "out.csv", True, False, 10)
    assert [e["href"] for e in result["all_index_results_phase1"]] == ["/v/aaa"]
    assert result["all_index_results_phase2"] == []
    assert result["csv_path"] == "out.csv"


def test_cli_rejects_href_file_with_url(monkeypatch):
    from javdb.spider.app.cli import parse_arguments
    from javdb.spider.app.options import spider_options_from_args

    monkeypatch.setattr(sys, "argv", ["spider", "--href-file", "h.tsv"])
    opts = spider_options_from_args(parse_arguments())
    assert opts.href_file == "h.tsv" and opts.mode == "daily"

    monkeypatch.setattr(sys, "argv", ["spider", "--href-file", "h.tsv", "--url", "https://javdb.com/x"])
    with pytest.raises(SystemExit):
        parse_arguments()
