"""Append-only recovery outbox helpers for D1 write failures.

ADR-010 recovery events preserve safe D1 writes that exhausted retry so an
operator or startup drain can replay them later without hiding failures.
"""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from javdb.infra.logging import get_logger
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Tuple, Union

from javdb.storage.d1_client import D1PermanentError, D1TransientError

try:  # POSIX advisory file locks.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - exercised by Windows import control.
    _fcntl = None

try:  # Windows byte-range file locks.
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - exercised by POSIX hosts.
    _msvcrt = None

# Windows cannot open a directory to fsync a created or replaced name.
_DIRECTORY_FSYNC_SUPPORTED = os.name != "nt"

logger = get_logger(__name__)

PathLike = Union[str, Path]

RECOVERY_STATES = frozenset(
    {"queued", "attempting", "replayed", "dead_lettered", "abandoned"}
)
PENDING_STATES = frozenset({"queued", "attempting"})
BLOCKING_STATES = frozenset({"dead_lettered"})
COMPACTED_STATES = frozenset({"replayed", "abandoned"})


@contextmanager
def _outbox_lock(path: PathLike, *, blocking: bool = True) -> Iterator[None]:
    """Serialize appends and compaction for one outbox across processes.

    The sidecar is intentionally not the JSONL itself: compaction replaces the
    active pathname, whereas this lock must remain attached to a stable inode.
    """
    outbox = Path(path)
    outbox.parent.mkdir(parents=True, exist_ok=True)
    lock_path = outbox.with_name(f"{outbox.name}.lock")
    with lock_path.open("a+b") as lock_file:
        if _fcntl is not None:
            flags = _fcntl.LOCK_EX | (_fcntl.LOCK_NB if not blocking else 0)
            _fcntl.flock(lock_file.fileno(), flags)

            def release() -> None:
                _fcntl.flock(lock_file.fileno(), _fcntl.LOCK_UN)

        elif _msvcrt is not None:
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            mode = _msvcrt.LK_LOCK if blocking else _msvcrt.LK_NBLCK
            _msvcrt.locking(lock_file.fileno(), mode, 1)

            def release() -> None:
                lock_file.seek(0)
                _msvcrt.locking(lock_file.fileno(), _msvcrt.LK_UNLCK, 1)

        else:
            raise RuntimeError(
                "No interprocess lock backend is available; refusing recovery journal write."
            )
        try:
            yield
        finally:
            release()


def _flush_and_sync(file_handle: Any) -> None:
    """Make a completed journal write durable before its caller returns."""
    file_handle.flush()
    os.fsync(file_handle.fileno())


