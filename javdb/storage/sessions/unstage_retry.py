"""Hand-off of rejected-torrent history rows the uploader could not unstage.

The qB uploader drops the staged ``PendingTorrentHistoryWrites`` row of every
torrent qBittorrent rejected (BFR-051). When that DELETE fails, the uploader
records the ``(category, magnet)`` pair in a per-session file instead of
failing the run; the session commit retries those DELETEs before draining and
refuses to commit if the retry fails too, so a rejected magnet is never
recorded as downloaded (BFR-052 #12).

The file lives at ``<REPORTS_DIR>/D1/unstage_retry/<session_id>.json``. Every
producer/consumer pair (the DailyIngestion / AdHocIngestion uploader and
commit steps, SubscriptionMonitor, the local pipeline) runs in the same
workspace with the same environment, so the path needs no extra wiring.
"""
from __future__ import annotations

import json
import os
from typing import Callable, Iterable, List, Optional, Tuple

from javdb.infra.paths import atomic_write


def retry_file_path(session_id: str) -> str:
    base = os.environ.get("REPORTS_DIR") or "reports"
    return os.path.join(base, "D1", "unstage_retry", f"{session_id}.json")


def _load(path: str) -> List[List[str]]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def record_failed_unstages(
    session_id: str,
    pairs: Iterable[Tuple[str, str]],
    accepted: Optional[Callable[[str, str], bool]] = None,
) -> str:
    """Persist ``(category, magnet)`` pairs for the commit to retry. Raises on I/O error.

    Pairs merge into an existing file; *accepted* drops earlier entries the
    current run got into qB, so a same-session re-run never has the commit
    unstage a torrent qB now holds.
    """
    path = retry_file_path(session_id)
    merged = _load(path) if os.path.exists(path) else []
    if accepted:
        merged = [p for p in merged if not accepted(p[0], p[1])]
    for category, magnet in pairs:
        if [category, magnet] not in merged:
            merged.append([category, magnet])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps(merged, ensure_ascii=False))
    return path


def retry_failed_unstages(session_id: str) -> int:
    """Re-run the uploader's failed unstage DELETEs for *session_id*.

    Returns the number of pairs retried (0 when there is no file). Any error
    propagates so the caller refuses to drain the session; the file is kept
    for the next commit attempt and removed only after every DELETE ran.
    """
    path = retry_file_path(session_id)
    if not os.path.exists(path):
        return 0
    pairs = _load(path)
    from javdb.storage.db import HISTORY_DB_PATH, get_db
    from javdb.storage.repos.history_repo import HistoryRepo
    try:
        with get_db(HISTORY_DB_PATH) as conn:
            for category, magnet in pairs:
                HistoryRepo.drop_pending_torrent_write(conn, session_id, category, magnet)
    except Exception as exc:
        raise RuntimeError(
            f"retry of {len(pairs)} failed rejected-torrent unstage(s) from "
            f"{path} failed; refusing to commit: {exc}"
        ) from exc
    os.remove(path)
    return len(pairs)
