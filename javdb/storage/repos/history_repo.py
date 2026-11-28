"""History-related SQLite helpers used by `javdb.storage.db`."""

from __future__ import annotations

import base64
import csv
import io
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Tuple

from javdb.parsing.common import (
    normalize_javdb_href_path,
    movie_href_lookup_values,
    javdb_absolute_url,
    absolutize_supporting_actors_json,
)
from javdb.infra.config import cfg
from javdb.spider.contracts import indicators_to_category as _indicators_to_category


def _normalize_date_bound(value: str, *, is_end: bool) -> str:
    """Normalize a date/datetime string to the DB format ``YYYY-MM-DD HH:MM:SS``.

    Accepts:
    - Full ISO 8601 datetime: ``2026-01-01T10:00:00Z``, ``2026-01-01T10:00:00``,
      with optional timezone offset or fractional seconds.
    - Space-separated datetime already in DB format: ``2026-01-01 10:00:00``.
    - Date-only: ``2026-01-01``.  ``is_end=False`` → ``00:00:00``;
      ``is_end=True`` → ``23:59:59`` (inclusive of the whole day).

    Raises:
        ValueError: If the input cannot be parsed as a recognisable date/datetime.
    """
    v = value.strip()
    # Date-only: exactly 10 chars matching YYYY-MM-DD, no time component
    if len(v) == 10 and v[4] == "-" and v[7] == "-":
        try:
            dt = datetime.strptime(v, "%Y-%m-%d")
            if is_end:
                return dt.strftime("%Y-%m-%d 23:59:59")
            return dt.strftime("%Y-%m-%d 00:00:00")
        except ValueError:
            pass
    # Normalize a trailing 'Z' to an explicit UTC offset. datetime.fromisoformat
    # (3.11+) accepts both the 'T' and space separators and a timezone offset.
    iso = (v[:-1] + "+00:00") if v.endswith("Z") else v
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        raise ValueError(f"invalid date: {value!r}")
    # A timezone-aware input is converted to UTC and made naive so the SQL
    # comparison matches the DB's UTC-naive datetime strings — truncating the
    # offset (the previous behaviour) silently mis-shifted cross-timezone input.
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def load_history_joined(conn) -> Dict[str, dict]:
    """Load MovieHistory+TorrentHistory in one LEFT JOIN query."""
    rows = conn.execute(
        """
        SELECT
            m.Id AS MovieId,
            m.VideoCode,
            m.Href,
            m.ActorName,
            m.ActorGender,
            m.ActorLink,
            m.SupportingActors,
            m.DateTimeCreated AS MovieDateTimeCreated,
            m.DateTimeUpdated AS MovieDateTimeUpdated,
            m.DateTimeVisited,
            m.PerfectMatchIndicator,
            m.HiResIndicator,
            t.SubtitleIndicator,
            t.CensorIndicator,
            t.MagnetUri,
            t.Size,
            t.FileCount,
            t.ResolutionType,
            t.DateTimeCreated AS TorrentDateTimeCreated,
            t.DateTimeUpdated AS TorrentDateTimeUpdated
        FROM MovieHistory m
        LEFT JOIN TorrentHistory t ON t.MovieHistoryId = m.Id
        ORDER BY m.Id
        """
    ).fetchall()

    history: Dict[str, dict] = {}
    for row in rows:
        r = dict(row)
        href = normalize_javdb_href_path(r["Href"]) or r["Href"]
        item = history.get(href)
        if item is None:
            item = {
                "VideoCode": r.get("VideoCode", ""),
                "DateTimeCreated": r.get("MovieDateTimeCreated", ""),
                "DateTimeUpdated": r.get("MovieDateTimeUpdated", ""),
                "DateTimeVisited": r.get("DateTimeVisited", ""),
                "PerfectMatchIndicator": bool(r.get("PerfectMatchIndicator", 0)),
                "HiResIndicator": bool(r.get("HiResIndicator", 0)),
                "ActorName": r.get("ActorName"),
                "ActorGender": r.get("ActorGender"),
                "ActorLink": r.get("ActorLink"),
                "SupportingActors": r.get("SupportingActors"),
                "torrent_types": [],
                "torrents": {},
            }
            history[href] = item

        if r.get("SubtitleIndicator") is None or r.get("CensorIndicator") is None:
            continue

        sub = int(r["SubtitleIndicator"])
        cen = int(r["CensorIndicator"])
        cat = _indicators_to_category(sub, cen)
        item["torrent_types"].append(cat)
        item["torrents"][(sub, cen)] = {
            "MagnetUri": r.get("MagnetUri", ""),
            "Size": r.get("Size", ""),
            "FileCount": r.get("FileCount", 0),
            "ResolutionType": r.get("ResolutionType"),
            "DateTimeCreated": r.get("TorrentDateTimeCreated", ""),
            "DateTimeUpdated": r.get("TorrentDateTimeUpdated", ""),
        }
    return history


