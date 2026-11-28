"""Repositories for the ADR-036 event spine (reports DB)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotation-only; importing it at module load would create a
    # storage -> javdb.pipeline.events -> storage import cycle (events/__init__
    # eagerly imports store + consumer, both of which import this module).
    from javdb.pipeline.events.models import PipelineEventRecord

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _d1_failure_count(conn) -> int | None:
    """Return a DualConnection transaction's recorded D1 failure count, if exposed."""
    try:
        count = conn.d1_failure_count
    except Exception:
        return None
    return count if isinstance(count, int) else None


def _read_authoritative(conn, sql: str, params: list):
    """Read D1 itself when ``conn`` is a DualConnection.

    Its plain ``execute`` answers a failed D1 read from the SQLite mirror,
    which can lag D1. Cursor state, generations and event pages decide which
    writes D1 accepts, so a failed D1 read must raise instead.
    """
    execute = getattr(conn, "execute_authoritative", None)
    return (execute if callable(execute) else conn.execute)(sql, params)


def _raise_on_new_d1_failure(conn, before: int | None, action: str) -> None:
    """Abort when DualConnection swallowed a failed authoritative D1 write.

    DualConnection records the failure as drift and lets SQLite continue, but
    D1 is authoritative: the summary consumer must not rebuild or advance its
    cursor past contributions that D1 does not hold.
    """
    after = _d1_failure_count(conn)
    if before is not None and after is not None and after > before:
        raise RuntimeError(
            f"authoritative D1 {action} failed; aborting before the "
            "run_event_summary cursor can advance"
        )


_EVENT_COLS = ("session_id", "run_id", "run_attempt", "event_type",
               "entity_type", "entity_id", "payload", "created_at")

# D1 caps a statement at 100 bound parameters; the scoped summary rebuild binds
# the consumer plus one parameter per session.
_SUMMARY_REBUILD_SESSION_CHUNK = 90


class PipelineEventRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        try:
            self._conn.row_factory = sqlite3.Row
        except Exception:
            logger.debug("row_factory set failed", exc_info=True)

    def append(self, record: PipelineEventRecord) -> int:
        created = record.created_at or _utc_now_iso()
        cur = self._conn.execute(
            f"INSERT INTO PipelineEvent ({', '.join(_EVENT_COLS)}) "
            f"VALUES ({', '.join(['?'] * len(_EVENT_COLS))})",
            [record.session_id, record.run_id, record.run_attempt, record.event_type,
             record.entity_type, record.entity_id, record.payload, created],
        )
        return int(cur.lastrowid)

    def read_since(self, last_seq: int, *, limit: int) -> list[PipelineEventRecord]:
        # D1 and the mirror assign seq independently, so a mirror page could
        # key D1 contributions to other events.
        rows = _read_authoritative(
            self._conn,
            "SELECT seq, session_id, run_id, run_attempt, event_type, entity_type, "
            "entity_id, payload, created_at FROM PipelineEvent "
            "WHERE seq > ? ORDER BY seq ASC LIMIT ?",
            [last_seq, limit],
        ).fetchall()
        from javdb.pipeline.events.models import PipelineEventRecord
        return [
            PipelineEventRecord(
                event_type=r["event_type"], session_id=r["session_id"],
                entity_type=r["entity_type"], entity_id=r["entity_id"],
                payload=r["payload"], run_id=r["run_id"], run_attempt=r["run_attempt"],
                seq=r["seq"], created_at=r["created_at"],
            ) for r in rows
        ]

    def get_cursor(self, consumer: str) -> int:
        row = self._conn.execute(
            "SELECT last_seq FROM EventConsumerCursor WHERE consumer = ?", [consumer],
        ).fetchone()
        return 0 if row is None else int(row["last_seq"])

    def get_cursor_state(self, consumer: str) -> tuple[int, int]:
        row = _read_authoritative(
            self._conn,
            "SELECT last_seq, generation FROM EventConsumerCursor WHERE consumer = ?", [consumer],
        ).fetchone()
        if row is None:
            return 0, 0
        return int(row["last_seq"]), int(row["generation"])

    def ensure_cursor_state(self, consumer: str) -> tuple[int, int]:
        """Create the shared consumer row before a generation-scoped apply."""
        failures_before = _d1_failure_count(self._conn)
        self._conn.execute(
            "INSERT OR IGNORE INTO EventConsumerCursor "
            "(consumer, last_seq, generation, updated_at) VALUES (?, 0, 0, ?)",
            [consumer, _utc_now_iso()],
        )
        # Without its D1 row every D1 contribution is fenced out, yet the later
        # cursor upsert would create that row past the page.
        _raise_on_new_d1_failure(self._conn, failures_before, "cursor creation")
        return self.get_cursor_state(consumer)

    def advance_cursor(self, consumer: str, last_seq: int, *, generation: int | None = None) -> None:
        if generation is not None:
            self._conn.execute(
                "INSERT INTO EventConsumerCursor (consumer, last_seq, generation, updated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(consumer) DO UPDATE SET "
                "last_seq=MAX(EventConsumerCursor.last_seq, excluded.last_seq), "
                "updated_at=excluded.updated_at "
                "WHERE EventConsumerCursor.generation=excluded.generation",
                [consumer, last_seq, generation, _utc_now_iso()],
            )
            return
        # Name generation explicitly: single-file SQLite schemas carry no
        # column DEFAULTs, and a new row starts at generation 0 everywhere.
        self._conn.execute(
            "INSERT INTO EventConsumerCursor (consumer, last_seq, generation, updated_at) "
            "VALUES (?, ?, 0, ?) ON CONFLICT(consumer) DO UPDATE SET "
            "last_seq=MAX(EventConsumerCursor.last_seq, excluded.last_seq), "
            "updated_at=excluded.updated_at",
            [consumer, last_seq, _utc_now_iso()],
        )

    def reset_cursor(self, consumer: str) -> None:
        self._conn.execute(
            "INSERT INTO EventConsumerCursor (consumer, last_seq, generation, updated_at) "
            "VALUES (?, 0, 0, ?) ON CONFLICT(consumer) DO UPDATE SET "
            "last_seq=0, updated_at=excluded.updated_at",
            [consumer, _utc_now_iso()],
        )


