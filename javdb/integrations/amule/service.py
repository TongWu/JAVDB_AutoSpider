"""Send ed2k links to aMule and read their state back (ADR-064).

State lives in ``PikpakHistory``, keyed by the lower-case ed2k hash, under
``amule_*`` statuses so PikPak readers never take an aMule file for a PikPak one.
Nothing here touches qBittorrent, ``TorrentHistory`` or the dedup tables.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from javdb.infra.config import cfg, use_db_storage
from javdb.infra.logging import get_logger
from javdb.integrations.amule.client import AmuleApiClient, AmuleApiError, number_in

logger = get_logger(__name__)

STATUS_SUBMITTED = "amule_submitted"
STATUS_SUCCESS = "amule_success"
STATUS_FAILED = "amule_failed"
# The last two are PikPak's: a hash PikPak holds or is fetching is not sent again.
_HANDED_OVER = {STATUS_SUBMITTED, STATUS_SUCCESS, "submitted", "success"}

STALLED_AFTER_DAYS = 14
_HISTORY_CATEGORY = "aMule"
# The category in aMule itself; the operator creates it there and picks its folder.
AMULE_CATEGORY = "JavDB LTX"
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_ED2K_LINK = re.compile(r"ed2k://\|file\|([^|\s]+)\|([1-9]\d*)\|([0-9a-fA-F]{32})\|\S*")


@dataclass(frozen=True)
class AmuleSubmitResult:
    """Outcome of :func:`submit_ed2k`.

    ``status`` is one of:

    * ``submitted`` - aMule accepted the link now.
    * ``duplicate`` - aMule or PikPak already has it; nothing was sent.
    * ``rejected`` - aMule refused the link, or it is not a valid ed2k file link.
    * ``failed`` - not sent, or the outcome is unknown; safe to call again.

    ``recorded`` is False when the PikpakHistory row could not be saved; calling
    again writes it without a second download.
    """

    status: str
    ed2k_hash: str = ""
    detail: str = ""
    recorded: bool = True

    @property
    def ok(self) -> bool:
        return self.recorded and self.status in ("submitted", "duplicate")


@dataclass(frozen=True)
class AmuleDownload:
    ed2k_hash: str
    name: str
    state: str
    percent: float
    sources: int
    tracked: bool
    stalled: bool = False


def ed2k_hash_of(link: str) -> Optional[str]:
    """Lower-case hash of a single ed2k file link, or None when it is not one."""
    match = _ED2K_LINK.fullmatch(link or "")
    return match.group(3).lower() if match else None


def is_configured() -> bool:
    return bool(cfg("AMULE_API_URL", "")) and bool(cfg("AMULE_API_PASSWORD", ""))


def _client() -> AmuleApiClient:
    return AmuleApiClient(cfg("AMULE_API_URL", ""), cfg("AMULE_API_PASSWORD", ""))


def _repo(session_id: Optional[str]):
    from javdb.storage.db import init_db
    from javdb.storage.repos.operations_repo import OperationsRepo

    init_db()
    return OperationsRepo(session_id=session_id)


def _is_complete(entry: dict) -> bool:
    # Queue rows carry ``status``; shared files carry ``incomplete`` instead.
    if "status" in entry:
        return entry["status"] == "completed"
    return entry.get("incomplete") is False


def _record(
    repo, ed2k_hash: str, video_code: str, link: str, status: str, detail: str = "",
    if_latest: Optional[str] = None,
) -> None:
    # DateTimeUploadedToPikpak stays empty: the PikPak trend chart counts it.
    repo.append_pikpak_history({
        "torrent_hash": ed2k_hash,
        "torrent_name": video_code,
        "category": _HISTORY_CATEGORY,
        "magnet_uri": link,
        "added_to_qb_date": datetime.now().strftime(_TIME_FORMAT),
        "deleted_from_qb_date": "",
        "uploaded_to_pikpak_date": "",
        "transfer_status": status,
        "error_message": detail,
    }, if_latest=if_latest)


def submit_ed2k(
    link: str, video_code: str, *, session_id: Optional[str] = None,
) -> AmuleSubmitResult:
    """Queue one ed2k link in aMule, at most once per ed2k hash. Never raises."""
    link = (link or "").strip()
    ed2k_hash = ed2k_hash_of(link)
    if ed2k_hash is None:
        return AmuleSubmitResult("rejected", detail="not an ed2k file link")
    if not is_configured():
        return AmuleSubmitResult("failed", ed2k_hash, "AMULE_API_URL / AMULE_API_PASSWORD not set")
    if not use_db_storage():
        return AmuleSubmitResult("failed", ed2k_hash, "database storage is off, cannot track it")

    try:
        repo = _repo(session_id)
        previous = repo.latest_pikpak_status(ed2k_hash)
    except Exception as exc:
        # Without the history a repeat cannot be ruled out, so nothing is sent.
        logger.warning("aMule: could not read PikpakHistory: %s", type(exc).__name__)
        return AmuleSubmitResult("failed", ed2k_hash, "could not read PikpakHistory")
    if previous in _HANDED_OVER:
        return AmuleSubmitResult("duplicate", ed2k_hash, f"already recorded as {previous}")

    try:
        client = _client()
        existing = client.find(ed2k_hash)
        if existing is None:
            category_index = client.category_index(AMULE_CATEGORY)
            if not category_index:
                logger.info("aMule: no category %r, using the default one", AMULE_CATEGORY)
            try:
                client.add_link(link, category_index)
            except AmuleApiError as exc:
                # aMule also refuses a link whose file it already shares, so look again.
                existing = client.find(ed2k_hash) if exc.code == "amuled_rejected" else None
                if existing is None:
                    raise
        if existing is None:
            outcome = AmuleSubmitResult("submitted", ed2k_hash)
        else:
            outcome = AmuleSubmitResult("duplicate", ed2k_hash, "already in aMule")
        status = STATUS_SUCCESS if existing and _is_complete(existing) else STATUS_SUBMITTED
    except (AmuleApiError, ValueError) as exc:
        logger.warning("aMule: %s not submitted: %s", video_code, exc)
        if getattr(exc, "code", "") != "amuled_rejected":
            return AmuleSubmitResult("failed", ed2k_hash, str(exc))
        outcome = AmuleSubmitResult("rejected", ed2k_hash, str(exc))
        status = STATUS_FAILED

    try:
        _record(repo, ed2k_hash, video_code, link, status, outcome.detail)
    except Exception as exc:
        # A later call finds the file in aMule and writes the missing row.
        logger.error("aMule: %s is %s but its PikpakHistory row was not saved: %s",
                     video_code, outcome.status, type(exc).__name__)
        return AmuleSubmitResult(
            outcome.status, ed2k_hash, f"{outcome.detail} (history row not saved)".strip(),
            recorded=False,
        )
    logger.info("aMule: %s %s", video_code, outcome.status)
    return outcome


def _is_stalled(client: AmuleApiClient, row: dict) -> bool:
    """No data for STALLED_AFTER_DAYS. The timestamp is only in the detail call."""
    cutoff = time.time() - STALLED_AFTER_DAYS * 86400
    try:
        submitted_at = datetime.strptime(row.get("DateTimeAddedToQb") or "", _TIME_FORMAT).timestamp()
    except ValueError:
        submitted_at = 0
    if submitted_at > cutoff:
        return False
    last_received = (client.find(row["TorrentHash"]) or {}).get("last_received_at")
    # null means aMule does not know, which is no evidence of a stall.
    return isinstance(last_received, (int, float)) and last_received <= cutoff


def read_status(
    *, save: bool = False, session_id: Optional[str] = None,
) -> tuple[dict, list[AmuleDownload]]:
    """Return aMule's connection status and its downloads.

    Links aMule took from this project stay listed: ``missing`` when aMule no longer
    knows them (finished and moved away, or cancelled), ``completed`` once recorded
    as finished. One that PikPak took over is listed only while aMule still has it.
    ``save=True`` also appends an ``amule_success`` row for each submitted file aMule
    reports as complete.
    Raises ``AmuleApiError`` or ``ValueError`` when aMule cannot be read, or when
    ``save`` is asked for without database storage.
    """
    if save and not use_db_storage():
        raise ValueError("database storage is off, cannot save")
    client = _client()
    connection = client.status()
    queue = {d["hash"].lower(): d for d in client.downloads()}

    repo = _repo(session_id) if use_db_storage() else None
    latest: dict[str, dict] = {}
    tracked = set()
    if repo is not None:
        for row in sorted(repo.load_pikpak_history(), key=lambda r: r["Id"]):
            key = (row["TorrentHash"] or "").lower()
            if key:
                latest[key] = row
                if row["TransferStatus"] in (STATUS_SUBMITTED, STATUS_SUCCESS):
                    tracked.add(key)

    downloads = []
    for ed2k_hash in [*queue, *(h for h in latest if h in tracked and h not in queue)]:
        row = latest.get(ed2k_hash) or {}
        # Newest row of any kind: after a PikPak takeover its row must stay the
        # newest, so no amule_success is appended then.
        recorded = row.get("TransferStatus")
        entry = queue.get(ed2k_hash)
        if entry is None and recorded != STATUS_SUCCESS:
            entry = client.find(ed2k_hash)
        if entry is None and recorded not in (STATUS_SUBMITTED, STATUS_SUCCESS):
            continue
        complete = _is_complete(entry) if entry else recorded == STATUS_SUCCESS
        if complete and save and recorded == STATUS_SUBMITTED:
            # PikPak may have taken the link over since the history was read.
            _record(repo, ed2k_hash, row["TorrentName"], row["MagnetUri"], STATUS_SUCCESS,
                    if_latest=STATUS_SUBMITTED)
        if complete:
            state = "completed"
        elif entry is None:
            state = "missing"
        else:
            state = str(entry.get("status") or "unknown")
        entry = entry or {}
        downloads.append(AmuleDownload(
            ed2k_hash=ed2k_hash,
            name=str(entry.get("name") or row.get("TorrentName") or ""),
            state=state,
            percent=100.0 if complete else float(number_in(entry, "progress", "percent") or 0),
            sources=int(number_in(entry, "sources", "total") or 0),
            tracked=ed2k_hash in tracked,
            stalled=(recorded == STATUS_SUBMITTED and state not in ("missing", "completed")
                     and _is_stalled(client, row)),
        ))
    return connection, downloads