def _has_meaningful_actor_data(an: str, al: str, sup: str) -> bool:
    """True when at least one actor field carries real content (not just ``'[]'``)."""
    if an.strip():
        return True
    if al.strip():
        return True
    s = sup.strip()
    return bool(s and s != '[]')


def batch_update_movie_actors(
    conn,
    updates: List[Tuple[str, str, str, str, str]],
    *,
    session_id: Optional[str] = None,
) -> int:
    """Batch update actor fields using executemany.

    Entries with no meaningful actor data (empty name/link and only ``'[]'``
    supporting actors) are silently skipped to avoid overwriting existing
    good data with empty values.

    When *session_id* is set, each affected MovieHistory row also gets
    ``SessionId=?`` stamped.
    """
    if not updates:
        return 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    base_url = cfg('BASE_URL', 'https://javdb.com')
    payload = []
    for href, an, ag, al, sup in updates:
        if not _has_meaningful_actor_data(an, al, sup):
            continue
        path_href, abs_href = movie_href_lookup_values(href, base_url)
        if not path_href and not abs_href:
            path_href = href
            abs_href = href
        payload.append((
            an,
            ag,
            javdb_absolute_url(al, base_url) if al else al,
            absolutize_supporting_actors_json(sup, base_url) if sup else sup,
            now,
            path_href,
            abs_href,
        ))
    if not payload:
        return 0

    if session_id is not None:
        before = conn.total_changes
        ext_payload = [
            (an, ag, al, sup, now_v, session_id, p, a)
            for (an, ag, al, sup, now_v, p, a) in payload
        ]
        conn.executemany(
            """
            UPDATE MovieHistory
            SET ActorName=?, ActorGender=?, ActorLink=?, SupportingActors=?,
                DateTimeUpdated=?, SessionId=?
            WHERE Href IN (?, ?)
            """,
            ext_payload,
        )
        return conn.total_changes - before

    before = conn.total_changes
    conn.executemany(
        """
        UPDATE MovieHistory
        SET ActorName=?, ActorGender=?, ActorLink=?, SupportingActors=?, DateTimeUpdated=?
        WHERE Href IN (?, ?)
        """,
        payload,
    )
    return conn.total_changes - before


# ── Filter helpers (Issue 3) ──────────────────────────────────────────


def _build_movie_filters(
    *,
    q: Optional[str] = None,
    actor: Optional[str] = None,
    perfect_match: Optional[bool] = None,
    hi_res: Optional[bool] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    cursor_id: Optional[int] = None,
) -> Tuple[str, List]:
    """Build the WHERE clause and params list for MovieHistory queries.

    The ``cursor_id`` arg is the already-decoded integer Id (not the raw
    base64 cursor); callers must decode the cursor before calling.

    Raises:
        ValueError: Propagated from ``_normalize_date_bound`` on bad dates.
    """
    wheres: List[str] = []
    params: List = []

    if cursor_id is not None:
        wheres.append("m.Id > ?")
        params.append(cursor_id)

    if q is not None:
        like = f"%{q}%"
        wheres.append(
            "(m.VideoCode LIKE ? OR m.ActorName LIKE ? OR m.SupportingActors LIKE ?)"
        )
        params.extend([like, like, like])

    if actor is not None:
        wheres.append("m.ActorName = ?")
        params.append(actor)

    if perfect_match is not None:
        wheres.append("m.PerfectMatchIndicator = ?")
        params.append(1 if perfect_match else 0)

    if hi_res is not None:
        wheres.append("m.HiResIndicator = ?")
        params.append(1 if hi_res else 0)

    if session_id is not None:
        wheres.append("m.SessionId = ?")
        params.append(session_id)

    if date_from is not None:
        wheres.append("m.DateTimeCreated >= ?")
        params.append(_normalize_date_bound(date_from, is_end=False))

    if date_to is not None:
        wheres.append("m.DateTimeCreated <= ?")
        params.append(_normalize_date_bound(date_to, is_end=True))

    where_clause = ("WHERE " + " AND ".join(wheres)) if wheres else ""
    return where_clause, params