class RunEventSummaryRepo:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        try:
            self._conn.row_factory = sqlite3.Row
        except Exception:
            logger.debug("row_factory set failed", exc_info=True)

    def apply(self, events: list[PipelineEventRecord], *, consumer: str, generation: int) -> None:
        """Idempotently record events, then rebuild this additive projection.

        D1's ``batch_execute`` gives atomicity only inside one HTTP batch.  A
        contribution row is therefore the durable unit of work: a retry after
        any request boundary can insert it at most once.  Each rebuild batch
        then derives the summary rows of the page's sessions from the current
        cursor generation.  Other sessions keep rows derived from ledger rows
        this page did not change, so a page costs its own sessions, not the
        whole history.
        """
        contribution_statements = []
        for event in events:
            if event.seq is None:
                raise ValueError("summary projection requires persisted event seq")
            contribution_statements.append((
                "INSERT OR IGNORE INTO RunEventSummaryAppliedEvent "
                "(consumer, generation, event_seq, session_id, event_type) "
                "SELECT ?, ?, ?, ?, ? WHERE EXISTS ("
                "SELECT 1 FROM EventConsumerCursor WHERE consumer=? AND generation=?"
                ")",
                [consumer, generation, event.seq, event.session_id, event.event_type,
                 consumer, generation],
            ))
        if contribution_statements:
            # Contributions are individually idempotent, so a large page may
            # span D1 requests at ``D1_BATCH_LIMIT``.
            self._execute_batch(contribution_statements, atomic=False)
        session_ids = list(dict.fromkeys(event.session_id for event in events))
        for start in range(0, len(session_ids), _SUMMARY_REBUILD_SESSION_CHUNK):
            chunk = session_ids[start:start + _SUMMARY_REBUILD_SESSION_CHUNK]
            placeholders = ", ".join("?" * len(chunk))
            self._execute_batch([
                (f"DELETE FROM RunEventSummary WHERE session_id IN ({placeholders})", chunk),
                (
                    "INSERT INTO RunEventSummary (session_id, event_type, count) "
                    "SELECT applied.session_id, applied.event_type, COUNT(*) "
                    "FROM RunEventSummaryAppliedEvent AS applied "
                    "JOIN EventConsumerCursor AS cursor "
                    "ON cursor.consumer=applied.consumer "
                    "AND cursor.generation=applied.generation "
                    f"WHERE applied.consumer=? AND applied.session_id IN ({placeholders}) "
                    "GROUP BY applied.session_id, applied.event_type",
                    [consumer, *chunk],
                ),
            ], atomic=True)

    def reset(self) -> None:
        self._execute_batch([
            ("DELETE FROM RunEventSummaryAppliedEvent", []),
            ("DELETE FROM RunEventSummary", []),
        ], atomic=True)

    def reset_for_replay(self, consumer: str) -> None:
        """Atomically fence stale consumers and clear the replay projection.

        D1 re-sends a batch whose response was lost, so every statement must be
        safe to execute twice.  The cursor only moves up to a fixed target, one
        past the generation read here, and both deletes are scoped to that
        target: a re-run neither bumps the generation again (which would fence
        out the dual-mode SQLite mirror for good) nor discards what a consumer
        has already contributed to the target generation.  A mirror already
        left behind D1 moves up to the same target, so a replay rejoins it.
        """
        row = _read_authoritative(
            self._conn,
            "SELECT generation FROM EventConsumerCursor WHERE consumer = ?", [consumer],
        ).fetchone()
        target = (0 if row is None else int(row["generation"])) + 1
        at_target = "EXISTS (SELECT 1 FROM EventConsumerCursor WHERE consumer=? AND generation=?)"
        self._execute_batch([
            (
                "INSERT INTO EventConsumerCursor (consumer, last_seq, generation, updated_at) "
                "VALUES (?, 0, ?, ?) ON CONFLICT(consumer) DO UPDATE SET "
                "last_seq=0, generation=excluded.generation, updated_at=excluded.updated_at "
                "WHERE EventConsumerCursor.generation<excluded.generation",
                [consumer, target, _utc_now_iso()],
            ),
            (
                "DELETE FROM RunEventSummaryAppliedEvent "
                f"WHERE consumer=? AND generation<>? AND {at_target}",
                [consumer, target, consumer, target],
            ),
            (
                # Rows of sessions already rebuilt in the target generation are
                # current; every other row belongs to a replaced generation.
                "DELETE FROM RunEventSummary WHERE session_id NOT IN ("
                "SELECT session_id FROM RunEventSummaryAppliedEvent "
                f"WHERE consumer=? AND generation=?) AND {at_target}",
                [consumer, target, consumer, target],
            ),
        ], atomic=True)

    def _execute_batch(self, statements, *, atomic: bool) -> None:
        """Run statements in one D1 request when ``atomic``; SQLite uses a savepoint."""
        batch_execute = getattr(self._conn, "batch_execute", None)
        if callable(batch_execute):
            failures_before = _d1_failure_count(self._conn)
            if atomic:
                batch_execute(statements, atomic=True)
            else:
                batch_execute(statements)
            _raise_on_new_d1_failure(self._conn, failures_before, "summary batch")
            return

        self._conn.execute("SAVEPOINT run_event_summary_projection")
        try:
            for sql, params in statements:
                self._conn.execute(sql, params)
        except Exception:
            self._conn.execute("ROLLBACK TO run_event_summary_projection")
            self._conn.execute("RELEASE run_event_summary_projection")
            raise
        self._conn.execute("RELEASE run_event_summary_projection")

    def get(self, session_id: str) -> dict:
        rows = self._conn.execute(
            "SELECT event_type, count FROM RunEventSummary WHERE session_id = ?",
            [session_id],
        ).fetchall()
        return {r["event_type"]: r["count"] for r in rows}


