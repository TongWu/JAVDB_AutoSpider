#!/usr/bin/env python3
"""Align rclone inventory with MovieHistory for missing movie codes.

Scope:
1) Only process movie codes present in RcloneInventory but missing in MovieHistory.
2) For each missing code, search JavDB by code, match exact video code (with a
   letter-suffix fallback for codes like ``200GANA-3327`` → ``GANA-3327`` on the
   same page, then a slept re-search if needed), parse detail page, and upsert
   MovieHistory/TorrentHistory. History rows use the **listing** code from JavDB
   (e.g. ``GANA-3327``); magnets and upgrade planning still key on the inventory
   code (e.g. ``200GANA-3327``).
3) Compare parsed torrents against inventory per family. The planner keeps the
   best censored variant and the best uncensored variant independently, then
   generates qBittorrent upgrade tasks and an rclone purge plan for only the
   lower-quality entries inside the upgraded family.

Proxy-backed fetching is enabled by default. Parallel mode (one worker per
proxy) is used when proxy is enabled and the proxy pool is configured. Use
``--no-proxy`` to force direct/sequential fetching for debugging.

HTTP fetching matches the main spider: initial requests do not force CF bypass;
``RequestHandler`` / global handler may enable bypass on fallback after failures.
Search uses **only the first results page** per video code.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin

import requests

REPO_ROOT = Path(__file__).resolve().parents[3]
os.chdir(REPO_ROOT)
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from javdb.parsing import parse_detail_page, parse_index_page
from javdb.parsing.common import normalize_javdb_href_path
from javdb.parsing.fallback.index_parser import (
    derive_letter_suffix_fallback_video_code,
    find_exact_video_code_match,
)
from javdb.parsing.search_exact import find_exact_entry_first_search_page
from javdb.spider.fetch.fallback import get_page_url
from javdb.spider.fetch.fetch_engine import PER_WORKER_TASK_CAP_ERROR
from javdb.spider.fetch.session import is_login_page
import javdb.spider.runtime.state as spider_state
from javdb.pipeline.adapters import (
    build_alignment_purge_plan_rows as _ie_build_alignment_purge_plan_rows,
    build_alignment_qb_row as _ie_build_alignment_qb_row,
)
from javdb.pipeline.planner import build_alignment_upgrade_plan
from javdb.pipeline.policies import (
    alignment_best_inventory_rank as _ie_best_inventory_rank,
    alignment_best_parsed_category as _ie_best_parsed_category,
    alignment_inventory_entry_rank as _ie_inventory_entry_rank,
    alignment_parsed_category_rank as _ie_parsed_category_rank,
)
from javdb.infra.config import cfg
from javdb.storage.db import (
    init_db,
    set_active_run_identity,
    SESSION_ID_PATTERN,
)
from javdb.storage.repos.history_repo import HistoryRepo
from javdb.storage.repos.operations_repo import OperationsRepo
from javdb.storage.repos.session_lifecycle_repo import SessionLifecycleRepo
from javdb.infra.logging import get_logger, setup_logging
from javdb.spider.magnet_extractor import extract_magnets
from javdb.infra.paths import ensure_dated_dir
from javdb.spider.url_helper import build_search_url
from javdb.spider.runtime.sleep import movie_sleep_mgr

setup_logging()
logger = get_logger(__name__)
# Same channel as fetch_engine so "Per-worker cap" lines keep the FetchEngine label.
_fetch_engine_logger = get_logger('javdb.spider.fetch.fetch_engine')

_QB_FIELDNAMES = [
    'href',
    'video_code',
    'page',
    'hacked_subtitle',
    'hacked_no_subtitle',
    'subtitle',
    'no_subtitle',
]

_PURGE_PLAN_FIELDNAMES = [
    'video_code',
    'source_path',
    'existing_sensor',
    'existing_subtitle',
    'new_torrent_category',
    'reason',
]

_RESULT_FIELDNAMES = [
    'video_code',
    'status',
    'href',
    'detail_href',
    'actor_name',
    'chosen_upgrade_category',
    'message',
]

_RESULT_CSV_BASENAME = 'InventoryHistoryAlign_Result.csv'


@dataclass
class MissingProcessResult:
    video_code: str
    status: str
    href: str = ''
    detail_href: str = ''
    actor_name: str = ''
    chosen_upgrade_category: str = ''
    message: str = ''


def _normalize_code(value: str) -> str:
    return (value or '').strip().upper()


def compute_missing_codes(
    inventory: Dict[str, List[dict]],
    history_by_href: Dict[str, dict],
    only_codes: Optional[Iterable[str]] = None,
    skip_codes: Optional[Iterable[str]] = None,
) -> List[str]:
    history_codes = {
        _normalize_code(v.get('VideoCode', ''))
        for v in history_by_href.values()
        if _normalize_code(v.get('VideoCode', ''))
    }
    inventory_codes = {_normalize_code(c) for c in inventory.keys() if _normalize_code(c)}
    missing = sorted(inventory_codes - history_codes)
    if only_codes:
        wanted = {_normalize_code(c) for c in only_codes if _normalize_code(c)}
        missing = [c for c in missing if c in wanted]
    if skip_codes:
        skip = {_normalize_code(c) for c in skip_codes if _normalize_code(c)}
        missing = [c for c in missing if c not in skip]
    return missing


def _parsed_category_rank(category: str) -> int:
    return _ie_parsed_category_rank(category)


def _inventory_entry_rank(entry: dict) -> int:
    return _ie_inventory_entry_rank(entry)


def _best_inventory_rank(entries: List[dict]) -> int:
    return _ie_best_inventory_rank(entries)


def _best_parsed_category(magnet_links: Dict[str, str]) -> str:
    return _ie_best_parsed_category(magnet_links)


def _to_qb_row(href: str, video_code: str, chosen_category: str, magnet_links: Dict[str, str]) -> dict:
    return _ie_build_alignment_qb_row(href, video_code, chosen_category, magnet_links)


def _to_purge_plan_rows(
    video_code: str,
    inventory_entries: List[dict],
    parsed_best_rank: int,
    new_torrent_category: str,
) -> List[dict]:
    return _ie_build_alignment_purge_plan_rows(
        video_code,
        inventory_entries,
        parsed_best_rank,
        new_torrent_category,
    )


def _history_video_code_for_moviehistory(exact_entry, inventory_video_code: str) -> str:
    """Video code stored in MovieHistory: JavDB list/detail code, not the inventory alias."""
    listed = (getattr(exact_entry, 'video_code', None) or '').strip().upper()
    return listed or (inventory_video_code or '').strip().upper()


_DEFAULT_HISTORY_BATCH_SIZE = 50

# Torrent buckets recorded for each aligned movie. All four are staged when
# present — matching the pre-ADR-005 alignment behaviour (the retired
# ``db_upsert_history`` wrote every non-empty category), not the spider's
# best-of-pair collapse in ``save_parsed_movie_to_history``.
_TORRENT_CATEGORIES = ('hacked_subtitle', 'hacked_no_subtitle', 'subtitle', 'no_subtitle')


def _blank_actor_field_to_none(value):
    """Map an empty / placeholder actor value to ``None``.

    The pending-stage write coerces an empty ``ActorName`` / ``ActorGender`` /
    ``ActorLink`` (``''``) to ``None`` (``payload.get("X") or ...``), but an
    empty ``SupportingActors`` of ``'[]'`` is truthy and survives verbatim.
    The commit path treats a ``None`` field as "leave the existing column
    unchanged" and a non-``None`` field as "overwrite", so a parse that found
    no actors would otherwise stamp ``'[]'`` over good supporting-actor data on
    an existing canonical movie. The retired ``db_upsert_history`` was guarded
    by ``_has_meaningful_actor_data``; reproduce that protection here by
    nulling blank fields before they reach the stage so the commit preserves
    existing actor metadata.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == '[]':
        return None
    return value