def _build_torrent_filters(
    *,
    q: Optional[str] = None,
    resolution_type: Optional[int] = None,
    has_subtitle: Optional[bool] = None,
    uncensored: Optional[bool] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    cursor_id: Optional[int] = None,
) -> Tuple[str, List]:
    """Build the WHERE clause and params list for TorrentHistory queries.

    Raises:
        ValueError: Propagated from ``_normalize_date_bound`` on bad dates.
    """
    wheres: List[str] = []
    params: List = []

    if cursor_id is not None:
        wheres.append("t.Id > ?")
        params.append(cursor_id)

    if q is not None:
        like = f"%{q}%"
        wheres.append("m.VideoCode LIKE ?")
        params.append(like)

    if resolution_type is not None:
        wheres.append("t.ResolutionType = ?")
        params.append(resolution_type)

    if has_subtitle is not None:
        wheres.append("t.SubtitleIndicator = ?")
        params.append(1 if has_subtitle else 0)

    if uncensored is not None:
        if uncensored:
            wheres.append("t.CensorIndicator = 0")
        else:
            wheres.append("t.CensorIndicator != 0")

    if session_id is not None:
        wheres.append("t.SessionId = ?")
        params.append(session_id)

    if date_from is not None:
        wheres.append("t.DateTimeCreated >= ?")
        params.append(_normalize_date_bound(date_from, is_end=False))

    if date_to is not None:
        wheres.append("t.DateTimeCreated <= ?")
        params.append(_normalize_date_bound(date_to, is_end=True))

    where_clause = ("WHERE " + " AND ".join(wheres)) if wheres else ""
    return where_clause, params


def build_movie_count(
    *,
    q: Optional[str] = None,
    actor: Optional[str] = None,
    perfect_match: Optional[bool] = None,
    hi_res: Optional[bool] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    cursor_id: Optional[int] = None,
) -> Tuple[str, List]:
    where_clause, params = _build_movie_filters(
        q=q,
        actor=actor,
        perfect_match=perfect_match,
        hi_res=hi_res,
        session_id=session_id,
        date_from=date_from,
        date_to=date_to,
        cursor_id=cursor_id,
    )
    sql = f"SELECT MIN(COUNT(*), 10000) AS cnt FROM MovieHistory m {where_clause}"
    return sql, params


def build_torrent_count(
    *,
    q: Optional[str] = None,
    resolution_type: Optional[int] = None,
    has_subtitle: Optional[bool] = None,
    uncensored: Optional[bool] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    cursor_id: Optional[int] = None,
) -> Tuple[str, List]:
    where_clause, params = _build_torrent_filters(
        q=q,
        resolution_type=resolution_type,
        has_subtitle=has_subtitle,
        uncensored=uncensored,
        session_id=session_id,
        date_from=date_from,
        date_to=date_to,
        cursor_id=cursor_id,
    )
    sql = (
        "SELECT MIN(COUNT(*), 10000) AS cnt "
        "FROM TorrentHistory t "
        "JOIN MovieHistory m ON m.Id = t.MovieHistoryId "
        f"{where_clause}"
    )
    return sql, params


# ── HistoryRepo (ADR-005 PR-1) ────────────────────────────────────────
#
# A typed surface over the write-domain function family in
# ``javdb/storage/db/db_history_read.py`` and
# ``db_history_write.py``. PR-1 is purely additive: every method is a
# thin delegate to the existing ``db_*`` function. Callers can adopt
# ``HistoryRepo`` at their own pace; the function family stays the
# source of truth until ADR-005 PR-2 inlines the SQL here and retires
# the functions.
#
# Pattern: ``HistoryRepo(*, db_path=None)`` per ADR-005 amendment 2 —
# the underlying function family already opens its own conn from
# ``db_path``; the Repo carries no per-call state. ``session_id`` flows
# explicitly through every method that needs it (D5 goal preserved).


