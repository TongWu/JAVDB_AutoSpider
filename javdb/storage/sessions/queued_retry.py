"""Hand-off of AcquisitionOutcome 'queued' rows the uploader could not write.

``record_queued`` writes a 'queued' AcquisitionOutcome row for every torrent
just added to qB. That write resets an earlier completion credential of the
same hash (BFR-052): without it, a stale 'completed' row could license a dedup
purge before the new qB copy completes. When the write fails, the row is
persisted to a per-session file instead. The rclone dedup executor, which
runs before the commit, retries every pending file first and trusts no
AcquisitionOutcome completion while one is left; the session commit retries
them before draining and refuses to commit if the retry fails too. A file lost
with a failed run's runner is covered by reconcile, which re-queues a row
whose torrent qB re-added after the stored ``queued_at``.

The file lives at ``<REPORTS_DIR>/D1/queued_retry/<session_id>.json``, next to
the rejected-torrent unstage hand-off (:mod:`.unstage_retry`), and reaches the
commit the same way. Every read-modify-write and every retry holds one
cross-process lock on the directory, so the uploader, the dedup executor and a
session commit in one workspace never interleave on a file; the lock is
released if its holder dies, and a file is only removed after its rows landed.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Dict, List

from javdb.infra.api_config_store import locked_store
from javdb.infra.paths import atomic_write

logger = logging.getLogger(__name__)


def retry_file_path(session_id: str) -> str:
    base = os.environ.get("REPORTS_DIR") or "reports"
    return os.path.join(base, "D1", "queued_retry", f"{session_id}.json")


def _load(path: str) -> List[Dict]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _lock():
    # The lock lives in the system temp dir, keyed by the workspace's hand-off
    # directory, so it never litters the repo's reports/ tree.
    import hashlib
    import tempfile
    directory = os.path.abspath(os.path.dirname(retry_file_path("_")))
    key = hashlib.sha256(directory.encode("utf-8")).hexdigest()[:16]
    return locked_store(Path(tempfile.gettempdir()) / f"javdb-queued-retry-{key}")


def record_failed_queued(session_id: str, record: Dict) -> str:
    """Persist one AcquisitionOutcome row (as a dict) for the commit to retry.

    A later entry for the same ``qb_hash`` replaces the earlier one. Raises on
    I/O error.
    """
    path = retry_file_path(session_id)
    with _lock():
        rows = _load(path) if os.path.exists(path) else []
        rows = [r for r in rows if r.get("qb_hash") != record.get("qb_hash")] + [record]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, json.dumps(rows, ensure_ascii=False))
    return path


def _check_landed(repo, row: Dict) -> None:
    """Read the row back from D1, which alone decides whether the write landed.

    ``upsert``'s result is not used: under dual it is SQLite's rowcount, so a
    drifted mirror would report a lost guard that D1 took, or the reverse.
    """
    got = repo.get(row["qb_hash"], authoritative=True)
    if got is None or got.state != row.get("state") or got.queued_at != row.get("queued_at"):
        raise RuntimeError(f"{row['qb_hash']} did not land on the read side")


def _retry_locked(session_id: str) -> int:
    """Body of :func:`retry_failed_queued`; the caller holds :func:`_lock`."""
    path = retry_file_path(session_id)
    if not os.path.exists(path):
        return 0
    from javdb.ops.reconcile.models import AcquisitionOutcomeRecord
    from javdb.ops.reconcile.persistence import open_outcome_repo
    try:
        rows = _load(path)
        with open_outcome_repo() as repo:
            conn = getattr(repo, "_conn", None)
            failures_before = getattr(conn, "d1_failure_count", 0)
            for row in rows:
                current = repo.get(row["qb_hash"], authoritative=True)
                if current is None:
                    # Insert only: a direct write may land between the read and here.
                    repo.upsert(AcquisitionOutcomeRecord(**row), insert_only=True)
                    _check_landed(repo, row)
                    continue
                if (current.queued_at or "") > (row.get("queued_at") or ""):
                    continue  # a later add of the hash already landed directly
                # Compare-and-set on the row just read: another writer (the
                # PikPak bridge, reconcile) may move it meanwhile.
                repo.upsert(AcquisitionOutcomeRecord(**row),
                            expected_state=current.state,
                            expected_completed_at=current.completed_at,
                            expected_last_seen_at=current.last_seen_at)
                _check_landed(repo, row)
            if getattr(conn, "d1_failure_count", 0) > failures_before:
                raise RuntimeError("D1 rejected a queued-outcome write")
    except Exception as exc:
        raise RuntimeError(
            f"retry of failed acquisition 'queued' write(s) from {path} "
            f"failed; refusing to commit: {exc}"
        ) from exc
    os.remove(path)
    return len(rows)


def retry_failed_queued(session_id: str) -> int:
    """Re-run the uploader's failed 'queued' upserts for *session_id*.

    Returns the number of rows retried (0 when there is no file). Any error,
    including a write D1 rejected under a non-strict dual connection or a
    row another writer moved meanwhile, raises so the caller refuses to drain
    the session; the file is then kept as is and removed only after every
    row landed. A row whose stored ``queued_at`` is already newer (a later
    add of the same hash landed directly) is left alone.
    """
    with _lock():
        return _retry_locked(session_id)


def has_pending_queued() -> bool:
    """True when this workspace holds a hand-off file not yet landed."""
    directory = os.path.dirname(retry_file_path("_"))
    return os.path.isdir(directory) and any(n.endswith(".json") for n in os.listdir(directory))


def retry_all_failed_queued() -> bool:
    """Retry every pending hand-off in this workspace; True when none is left."""
    directory = os.path.dirname(retry_file_path("_"))
    with _lock():
        for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
            if not name.endswith(".json"):
                continue
            try:
                _retry_locked(name[: -len(".json")])
            except Exception:
                logger.warning("Queued-outcome hand-off %s is still pending", name, exc_info=True)
        return not has_pending_queued()