def _stage_aligned_movie(repo: HistoryRepo, session_id: str, upsert_kwargs: dict) -> None:
    """Stage one aligned movie + its torrents into the session pending tables.

    Mirrors the write surface of the retired ``db_upsert_history``: a
    MovieHistory row plus one TorrentHistory row per non-empty bucket in
    ``_TORRENT_CATEGORIES``. The rows land in the live tables only when the
    caller commits the session (``HistoryRepo.commit_session``).
    """
    href = upsert_kwargs['href']
    video_code = upsert_kwargs['video_code']
    magnet_links = upsert_kwargs.get('magnet_links') or {}
    size_links = upsert_kwargs.get('size_links') or {}
    file_count_links = upsert_kwargs.get('file_count_links') or {}
    resolution_links = upsert_kwargs.get('resolution_links') or {}

    repo.stage_movie(
        session_id,
        {
            'Href': href,
            'VideoCode': video_code,
            'ActorName': _blank_actor_field_to_none(upsert_kwargs.get('actor_name')),
            'ActorGender': _blank_actor_field_to_none(upsert_kwargs.get('actor_gender')),
            'ActorLink': _blank_actor_field_to_none(upsert_kwargs.get('actor_link')),
            'SupportingActors': _blank_actor_field_to_none(
                upsert_kwargs.get('supporting_actors')
            ),
        },
    )
    for cat in _TORRENT_CATEGORIES:
        magnet = magnet_links.get(cat)
        if not magnet:
            continue
        repo.stage_torrent(
            session_id,
            {
                'Href': href,
                'VideoCode': video_code,
                'Category': cat,
                'MagnetUri': magnet,
                'Size': size_links.get(cat, ''),
                'FileCount': int(file_count_links.get(cat, 0) or 0),
                'ResolutionType': resolution_links.get(cat),
            },
        )


class _BatchedHistoryWriter:
    """Buffer aligned movies and stage them into the session pending tables.

    Replaces the retired ``db_upsert_history`` direct-upsert path (ADR-005
    PR-4). Buffered rows are flushed in batches through the session-scoped
    staging API (``HistoryRepo.stage_movie`` / ``stage_torrent``); the
    caller commits the session once at the end of the run so the pending
    rows land in MovieHistory / TorrentHistory.

    ``session_id`` is the active ``ReportSessions.Id`` (pending mode) for
    this run. Use from a single thread (alignment's result consumer runs in
    the main thread; workers do not call ``add`` directly).
    """

    def __init__(self, session_id: str, batch_size: int = _DEFAULT_HISTORY_BATCH_SIZE):
        self._session_id = session_id
        self._batch_size = max(1, int(batch_size))
        self._upsert_rows: List[dict] = []
        self._delete_codes: List[str] = []
        self.flushed_rows = 0
        self.flushed_batches = 0

    def add(self, upsert_kwargs: dict, delete_code: Optional[str] = None) -> None:
        self._upsert_rows.append(upsert_kwargs)
        if delete_code:
            self._delete_codes.append(delete_code)
        if len(self._upsert_rows) >= self._batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._upsert_rows and not self._delete_codes:
            return
        if not self._session_id:
            # Defensive: dry-run constructs the writer with session_id=None but
            # never stages (add()/flush() are guarded by `not args.dry_run`).
            # Guard against a future refactor staging without a real session.
            raise RuntimeError(
                "_BatchedHistoryWriter.flush() requires a session_id; "
                "staged history rows cannot land without a pending session."
            )
        n_up = len(self._upsert_rows)
        if self._upsert_rows:
            repo = HistoryRepo()
            for row in self._upsert_rows:
                _stage_aligned_movie(repo, self._session_id, row)
            self._upsert_rows = []
        if self._delete_codes:
            ops_repo = OperationsRepo()
            for code in self._delete_codes:
                ops_repo.delete_align_no_exact_match(code)
        self._delete_codes = []
        if n_up:
            self.flushed_rows += n_up
            self.flushed_batches += 1
            logger.info(
                "Staged history batch: %d movie(s) (cumulative %d in %d batch(es))",
                n_up, self.flushed_rows, self.flushed_batches,
            )


def _build_db_upsert_kwargs(detail_href: str, video_code: str, magnet_links: dict,
                            actor_name: str, actor_gender: str, actor_link: str,
                            supporting_actors: str) -> dict:
    """Build the row dict consumed by ``_stage_aligned_movie`` / the writer."""
    return {
        'href': detail_href,
        'video_code': video_code,
        'magnet_links': {
            'hacked_subtitle': magnet_links.get('hacked_subtitle', ''),
            'hacked_no_subtitle': magnet_links.get('hacked_no_subtitle', ''),
            'subtitle': magnet_links.get('subtitle', ''),
            'no_subtitle': magnet_links.get('no_subtitle', ''),
        },
        'size_links': {
            'hacked_subtitle': magnet_links.get('size_hacked_subtitle', ''),
            'hacked_no_subtitle': magnet_links.get('size_hacked_no_subtitle', ''),
            'subtitle': magnet_links.get('size_subtitle', ''),
            'no_subtitle': magnet_links.get('size_no_subtitle', ''),
        },
        'file_count_links': {
            'hacked_subtitle': int(magnet_links.get('file_count_hacked_subtitle', 0) or 0),
            'hacked_no_subtitle': int(magnet_links.get('file_count_hacked_no_subtitle', 0) or 0),
            'subtitle': int(magnet_links.get('file_count_subtitle', 0) or 0),
            'no_subtitle': int(magnet_links.get('file_count_no_subtitle', 0) or 0),
        },
        'resolution_links': {
            'hacked_subtitle': magnet_links.get('resolution_hacked_subtitle'),
            'hacked_no_subtitle': magnet_links.get('resolution_hacked_no_subtitle'),
            'subtitle': magnet_links.get('resolution_subtitle'),
            'no_subtitle': magnet_links.get('resolution_no_subtitle'),
        },
        'actor_name': actor_name,
        'actor_gender': actor_gender,
        'actor_link': actor_link,
        'supporting_actors': supporting_actors,
    }


def _init_spider_requester(use_proxy: bool) -> requests.Session:
    reports_dir = cfg('REPORTS_DIR', 'reports')
    os.makedirs(reports_dir, exist_ok=True)
    spider_state.setup_proxy_pool(use_proxy=use_proxy)
    spider_state.initialize_request_handler()
    return requests.Session()