class HistoryRepo:
    """Thin typed wrapper over the History domain (`history.db`).

    Method-for-method delegation to the ``db_*`` function family in
    ``javdb/storage/db/db_history_*.py``. Establishes the interface
    surface so callers can migrate incrementally; PR-2 will inline the
    SQL here and retire the underlying functions.

    Construction takes an optional ``db_path`` override and an optional
    ``session_id``. Writes resolve their session as **explicit arg >
    constructor-bound session > raise** (ADR-046 D2) — the process-global
    is never read. Methods that take an explicit ``session_id``
    (``commit_session``, ``resume_finalizing_session``, ``stage_*``,
    ``pending_session_stats``) still let one Repo service a sweep over many
    sessions; the bulk ``batch_update_*`` writes use the bound session.
    """

    def __init__(
        self, *, db_path: Optional[str] = None, session_id: Optional[str] = None,
    ) -> None:
        self._db_path = db_path
        self._session_id = session_id

    def _require_session(self, explicit: Optional[str] = None) -> str:
        """Resolve the session for a write: explicit arg > bound session > raise.

        The process-global ``get_active_session_id()`` is never consulted
        (ADR-046 D2).
        """
        sid = explicit if explicit is not None else self._session_id
        if not sid:
            raise RuntimeError(
                "HistoryRepo write requires a session_id "
                "(pass it, or bind via HistoryRepo(session_id=...))"
            )
        return sid

    # ── Reads (no session_id required) ────────────────────────────

    def load_history(
        self, *, phase: Optional[int] = None,
    ) -> Dict[str, dict]:
        """Load full MovieHistory + TorrentHistory state, keyed by Href."""
        from javdb.storage.db._db_history_read import db_load_history
        return db_load_history(db_path=self._db_path, phase=phase)

    def load_history_snapshot(
        self, session_id: Optional[str],
    ) -> Dict[str, dict]:
        """Load history + this session's Pending overlay (for spider reads)."""
        from javdb.storage.db._db_history_read import db_load_history_snapshot
        return db_load_history_snapshot(
            session_id=session_id, db_path=self._db_path,
        )

    def check_torrent_in_history(
        self, href: str, torrent_type: str,
    ) -> bool:
        """True iff ``(href, torrent_type)`` already lives in TorrentHistory."""
        from javdb.storage.db._db_history_read import db_check_torrent_in_history
        return db_check_torrent_in_history(
            href=href, torrent_type=torrent_type, db_path=self._db_path,
        )

    def get_all_history_records(self) -> list:
        """All MovieHistory rows as plain dicts (forensic / export use)."""
        from javdb.storage.db._db_history_read import db_get_all_history_records
        return db_get_all_history_records(db_path=self._db_path)

    # ── Writes (session_id required) ──────────────────────────────

    def stage_history_write(
        self, session_id: str, kind: str, payload: Dict,
    ) -> str:
        """Append a pending movie/torrent history row. Returns Seq."""
        from javdb.storage.db._db_history_write import db_stage_history_write
        return db_stage_history_write(
            session_id=session_id, kind=kind, payload=payload,
            db_path=self._db_path,
        )

    def stage_movie(self, session_id: str, payload: Dict) -> str:
        """Append a row to PendingMovieHistoryWrites. Returns Seq."""
        return self.stage_history_write(session_id, "movie", payload)

    def stage_torrent(self, session_id: str, payload: Dict) -> str:
        """Append a row to PendingTorrentHistoryWrites. Returns Seq."""
        return self.stage_history_write(session_id, "torrent", payload)

    def commit_session(self, session_id: str, **kwargs) -> dict:
        """Drain Pending* tables into live MovieHistory / TorrentHistory."""
        from javdb.storage.db._db_history_write import db_commit_session_history
        return db_commit_session_history(session_id, **kwargs)

    def resume_finalizing_session(self, session_id: str, **kwargs) -> dict:
        """Idempotently finish a session left in ``Status='finalizing'``."""
        from javdb.storage.db._db_history_write import db_resume_finalizing_session
        return db_resume_finalizing_session(session_id, **kwargs)

    def pending_session_stats(self, session_id: str) -> dict[str, int]:
        """Snapshot pending-table counts for *session_id* (Phase 2 verify).

        Queries the **history** DB (``PendingMovieHistoryWrites`` /
        ``PendingTorrentHistoryWrites``), so it lives on the history-owned
        Repo: ``self._db_path`` is the history DB path. (Not on
        ``SessionLifecycleRepo``, whose ``db_path`` is the reports/session DB
        — threading that here would mis-route the query.)
        """
        from javdb.storage.db._db_reports import db_pending_session_stats
        return db_pending_session_stats(session_id, db_path=self._db_path)

    def batch_update_last_visited(
        self, hrefs: List[str], video_codes: Optional[dict] = None,
    ) -> int:
        """Bump LastVisited on each href; staging-aware under pending mode."""
        from javdb.storage.db._db_history_write import db_batch_update_last_visited
        kwargs = {"video_codes": video_codes} if video_codes else {}
        return db_batch_update_last_visited(
            hrefs,
            db_path=self._db_path,
            session_id=self._require_session(),
            **kwargs,
        )

    def batch_update_movie_actors(
        self, updates: List[Tuple[str, str, str, str, str]],
    ) -> int:
        """Bulk overwrite actor fields, preserving pending-mode staging."""
        # The db.py facade owns pending-mode staging for actor-only writes.
        from javdb.storage.db._db_history_write import db_batch_update_movie_actors
        return db_batch_update_movie_actors(
            updates,
            db_path=self._db_path,
            session_id=self._require_session(),
        )

    # ── Search / export (Phase 2, Task 1) ────────────────────────────

    def search_movies(
        self,
        *,
        q: Optional[str] = None,
        actor: Optional[str] = None,
        perfect_match: Optional[bool] = None,
        hi_res: Optional[bool] = None,
        session_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: int = 50,
    ) -> Tuple[List[dict], Optional[str], int]:
        """Search MovieHistory with optional filters and keyset pagination.

        Returns (items, next_cursor, total_estimate).
        - items: list of dicts with DB column names + torrent_count.
        - next_cursor: base64-encoded Id of the last returned row, or None.
        - total_estimate: COUNT(*) with same WHERE, capped at 10000.

        Raises:
            ValueError: On malformed cursor or unparseable date bounds.
        """
        from javdb.storage.db import get_db, HISTORY_DB_PATH

        cursor_id: Optional[int] = None
        if cursor is not None:
            try:
                cursor_id = int(base64.b64decode(cursor).decode())
            except Exception:
                raise ValueError("invalid cursor")

        count_sql, params = build_movie_count(
            q=q,
            actor=actor,
            perfect_match=perfect_match,
            hi_res=hi_res,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
            cursor_id=cursor_id,
        )
        where_clause, _ = _build_movie_filters(
            q=q,
            actor=actor,
            perfect_match=perfect_match,
            hi_res=hi_res,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
            cursor_id=cursor_id,
        )

        data_sql = f"""
            SELECT
                m.Id,
                m.VideoCode,
                m.Href,
                m.ActorName,
                m.ActorGender,
                m.SupportingActors,
                m.PerfectMatchIndicator,
                m.HiResIndicator,
                m.DateTimeCreated,
                m.DateTimeUpdated,
                m.SessionId,
                COUNT(t.Id) AS torrent_count
            FROM MovieHistory m
            LEFT JOIN TorrentHistory t ON t.MovieHistoryId = m.Id
            {where_clause}
            GROUP BY m.Id
            ORDER BY m.Id
            LIMIT ?
        """

        fetch_limit = limit + 1
        with get_db(self._db_path or HISTORY_DB_PATH) as conn:
            total = conn.execute(count_sql, params).fetchone()[0]
            rows = conn.execute(data_sql, params + [fetch_limit]).fetchall()

        items = [dict(r) for r in rows]
        has_more = len(items) > limit
        if has_more:
            items = items[:limit]

        next_cursor: Optional[str] = None
        if has_more and items:
            next_cursor = base64.b64encode(str(items[-1]["Id"]).encode()).decode()

        return items, next_cursor, int(total)

    def search_torrents(
        self,
        *,
        q: Optional[str] = None,
        resolution_type: Optional[int] = None,
        has_subtitle: Optional[bool] = None,
        uncensored: Optional[bool] = None,
        session_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: int = 50,
    ) -> Tuple[List[dict], Optional[str], int]:
        """Search TorrentHistory (JOINed with MovieHistory) with keyset pagination.

        Returns (items, next_cursor, total_estimate).

        Raises:
            ValueError: On malformed cursor or unparseable date bounds.
        """
        from javdb.storage.db import get_db, HISTORY_DB_PATH

        cursor_id: Optional[int] = None
        if cursor is not None:
            try:
                cursor_id = int(base64.b64decode(cursor).decode())
            except Exception:
                raise ValueError("invalid cursor")

        count_sql, params = build_torrent_count(
            q=q,
            resolution_type=resolution_type,
            has_subtitle=has_subtitle,
            uncensored=uncensored,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
            cursor_id=cursor_id,
        )
        where_clause, _ = _build_torrent_filters(
            q=q,
            resolution_type=resolution_type,
            has_subtitle=has_subtitle,
            uncensored=uncensored,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
            cursor_id=cursor_id,
        )
        data_sql = f"""
            SELECT
                t.Id,
                m.VideoCode AS movie_video_code,
                m.Href AS movie_href,
                t.MagnetUri,
                t.Size,
                t.SubtitleIndicator,
                t.CensorIndicator,
                t.ResolutionType,
                t.FileCount,
                t.DateTimeCreated,
                t.SessionId
            FROM TorrentHistory t
            JOIN MovieHistory m ON m.Id = t.MovieHistoryId
            {where_clause}
            ORDER BY t.Id
            LIMIT ?
        """

        fetch_limit = limit + 1
        with get_db(self._db_path or HISTORY_DB_PATH) as conn:
            total = conn.execute(count_sql, params).fetchone()[0]
            rows = conn.execute(data_sql, params + [fetch_limit]).fetchall()

        items = [dict(r) for r in rows]
        has_more = len(items) > limit
        if has_more:
            items = items[:limit]

        next_cursor: Optional[str] = None
        if has_more and items:
            next_cursor = base64.b64encode(str(items[-1]["Id"]).encode()).decode()

        return items, next_cursor, int(total)

    def export_movies_csv(
        self,
        *,
        q: Optional[str] = None,
        actor: Optional[str] = None,
        perfect_match: Optional[bool] = None,
        hi_res: Optional[bool] = None,
        session_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> Iterator[str]:
        """Yield CSV rows for MovieHistory (header first, no pagination limit).

        Each yielded string is one CSV line (newline included).
        Rows are streamed lazily — the DB connection stays open during iteration.

        Raises:
            ValueError: On unparseable date bounds.
        """
        from javdb.storage.db import get_db, HISTORY_DB_PATH

        where_clause, params = _build_movie_filters(
            q=q,
            actor=actor,
            perfect_match=perfect_match,
            hi_res=hi_res,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
        )

        sql = f"""
            SELECT
                m.Id,
                m.VideoCode,
                m.Href,
                m.ActorName,
                m.ActorGender,
                m.SupportingActors,
                m.PerfectMatchIndicator,
                m.HiResIndicator,
                m.DateTimeCreated,
                m.DateTimeUpdated,
                m.SessionId,
                COUNT(t.Id) AS torrent_count
            FROM MovieHistory m
            LEFT JOIN TorrentHistory t ON t.MovieHistoryId = m.Id
            {where_clause}
            GROUP BY m.Id
            ORDER BY m.Id
        """

        columns = [
            "Id", "VideoCode", "Href", "ActorName", "ActorGender",
            "SupportingActors", "PerfectMatchIndicator", "HiResIndicator",
            "DateTimeCreated", "DateTimeUpdated", "SessionId", "torrent_count",
        ]

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(columns)
        yield buf.getvalue()

        with get_db(self._db_path or HISTORY_DB_PATH) as conn:
            for row in conn.execute(sql, params):
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([dict(row).get(c) for c in columns])
                yield buf.getvalue()

    def export_torrents_csv(
        self,
        *,
        q: Optional[str] = None,
        resolution_type: Optional[int] = None,
        has_subtitle: Optional[bool] = None,
        uncensored: Optional[bool] = None,
        session_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> Iterator[str]:
        """Yield CSV rows for TorrentHistory (header first, no pagination limit).

        Each yielded string is one CSV line (newline included).
        Rows are streamed lazily — the DB connection stays open during iteration.

        Raises:
            ValueError: On unparseable date bounds.
        """
        from javdb.storage.db import get_db, HISTORY_DB_PATH

        where_clause, params = _build_torrent_filters(
            q=q,
            resolution_type=resolution_type,
            has_subtitle=has_subtitle,
            uncensored=uncensored,
            session_id=session_id,
            date_from=date_from,
            date_to=date_to,
        )

        sql = f"""
            SELECT
                t.Id,
                m.VideoCode AS movie_video_code,
                m.Href AS movie_href,
                t.MagnetUri,
                t.Size,
                t.SubtitleIndicator,
                t.CensorIndicator,
                t.ResolutionType,
                t.FileCount,
                t.DateTimeCreated,
                t.SessionId
            FROM TorrentHistory t
            JOIN MovieHistory m ON m.Id = t.MovieHistoryId
            {where_clause}
            ORDER BY t.Id
        """

        columns = [
            "Id", "movie_video_code", "movie_href", "MagnetUri", "Size",
            "SubtitleIndicator", "CensorIndicator", "ResolutionType",
            "FileCount", "DateTimeCreated", "SessionId",
        ]

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(columns)
        yield buf.getvalue()

        with get_db(self._db_path or HISTORY_DB_PATH) as conn:
            for row in conn.execute(sql, params):
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([dict(row).get(c) for c in columns])
                yield buf.getvalue()

    # ── Drift diagnostics (ADR-009) ────────────────────────────────

    @staticmethod
    def count_pending_movie_writes(conn, session_id: str) -> int:
        """Count active pending movie-history writes for *session_id*."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM PendingMovieHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        ).fetchone()
        if row is None:
            return 0
        return int(row["cnt"] if not isinstance(row, dict) else row.get("cnt", 0))

    @staticmethod
    def count_pending_torrent_writes(conn, session_id: str) -> int:
        """Count active pending torrent-history writes for *session_id*."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM PendingTorrentHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        ).fetchone()
        if row is None:
            return 0
        return int(row["cnt"] if not isinstance(row, dict) else row.get("cnt", 0))

    @staticmethod
    def list_zero_torrent_movies(
        conn, *, since: str, after_id: int = 0, limit: int = 300,
    ) -> list[dict]:
        """Movies touched since ``since`` that own no TorrentHistory row.

        Backfill source for runs whose detail parser yielded no magnets
        (2026-09-07 .. 2026-11-19). Ordered by ``Id`` so batches advance with
        an ``after_id`` cursor: a movie the rerun skips (e.g. already on GDrive)
        still stays zero-torrent, so "still zero" cannot mark progress.
        """
        rows = conn.execute(
            "SELECT m.Id AS Id, m.Href AS Href, m.VideoCode AS VideoCode "
            "FROM MovieHistory m "
            "WHERE m.Id > ? "
            "AND COALESCE(m.DateTimeUpdated, m.DateTimeCreated, '') >= ? "
            "AND NOT EXISTS (SELECT 1 FROM TorrentHistory t WHERE t.MovieHistoryId = m.Id) "
            "ORDER BY m.Id LIMIT ?",
            [int(after_id), since, int(limit)],
        ).fetchall()
        return [dict(row) for row in rows]

    # A TorrentHistory row whose derived quality columns were never filled
    # (BFR-052 #9: the Rust categorizer dropped them).
    _QUALITY_MISSING = "(t.ResolutionType IS NULL OR COALESCE(t.FileCount, 0) = 0)"

    @staticmethod
    def _movie_ids_filter(movie_ids) -> str:
        """``AND t.MovieHistoryId IN (...)`` for an exact target set, else "".
        Ids are inlined as ints (no bound-parameter cap on D1)."""
        if not movie_ids:
            return ""
        return f" AND t.MovieHistoryId IN ({','.join(str(int(i)) for i in movie_ids)})"

    @staticmethod
    def list_torrents_missing_quality(
        conn, *, since: str = "", after_id: int = 0, limit: int = 50, movie_ids=(),
    ) -> list[dict]:
        """TorrentHistory rows with ResolutionType NULL or FileCount 0, for the
        next ``limit`` movies after MovieHistory ``after_id`` (Id order), with
        the movie's Href. ``movie_ids`` restricts it to exactly those movies.
        ``since`` bounds the row's last write (DateTimeUpdated, else
        DateTimeCreated): an upsert rewrites the quality columns but keeps
        DateTimeCreated."""
        rows = conn.execute(
            "SELECT m.Id AS MovieId, m.Href AS Href, m.VideoCode AS VideoCode, "
            "t.Id AS TorrentId, t.MagnetUri AS MagnetUri, "
            "t.ResolutionType AS ResolutionType, t.FileCount AS FileCount "
            "FROM (SELECT DISTINCT t.MovieHistoryId AS Id FROM TorrentHistory t "
            f"      WHERE t.MovieHistoryId > ? AND {HistoryRepo._QUALITY_MISSING} "
            f"      {HistoryRepo._movie_ids_filter(movie_ids)} "
            "      AND COALESCE(t.DateTimeUpdated, t.DateTimeCreated, '') >= ? "
            "      ORDER BY t.MovieHistoryId LIMIT ?) c "
            "JOIN MovieHistory m ON m.Id = c.Id "
            "JOIN TorrentHistory t ON t.MovieHistoryId = m.Id "
            f"WHERE {HistoryRepo._QUALITY_MISSING} "
            "AND COALESCE(t.DateTimeUpdated, t.DateTimeCreated, '') >= ? "
            "ORDER BY m.Id, t.Id",
            [int(after_id), since, int(limit), since],
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def backfill_torrent_quality(
        conn, movie_id: int, updates: list[tuple[int, Optional[int], int]],
    ) -> None:
        """Recompute one movie's HiResIndicator, then fill a still-missing
        ResolutionType / FileCount on its ``(torrent_id, resolution,
        file_count)`` rows (a value another writer set meanwhile is kept).
        Touches no other column.

        The flag goes first, already counting the planned resolutions: on D1
        every statement commits on its own, so if a later row update fails
        that row stays missing and the next run re-selects the movie and
        recomputes the flag. Flag-last could leave it stale with every row
        filled, i.e. never re-selected. A final recompute from the rows as
        stored corrects the planned guess when a concurrent writer's value
        was kept instead; if that last statement fails, the movie may no
        longer be selected, and ``list_hires_recompute_candidates`` +
        ``recompute_hires`` are the recovery path. Raises when a non-strict
        DualConnection swallowed a D1 write, so callers report the movie."""
        failures_before = getattr(conn, "d1_failure_count", 0)
        planned_hires = any(r is not None and r >= 2560 for _t, r, _f in updates)
        conn.execute(
            "UPDATE MovieHistory SET HiResIndicator = (EXISTS ("
            "SELECT 1 FROM TorrentHistory WHERE MovieHistoryId = ? "
            "AND ResolutionType >= 2560) OR ?) WHERE Id = ?",
            [int(movie_id), int(planned_hires), int(movie_id)],
        )
        for torrent_id, resolution, file_count in updates:
            conn.execute(
                "UPDATE TorrentHistory SET "
                "ResolutionType = COALESCE(ResolutionType, ?), "
                "FileCount = CASE WHEN COALESCE(FileCount, 0) = 0 THEN ? ELSE FileCount END "
                "WHERE Id = ? AND MovieHistoryId = ?",
                [resolution, int(file_count), int(torrent_id), int(movie_id)],
            )
        HistoryRepo.recompute_hires(conn, movie_id)
        if getattr(conn, "d1_failure_count", 0) > failures_before:
            raise RuntimeError("D1 torrent-quality backfill write failed")

    @staticmethod
    def recompute_hires(conn, movie_id: int) -> None:
        """Set one movie's HiResIndicator from its stored TorrentHistory rows.
        Raises when a non-strict DualConnection swallowed the D1 write."""
        failures_before = getattr(conn, "d1_failure_count", 0)
        conn.execute(
            "UPDATE MovieHistory SET HiResIndicator = EXISTS ("
            "SELECT 1 FROM TorrentHistory WHERE MovieHistoryId = ? "
            "AND ResolutionType >= 2560) WHERE Id = ?",
            [int(movie_id), int(movie_id)],
        )
        if getattr(conn, "d1_failure_count", 0) > failures_before:
            raise RuntimeError("D1 HiResIndicator write failed")

    @staticmethod
    def list_hires_recompute_candidates(
        conn, *, since: str = "", after_id: int = 0, limit: int = 50, movie_ids=(),
    ) -> list[dict]:
        """The next ``limit`` movies after ``after_id`` (Id order, only
        ``movie_ids`` when given) owning a
        TorrentHistory row written since ``since`` (same filter as
        ``list_torrents_missing_quality``), with the stored HiResIndicator and
        the value its rows imply (``ExpectedHiRes``). Independent of missing
        quality columns, so it still finds a flag whose recompute failed."""
        rows = conn.execute(
            "SELECT m.Id AS MovieId, m.VideoCode AS VideoCode, "
            "COALESCE(m.HiResIndicator, 0) AS HiResIndicator, "
            "EXISTS (SELECT 1 FROM TorrentHistory t WHERE t.MovieHistoryId = m.Id "
            "        AND t.ResolutionType >= 2560) AS ExpectedHiRes "
            "FROM (SELECT DISTINCT t.MovieHistoryId AS Id FROM TorrentHistory t "
            f"      WHERE t.MovieHistoryId > ? {HistoryRepo._movie_ids_filter(movie_ids)} "
            "      AND COALESCE(t.DateTimeUpdated, t.DateTimeCreated, '') >= ? "
            "      ORDER BY t.MovieHistoryId LIMIT ?) c "
            "JOIN MovieHistory m ON m.Id = c.Id ORDER BY m.Id",
            [int(after_id), since, int(limit)],
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def list_pending_movie_writes(conn, session_id: str) -> list[dict]:
        """Return active pending movie-history rows for *session_id*."""
        rows = conn.execute(
            "SELECT * FROM PendingMovieHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def list_pending_torrent_writes(conn, session_id: str) -> list[dict]:
        """Return active pending torrent-history rows for *session_id*."""
        rows = conn.execute(
            "SELECT * FROM PendingTorrentHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def get_movie_by_href(conn, href: str) -> dict | None:
        """Return a MovieHistory row by href."""
        row = conn.execute(
            "SELECT * FROM MovieHistory WHERE Href = ?",
            [href],
        ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def list_torrents_for_movie(conn, movie_id) -> list[dict]:
        """Return TorrentHistory rows for *movie_id*."""
        rows = conn.execute(
            "SELECT * FROM TorrentHistory WHERE MovieHistoryId = ?",
            [movie_id],
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def delete_pending_movie_writes(conn, session_id: str) -> int:
        """Delete D1 orphan pending movie-history rows for *session_id*."""
        cur = conn.execute(
            "DELETE FROM PendingMovieHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        )
        return int(cur.rowcount or 0)

    @staticmethod
    def drop_pending_torrent_write(conn, session_id: str, category: str, magnet_uri: str) -> int:
        """Drop one staged torrent row whose qBittorrent add was rejected.

        Without this the session commit would record the magnet as
        downloaded and block that category on later runs (BFR-051).
        Raises when a non-strict DualConnection swallowed the D1 DELETE, so
        callers keep the row for a retry instead of treating it as dropped.
        """
        failures_before = getattr(conn, "d1_failure_count", 0)
        cur = conn.execute(
            "DELETE FROM PendingTorrentHistoryWrites "
            "WHERE SessionId = ? AND Category = ? AND MagnetUri = ? "
            "AND ApplyState = 'pending'",
            [session_id, category, magnet_uri],
        )
        if getattr(conn, "d1_failure_count", 0) > failures_before:
            raise RuntimeError("D1 DELETE of the rejected torrent's pending row failed")
        return int(cur.rowcount or 0)

    @staticmethod
    def delete_pending_torrent_writes(conn, session_id: str) -> int:
        """Delete D1 orphan pending torrent-history rows for *session_id*."""
        cur = conn.execute(
            "DELETE FROM PendingTorrentHistoryWrites "
            "WHERE SessionId = ? AND ApplyState = 'pending'",
            [session_id],
        )
        return int(cur.rowcount or 0)
