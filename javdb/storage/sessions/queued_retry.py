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
commit the same way.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Dict, List

from javdb.infra.paths import atomic_write

logger = logging.getLogger(__name__)


def retry_file_path(session_id: str) -> str:
    base = os.environ.get("REPORTS_DIR") or "reports"
    return os.path.join(base, "D1", "queued_retry", f"{session_id}.json")


def _load(path: str) -> List[Dict]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def record_failed_queued(session_id: str, record: Dict) -> str:
    """Persist one AcquisitionOutcome row (as a dict) for the commit to retry.

    A later entry for the same ``qb_hash`` replaces the earlier one. Raises on
    I/O error.
    """
    path = retry_file_path(session_id)
    rows = _load(path) if os.path.exists(path) else []
    rows = [r for r in rows if r.get("qb_hash") != record.get("qb_hash")] + [record]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps(rows, ensure_ascii=False))
    return path


def retry_failed_queued(session_id: str) -> int:
    """Re-run the uploader's failed 'queued' upserts for *session_id*.

    Returns the number of rows retried (0 when there is no file). Any error,
    including a write D1 rejected under a non-strict dual connection, raises
    so the caller refuses to drain the session; the file is removed only
    after every upsert landed.
    """
    path = retry_file_path(session_id)
    if not os.path.exists(path):
        return 0
    rows = _load(path)
    from javdb.ops.reconcile.models import AcquisitionOutcomeRecord
    from javdb.ops.reconcile.persistence import open_outcome_repo
    try:
        with open_outcome_repo() as repo:
            conn = getattr(repo, "_conn", None)
            failures_before = getattr(conn, "d1_failure_count", 0)
            for row in rows:
                repo.upsert(AcquisitionOutcomeRecord(**row))
            if getattr(conn, "d1_failure_count", 0) > failures_before:
                raise RuntimeError("D1 rejected a queued-outcome write")
    except Exception as exc:
        raise RuntimeError(
            f"retry of {len(rows)} failed acquisition 'queued' write(s) from "
            f"{path} failed; refusing to commit: {exc}"
        ) from exc
    os.remove(path)
    return len(rows)


def has_pending_queued() -> bool:
    """True when this workspace holds a hand-off file not yet retried."""
    directory = os.path.dirname(retry_file_path("_"))
    return os.path.isdir(directory) and any(n.endswith(".json") for n in os.listdir(directory))


def retry_all_failed_queued() -> bool:
    """Retry every pending hand-off in this workspace; True when none is left."""
    directory = os.path.dirname(retry_file_path("_"))
    if not os.path.isdir(directory):
        return True
    landed = True
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        try:
            retry_failed_queued(name[: -len(".json")])
        except Exception:
            logger.warning("Queued-outcome hand-off %s is still pending", name, exc_info=True)
            landed = False
    return landed
