"""LTX releases that JavDB lists only as ed2k links (ADR-066).

The spider queues a link in ``PikpakHistory`` (:func:`queue_ltx_ed2k`); a later
pipeline step hands the queue to aMule, and to PikPak offline download what aMule
does not take or does not finish (:func:`submit_queued`).
Nothing here touches qBittorrent, ``TorrentHistory`` or ``DedupRecords``.

The bridge service is imported only while submitting: importing it opens the
bridge's log file, which the spider must not do.
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import unquote

from javdb.infra.logging import get_logger
from javdb.parsing.magnet_categorize import _has_subtitle_tag, _sort_key, is_ltx_name
from javdb.quality.features import SUBTITLE_EXTENSIONS
from javdb.storage.repos.operations_repo import OperationsRepo

logger = get_logger(__name__)

CATEGORY = "LTX ed2k"  # also the PikPak folder below PIKPAK_ROOT_FOLDER
STATUS_QUEUED = "queued"
_FAILED = ("failed", "amule_failed")  # amule_* rows are written by the aMule integration

MAX_PER_RUN = 20
MAX_TRIES = 3
RETRY_AFTER = timedelta(days=7)

_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_ED2K_LINK = re.compile(r"ed2k://\|file\|([^|\r\n]+)\|[1-9]\d*\|([0-9a-fA-F]{32})\|\S*")


def pick_ltx_ed2k(detail) -> Optional[str]:
    """The movie's best LTX ed2k link, or None when it has an LTX magnet or no such link."""
    if any(is_ltx_name(m.name) for m in detail.magnets):
        return None
    candidates = []
    for row in getattr(detail, "ed2k_links", None) or []:  # absent in an older Rust wheel
        match = _ED2K_LINK.fullmatch(row.href)
        if (
            match
            and is_ltx_name(row.name)
            and os.path.splitext(unquote(match.group(1)))[1].lower() not in SUBTITLE_EXTENSIONS
        ):
            candidates.append(row.to_dict())
    if not candidates:
        return None
    return max(candidates, key=lambda m: (_has_subtitle_tag(m), _sort_key(m)))["href"]


def _latest_by_hash(rows: list[dict]) -> dict[str, dict]:
    return {row["TorrentHash"].lower(): row for row in rows}


def _record(
    repo, ed2k_hash: str, video_code: str, link: str, status: str, error: str = "",
    if_latest: Optional[str] = None,
) -> None:
    now = datetime.now().strftime(_TIME_FORMAT)
    repo.append_pikpak_history({
        "torrent_hash": ed2k_hash,
        "torrent_name": video_code,
        "category": CATEGORY,
        "magnet_uri": link,
        "added_to_qb_date": now,  # when this row was written; ed2k links never enter qB
        "deleted_from_qb_date": "",
        "uploaded_to_pikpak_date": now if status == "success" else "",
        "transfer_status": status,
        "error_message": error,
    }, if_latest=if_latest)


def queue_ltx_ed2k(detail, video_code: str, session_id: Optional[str]) -> bool:
    """Queue the movie's LTX ed2k link unless it is already known. Never raises."""
    try:
        link = pick_ltx_ed2k(detail)
        if link is None or not video_code:
            return False
        ed2k_hash = _ED2K_LINK.fullmatch(link).group(2).lower()
        repo = OperationsRepo(session_id=session_id)
        for known_hash, row in _latest_by_hash(repo.load_ed2k_history()).items():
            if known_hash == ed2k_hash or (
                row["TorrentName"].upper() == video_code.upper()
                and row["TransferStatus"] not in _FAILED
            ):
                return False
        _record(repo, ed2k_hash, video_code, link, STATUS_QUEUED)
    except Exception:  # noqa: BLE001 - an ed2k problem must never break ingestion
        logger.warning("Could not queue the LTX ed2k link of %s", video_code, exc_info=True)
        return False
    logger.info("Queued LTX ed2k link for %s", video_code)
    return True