def _fetch_html(
    session: requests.Session,
    url: str,
    *,
    use_proxy: bool,
) -> Optional[str]:
    # Same default as spider main: no forced CF bypass; handler may fall back.
    return spider_state.get_page(
        url,
        session=session,
        use_cookie=True,
        use_proxy=use_proxy,
        module_name='spider',
        max_retries=3,
        use_cf_bypass=False,
    )


def _write_csv(path: str, fieldnames: List[str], rows: List[dict]) -> str:
    if not rows:
        if os.path.exists(path):
            os.remove(path)
        logger.info("Skipping empty CSV output (header-only suppressed): %s", path)
        return ''
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def _normalize_result_row(row: dict) -> dict:
    normalized = {
        field: '' if row.get(field) is None else str(row.get(field, ''))
        for field in _RESULT_FIELDNAMES
    }
    normalized['video_code'] = _normalize_code(normalized.get('video_code', ''))
    return normalized


def _read_csv_rows(path: str) -> List[dict]:
    try:
        with open(path, 'r', newline='', encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []
    except Exception as exc:
        logger.warning("Failed to read CSV %s: %s", path, exc)
        raise


def _find_legacy_result_csvs(output_dir: str) -> List[str]:
    root = Path(output_dir)
    if not root.exists():
        return []
    return sorted(
        str(path)
        for path in root.rglob('InventoryHistoryAlign_Result_*.csv')
        if path.is_file()
    )


def _merge_result_rows(rows: Iterable[dict], merged_by_code: Dict[str, dict], *, overwrite: bool) -> None:
    for row in rows:
        normalized = _normalize_result_row(row)
        video_code = normalized.get('video_code', '')
        if not video_code:
            logger.warning("Skipping align result row without video_code: %s", row)
            continue
        if overwrite or video_code not in merged_by_code:
            merged_by_code[video_code] = normalized


def _write_consolidated_result_csv(output_dir: str, rows: List[dict]) -> str:
    os.makedirs(output_dir, exist_ok=True)
    consolidated_path = os.path.join(output_dir, _RESULT_CSV_BASENAME)
    legacy_paths = _find_legacy_result_csvs(output_dir)
    merged_by_code: Dict[str, dict] = {}

    if os.path.exists(consolidated_path):
        _merge_result_rows(_read_csv_rows(consolidated_path), merged_by_code, overwrite=True)
        for legacy_path in legacy_paths:
            _merge_result_rows(_read_csv_rows(legacy_path), merged_by_code, overwrite=False)
    else:
        for legacy_path in legacy_paths:
            _merge_result_rows(_read_csv_rows(legacy_path), merged_by_code, overwrite=True)

    _merge_result_rows(rows, merged_by_code, overwrite=True)

    merged_rows = sorted(merged_by_code.values(), key=lambda row: row['video_code'])
    written_path = _write_csv(consolidated_path, _RESULT_FIELDNAMES, merged_rows)

    removed_legacy = 0
    for legacy_path in legacy_paths:
        try:
            os.remove(legacy_path)
            removed_legacy += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Failed to remove legacy align result CSV %s: %s", legacy_path, exc)

    if legacy_paths:
        logger.info(
            "Consolidated %d legacy align result CSV(s) into %s",
            removed_legacy,
            written_path or consolidated_path,
        )

    return written_path


def _enqueue_qb_from_csv(
    csv_path: str, use_proxy: bool, category_override: str = '',
    session_id: Optional[str] = None, dry_run: bool = False,
) -> Tuple[bool, Set[str]]:
    """Enqueue the upgrade CSV into qB.

    Returns ``(all_ok, accepted_codes)``: ``all_ok`` is False when qB was
    unreachable or any add failed; ``accepted_codes`` holds the video codes
    whose every upgrade torrent was added or already present in qB. Only
    those codes may have their lower-version folders scheduled for purge.

    Each new add writes a 'queued' AcquisitionOutcome row (as the qB
    uploader does) so the dedup executor can see it complete.
    """
    from javdb.integrations.qb.uploader import service as qb_uploader

    qb_uploader.initialize_proxy_helper(use_proxy)
    if not qb_uploader.test_qbittorrent_connection(use_proxy):
        logger.error("qBittorrent is not reachable")
        return False, set()
    session = requests.Session()
    if not qb_uploader.login_to_qbittorrent(session, use_proxy):
        logger.error("qBittorrent login failed")
        return False, set()

    torrents, exists = qb_uploader.read_csv_file(csv_path)
    if not exists:
        logger.error("qB input CSV not found: %s", csv_path)
        return False, set()
    if not torrents:
        logger.info("No upgrade torrents to enqueue")
        return True, set()

    existing_hashes = qb_uploader.get_existing_torrents(session, use_proxy)
    added = 0
    accepted: Set[str] = set()
    failed: Set[str] = set()
    queued_lost: Set[str] = set()
    for t in torrents:
        code = t.get('video_code', '')
        if qb_uploader.is_torrent_exists(t['magnet'], existing_hashes):
            accepted.add(code)
            continue
        if dry_run:
            logger.info("[DRY RUN] Would enqueue upgrade torrent for %s", code)
            continue
        ok = qb_uploader.add_torrent_to_qbittorrent(
            session,
            t['magnet'],
            t['title'],
            mode='adhoc',
            use_proxy=use_proxy,
            category_override=category_override or None,
        )
        if ok:
            added += 1
            accepted.add(code)
            if qb_uploader._record_queued_acquisition(t, session_id) is False:
                queued_lost.add(code)
        else:
            failed.add(code)
    logger.info("qB enqueue complete: %d/%d added", added, len(torrents))
    if session_id and not dry_run:
        # The alignment session is already committed, so nothing else would
        # retry a handed-off 'queued' write (it resets a stale completion).
        from javdb.storage.sessions.queued_retry import retry_failed_queued
        try:
            retry_failed_queued(session_id)
        except Exception:
            logger.error("Could not write handed-off acquisition 'queued' rows",
                         exc_info=True)
            return False, accepted - failed
    if queued_lost:
        logger.error("Acquisition 'queued' rows were not written for %d code(s): %s",
                     len(queued_lost), ', '.join(sorted(queued_lost)))
        return False, accepted - failed
    if failed:
        logger.error(
            "qB rejected upgrade torrents for %d code(s): %s",
            len(failed), ', '.join(sorted(failed)),
        )
    return not failed, accepted - failed


def _schedule_dedup_purges(
    rows: List[dict], detected_at: str, session_id: Optional[str], *, dry_run: bool,
) -> None:
    """Persist gated purge-plan rows as pending DedupRecords instead of purging.

    qB accepting the upgrade is not enough: a queued torrent can stall forever.
    The daily ``apps.cli.rclone.manager --execute`` step purges a record only
    once its replacement completed or landed in the inventory.
    """
    if dry_run:
        logger.info("[DRY RUN] Would schedule %d folder(s) for dedup purge", len(rows))
        return
    from javdb.spider.services.dedup_store import append_dedup_record
    from javdb.spider.services.dedup_types import DedupRecord

    appended = 0
    for r in rows:
        category = r.get('new_torrent_category', '')
        rec = DedupRecord(
            video_code=r.get('video_code', ''),
            existing_sensor=r.get('existing_sensor', ''),
            existing_subtitle=r.get('existing_subtitle', ''),
            existing_gdrive_path=r.get('source_path', ''),
            existing_folder_size=0,
            new_torrent_category=category,
            deletion_reason=f"Alignment upgrade ({category}): {r.get('reason', '')}",
            detect_datetime=detected_at,
            is_deleted='False',
            delete_datetime='',
        )
        if append_dedup_record('', rec, session_id=session_id):
            appended += 1
    logger.info(
        "Scheduled %d folder(s) for dedup purge (%d already pending); the daily "
        "rclone dedup executor purges each once its replacement completes",
        appended, len(rows) - appended,
    )


def _make_align_process_fn(inventory_map, *, no_login: bool = False):
    """Build the ``process_fn`` for FetchEngine (advanced mode).

    Multi-step: search JavDB by code → fetch detail → parse → compare ranks.
    Returns a non-None dict on success or definitive miss; ``None`` signals a
    proxy-level fetch failure so the engine re-queues to another proxy.

    When *no_login* is True, ``LoginRequired`` is caught inside the process
    function and returned as a ``login_required`` result instead of propagating
    to the engine's login coordinator.
    """
    from javdb.spider.fetch.fetch_engine import LoginRequired, WorkerContext, EngineTask

    def _align_process(ctx: WorkerContext, task: EngineTask):
        from javdb.spider.url_helper import get_page_url as _get_page_url

        meta = task.meta
        video_code = meta['video_code']
        search_url = meta['search_url']
        base_url = meta['base_url']
        inventory_entries = inventory_map.get(video_code, [])

        try:
            # 1) Search first results page
            page_num = 1
            paged_url = _get_page_url(page_num, base_url, custom_url=search_url)
            search_html = ctx.fetch(paged_url)
            if not search_html:
                return None

            parsed = parse_index_page(search_html, page_num=page_num)
            movies = parsed.movies if parsed.has_movie_list else []
            exact_entry = find_exact_entry_first_search_page(movies, video_code)

            if exact_entry is None:
                alt_code = derive_letter_suffix_fallback_video_code(video_code)
                if alt_code is not None:
                    ctx.sleep()
                    alt_search_url = build_search_url(alt_code, f='all', base_url=base_url)
                    paged_alt = _get_page_url(page_num, base_url, custom_url=alt_search_url)
                    search_html_alt = ctx.fetch(paged_alt)
                    if search_html_alt:
                        parsed_alt = parse_index_page(search_html_alt, page_num=page_num)
                        m_alt = parsed_alt.movies if parsed_alt.has_movie_list else []
                        exact_entry = find_exact_video_code_match(m_alt, alt_code)

            if exact_entry is None:
                return {
                    'status': 'search_miss',
                    'video_code': video_code,
                    'proxy_name': ctx.proxy_name,
                    'worker_id': ctx.worker_id,
                    'message': 'exact_video_code_not_found',
                }

            # Only after an exact search hit: pause before detail fetch; miss path skips this (see above).
            # Use the worker-local sleep manager so each proxy's throttle
            # budget is independent (the global singleton would serialise
            # all workers through a single TripleWindowThrottle).
            ctx.sleep()

            # 2) Fetch detail page
            detail_href = normalize_javdb_href_path(exact_entry.href)
            detail_url = urljoin(base_url + '/', detail_href.lstrip('/'))
            detail_html = ctx.fetch(detail_url)
            if not detail_html:
                return None

            # 3) Parse detail page
            detail = parse_detail_page(detail_html)
            if not detail.parse_success:
                return {
                    'status': 'detail_parse_failed',
                    'video_code': video_code,
                    'href': detail_href,
                    'detail_href': detail_href,
                    'proxy_name': ctx.proxy_name,
                    'worker_id': ctx.worker_id,
                    'message': 'parse_detail_page returned parse_success=False',
                }

            magnets_payload = [m.to_dict() for m in detail.magnets]
            magnet_links = extract_magnets(magnets_payload, index=video_code)
            actor_name = detail.get_first_actor_name()
            actor_gender = detail.get_first_actor_gender()
            actor_link = detail.get_first_actor_href()
            supporting_actors = detail.get_supporting_actors_json()

            history_code = _history_video_code_for_moviehistory(exact_entry, video_code)
            db_kwargs = _build_db_upsert_kwargs(
                detail_href, history_code, magnet_links,
                actor_name, actor_gender, actor_link, supporting_actors,
            )

            # 4) Compare ranks and build upgrade plan
            upgrade_plan = build_alignment_upgrade_plan(
                detail_href=detail_href,
                video_code=video_code,
                magnet_links=magnet_links,
                inventory_entries=inventory_entries,
            )

            ctx._worker._sleep_mgr.record_parsed_movie()

            return {
                'status': 'ok',
                'video_code': video_code,
                'href': detail_href,
                'detail_href': detail_href,
                'proxy_name': ctx.proxy_name,
                'worker_id': ctx.worker_id,
                'actor_name': actor_name,
                'chosen_upgrade_category': upgrade_plan.chosen_upgrade_category,
                'db_upsert_kwargs': db_kwargs,
                'qb_rows': upgrade_plan.qb_rows,
                'purge_plan_rows': upgrade_plan.purge_plan_rows,
            }
        except LoginRequired:
            if no_login:
                return {
                    'status': 'login_required',
                    'video_code': video_code,
                    'proxy_name': ctx.proxy_name,
                    'worker_id': ctx.worker_id,
                    'message': 'login_required (--no-login)',
                }
            raise

    return _align_process


# ---------------------------------------------------------------------------
# Alignment entry-point
# ---------------------------------------------------------------------------


def _align_eff_denominator(
    queued_total: int,
    limit_per_worker: int,
    active_proxy_count: int,
) -> int:
    """Denominator for ``align-<seq>/<eff>`` — must match ``_align_progress_label`` and ``task.entry_index``.

    *active_proxy_count* is the **configured** pool size (``len(PROXY_POOL)``), not the live
    post-ban count, so labels stay identical across Login, FetchEngine, and Parsed logs.

    When *limit_per_worker* is set, *eff* is ``min(queued_total, limit × active_proxy_count)``.
    """
    if limit_per_worker <= 0:
        return queued_total
    return min(queued_total, limit_per_worker * max(1, active_proxy_count))


def _open_alignment_session() -> str:
    """Create a pending ReportSessions row for an alignment run.

    Staged MovieHistory / TorrentHistory rows are tagged with this
    SessionId and land in the live tables only when the run commits
    (``HistoryRepo.commit_session``). The active run identity is primed so
    pending rows carry (RunId, RunAttempt) for rollback-by-run.
    """
    run_id = os.environ.get('GITHUB_RUN_ID') or None
    run_attempt: Optional[int] = None
    raw_attempt = os.environ.get('GITHUB_RUN_ATTEMPT')
    if raw_attempt:
        try:
            run_attempt = int(raw_attempt)
        except ValueError:
            run_attempt = None
    now = datetime.now()
    session_id = SessionLifecycleRepo().create_report_session(
        report_type='alignment',
        report_date=now.strftime('%Y-%m-%d'),
        csv_filename=f'inventory_history_align_{now.strftime("%Y%m%d_%H%M%S")}.csv',
        url_type='alignment',
        display_name='Inventory↔MovieHistory alignment',
        run_id=run_id,
        run_attempt=run_attempt,
        write_mode='pending',
    )
    try:
        set_active_run_identity(run_id, run_attempt)
    except Exception as exc:  # best-effort; staging still works without it
        logger.debug("Could not prime active run identity: %s", exc)
    logger.info(
        "Opened alignment session %s (run_id=%s attempt=%s, write_mode=pending)",
        session_id, run_id, run_attempt,
    )
    return session_id


def _verify_adoptable_session(session_id: str) -> None:
    """Fail fast if an explicit ``--session-id`` cannot receive staged history.

    Staging never validates ``ReportSessions``. The commit raises for a session
    that does not exist (the outer guard then rolls back the staged pending
    rows) and is a no-op for one already ``committed`` (the residual-cleanup
    branch just deletes the freshly-staged pending rows). Either way the run
    writes nothing, so fail before scraping: require the row to exist, be
    pending mode, and still be ``in_progress`` so commit can actually drain.
    """
    from javdb.storage.db._db_reports import db_get_session_status

    state = db_get_session_status(session_id)
    if state is None:
        raise SystemExit(
            f"--session-id {session_id} does not exist in ReportSessions; "
            "omit it to open a fresh session."
        )
    write_mode, status = state
    if write_mode != 'pending' or status != 'in_progress':
        raise SystemExit(
            f"--session-id {session_id} is not adoptable "
            f"(WriteMode={write_mode!r}, Status={status!r}); alignment needs a "
            "pending session still in_progress so its history can commit."
        )


def _finalize_alignment_session(session_id: Optional[str], rc: int) -> int:
    """Commit the alignment session on success; roll it back otherwise.

    Returns 0 when there is nothing to do or after a clean commit/rollback.
    On a failing ``rc`` the session is rolled back here. A commit that itself
    raises is **re-raised** so the caller's outer guard runs the status-aware
    cleanup: ``rollback_session`` resumes a ``finalizing`` session (whose drain
    started, so rolling it back would lose applied rows) and rolls back one
    still ``in_progress``.

    That resume re-runs the *same* drain, so it only recovers a transient
    failure. A deterministic one (BFR-035: a stale local-SQLite row vetoing a
    ``MovieHistory`` INSERT that D1 accepts) fails again and leaves the row in
    ``finalizing`` with its pending writes undrained for the 48h stale-session
    sweep — so name that state instead of logging a bare "rollback failed".

    A session that already reached ``committed`` is left alone: the commit
    boundary sits mid-``_run_alignment_core``, so the CSV writes and the qB
    enqueue that follow it can still fail. ``rollback_session`` rightly refuses
    a committed session, and reporting that refusal as "pending writes left
    undrained" sends the operator to re-commit a session that drained cleanly.
    """
    if not session_id:
        return 0
    if rc != 0:
        from javdb.storage.db._db_reports import db_get_session_status

        try:
            state = db_get_session_status(session_id)
            if state and state[1] == 'committed':
                logger.info(
                    "Alignment session %s is already committed; its history "
                    "drained cleanly and rc=%s comes from a post-commit step "
                    "(CSV / qB enqueue). Nothing to roll back.",
                    session_id, rc,
                )
                return 0
            logger.warning(
                "Alignment did not complete cleanly (rc=%s); rolling back "
                "session %s",
                rc, session_id,
            )
            SessionLifecycleRepo().rollback_session(
                session_id, failure_reason=f'alignment rc={rc}',
            )
        except Exception as exc:
            logger.error(
                "Could not clean up alignment session %s: %s. Its pending "
                "writes are left undrained — resume it with `python3 -m "
                "apps.cli.db.commit_session --session-id %s`",
                session_id, exc, session_id,
            )
        return 0
    drain = HistoryRepo().commit_session(session_id)
    logger.info("Committed alignment session %s: %s", session_id, drain)
    return 0


def run_alignment(args: argparse.Namespace) -> int:
    if args.execute_delete and not args.enqueue_qb:
        # The purge is gated on qB accepting the replacement; without the
        # enqueue step nothing proves the upgrade exists, so refuse up front.
        logger.error(
            "--execute-delete requires --enqueue-qb: refusing to purge inventory "
            "folders whose upgrade torrent was never enqueued",
        )
        return 2
    init_db(force=True)
    history = HistoryRepo().load_history()
    inventory = OperationsRepo().load_rclone_inventory()
    only_codes = []
    if args.codes:
        only_codes = [c.strip() for c in args.codes.split(',') if c.strip()]

    no_match_codes = OperationsRepo().load_align_no_exact_match_codes()
    if no_match_codes:
        logger.info("Skipping %d previously unmatched codes", len(no_match_codes))
    missing_codes = compute_missing_codes(
        inventory, history, only_codes=only_codes, skip_codes=no_match_codes,
    )
    if getattr(args, 'shuffle', False):
        random.shuffle(missing_codes)

    use_proxy = getattr(args, 'use_proxy', not getattr(args, 'no_proxy', False))
    limit_per_worker = int(getattr(args, 'limit_per_worker', 0) or 0)
    absolute_limit = int(getattr(args, 'limit', 0) or 0)

    if limit_per_worker > 0:
        from javdb.spider.runtime.config import PROXY_POOL

        num_workers = len(PROXY_POOL) if (use_proxy and PROXY_POOL) else 1
        effective_limit = limit_per_worker * num_workers
        logger.info(
            "Alignment cap: %d code(s) per worker × %d worker(s) = %d max queued "
            "(each worker stops after %d completed tasks; surplus flushed if workers ban/cap). "
            "Progress align-<n>/<eff> uses eff=min(queued, %d×pool_size) with pool_size=len(PROXY_POOL) "
            "so Login / Parsed lines match; live bans reduce throughput but do not change eff.",
            limit_per_worker,
            num_workers,
            effective_limit,
            limit_per_worker,
            limit_per_worker,
        )
    elif absolute_limit > 0:
        effective_limit = absolute_limit
    else:
        effective_limit = 0

    if effective_limit > 0:
        missing_codes = missing_codes[:effective_limit]

    total = len(missing_codes)
    logger.info("Missing movie codes to align: %d", total)
    if not missing_codes:
        return 0

    # Common network setup
    reports_dir = cfg('REPORTS_DIR', 'reports')
    os.makedirs(reports_dir, exist_ok=True)
    spider_state.setup_proxy_pool(use_proxy=use_proxy)
    spider_state.initialize_request_handler()
    base_url = cfg('BASE_URL', 'https://javdb.com').rstrip('/')

    # Open the pending session now that there is work to do — staged history
    # rows land in MovieHistory / TorrentHistory only when this session commits
    # (ADR-005 PR-4 retired the direct db_upsert_history path). An explicit
    # --session-id is adopted instead. Dry-run never writes, so it stays None.
    # Everything that stages or commits runs inside _run_alignment_core under a
    # guard: any failure — mid-batch staging, an interrupt, an unexpected error
    # — rolls the session back rather than orphaning an in_progress row with
    # staged pending writes for a later stale-session resume to pick up.
    session_id = getattr(args, 'session_id', None)
    if not args.dry_run:
        if session_id is None:
            session_id = _open_alignment_session()
        else:
            _verify_adoptable_session(session_id)
    args.session_id = session_id
    try:
        return _run_alignment_core(
            args, session_id, inventory, missing_codes, total,
            use_proxy=use_proxy, limit_per_worker=limit_per_worker,
            base_url=base_url,
        )
    except BaseException:
        if not args.dry_run and session_id:
            logger.error(
                "Alignment aborted; finalizing session %s", session_id,
                exc_info=True,
            )
            _finalize_alignment_session(session_id, 1)
        raise


def _run_alignment_core(
    args: argparse.Namespace,
    session_id: Optional[str],
    inventory: Dict,
    missing_codes: List[str],
    total: int,
    *,
    use_proxy: bool,
    limit_per_worker: int,
    base_url: str,
) -> int:
    """Run the staging + commit body of an alignment. Wrapped by
    ``run_alignment`` so any failure rolls the session back."""
    no_login = getattr(args, 'no_login', False)
    process_results: List[MissingProcessResult] = []
    qb_rows: List[dict] = []
    purge_plan_rows: List[dict] = []
    rc = 0
    # Each aligned movie is staged into the session pending tables and only
    # lands in MovieHistory / TorrentHistory when the session commits at the
    # end of the run. The writer buffers rows and stages them in batches; the
    # heavy D1 work is the single commit drain, not per-row staging.
    history_writer = _BatchedHistoryWriter(session_id)

    from javdb.spider.runtime.config import PROXY_POOL

    # ------------------------------------------------------------------
    # Parallel mode: FetchEngine (advanced) with one worker per proxy
    # ------------------------------------------------------------------
    if use_proxy and PROXY_POOL:
        from javdb.spider.fetch.fetch_engine import FetchEngine

        movie_sleep_mgr.apply_volume_multiplier(
            total, num_workers=len(PROXY_POOL),
        )
        stop_event = threading.Event()

        engine = FetchEngine(
            process_fn=_make_align_process_fn(inventory, no_login=no_login),
            use_cookie=True,
            stop_event=stop_event,
            sleep_min=movie_sleep_mgr.base_min,
            sleep_max=movie_sleep_mgr.base_max,
            per_worker_task_limit=limit_per_worker if limit_per_worker > 0 else 0,
        )
        engine.start()

        pool_n = max(1, len(PROXY_POOL))
        align_denom = _align_eff_denominator(total, limit_per_worker, pool_n)

        for i, code in enumerate(missing_codes, 1):
            engine.submit(
                build_search_url(code, f='all', base_url=base_url),
                entry_index=f"align-{i}/{align_denom}",
                meta={
                    'video_code': code,
                    'align_seq': i,
                    'search_url': build_search_url(code, f='all', base_url=base_url),
                    'base_url': base_url,
                },
            )
        engine.mark_done()

        logger.info(
            "Starting %d workers for %d queued alignment tasks (search + detail per code)",
            len(engine._workers), total,
        )

        processed = 0
        failed = 0
        skipped = 0
        login_skipped = 0
        parallel_interrupted = False

        def _align_progress_label(task) -> str:
            """Build align-<seq>/<eff> — same formula as ``entry_index`` (configured pool size, not live bans)."""
            meta = task.meta
            seq = meta.get('align_seq')
            if seq is None:
                return task.entry_index
            if limit_per_worker <= 0:
                return f"align-{seq}/{total}"
            pool_sz = max(1, len(PROXY_POOL))
            eff = _align_eff_denominator(total, limit_per_worker, pool_sz)
            return f"align-{seq}/{eff}"

        def _log_per_worker_cap_after_movie_line(engine_result):
            """Emit cap line after the per-film align log (see EngineResult flags)."""
            if not getattr(engine_result, 'per_worker_cap_reached', False):
                return
            lim = getattr(engine_result, 'per_worker_cap_limit', 0) or 0
            wn = engine_result.worker_name or 'worker'
            _fetch_engine_logger.info(
                "[%s] Per-worker task cap reached (%d) — stopping worker",
                wn,
                lim,
            )

        def _apply_align_result(result):
            nonlocal processed, failed, skipped, login_skipped
            video_code = result.task.meta['video_code']
            idx_str = _align_progress_label(result.task)

            if not result.success:
                if result.error == PER_WORKER_TASK_CAP_ERROR:
                    process_results.append(MissingProcessResult(
                        video_code=video_code,
                        status='per_worker_cap',
                        message='not dispatched: per-worker limit reached on all workers',
                    ))
                    skipped += 1
                    logger.info(
                        "[%s] %s skipped — queue flushed after per-worker task cap",
                        idx_str,
                        video_code,
                    )
                    return
                logger.warning("[%s] All proxies failed for %s", idx_str, video_code)
                process_results.append(MissingProcessResult(
                    video_code=video_code, status='all_proxies_failed',
                    message=f'failed on all proxies',
                ))
                failed += 1
                return

            data = result.data
            status = data['status']
            proxy_name = str(data.get('proxy_name') or 'unknown-proxy')
            worker_label = proxy_name

            if status == 'login_required':
                process_results.append(MissingProcessResult(
                    video_code=video_code, status='login_required',
                    message=data.get('message', ''),
                ))
                logger.info("[%s][%s] %s requires login, skipped (--no-login)", idx_str, worker_label, video_code)
                _log_per_worker_cap_after_movie_line(result)
                login_skipped += 1
                return

            if status == 'search_miss':
                process_results.append(MissingProcessResult(
                    video_code=video_code, status='search_miss',
                    message=data.get('message', ''),
                ))
                if not args.dry_run:
                    OperationsRepo(session_id=args.session_id).upsert_align_no_exact_match(
                        video_code,
                        reason=data.get('message', ''),
                    )
                logger.info("[%s][%s] No exact match for %s", idx_str, worker_label, video_code)
                _log_per_worker_cap_after_movie_line(result)
                skipped += 1
                return

            if status == 'detail_parse_failed':
                process_results.append(MissingProcessResult(
                    video_code=video_code, status='detail_parse_failed',
                    href=data.get('href', ''),
                    detail_href=data.get('detail_href', ''),
                    message=data.get('message', ''),
                ))
                logger.warning(
                    "[%s][%s] Detail parse failed for %s",
                    idx_str,
                    worker_label,
                    video_code,
                )
                _log_per_worker_cap_after_movie_line(result)
                failed += 1
                return

            if data.get('db_upsert_kwargs') and not args.dry_run:
                history_writer.add(
                    data['db_upsert_kwargs'], delete_code=video_code,
                )
            qb_rows.extend(data.get('qb_rows', []))
            purge_plan_rows.extend(data.get('purge_plan_rows', []))

            process_results.append(MissingProcessResult(
                video_code=video_code, status='ok',
                href=data.get('href', ''),
                detail_href=data.get('detail_href', ''),
                actor_name=data.get('actor_name', ''),
                chosen_upgrade_category=data.get('chosen_upgrade_category', ''),
            ))
            logger.info("[%s][%s] Parsed %s", idx_str, worker_label, video_code)
            _log_per_worker_cap_after_movie_line(result)
            processed += 1

        try:
            for result in engine.results():
                _apply_align_result(result)
        except KeyboardInterrupt:
            parallel_interrupted = True
            logger.warning("Keyboard interrupt — shutting down engine …")
            orphaned = engine.shutdown(timeout=30)

            for result in engine.drain_remaining():
                _apply_align_result(result)

            logger.info(
                "Alignment interrupted (parallel, %d workers). "
                "Processed: %d, Skipped: %d, Login-skipped: %d, Failed: %d — "
                "%d tasks orphaned",
                len(engine._workers), processed, skipped, login_skipped, failed, len(orphaned),
            )
        else:
            engine.shutdown()
            logger.info(
                "Alignment done (parallel, %d workers). "
                "Processed: %d, Skipped: %d, Login-skipped: %d, Failed: %d",
                len(engine._workers), processed, skipped, login_skipped, failed,
            )

        if parallel_interrupted:
            rc = 130

    else:
        # ------------------------------------------------------------------
        # Sequential fallback (no proxy or no PROXY_POOL configured)
        # ------------------------------------------------------------------
        session = requests.Session()

        for idx, code in enumerate(missing_codes, 1):
            logger.info("[%d/%d] Processing %s", idx, total, code)
            search_url = build_search_url(code, f='all', base_url=base_url)
            page_num = 1
            paged_url = get_page_url(page_num, custom_url=search_url)
            search_html = _fetch_html(session, paged_url, use_proxy=use_proxy)

            if search_html and is_login_page(search_html) and no_login:
                process_results.append(
                    MissingProcessResult(
                        video_code=code,
                        status='login_required',
                        message='login_required (--no-login)',
                    )
                )
                logger.info("[%d/%d] %s requires login, skipping (--no-login)", idx, total, code)
                continue

            exact_entry = None
            if search_html:
                parsed = parse_index_page(search_html, page_num=page_num)
                movies = parsed.movies if parsed.has_movie_list else []
                exact_entry = find_exact_entry_first_search_page(movies, code)

            if exact_entry is None:
                alt_code = derive_letter_suffix_fallback_video_code(code)
                if alt_code is not None:
                    movie_sleep_mgr.sleep()
                    alt_url = build_search_url(alt_code, f='all', base_url=base_url)
                    paged_alt = get_page_url(page_num, custom_url=alt_url)
                    search_html_alt = _fetch_html(session, paged_alt, use_proxy=use_proxy)
                    if search_html_alt and is_login_page(search_html_alt) and no_login:
                        process_results.append(
                            MissingProcessResult(
                                video_code=code,
                                status='login_required',
                                message='login_required (--no-login)',
                            )
                        )
                        logger.info(
                            "[%d/%d] %s fallback search requires login, skipping (--no-login)",
                            idx, total, code,
                        )
                        continue
                    if search_html_alt:
                        parsed_alt = parse_index_page(search_html_alt, page_num=page_num)
                        m_alt = parsed_alt.movies if parsed_alt.has_movie_list else []
                        exact_entry = find_exact_video_code_match(m_alt, alt_code)

            if exact_entry is None:
                process_results.append(
                    MissingProcessResult(
                        video_code=code,
                        status='search_miss',
                        message='exact_video_code_not_found',
                    )
                )
                if not args.dry_run:
                    OperationsRepo(session_id=args.session_id).upsert_align_no_exact_match(
                        code,
                    )
                if not (use_proxy and PROXY_POOL):
                    movie_sleep_mgr.sleep()
                continue

            # Only after an exact search hit: pause before detail fetch.
            movie_sleep_mgr.sleep()

            detail_href = normalize_javdb_href_path(exact_entry.href)
            detail_url = urljoin(base_url + '/', detail_href.lstrip('/'))
            detail_html = _fetch_html(session, detail_url, use_proxy=use_proxy)

            if detail_html and is_login_page(detail_html) and no_login:
                process_results.append(
                    MissingProcessResult(
                        video_code=code,
                        status='login_required',
                        href=detail_href,
                        detail_href=detail_href,
                        message='login_required (--no-login)',
                    )
                )
                logger.info("[%d/%d] %s detail requires login, skipping (--no-login)", idx, total, code)
                continue

            if not detail_html:
                process_results.append(
                    MissingProcessResult(
                        video_code=code,
                        status='detail_fetch_failed',
                        href=detail_href,
                        detail_href=detail_href,
                    )
                )
                continue

            detail = parse_detail_page(detail_html)
            if not detail.parse_success:
                process_results.append(
                    MissingProcessResult(
                        video_code=code,
                        status='detail_parse_failed',
                        href=detail_href,
                        detail_href=detail_href,
                        message='parse_detail_page returned parse_success=False',
                    )
                )
                continue

            magnets_payload = [m.to_dict() for m in detail.magnets]
            magnet_links = extract_magnets(magnets_payload, index=code)
            actor_name = detail.get_first_actor_name()
            actor_gender = detail.get_first_actor_gender()
            actor_link = detail.get_first_actor_href()
            supporting_actors = detail.get_supporting_actors_json()

            history_code = _history_video_code_for_moviehistory(exact_entry, code)
            if not args.dry_run:
                history_writer.add(
                    _build_db_upsert_kwargs(
                        detail_href, history_code, magnet_links,
                        actor_name, actor_gender, actor_link, supporting_actors,
                    ),
                    delete_code=code,
                )

            inventory_entries = inventory.get(code, [])
            upgrade_plan = build_alignment_upgrade_plan(
                detail_href=detail_href,
                video_code=code,
                magnet_links=magnet_links,
                inventory_entries=inventory_entries,
            )
            qb_rows.extend(upgrade_plan.qb_rows)
            purge_plan_rows.extend(upgrade_plan.purge_plan_rows)

            process_results.append(
                MissingProcessResult(
                    video_code=code,
                    status='ok',
                    href=detail_href,
                    detail_href=detail_href,
                    actor_name=actor_name,
                    chosen_upgrade_category=upgrade_plan.chosen_upgrade_category,
                )
            )
            movie_sleep_mgr.record_parsed_movie()

    # Flush any staged history rows that did not fill a full batch, then
    # commit the session so the pending rows drain into MovieHistory /
    # TorrentHistory. A non-zero rc (e.g. parallel interrupt) rolls the session
    # back instead of committing a partial alignment. A failure in flush (e.g. a
    # D1 write under STRICT_DUAL_WRITE) or in the commit propagates to
    # run_alignment's guard, which rolls back / resumes the session and
    # re-raises — neither leaves an orphaned in_progress row.
    if not args.dry_run:
        history_writer.flush()
        _finalize_alignment_session(session_id, rc)

    # ------------------------------------------------------------------
    # Write outputs (common for both paths)
    # ------------------------------------------------------------------
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    os.makedirs(args.output_dir, exist_ok=True)
    out_dir = ensure_dated_dir(args.output_dir)
    qb_csv = os.path.join(out_dir, f'InventoryHistoryAlign_QBUpgrade_{timestamp}.csv')
    purge_plan_csv = os.path.join(out_dir, f'InventoryHistoryAlign_PurgePlan_{timestamp}.csv')
    summary_json = os.path.join(out_dir, f'InventoryHistoryAlign_Summary_{timestamp}.json')

    process_csv = _write_consolidated_result_csv(
        args.output_dir,
        [r.__dict__ for r in process_results],
    )
    qb_csv = _write_csv(qb_csv, _QB_FIELDNAMES, qb_rows)
    purge_plan_csv = _write_csv(purge_plan_csv, _PURGE_PLAN_FIELDNAMES, purge_plan_rows)

    summary = {
        'missing_codes_total': len(missing_codes),
        'processed_ok': sum(1 for r in process_results if r.status == 'ok'),
        'search_miss': sum(1 for r in process_results if r.status == 'search_miss'),
        'login_required': sum(1 for r in process_results if r.status == 'login_required'),
        'detail_fetch_failed': sum(1 for r in process_results if r.status == 'detail_fetch_failed'),
        'detail_parse_failed': sum(1 for r in process_results if r.status == 'detail_parse_failed'),
        'qb_upgrade_rows': len(qb_rows),
        'purge_plan_rows': len(purge_plan_rows),
        'dry_run': args.dry_run,
        'files': {
            'result_csv': process_csv,
            'qb_upgrade_csv': qb_csv,
            'purge_plan_csv': purge_plan_csv,
        },
    }
    with open(summary_json, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    logger.info("Alignment summary saved: %s", summary_json)
    logger.info("Result CSV: %s", process_csv or '(not written; no rows)')
    logger.info("qB Upgrade CSV: %s", qb_csv or '(not written; no rows)')
    logger.info("Purge-plan CSV: %s", purge_plan_csv or '(not written; no rows)')

    if rc != 0:
        return rc

    qb_ok = True
    accepted_codes: Set[str] = set()
    # Taken before the adds: the dedup executor only counts replacements
    # queued at or after a record's DateTimeDetected.
    detected_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if args.enqueue_qb and qb_rows:
        qb_ok, accepted_codes = _enqueue_qb_from_csv(
            qb_csv, use_proxy=use_proxy, category_override=args.qb_category,
            session_id=session_id, dry_run=args.dry_run,
        )
        if not qb_ok:
            # History is committed before this step on purpose: the aligned codes
            # must be recorded so the next run does not re-scrape JavDB for them.
            # The flip side is that those codes are now in MovieHistory, so a
            # future run's compute_missing_codes excludes them and will NOT
            # regenerate this upgrade plan. The plan is persisted to qb_csv —
            # re-enqueue it once qB is reachable rather than re-running alignment.
            logger.error(
                "qB enqueue failed. The aligned codes are already committed to "
                "history and will not be re-aligned; re-enqueue the upgrade plan "
                "from %s once qB is reachable.",
                qb_csv,
            )

    if args.execute_delete and purge_plan_rows:
        # Only schedule lower-version folders whose replacement qB actually holds.
        gated_rows = [r for r in purge_plan_rows if r.get('video_code') in accepted_codes]
        if len(gated_rows) < len(purge_plan_rows):
            logger.warning(
                "Skipping %d purge-plan row(s) whose upgrade torrent was not accepted by qB",
                len(purge_plan_rows) - len(gated_rows),
            )
        _schedule_dedup_purges(gated_rows, detected_at, session_id, dry_run=args.dry_run)

    return 0 if qb_ok else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Align inventory-only movie codes into MovieHistory with JavDB search/detail enrichment.',
    )
    parser.add_argument('--dry-run', action='store_true', help='Parse and plan only; do not open a session or write DB.')
    parser.add_argument(
        '--limit',
        type=int,
        default=0,
        help='Max missing codes in total (0=all). Ignored when --limit-per-worker > 0.',
    )
    parser.add_argument(
        '--limit-per-worker',
        type=int,
        default=0,
        dest='limit_per_worker',
        help='Max completed align tasks per proxy worker (0=use --limit or all). '
        'Queue upper bound is this × pool size; each worker stops after N successes; '
        'surplus queued codes are flushed if all workers stop (e.g. bans/caps).',
    )
    parser.add_argument('--codes', type=str, default='', help='Comma-separated codes to process.')
    parser.add_argument(
        '--no-proxy',
        action='store_true',
        help='Direct HTTP without spider proxy configuration (debug; proxy enabled by default).',
    )
    parser.add_argument('--use-proxy', dest='legacy_use_proxy', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument(
        '--no-login',
        action='store_true',
        help='Skip movies that require JavDB login instead of attempting authentication.',
    )
    parser.add_argument(
        '--shuffle',
        action='store_true',
        help='Randomise the processing queue to avoid consecutive failures on similar prefixes.',
    )
    parser.add_argument('--output-dir', type=str, default=cfg('MIGRATION_REPORT_DIR', 'reports/Migration'))
    parser.add_argument('--enqueue-qb', action='store_true', help='Enqueue upgrade magnets to qBittorrent.')
    parser.add_argument('--qb-category', type=str, default=cfg('TORRENT_CATEGORY_ADHOC', 'Ad Hoc'))
    parser.add_argument(
        '--execute-delete',
        action='store_true',
        help='After enqueue, schedule purge-plan rows whose upgrade qB accepted as pending '
        'dedup records; the daily rclone dedup executor purges each folder once its '
        'replacement completes (destructive; requires --enqueue-qb).',
    )
    parser.add_argument(
        '--session-id',
        type=str,
        default=None,
        help='Adopt an existing pending ReportSessions.Id for this run '
             '(TEXT: YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS). Optional; if omitted '
             'the tool opens its own pending session. The run stages history '
             'into this session and commits it at the end, so a half-finished '
             'run is rolled back rather than left applied.',
    )
    args = parser.parse_args()
    if args.no_proxy and args.legacy_use_proxy:
        parser.error('--no-proxy and deprecated --use-proxy cannot be used together')
    if args.legacy_use_proxy:
        logger.warning(
            '--use-proxy is deprecated; alignment now uses proxy by default. '
            'Use --no-proxy to disable proxy.',
        )
    setattr(args, 'use_proxy', not args.no_proxy)
    if args.session_id is not None:
        args.session_id = args.session_id.strip()
        if not SESSION_ID_PATTERN.match(args.session_id):
            parser.error(
                '--session-id must match the TEXT format '
                'YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS'
            )
    return args


def main() -> int:
    args = parse_args()
    return run_alignment(args)


if __name__ == '__main__':
    raise SystemExit(main())