class AcquisitionOutcomeShadowRepo:
    """Shadow projection repo for AcquisitionOutcomeShadow (ADR-036 Phase 2).

    Populated by TorrentQueued and TorrentCompleted events.
    Cross-validation use only — never read by production decisions.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        try:
            self._conn.row_factory = sqlite3.Row
        except Exception:
            logger.debug("row_factory set failed", exc_info=True)

    def upsert_queued(
        self,
        qb_hash: str,
        href: str,
        video_code: str | None,
        category: str | None,
        queued_at: str | None,
        session_id: str | None,
    ) -> None:
        now = _utc_now_iso()
        self._conn.execute(
            "INSERT INTO AcquisitionOutcomeShadow "
            "(qb_hash, href, video_code, category, state, queued_at, session_id, updated_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?) "
            "ON CONFLICT(qb_hash) DO UPDATE SET "
            "href=excluded.href, video_code=excluded.video_code, "
            "category=excluded.category, state='queued', "
            "queued_at=excluded.queued_at, session_id=excluded.session_id, "
            "updated_at=excluded.updated_at",
            [qb_hash, href or "", video_code, category, queued_at, session_id, now],
        )

    def mark_completed(self, qb_hash: str, completed_at: str | None) -> None:
        now = _utc_now_iso()
        self._conn.execute(
            "UPDATE AcquisitionOutcomeShadow "
            "SET state='completed', completed_at=?, updated_at=? "
            "WHERE qb_hash=?",
            [completed_at or now, now, qb_hash],
        )

    def get(self, qb_hash: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT qb_hash, href, video_code, category, state, "
            "queued_at, completed_at, session_id, updated_at "
            "FROM AcquisitionOutcomeShadow WHERE qb_hash=?",
            [qb_hash],
        ).fetchone()

    def list_all(self) -> list:
        return self._conn.execute(
            "SELECT qb_hash, href, video_code, category, state, "
            "queued_at, completed_at, session_id, updated_at "
            "FROM AcquisitionOutcomeShadow"
        ).fetchall()

    def reset(self) -> None:
        self._conn.execute("DELETE FROM AcquisitionOutcomeShadow")