def submit_queued(
    *, session_id: Optional[str] = None, root_folder: Optional[str] = None, dry_run: bool = False,
) -> int:
    """Settle earlier downloads, then submit due links, oldest first.

    Returns an exit code: 1 for a systemic failure (history, aMule or PikPak
    unreachable), 0 otherwise. A single rejected link is only recorded.
    """
    try:
        return _submit_queued(session_id, root_folder, dry_run)
    except Exception as exc:  # noqa: BLE001 - reported through the exit code
        logger.exception("LTX ed2k step failed: %s", exc)
        return 1


def _submit_queued(session_id, root_folder, dry_run) -> int:
    from javdb.integrations.amule import service as amule
    from javdb.integrations.pikpak.bridge import service as bridge
    from javdb.storage.db import init_db

    init_db()
    repo = OperationsRepo(session_id=session_id)
    now = datetime.now()
    errors = 0

    rows = repo.load_ed2k_history()
    stalled: set[str] = set()
    if (
        not dry_run
        and amule.is_configured()
        and any(r["TransferStatus"] == amule.STATUS_SUBMITTED for r in _latest_by_hash(rows).values())
    ):
        try:
            _, downloads = amule.read_status(save=True, session_id=session_id)
            stalled = {d.ed2k_hash for d in downloads if d.stalled}
            rows = repo.load_ed2k_history()  # with the amule_success rows just saved
        except Exception as exc:  # noqa: BLE001 - PikPak's own work goes on
            logger.error("LTX ed2k: could not read aMule: %s", exc)
            errors += 1
    latest = _latest_by_hash(rows)
    origin: dict[str, dict] = {}  # our first row of a hash: the movie and link the spider chose
    failures: dict[str, list[dict]] = {}  # PikPak's, oldest first
    for row in rows:
        key = row["TorrentHash"].lower()
        if row["Category"] == CATEGORY:
            origin.setdefault(key, row)
        if row["TransferStatus"] == "failed":
            failures.setdefault(key, []).append(row)

    # A movie's newest link replaces its earlier, failed ones: those are not retried.
    current = {
        origin.get(h, row)["TorrentName"].upper(): h for h, row in latest.items()
        if h in origin or row["TransferStatus"] not in _FAILED
    }

    def is_due(ed2k_hash: str, status: str) -> bool:
        # A hash without a row of ours was sent with apps.cli.amule.submit: not ours to move.
        if ed2k_hash not in origin or current[origin[ed2k_hash]["TorrentName"].upper()] != ed2k_hash:
            return False
        if status not in (STATUS_QUEUED, *_FAILED) and not (
            status == amule.STATUS_SUBMITTED and ed2k_hash in stalled
        ):
            return False
        # Judged on PikPak's own tries, whatever aMule row came later.
        tries = failures.get(ed2k_hash)
        return not tries or (
            len(tries) < MAX_TRIES
            and now - datetime.strptime(tries[-1]["DateTimeAddedToQb"], _TIME_FORMAT) >= RETRY_AFTER
            and not any(
                (t["ErrorMessage"] or "").lower().endswith(bridge._FILE_DELETED_SUFFIX) for t in tries
            )
        )

    # ``latest`` keeps the order in which hashes first appeared, so oldest first.
    due = [(h, origin[h]) for h, row in latest.items() if is_due(h, row["TransferStatus"])]
    submitted = [
        (h, row) for h, row in latest.items()
        if row["TransferStatus"] == bridge.PIKPAK_STATUS_SUBMITTED
    ]
    logger.info(
        "LTX ed2k: %d to submit (up to %d this run), %d in progress on PikPak",
        len(due), min(len(due), MAX_PER_RUN), len(submitted),
    )
    if dry_run:
        for _, row in due[:MAX_PER_RUN]:
            logger.info("[Dry-Run] Would submit the ed2k link of %s", row["TorrentName"])
        return 0

    batch: dict[str, tuple[str, str]] = {}  # what goes to PikPak
    use_amule = amule.is_configured()
    handled = failed_in_a_row = 0
    for ed2k_hash, row in due:
        if handled == MAX_PER_RUN:
            break
        link, code = row["MagnetUri"], row["TorrentName"]
        # A PikPak try is never handed back to aMule, so only queued links go there.
        if use_amule and latest[ed2k_hash]["TransferStatus"] == STATUS_QUEUED:
            if failed_in_a_row == 3:
                continue  # aMule itself is down: the link waits, PikPak's own work goes on
            result = amule.submit_ed2k(link, code, session_id=session_id)
            failed = result.status == "failed"
            failed_in_a_row = failed_in_a_row + 1 if failed else 0
            errors += failed or not result.recorded
            if result.status != "rejected":
                handled += 1
                continue
        handled += 1
        batch[link] = (ed2k_hash, code)

    def record(*row, if_latest: Optional[str] = None) -> None:
        # Keep going: every row not written here is a link sent again next run.
        nonlocal errors
        try:
            _record(repo, *row, if_latest=if_latest)
        except Exception as exc:  # noqa: BLE001 - reported through the exit code
            logger.error("LTX ed2k: %s is %s but its PikpakHistory row was not saved: %s", row[1], row[3], exc)
            errors += 1

    if submitted:
        phases = asyncio.run(
            bridge.fetch_pikpak_task_phases(bridge.PIKPAK_EMAIL, bridge.PIKPAK_PASSWORD)
        )
        for ed2k_hash, row in submitted:
            outcome = _settle(bridge, row, phases, now)
            if outcome:
                logger.info("LTX ed2k: %s %s %s", row["TorrentName"], *outcome)
                # Another run may have settled this task already; failures are counted.
                record(ed2k_hash, row["TorrentName"], row["MagnetUri"], *outcome,
                       if_latest=bridge.PIKPAK_STATUS_SUBMITTED)

    accepted, rejected = asyncio.run(bridge.process_pikpak_batch(
        list(batch), bridge.PIKPAK_EMAIL, bridge.PIKPAK_PASSWORD,
        delay_between_requests=bridge.PIKPAK_REQUEST_DELAY,
        root_folder=root_folder,
        magnet_to_category=dict.fromkeys(batch, CATEGORY),
    ))
    submitted_at = datetime.now().strftime(_TIME_FORMAT)
    for link, task_id, phase in accepted:
        done = phase == bridge.PIKPAK_PHASE_COMPLETE
        record(
            *batch[link], link,
            "success" if done else bridge.PIKPAK_STATUS_SUBMITTED,
            "" if done else f"{task_id}{bridge._SUBMITTED_AT_SEP}{submitted_at}",
        )
    for link, error in rejected:
        # A full drive is not the link's fault: no row, so it stays queued.
        if bridge.PIKPAK_STORAGE_FULL_ERROR not in error.lower():
            record(*batch[link], link, "failed", error)
    return 1 if errors else 0


def _settle(bridge, row: dict, phases: dict, now: datetime) -> Optional[tuple[str, str]]:
    """``(status, error)`` for a finished PikPak task, None while it is still running."""
    task_id, _, since = (row["ErrorMessage"] or "").partition(bridge._SUBMITTED_AT_SEP)
    if task_id not in phases:
        return "failed", f"PikPak offline task {task_id} is no longer listed"
    phase, message = phases[task_id]
    if phase == bridge.PIKPAK_PHASE_COMPLETE:
        return "success", ""
    if phase == bridge.PIKPAK_PHASE_ERROR:
        return "failed", f"PikPak offline task {task_id} failed: {message or phase}"
    if now - datetime.strptime(since, _TIME_FORMAT) >= bridge.PIKPAK_SUBMITTED_DEADLINE:
        return "failed", f"PikPak offline task {task_id} not complete in time (phase={phase})"
    return None
