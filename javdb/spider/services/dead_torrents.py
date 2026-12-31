"""Replace torrents that PikPak cannot reach (ADR-068)."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from javdb.infra.config import use_sqlite
from javdb.infra.logging import get_logger
from javdb.integrations.qb.client import extract_hash_from_magnet
from javdb.ops.reconcile.persistence import open_outcome_repo
from javdb.parsing.magnet_categorize import categorize
from javdb.spider.contracts import indicators_to_category
from javdb.spider.fetch.index import detail_entry

logger = get_logger(__name__)

MAX_REPLACEMENTS = 3  # per movie
MAX_MOVIES_PER_RUN = 20
REVISIT_DAYS = 7


def load_dead_torrents() -> dict[str, str]:
    """``{torrent hash: video code}``; empty without DB storage or on a read failure."""
    if not use_sqlite():
        return {}
    try:
        with open_outcome_repo() as repo:
            return repo.list_dead_torrents()
    except Exception as e:
        logger.warning(f"Could not load dead torrents, none is replaced in this run: {e}")
        return {}


def release_dead_torrents(history: dict, dead: dict[str, str], rclone_inventory: dict) -> list[dict]:
    """Remove dead torrents from *history* for the movies we have no copy of.

    Their category then counts as missing, so the normal rules pick the next
    torrent. Movies in the library keep their history: releasing them would
    download them again. Returns the detail-page entries of the movies not
    visited for ``REVISIT_DAYS``, oldest visit first.

    shortcut: a page that always fails or is content-filtered stays first in
    this order; record the attempt if such movies ever fill the per-run cap.
    """
    if not dead or not rclone_inventory:
        return []
    movies = {}  # href -> (video code, dead torrent keys)
    for href, record in history.items():
        keys = [k for k, t in record.get("torrents", {}).items()
                if extract_hash_from_magnet(t.get("MagnetUri") or "") in dead]
        code = (record.get("VideoCode") or "").upper()
        if keys and code and code not in rclone_inventory:
            movies[href] = (code, keys)
    if not movies:
        return []
    try:
        with open_outcome_repo() as repo:
            obtained = repo.obtained_by_video_code({code for code, _ in movies.values()})
    except Exception as e:
        logger.warning(f"Could not check dead torrents, none is replaced in this run: {e}")
        return []

    dead_per_code = Counter(dead.values())
    cutoff = (datetime.now() - timedelta(days=REVISIT_DAYS)).strftime("%Y-%m-%d")
    due, gave_up = [], []
    for href, (code, keys) in movies.items():
        if code in obtained:
            continue
        if dead_per_code[code] > MAX_REPLACEMENTS:
            gave_up.append(code)
            continue
        record = history[href]
        for key in keys:
            del record["torrents"][key]
        record["torrent_types"] = [indicators_to_category(*key) for key in record["torrents"]]
        visited = record.get("DateTimeVisited") or ""
        if visited[:10] <= cutoff:
            due.append((visited, href, code))
    if gave_up:
        logger.warning(
            f"No torrent could be downloaded for {len(gave_up)} movies after "
            f"{MAX_REPLACEMENTS} replacements: {', '.join(sorted(gave_up))}"
        )
    return [detail_entry(href, code) for _, href, code in sorted(due)]


def drop_dead_magnets(magnet_links: dict, movie_detail, dead, entry_index: str) -> dict:
    """*magnet_links*, picked again without the *dead* torrents if the page has any."""
    if not dead or movie_detail is None:
        return magnet_links
    magnets = movie_detail.get_magnets_as_legacy()
    alive = [m for m in magnets if extract_hash_from_magnet(m["href"]) not in dead]
    return magnet_links if len(alive) == len(magnets) else categorize(alive, entry_index)
