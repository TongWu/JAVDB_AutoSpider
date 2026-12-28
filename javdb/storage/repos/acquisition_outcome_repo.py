"""Repository for ADR-033 AcquisitionOutcome rows (operations DB)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from javdb.ops.reconcile.models import (
    ACQUISITION_STATES,
    TERMINAL_STATES,
    AcquisitionOutcomeRecord,
    utc_now_iso,
)

_COLUMNS = (
    "qb_hash",
    "href",
    "video_code",
    "category",
    "state",
    "queued_at",
    "completed_at",
    "landed_at",
    "last_seen_at",
    "session_id",
    "state_changed_at",
)
_ACTIVE_STATES = tuple(
    state for state in ACQUISITION_STATES if state not in TERMINAL_STATES
)

DEAD_AFTER_DAYS = 8  # since the PikPak submission, about 7 days back in qB


def _upsert_assignment(column: str) -> str:
    if column in {"completed_at", "landed_at", "state_changed_at"}:
        # Never let a caller that did not supply these blank out a recorded
        # timestamp: state_changed_at in particular is written once per
        # transition, and passes that observe no change carry it through as-is.
        return f"{column}=COALESCE(excluded.{column}, AcquisitionOutcome.{column})"
    return f"{column}=excluded.{column}"


def _parse_utc(iso_ts: str) -> datetime:
    parsed = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _strictly_after(changed_at: str, stored: Optional[str]) -> str:
    """*changed_at*, bumped 1µs past *stored* when it would not move past it.

    Keeps the stamp strictly increasing so a compare-and-set on the old value
    always misses, even when both fall on the same clock tick. Same format as
    :func:`utc_now_iso`.
    """
    if not stored:
        return changed_at
    try:
        floor = _parse_utc(stored) + timedelta(microseconds=1)
        if _parse_utc(changed_at) >= floor:
            return changed_at
    except (TypeError, ValueError):
        return changed_at  # unparsable stored value: any well-formed stamp differs
    return floor.isoformat().replace("+00:00", "Z")


def _row_to_record(row: Any) -> AcquisitionOutcomeRecord:
    return AcquisitionOutcomeRecord(**{column: row[column] for column in _COLUMNS})


class AcquisitionOutcomeRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.row_factory = sqlite3.Row

    def upsert(
        self,
        record: AcquisitionOutcomeRecord,
        *,
        expected_state: Optional[str] = None,
        expected_completed_at: Optional[str] = None,
        expected_last_seen_at: Optional[str] = None,
        insert_only: bool = False,
    ) -> bool:
        """Insert or overwrite a row; return whether a row was written.

        With *insert_only*, an existing row is never touched (returns False).

        With *expected_state*, an existing row is only updated while it still
        has that state, *expected_completed_at* and *expected_last_seen_at*
        (compare-and-set): a read-then-write caller must not clobber a
        concurrent writer such as the PikPak bridge's 'offloaded' mark, nor a
        :meth:`revoke_completion` that changed neither state nor (already NULL)
        ``completed_at`` but always stamps ``last_seen_at``. A lost
        compare-and-set is a silent no-op in SQL, so it returns False.
        """
        if insert_only and expected_state is not None:
            raise ValueError("insert_only and expected_state are mutually exclusive")
        values = [getattr(record, column) for column in _COLUMNS]
        placeholders = ", ".join(["?"] * len(_COLUMNS))
        columns = ", ".join(_COLUMNS)
        updates = ", ".join(_upsert_assignment(column) for column in _COLUMNS if column != "qb_hash")
        guard = " WHERE 0" if insert_only else ""
        if expected_state is not None:
            guard = (
                " WHERE AcquisitionOutcome.state = ?"
                " AND AcquisitionOutcome.completed_at IS ?"
                " AND AcquisitionOutcome.last_seen_at IS ?"
            )
            values += [expected_state, expected_completed_at, expected_last_seen_at]
        cur = self._conn.execute(
            f"""
            INSERT INTO AcquisitionOutcome ({columns})
            VALUES ({placeholders})
            ON CONFLICT(qb_hash) DO UPDATE SET {updates}{guard}
            """,
            values,
        )
        if expected_state is None:
            return self._wrote(cur, record.qb_hash, record.state)
        # The COALESCE assignment keeps the guarded value when none was supplied.
        landed_completed_at = (
            record.completed_at if record.completed_at is not None else expected_completed_at
        )
        return self._wrote(
            cur, record.qb_hash, record.state, completed_at=landed_completed_at
        )

    def mark_state(
        self,
        qb_hash: str,
        state: str,
        *,
        completed_at: Optional[str] = None,
        last_seen_at: Optional[str] = None,
        state_changed_at: Optional[str] = None,
        expected_state: Optional[str] = None,
        keep_states: tuple[str, ...] = (),
        queued_by: Optional[str] = None,
    ) -> bool:
        """Update state in place, inserting a minimal row when qb_hash is new.

        With *expected_state*, an existing row is only updated while it is still
        in that state (compare-and-set, see :meth:`upsert`). An existing row in
        one of *keep_states* is left untouched, checked in the same statement so
        a concurrent writer cannot slip in between. With *queued_by*, so is a row
        queued after that time. Returns whether a row was written.

        Both timestamps only advance when the state actually changes. The caller
        names a target state, not necessarily a transition: the hourly
        acquisition pass can already have marked a hash 'completed' before the
        daily PikPak cleanup hands the same hash to apply_cleanup_completed().
        Stamping unconditionally would drag that row from the real completion
        time to the cleanup time — the exact confusion state_changed_at exists to
        remove. ``completed_at`` needs the same guard: its plain COALESCE only
        stopped a NULL from erasing a value, not a fresh timestamp from
        overwriting one on a repeat report. Both ELSE branches still COALESCE, so
        a row that predates the column gets a value backfilled.
        """
        now = utc_now_iso()
        conditions, guard_values = [], []
        if expected_state is not None:
            conditions.append("AcquisitionOutcome.state = ?")
            guard_values.append(expected_state)
        if keep_states:
            conditions.append(
                f"AcquisitionOutcome.state NOT IN ({', '.join('?' * len(keep_states))})"
            )
            guard_values.extend(keep_states)
        if queued_by is not None:
            # Without the Z, "…00" sorts before "…00.5" as text.
            conditions.append(
                "(AcquisitionOutcome.queued_at IS NULL "
                "OR rtrim(AcquisitionOutcome.queued_at, 'Z') <= rtrim(?, 'Z'))"
            )
            guard_values.append(queued_by)
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        cur = self._conn.execute(
            """
            INSERT INTO AcquisitionOutcome
                (qb_hash, href, state, completed_at, last_seen_at, state_changed_at)
            VALUES (?, '', ?, ?, ?, ?)
            ON CONFLICT(qb_hash) DO UPDATE SET
              state=excluded.state,
              completed_at=CASE
                  WHEN AcquisitionOutcome.state IS NOT excluded.state
                      THEN COALESCE(
                          excluded.completed_at, AcquisitionOutcome.completed_at)
                  ELSE COALESCE(
                      AcquisitionOutcome.completed_at, excluded.completed_at)
              END,
              last_seen_at=excluded.last_seen_at,
              state_changed_at=CASE
                  WHEN AcquisitionOutcome.state IS NOT excluded.state
                      THEN excluded.state_changed_at
                  ELSE COALESCE(
                      AcquisitionOutcome.state_changed_at, excluded.state_changed_at)
              END
            """ + where,
            [
                qb_hash,
                state,
                completed_at,
                last_seen_at or now,
                state_changed_at or now,
            ] + guard_values,
        )
        return self._wrote(cur, qb_hash, state)

    def _wrote(self, cur: Any, qb_hash: str, state: str, completed_at: Any = ...) -> bool:
        if cur.rowcount > 0:
            return True
        # A D1 retry after a lost response re-runs a write that already landed;
        # the retry then misses the compare-and-set guard. Read the row back.
        # completed_at (when given) is also checked: a revoke clears it without
        # changing state, so a state match alone cannot tell a miss from a write.
        if getattr(cur, "response_retried", False):
            row = self.get(qb_hash, authoritative=True)
            return (
                row is not None
                and row.state == state
                and (completed_at is ... or row.completed_at == completed_at)
            )
        return False

    def _read(self, sql: str, params=()):
        """Read D1 itself under a DualConnection: these reads decide a write or
        a purge, so a failed D1 read raises instead of being answered from the
        lagging SQLite mirror (BFR-052)."""
        execute = getattr(self._conn, "execute_authoritative", None)
        return (execute if callable(execute) else self._conn.execute)(sql, params)

    def get(self, qb_hash: str, *, authoritative: bool = False) -> AcquisitionOutcomeRecord | None:
        """With *authoritative*, a failed D1 read raises instead of being
        answered from a DualConnection's lagging SQLite mirror."""
        execute = getattr(self._conn, "execute_authoritative", None) if authoritative else None
        row = (execute if callable(execute) else self._conn.execute)(
            f"SELECT {', '.join(_COLUMNS)} FROM AcquisitionOutcome WHERE qb_hash = ?",
            [qb_hash],
        ).fetchone()
        return None if row is None else _row_to_record(row)

    def list_credentialed(self, qb_hashes) -> list[AcquisitionOutcomeRecord]:
        """'completed' / 'in_library' rows among *qb_hashes* (chunked: D1 caps bound params).

        ``+state`` keeps the planner off ``idx_acq_outcome_state``: without
        statistics it prefers that index for a long IN-list and reads every
        credentialed row per chunk (D1 bills rows read) instead of seeking
        each hash by primary key.
        """
        hashes = list(qb_hashes)
        out: list[AcquisitionOutcomeRecord] = []
        for i in range(0, len(hashes), 90):
            chunk = hashes[i:i + 90]
            rows = self._read(
                f"SELECT {', '.join(_COLUMNS)} FROM AcquisitionOutcome "
                f"WHERE +state IN ('completed', 'in_library') "
                f"AND qb_hash IN ({', '.join(['?'] * len(chunk))})",
                chunk,
            ).fetchall()
            out.extend(_row_to_record(row) for row in rows)
        return out

    def list_active(self) -> list[AcquisitionOutcomeRecord]:
        placeholders = ", ".join(["?"] * len(_ACTIVE_STATES))
        rows = self._read(
            f"""
            SELECT {', '.join(_COLUMNS)}
            FROM AcquisitionOutcome
            WHERE state IN ({placeholders})
            """,
            list(_ACTIVE_STATES),
        ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_failed(self) -> list[AcquisitionOutcomeRecord]:
        rows = self._read(
            f"SELECT {', '.join(_COLUMNS)} FROM AcquisitionOutcome WHERE state = 'failed'"
        ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_pending_landing(
        self, states: tuple[str, ...] = ("queued", "downloading", "completed"),
    ) -> list[AcquisitionOutcomeRecord]:
        """Rows whose video_code may still be promoted to in_library.

        Excludes 'failed' (left untouched, D-P2-8) and 'in_library' (already
        landed). Uses the indexed video_code column downstream."""
        placeholders = ", ".join(["?"] * len(states))
        rows = self._read(
            f"SELECT {', '.join(_COLUMNS)} FROM AcquisitionOutcome "
            f"WHERE state IN ({placeholders})",
            list(states),
        ).fetchall()
        return [_row_to_record(row) for row in rows]

    # Promotion is idempotent: re-running the landing pass over a row that is
    # already 'in_library' must not move landed_at or state_changed_at to the
    # retry time — same guard as mark_state, for the same reason. COALESCE on the
    # unchanged branch still backfills a row that predates the column.
    # An 'offloaded' row drops its completed_at: that qB completion was deleted
    # with the qB copy, and the video_code-only match may be the very folder a
    # replacement is meant to purge, so it must not license has_completed_since.
    _MARK_IN_LIBRARY_SQL = (
        "UPDATE AcquisitionOutcome SET "
        "completed_at = CASE WHEN state = 'offloaded' "
        "THEN NULL ELSE completed_at END, "
        "landed_at = CASE WHEN state IS NOT 'in_library' "
        "THEN ? ELSE COALESCE(landed_at, ?) END, "
        "state_changed_at = CASE WHEN state IS NOT 'in_library' "
        "THEN ? ELSE COALESCE(state_changed_at, ?) END, "
        "state = 'in_library' "
        "WHERE qb_hash = ?"
    )

    def mark_in_library(self, qb_hash: str, landed_at: str) -> None:
        self._conn.execute(
            self._MARK_IN_LIBRARY_SQL,
            [landed_at, landed_at, landed_at, landed_at, qb_hash],
        )

    def mark_in_library_batch(self, qb_hashes: list[str], landed_at: str) -> int:
        """Batch-promote rows to in_library. Returns count updated."""
        if not qb_hashes:
            return 0
        params = [[landed_at, landed_at, landed_at, landed_at, h] for h in qb_hashes]
        self._conn.executemany(self._MARK_IN_LIBRARY_SQL, params)
        return len(params)

    def revoke_completion(self, qb_hash: str, changed_at: str) -> None:
        """Drop the row's completion credential for :meth:`has_completed_since`.

        Fallback for an offloaded torrent while the store's CHECK still rejects
        'offloaded' (BFR-052): clears ``completed_at`` and moves a 'completed'
        row, whose state alone counts as a completion, to terminal 'failed'.
        Always stamps ``last_seen_at`` (the bridge just saw the qB copy, as the
        'offloaded' mark would record), so run()'s compare-and-set misses even
        when state and ``completed_at`` were already unchanged. The stamp is
        kept strictly past the stored one (see :func:`_strictly_after`), since
        an equal *changed_at* would leave that compare-and-set matching.

        Raises when the revoke did not land (including a stamp that kept
        moving under it): a non-strict DualConnection only
        counts D1's rejection as drift, and D1 (which these reads serve) is canonical.
        """
        failures_before = getattr(self._conn, "d1_failure_count", 0)
        # Conditional on the stamp just read, retried on a miss: two concurrent
        # revokes that read the same stamp would otherwise both write the same
        # bumped value, letting a run() that read the first one still match.
        landed = False
        for _ in range(5):
            current = self.get(qb_hash, authoritative=True)
            if current is None:
                landed = True
                break
            cur = self._conn.execute(
                "UPDATE AcquisitionOutcome SET completed_at = NULL, last_seen_at = ?, "
                "state_changed_at = CASE WHEN state = 'completed' "
                "THEN ? ELSE state_changed_at END, "
                "state = CASE WHEN state = 'completed' THEN 'failed' ELSE state END "
                "WHERE qb_hash = ? AND last_seen_at IS ?",
                [
                    _strictly_after(changed_at, current.last_seen_at),
                    changed_at,
                    qb_hash,
                    current.last_seen_at,
                ],
            )
            if cur.rowcount != 0:
                landed = True
                break
        row = self.get(qb_hash, authoritative=True)
        if not landed or getattr(self._conn, "d1_failure_count", 0) > failures_before or (
            row is not None and row.state not in ("failed", "offloaded")
            and (row.state == "completed" or row.completed_at is not None)
        ):
            raise RuntimeError(f"completion revoke for {qb_hash} did not land")

    def list_dead_torrents(self) -> dict[str, str]:
        """``{hash: upper-case video code or ''}`` of torrents neither PikPak nor
        qBittorrent could download (ADR-068 D1).

        A failure row has no time of its own, so the age is taken from the
        submission, one day earlier, or, when no submission time was recorded
        (PikPak refused at once), from when the torrent was added to qB.
        """
        submitted_before = (
            datetime.now() - timedelta(days=DEAD_AFTER_DAYS)
        ).strftime("%Y-%m-%d %H:%M:%S")
        rows = self._read(
            "SELECT f.TorrentHash AS qb_hash, UPPER(COALESCE(a.video_code, '')) AS code "
            "FROM PikpakHistory f "
            "LEFT JOIN AcquisitionOutcome a ON a.qb_hash = f.TorrentHash "
            "WHERE f.TransferStatus = 'failed' "
            "AND f.ErrorMessage LIKE '%: Task connection timeout%' "
            "AND f.Id = (SELECT MAX(l.Id) FROM PikpakHistory l WHERE l.TorrentHash = f.TorrentHash) "
            "AND NOT EXISTS (SELECT 1 FROM PikpakHistory s "
            "WHERE s.TorrentHash = f.TorrentHash AND s.TransferStatus = 'success') "
            "AND COALESCE((SELECT CASE WHEN instr(p.ErrorMessage, ' submitted_at=') > 0 "
            "THEN substr(p.ErrorMessage, instr(p.ErrorMessage, ' submitted_at=') + 14) END "
            "FROM PikpakHistory p WHERE p.TorrentHash = f.TorrentHash "
            "AND p.TransferStatus = 'submitted' ORDER BY p.Id DESC LIMIT 1), "
            "f.DateTimeAddedToQb) <= ? "
            "AND a.completed_at IS NULL "
            "AND COALESCE(a.state, '') NOT IN ('completed', 'offloaded')",
            [submitted_before],
        ).fetchall()
        return {row["qb_hash"]: row["code"] for row in rows}

    def obtained_by_video_code(self, video_codes) -> dict[str, str]:
        """``{upper-case code: queued_at of its newest stored torrent}`` for the
        *video_codes* we have; ``''`` when no single torrent is known to be stored
        away from qB's disk: it only 'completed' (qB no longer lists it, but its
        files may still be there, under the same path as a dead torrent's), the
        movie is only 'in_library', or a PikPak success may belong to an earlier
        download of a torrent that was queued again.

        shortcut: landing matches the video code, so for a movie that was in the
        library before, 'in_library' does not prove the upload of the new files;
        compare the file paths if such movies share them.
        """
        codes = sorted({code.upper() for code in video_codes if code})
        out: dict[str, str] = {}
        for i in range(0, len(codes), 90):
            chunk = codes[i:i + 90]
            rows = self._read(
                "SELECT code, MAX(queued) AS queued FROM ("
                "SELECT UPPER(a.video_code) AS code, CASE WHEN a.state = 'offloaded' "
                "OR (a.state = 'in_library' AND a.completed_at >= a.queued_at) "
                "THEN COALESCE(a.queued_at, '') "
                "WHEN a.state IN ('completed', 'in_library') "
                "OR a.completed_at >= a.queued_at OR EXISTS (SELECT 1 FROM PikpakHistory s "
                "WHERE s.TorrentHash = a.qb_hash AND s.TransferStatus = 'success') "
                "THEN '' END AS queued "
                "FROM AcquisitionOutcome a "
                f"WHERE UPPER(a.video_code) IN ({', '.join(['?'] * len(chunk))})"
                ") WHERE queued IS NOT NULL GROUP BY code",
                chunk,
            ).fetchall()
            out.update((row["code"], row["queued"]) for row in rows)
        return out

    def has_category(self, video_code: str, category: str) -> bool:
        """True when a *category* torrent for *video_code* was ever queued."""
        return self._read(
            "SELECT 1 FROM AcquisitionOutcome "
            "WHERE UPPER(video_code) = UPPER(?) AND category = ? LIMIT 1",
            [video_code, category],
        ).fetchone() is not None

    def has_completed_since(self, video_code: str, category: str, since: str) -> bool:
        """True when a *category* torrent for *video_code* queued at or after *since* has completed.

        *since* is a UTC ``YYYY-MM-DDTHH:MM:SS`` string. ``queued_at`` carries
        fractional seconds and a ``Z`` suffix, so a prefix-length *since*
        compares <= any timestamp in the same second. Only a real completion
        counts ('completed', or a ``completed_at`` at or after this row's own
        ``queued_at`` that ``mark_in_library`` keeps — except on a row promoted
        from 'offloaded', whose ``completed_at`` it clears; an older ``completed_at``
        survives a re-queue via upsert's COALESCE and belongs to a previous
        download), and never a
        'failed' row: a torrent still queued / downloading / stalled may never
        finish. Never an 'offloaded' row either: a PikPak-only copy is not in
        the library. 'in_library' alone does not count, because the landing pass
        matches on video_code only and so promotes a queued replacement as
        soon as the very folder it is meant to replace is in the ledger.
        Nor a hash whose latest PikpakHistory row is 'submitted' / 'success'
        (the bridge paused or deleted its qB copy): that covers a finalize
        whose 'offloaded' mark and revoke both failed with D1 down, which no
        later bridge run can retry once the qB copy is gone. A later 'failed'
        row means the torrent was resumed in qB, so it counts again — unless
        the hash ever reached 'success': that copy was deleted from qB, so any
        completion still on the row may predate the offload (e.g. a re-queue
        whose record_queued write failed) and never licenses a purge.
        """
        # shortcut: a hash re-queued in qB after a PikPak offload stays withheld
        # (purge only waits for the rclone landing check); add a time bound if that matters.
        row = self._read(
            "SELECT 1 FROM AcquisitionOutcome "
            "WHERE UPPER(video_code) = UPPER(?) AND category = ? "
            "AND state NOT IN ('failed', 'offloaded') "
            "AND (state = 'completed' OR completed_at >= queued_at) "
            "AND queued_at >= ? "
            "AND COALESCE((SELECT p.TransferStatus FROM PikpakHistory p "
            "WHERE p.TorrentHash = AcquisitionOutcome.qb_hash "
            "ORDER BY p.Id DESC LIMIT 1), '') NOT IN ('submitted', 'success') "
            "AND NOT EXISTS (SELECT 1 FROM PikpakHistory s "
            "WHERE s.TorrentHash = AcquisitionOutcome.qb_hash AND s.TransferStatus = 'success') "
            "LIMIT 1",
            [video_code, category, since],
        ).fetchone()
        return row is not None
