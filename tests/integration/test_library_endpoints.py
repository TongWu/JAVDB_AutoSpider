import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


# One anchor for seeds and assertions: a run that crosses UTC midnight must
# not seed one day and assert the next.
_NOW = datetime.now(timezone.utc)


def _days_ago_iso(days: int) -> str:
    """Seed dates relative to now: the trend cutoff is computed from the current
    UTC date, so hard-coded dates silently fall out of the window over time."""
    stamp = _NOW - timedelta(days=days)
    return stamp.strftime("%Y-%m-%dT00:00:00.000000Z")


def _days_ago_day(days: int) -> str:
    return (_NOW - timedelta(days=days)).strftime("%Y-%m-%d")


@pytest.fixture(autouse=True, scope="module")
def _ensure_db_initialized():
    from javdb.storage.db import init_db
    init_db()


@pytest.fixture
def seeded_outcomes(_isolate_sqlite):
    """Seed AcquisitionOutcome rows; return the patched operations db_path."""
    db_path = _isolate_sqlite
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO AcquisitionOutcome
                (qb_hash, href, video_code, category, state, queued_at, completed_at,
                 last_seen_at, state_changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("h1", "/v/a", "AAA-001", "subtitle", "queued",
                 _days_ago_iso(40), None, _days_ago_iso(40), _days_ago_iso(40)),
                ("h2", "/v/b", "BBB-002", "no_subtitle", "downloading",
                 _days_ago_iso(39), None, _days_ago_iso(39), _days_ago_iso(39)),
                ("h3", "/v/c", "CCC-003", "subtitle", "completed",
                 _days_ago_iso(38), _days_ago_iso(37), _days_ago_iso(37),
                 _days_ago_iso(37)),
                # Last seen alive 36 days ago, transitioned to stalled a week
                # later: the trend must plot it on the transition day, not on
                # last_seen_at.
                ("h4", "/v/d", "DDD-004", "subtitle", "stalled",
                 _days_ago_iso(41), None, _days_ago_iso(36), _days_ago_iso(29)),
            ],
        )
        conn.commit()
    return db_path


def test_summary_counts_by_state(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/summary")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "queued": 1, "downloading": 1, "completed": 1,
        "stalled": 1, "failed": 0, "offloaded": 0, "total": 4,
    }


@pytest.mark.usefixtures("_isolate_sqlite")
def test_summary_empty_table_is_all_zero(admin_client):
    r = admin_client.get("/api/library/acquisition/summary")
    assert r.status_code == 200
    assert r.json() == {
        "queued": 0, "downloading": 0, "completed": 0,
        "stalled": 0, "failed": 0, "offloaded": 0, "total": 0,
    }


def test_summary_counts_offloaded(admin_client, _isolate_sqlite):
    # BFR-052: a torrent moved to PikPak is 'offloaded', its own KPI bucket.
    with sqlite3.connect(_isolate_sqlite) as conn:
        conn.execute(
            "INSERT INTO AcquisitionOutcome (qb_hash, href, state) "
            "VALUES ('o1', '/v/o1', 'offloaded')"
        )
        conn.commit()
    r = admin_client.get("/api/library/acquisition/summary")
    assert r.status_code == 200
    assert r.json()["offloaded"] == 1
    assert r.json()["total"] == 1


def test_recent_returns_rows_newest_first(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/recent")
    assert r.status_code == 200
    items = r.json()
    assert [i["qb_hash"] for i in items] == ["h3", "h2", "h1", "h4"]
    assert set(items[0].keys()) == {
        "qb_hash", "video_code", "href", "category", "state",
        "queued_at", "completed_at", "last_seen_at",
    }


def test_recent_state_filter(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/recent", params={"state": "completed"})
    assert r.status_code == 200
    items = r.json()
    assert [i["qb_hash"] for i in items] == ["h3"]


def test_recent_rejects_unknown_state(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/recent", params={"state": "bogus"})
    assert r.status_code == 400
    # Pin the documented 400 contract: {"detail": {"error": {code, message}}}.
    # FastAPI wraps HTTPException(detail=...) under a top-level "detail" key.
    error = r.json()["detail"]["error"]
    assert error["code"] == "library.invalid_state"
    assert isinstance(error["message"], str) and error["message"]


def test_recent_accepts_in_library_state(admin_client, seeded_outcomes):
    # in_library is Phase-2-gated but a valid enum value — must not 400.
    r = admin_client.get("/api/library/acquisition/recent", params={"state": "in_library"})
    assert r.status_code == 200
    assert r.json() == []


def test_trend_groups_terminal_states_by_day(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/trend", params={"period": "90d"})
    assert r.status_code == 200
    points = r.json()
    by_date = {p["date"]: p for p in points}
    assert by_date[_days_ago_day(37)]["completed"] == 1
    # Grouped on the transition day (29 days ago), NOT on last_seen_at (36).
    assert by_date[_days_ago_day(29)]["stalled"] == 1
    assert _days_ago_day(36) not in by_date
    # The still-downloading row is not a terminal state at all.
    assert _days_ago_day(39) not in by_date


def test_trend_rejects_bad_period(admin_client, seeded_outcomes):
    r = admin_client.get("/api/library/acquisition/trend", params={"period": "5h"})
    assert r.status_code == 400
    # Same documented 400 envelope as recent (library.invalid_period).
    error = r.json()["detail"]["error"]
    assert error["code"] == "library.invalid_period"
    assert isinstance(error["message"], str) and error["message"]


def test_endpoints_require_auth(anon_client):
    for path in (
        "/api/library/acquisition/summary",
        "/api/library/acquisition/recent",
        "/api/library/acquisition/trend",
    ):
        assert anon_client.get(path).status_code in (401, 403)


def test_summary_in_library_counts_toward_total_only(admin_client, _isolate_sqlite):
    # in_library is Phase-2-gated: rows count toward total (COUNT(*)) but appear
    # in no named KPI bucket. Pin this intentional divergence.
    with sqlite3.connect(_isolate_sqlite) as conn:
        conn.executemany(
            """
            INSERT INTO AcquisitionOutcome
                (qb_hash, href, video_code, category, state, queued_at, completed_at,
                 last_seen_at, state_changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("c1", "/v/c1", "CCC-1", "subtitle", "completed",
                 _days_ago_iso(38), _days_ago_iso(37), _days_ago_iso(37),
                 _days_ago_iso(37)),
                ("il1", "/v/il1", "ILL-1", "subtitle", "in_library",
                 _days_ago_iso(38), _days_ago_iso(37), _days_ago_iso(37),
                 _days_ago_iso(37)),
            ],
        )
        conn.commit()
    r = admin_client.get("/api/library/acquisition/summary")
    assert r.status_code == 200
    body = r.json()
    named_sum = (
        body["queued"] + body["downloading"] + body["completed"]
        + body["stalled"] + body["failed"]
    )
    assert body["completed"] == 1
    assert named_sum == 1
    assert body["total"] == 2  # in_library counts toward total, not a named bucket
