"""Visit-only history stages carry the video code (BFR-051 empty VideoCode)."""
from types import SimpleNamespace

from javdb.spider.detail import runner


def _commit_visit(href, codes, monkeypatch):
    from javdb.storage.db import get_db
    from javdb.storage.db._db_reports import db_create_report_session
    from javdb.storage.db._db_history_write import (
        db_batch_update_last_visited, db_commit_session_history)
    sid = db_create_report_session(report_type="DailyReport", report_date="2026-11-21",
                                   csv_filename=f"{href[-3:]}.csv", write_mode="pending")
    db_batch_update_last_visited([href], session_id=sid, video_codes=codes)
    db_commit_session_history(sid)
    with get_db() as conn:
        return [r[0] for r in conn.execute(
            "SELECT VideoCode FROM MovieHistory WHERE Href LIKE ?", (f"%{href}",))]


def test_visit_only_new_movie_keeps_code(monkeypatch):
    assert _commit_visit("/v/nv1", {"/v/nv1": "NEW-001"}, monkeypatch) == ["NEW-001"]


def test_visit_only_repairs_empty_code(monkeypatch):
    assert _commit_visit("/v/nv2", None, monkeypatch) == [""]  # the old bug
    assert _commit_visit("/v/nv2", {"/v/nv2": "NEW-002"}, monkeypatch) == ["NEW-002"]


def _persist(entry, inventory, rclone_filter):
    return runner.persist_parsed_detail_result(
        entry=entry, phase=1, entry_index="1/1", history_data={}, history_file="",
        csv_path="", fieldnames=[], dry_run=True, use_history_for_saving=False,
        is_adhoc_mode=False, rclone_inventory=inventory, magnet_links={},
        movie_detail=SimpleNamespace(video_code="ABC-123"), rclone_filter=rclone_filter)


def test_code_less_entry_takes_code_from_detail_and_rclone_skips(monkeypatch):
    monkeypatch.setattr(runner, "should_skip_from_rclone", lambda code, inv, dd: code == "ABC-123")
    entry = {"href": "/v/x", "video_code": "", "page": 0}
    out = _persist(entry, {"ABC-123": ["owned"]}, rclone_filter=True)
    assert entry["video_code"] == "ABC-123"
    assert (out.status, out.skipped_history, out.visited_href) == ("skipped", 1, "/v/x")


def test_coded_entry_is_not_rechecked(monkeypatch):
    def boom(*a):
        raise AssertionError("coded entries were checked before the fetch")
    monkeypatch.setattr(runner, "should_skip_from_rclone", boom)
    entry = {"href": "/v/y", "video_code": "XYZ-1", "page": 0, "actor": "", "rate": "",
             "comment_number": "", "is_today_release": False, "is_yesterday_release": False}
    _persist(entry, {"XYZ-1": ["owned"]}, rclone_filter=True)
    assert entry["video_code"] == "XYZ-1"