def _sync_directory(path: Path) -> None:
    """Persist a created/replaced journal name on supported POSIX filesystems."""
    if not _DIRECTORY_FSYNC_SUPPORTED:
        return
    directory_fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_recovery_allowed(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise ValueError("recovery_allowed must be a boolean")


def _parse_bool(raw: Any, *, field_name: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise ValueError(f"{field_name} must be a boolean")


@dataclass(frozen=True)
class RecoveryPolicy:
    """Policy metadata attached to every recovery outbox event."""

    logical_db: str
    operation_type: str
    idempotency_key: str
    ordering_key: str
    recovery_allowed: bool
    max_attempts: int
    batching_allowed: bool = False


@dataclass(frozen=True)
class RecoveryEvent:
    """One JSONL event in the D1 recovery outbox."""

    logical_db: str
    operation_type: str
    idempotency_key: str
    ordering_key: str
    recovery_allowed: bool
    max_attempts: int
    state: str
    attempt: int = 0
    batching_allowed: bool = False
    sql: Optional[str] = None
    params: Optional[List[Any]] = None
    error: Optional[str] = None
    ts: Optional[str] = None

    @classmethod
    def _from_policy(
        cls,
        policy: RecoveryPolicy,
        *,
        state: str,
        attempt: int = 0,
        sql: Optional[str] = None,
        params: Optional[Iterable[Any]] = None,
        error: Optional[str] = None,
    ) -> "RecoveryEvent":
        if state not in RECOVERY_STATES:
            raise ValueError(f"unknown recovery state: {state}")
        return cls(
            logical_db=policy.logical_db,
            operation_type=policy.operation_type,
            idempotency_key=policy.idempotency_key,
            ordering_key=policy.ordering_key,
            recovery_allowed=policy.recovery_allowed,
            max_attempts=policy.max_attempts,
            batching_allowed=policy.batching_allowed,
            state=state,
            attempt=int(attempt),
            sql=sql,
            params=list(params) if params is not None else None,
            error=error,
            ts=_utc_now_iso(),
        )

    @classmethod
    def queued(
        cls,
        policy: RecoveryPolicy,
        sql: str,
        params: Iterable[Any],
        error: str,
    ) -> "RecoveryEvent":
        return cls._from_policy(
            policy,
            state="queued",
            attempt=0,
            sql=sql,
            params=params,
            error=error,
        )

    @classmethod
    def attempting(cls, policy: RecoveryPolicy, *, attempt: int) -> "RecoveryEvent":
        return cls._from_policy(policy, state="attempting", attempt=attempt)

    @classmethod
    def replayed(cls, policy: RecoveryPolicy, *, attempt: int) -> "RecoveryEvent":
        return cls._from_policy(policy, state="replayed", attempt=attempt)

    @classmethod
    def dead_lettered(
        cls,
        policy: RecoveryPolicy,
        *,
        attempt: int,
        error: Optional[str] = None,
    ) -> "RecoveryEvent":
        return cls._from_policy(
            policy,
            state="dead_lettered",
            attempt=attempt,
            error=error,
        )

    @classmethod
    def abandoned(
        cls,
        policy: RecoveryPolicy,
        *,
        attempt: int = 0,
        error: Optional[str] = None,
    ) -> "RecoveryEvent":
        return cls._from_policy(
            policy,
            state="abandoned",
            attempt=attempt,
            error=error,
        )

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "ts": self.ts or _utc_now_iso(),
            "logical_db": self.logical_db,
            "operation_type": self.operation_type,
            "idempotency_key": self.idempotency_key,
            "ordering_key": self.ordering_key,
            "recovery_allowed": bool(self.recovery_allowed),
            "max_attempts": int(self.max_attempts),
            "batching_allowed": bool(self.batching_allowed),
            "state": self.state,
            "attempt": int(self.attempt),
        }
        if self.sql is not None:
            data["sql"] = self.sql
        if self.params is not None:
            data["params"] = self.params
        if self.error is not None:
            data["error"] = self.error
        return data

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "RecoveryEvent":
        state = str(raw["state"])
        if state not in RECOVERY_STATES:
            raise ValueError(f"unknown recovery state: {state}")
        params = raw.get("params")
        if params is not None and not isinstance(params, list):
            raise ValueError("params must be a JSON array when present")
        return cls(
            logical_db=str(raw["logical_db"]),
            operation_type=str(raw["operation_type"]),
            idempotency_key=str(raw["idempotency_key"]),
            ordering_key=str(raw["ordering_key"]),
            recovery_allowed=_parse_recovery_allowed(raw["recovery_allowed"]),
            max_attempts=int(raw["max_attempts"]),
            batching_allowed=_parse_bool(
                raw.get("batching_allowed", False),
                field_name="batching_allowed",
            ),
            state=state,
            attempt=int(raw.get("attempt", 0)),
            sql=str(raw["sql"]) if raw.get("sql") is not None else None,
            params=params,
            error=str(raw["error"]) if raw.get("error") is not None else None,
            ts=str(raw["ts"]) if raw.get("ts") is not None else None,
        )

    def with_payload_from(self, other: "RecoveryEvent") -> "RecoveryEvent":
        """Return this event with SQL payload copied from an earlier event."""
        return replace(
            self,
            sql=self.sql if self.sql is not None else other.sql,
            params=self.params if self.params is not None else other.params,
            error=self.error if self.error is not None else other.error,
        )


def append_event(path: PathLike, event: RecoveryEvent) -> None:
    """Durably append *event* to the JSONL recovery outbox.

    Returning normally acknowledges the append only after it is flushed and
    synchronized while holding the outbox's cross-process compaction lock.
    """
    outbox = Path(path)
    outbox.parent.mkdir(parents=True, exist_ok=True)
    with _outbox_lock(outbox):
        with outbox.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
            _flush_and_sync(fh)
        _sync_directory(outbox.parent)


def _iter_events(path: PathLike) -> Iterable[RecoveryEvent]:
    outbox = Path(path)
    if not outbox.exists():
        return []

    events: List[RecoveryEvent] = []
    with outbox.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                if isinstance(raw, Mapping):
                    events.append(RecoveryEvent.from_dict(raw))
            except Exception:
                logger.warning(
                    "Skipping malformed outbox line: %.120s", line, exc_info=True
                )
                continue
    return events


def _read_raw_event_lines(path: PathLike) -> List[Tuple[str, Optional[RecoveryEvent]]]:
    outbox = Path(path)
    if not outbox.exists():
        return []

    records: List[Tuple[str, Optional[RecoveryEvent]]] = []
    with outbox.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            event: Optional[RecoveryEvent] = None
            try:
                raw = json.loads(line)
                if isinstance(raw, Mapping):
                    event = RecoveryEvent.from_dict(raw)
            except Exception:
                event = None
            normalized_line = raw_line if raw_line.endswith("\n") else f"{raw_line}\n"
            records.append((normalized_line, event))
    return records


def _histories_from_events(
    events: Iterable[RecoveryEvent],
) -> "OrderedDict[str, List[RecoveryEvent]]":
    histories: "OrderedDict[str, List[RecoveryEvent]]" = OrderedDict()
    for event in events:
        histories.setdefault(event.idempotency_key, []).append(event)
    return histories


def _latest_events_with_payload(
    histories: "OrderedDict[str, List[RecoveryEvent]]",
    states: frozenset[str],
) -> "OrderedDict[str, List[RecoveryEvent]]":
    grouped: "OrderedDict[str, List[RecoveryEvent]]" = OrderedDict()
    for history in histories.values():
        latest = history[-1]
        if latest.state not in states:
            continue
        queued_payload = next(
            (event for event in history if event.sql is not None),
            latest,
        )
        latest_with_payload = latest.with_payload_from(queued_payload)
        grouped.setdefault(latest.ordering_key, []).append(latest_with_payload)
    return grouped


def load_latest_events(path: PathLike) -> Dict[str, RecoveryEvent]:
    """Return the latest recovery event for each idempotency key."""
    latest: Dict[str, RecoveryEvent] = {}
    for event in _iter_events(path):
        latest[event.idempotency_key] = event
    return latest


def processed_outbox_path(outbox: PathLike | None = None) -> Path:
    """Return the processed JSONL path next to *outbox*."""
    if outbox is None:
        root = Path(os.environ.get("REPORTS_DIR", "reports")) / "D1"
        return root / "d1_recovery_outbox.processed.jsonl"
    return Path(outbox).with_name("d1_recovery_outbox.processed.jsonl")


def _policy_from_event(event: RecoveryEvent) -> RecoveryPolicy:
    return RecoveryPolicy(
        logical_db=event.logical_db,
        operation_type=event.operation_type,
        idempotency_key=event.idempotency_key,
        ordering_key=event.ordering_key,
        recovery_allowed=event.recovery_allowed,
        max_attempts=event.max_attempts,
        batching_allowed=event.batching_allowed,
    )


def _is_pending_stage_seq_duplicate(
    event: RecoveryEvent,
    exc: D1PermanentError,
) -> bool:
    """Return true when replay hit an already-applied pending-stage Seq."""

    if (
        event.operation_type != "pending_stage"
        and not event.operation_type.startswith("pending_stage_")
    ) or event.sql is None:
        return False
    normalized_sql = " ".join(event.sql.lower().split())
    error_text = str(exc).lower()
    if "unique constraint" not in error_text and "constraint failed" not in error_text:
        return False
    for table in ("pendingmoviehistorywrites", "pendingtorrenthistorywrites"):
        if normalized_sql.startswith(f"insert into {table}") and f"{table}.seq" in error_text:
            return True
    return False


def pending_by_ordering_key(path: PathLike) -> Dict[str, List[RecoveryEvent]]:
    """Group active queued/attempting events by ordering key in FIFO order."""
    return dict(
        _latest_events_with_payload(
            _histories_from_events(_iter_events(path)),
            PENDING_STATES,
        )
    )


def outbox_status(path: PathLike) -> Dict[str, Any]:
    """Summarise latest active and malformed state for an outbox path."""
    records = _read_raw_event_lines(path)
    malformed_count = sum(1 for _, event in records if event is None)
    events = [event for _, event in records if event is not None]
    histories = _histories_from_events(events)
    pending_groups = _latest_events_with_payload(histories, PENDING_STATES)
    dead_lettered_groups = _latest_events_with_payload(histories, BLOCKING_STATES)

    latest_state_counts = {
        state: 0 for state in sorted(RECOVERY_STATES)
    }
    for history in histories.values():
        latest_state_counts[history[-1].state] += 1

    return {
        "pending_count": sum(len(events) for events in pending_groups.values()),
        "dead_lettered_count": sum(
            len(events) for events in dead_lettered_groups.values()
        ),
        "malformed_count": malformed_count,
        "ordering_key_count": len(
            set(pending_groups.keys()) | set(dead_lettered_groups.keys())
        ),
        "pending_groups": dict(pending_groups),
        "dead_lettered_groups": dict(dead_lettered_groups),
        "latest_state_counts": latest_state_counts,
    }


def replay_ordering_key(
    active: PathLike,
    processed: PathLike,
    ordering_key: str,
    conn: Any,
    *,
    max_events: int | None = None,
) -> Dict[str, int]:
    """Replay pending recovery events for one ordering key.

    Replayed histories are compacted to *processed*. Permanent failures or
    exhausted attempts are dead-lettered and stop the key so later events
    keep FIFO ordering; transient/unclassified failures stay active.
    """
    status = outbox_status(active)
    dead_lettered = len(status["dead_lettered_groups"].get(ordering_key, []))
    if dead_lettered:
        return {"replayed": 0, "dead_lettered": dead_lettered}

    pending = pending_by_ordering_key(active).get(ordering_key, [])
    if max_events is not None:
        pending = pending[: max(0, max_events)]
    result = {"replayed": 0, "dead_lettered": 0}

    for event in pending:
        policy = _policy_from_event(event)
        attempt = int(event.attempt or 0) + 1
        if attempt > int(event.max_attempts):
            append_event(
                active,
                RecoveryEvent.dead_lettered(
                    policy,
                    attempt=attempt,
                    error=f"max attempts exceeded ({event.max_attempts})",
                ),
            )
            result["dead_lettered"] += 1
            break
        append_event(active, RecoveryEvent.attempting(policy, attempt=attempt))
        try:
            if event.sql is None:
                raise D1PermanentError(
                    f"recovery event {event.idempotency_key} is missing SQL payload"
                )
            conn.execute(event.sql, tuple(event.params or ()))
        except D1TransientError:
            # The D1 connection has already exhausted its synchronous retries.
            # Leave the attempting event active so a later drain can retry it.
            raise
        except D1PermanentError as exc:
            if _is_pending_stage_seq_duplicate(event, exc):
                append_event(active, RecoveryEvent.replayed(policy, attempt=attempt))
                result["replayed"] += 1
                continue
            append_event(
                active,
                RecoveryEvent.dead_lettered(
                    policy,
                    attempt=attempt,
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )
            result["dead_lettered"] += 1
            break
        except Exception:
            # Unknown local/adapter failures are not proof the D1 operation is
            # permanently invalid. Leave it pending for operator diagnosis.
            raise
        append_event(active, RecoveryEvent.replayed(policy, attempt=attempt))
        result["replayed"] += 1

    if result["replayed"]:
        compact_replayed(active, processed)
    return result


def _single_logical_db(events: Iterable[RecoveryEvent], ordering_key: str) -> str:
    logical_dbs = {event.logical_db for event in events}
    if len(logical_dbs) != 1:
        raise RuntimeError(
            f"ordering key {ordering_key!r} spans multiple logical DBs: "
            f"{sorted(logical_dbs)}"
        )
    return next(iter(logical_dbs))


def startup_drain(
    active: PathLike,
    processed: PathLike,
    *,
    connection_factory,
    max_ordering_keys: int | None = None,
    max_events_per_key: int | None = None,
) -> Dict[str, int]:
    """Drain non-dead-lettered recovery work during D1 startup."""
    status = outbox_status(active)
    dead_keys = set(status["dead_lettered_groups"])
    result = {
        "ordering_keys": 0,
        "replayed": 0,
        "dead_lettered": sum(
            len(events) for events in status["dead_lettered_groups"].values()
        ),
    }
    pending_groups = pending_by_ordering_key(active)
    keys = [key for key in pending_groups if key not in dead_keys]
    if max_ordering_keys is not None:
        keys = keys[: max(0, max_ordering_keys)]

    for key in keys:
        events = pending_groups.get(key) or []
        if not events:
            continue
        logical_db = _single_logical_db(events, key)
        conn = connection_factory(logical_db)
        try:
            replayed = replay_ordering_key(
                active,
                processed,
                key,
                conn,
                max_events=max_events_per_key,
            )
        finally:
            close = getattr(conn, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.warning(
                        "Failed to close temporary D1 recovery connection",
                        exc_info=True,
                    )
        result["ordering_keys"] += 1
        result["replayed"] += int(replayed.get("replayed", 0))
        result["dead_lettered"] += int(replayed.get("dead_lettered", 0))
    return result


def compact_replayed(active: PathLike, processed: PathLike) -> Dict[str, int]:
    """Move replayed/abandoned histories without racing acknowledged appends.

    The active journal's sidecar lock spans snapshot, processed append, and
    replacement. An interruption before replacement leaves active work intact;
    a later compaction can safely reconcile any duplicate processed history.
    """
    active_path = Path(active)
    processed_path = Path(processed)
    with _outbox_lock(active_path):
        records = _read_raw_event_lines(active_path)
        if not records:
            return {"active": 0, "processed": 0}

        latest: Dict[str, RecoveryEvent] = {}
        for _, event in records:
            if event is not None:
                latest[event.idempotency_key] = event

        compacted_keys = {
            key for key, event in latest.items() if event.state in COMPACTED_STATES
        }
        active_lines: List[str] = []
        processed_lines: List[str] = []
        for raw_line, event in records:
            if event is not None and event.idempotency_key in compacted_keys:
                processed_lines.append(raw_line)
            else:
                active_lines.append(raw_line)

        active_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = active_path.with_name(f"{active_path.name}.tmp")
        with temp_path.open("w", encoding="utf-8") as fh:
            fh.writelines(active_lines)
            _flush_and_sync(fh)

        if processed_lines:
            processed_path.parent.mkdir(parents=True, exist_ok=True)
            with processed_path.open("a", encoding="utf-8") as fh:
                fh.writelines(processed_lines)
                _flush_and_sync(fh)
            _sync_directory(processed_path.parent)

        temp_path.replace(active_path)
        _sync_directory(active_path.parent)

        return {"active": len(active_lines), "processed": len(processed_lines)}
