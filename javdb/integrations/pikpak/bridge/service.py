import asyncio
import csv
import hashlib
import os
import time
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional
import requests
from pikpakapi import PikPakApi

REPO_ROOT = Path(__file__).resolve().parents[4]

from javdb.infra.config import cfg

QB_HOST = cfg('QB_HOST', 'your_qbittorrent_ip')
QB_PORT = cfg('QB_PORT', 'your_qbittorrent_port')
QB_USERNAME = cfg('QB_USERNAME', 'your_qbittorrent_username')
QB_PASSWORD = cfg('QB_PASSWORD', 'your_qbittorrent_password')
PIKPAK_EMAIL = cfg('PIKPAK_EMAIL', '')
PIKPAK_PASSWORD = cfg('PIKPAK_PASSWORD', '')
PIKPAK_LOG_FILE = cfg('PIKPAK_LOG_FILE', 'logs/pikpak_bridge.log')
REPORTS_DIR = cfg('REPORTS_DIR', 'reports')
TORRENT_CATEGORY = cfg('TORRENT_CATEGORY', 'Daily Ingestion')
TORRENT_CATEGORY_ADHOC = cfg('TORRENT_CATEGORY_ADHOC', 'Ad Hoc')

# Optional adhoc qBittorrent instance
QB_URL_ADHOC = cfg('QB_URL_ADHOC', '')
QB_USERNAME_ADHOC = cfg('QB_USERNAME_ADHOC', '') or QB_USERNAME  # fallback to primary
QB_PASSWORD_ADHOC = cfg('QB_PASSWORD_ADHOC', '') or QB_PASSWORD  # fallback to primary

GIT_USERNAME = cfg('GIT_USERNAME', 'github-actions')
GIT_PASSWORD = cfg('GIT_PASSWORD', '')
GIT_REPO_URL = cfg('GIT_REPO_URL', '')
GIT_BRANCH = cfg('GIT_BRANCH', 'main')

PIKPAK_REQUEST_DELAY = cfg('PIKPAK_REQUEST_DELAY', 3)
# PikPak rejects a magnet that does not fit with this error_description. A
# single rejection can be one oversized torrent; this many in a row means the
# drive is full, so the rest of the batch is left in qB for the next run.
PIKPAK_STORAGE_FULL_ERROR = 'storage space is not enough'
PIKPAK_STORAGE_FULL_STOP_AFTER = 3

# PikPak root folder. All torrents are uploaded under this folder, with one
# sub-folder per qBittorrent category (e.g. ``/Javdb_AutoSpider/Ad Hoc``).
# Override via GitHub variable ``PIKPAK_ROOT_FOLDER`` or CLI ``--root-folder``.
PIKPAK_ROOT_FOLDER_DEFAULT = '/Javdb_AutoSpider'
PIKPAK_ROOT_FOLDER = cfg('PIKPAK_ROOT_FOLDER', PIKPAK_ROOT_FOLDER_DEFAULT)

# PikPak offline task phases (``task['phase']`` in pikpakapi responses).
PIKPAK_PHASE_COMPLETE = 'PHASE_TYPE_COMPLETE'
PIKPAK_PHASE_ERROR = 'PHASE_TYPE_ERROR'
_PIKPAK_UNFINISHED_PHASES = ('PHASE_TYPE_PENDING', 'PHASE_TYPE_RUNNING')
_PIKPAK_ALL_PHASES = [
    'PHASE_TYPE_PENDING', 'PHASE_TYPE_RUNNING', PIKPAK_PHASE_ERROR, PIKPAK_PHASE_COMPLETE,
]

# PikpakHistory.TransferStatus for a task PikPak accepted but has not finished
# yet. The qB torrent is paused (not deleted) and ErrorMessage holds the PikPak
# task id so a later bridge run can finalize it.
PIKPAK_STATUS_SUBMITTED = 'submitted'
# ErrorMessage of a ``submitted`` row is ``"<task_id> submitted_at=<local time>"``
# (a bare task id has no known submission time, hence no deadline).
_SUBMITTED_AT_SEP = ' submitted_at='
# A submitted task not COMPLETE after this long is given up: the qB torrent is
# resumed and the row marked ``failed`` so nothing stays paused forever.
PIKPAK_SUBMITTED_DEADLINE = timedelta(days=7)
# PikPak usually finishes a task within seconds: wait this long after the last
# submission, then finalize what is done in the same run.
PIKPAK_FINISH_WAIT = 30
# Part of the ``failed`` ErrorMessage written at that deadline. A hash whose
# latest row carries it (with a confirmed phase) is never offloaded again.
_EXPIRED_MARKER = ' not complete after '
# End of the ``failed`` ErrorMessage of a task whose file was removed on PikPak
# ("File deleted" is PikPak's own text, compared in lower case). A hash whose
# latest row carries it is never offloaded again either.
_FILE_DELETED_SUFFIX = ' failed: file deleted'
# PikPak found no source for the torrent.
_CONNECTION_TIMEOUT_MARKER = ' failed: Task connection timeout'

PROXY_HTTP = cfg('PROXY_HTTP', None)
PROXY_HTTPS = cfg('PROXY_HTTPS', None)
PROXY_MODULES = cfg('PROXY_MODULES', ['spider'])

# Proxy pool
PROXY_MODE = cfg('PROXY_MODE', 'pool')
PROXY_POOL = cfg('PROXY_POOL', [])
PROXY_POOL_MAX_FAILURES = cfg('PROXY_POOL_MAX_FAILURES', 3)
QB_ALLOW_INSECURE_HTTP = cfg('QB_ALLOW_INSECURE_HTTP', False)

from javdb.infra.logging import setup_logging, get_logger
from javdb.infra.git_helper import has_git_credentials, mask_sensitive_info
from javdb.proxy.policy import (
    describe_proxy_override,
    should_proxy_module,
)
from javdb.infra.masking import mask_ip_address, mask_username, mask_email, mask_full

from javdb.integrations.pikpak.bridge.options import PikPakBridgeOptions
from javdb.integrations.pikpak.bridge.result import PikPakBridgeResult
from javdb.workflow.stats_sink import PikPakStats, save_pikpak_stats
from javdb.workflow.git_side_effects import GitCommitRequest, commit_workflow_outputs
from javdb.ops.reconcile.service import apply_cleanup_completed as _apply_cleanup_completed
from javdb.ops.reconcile.persistence import open_outcome_repo
from javdb.ops.reconcile.service import mark_offloaded as _mark_offloaded

# --------------------------
# Setup Logging
# --------------------------
setup_logging(log_file=PIKPAK_LOG_FILE)
logger = get_logger(__name__)

# Import proxy pool
from javdb.proxy.pool import create_proxy_pool_from_config

# Import proxy helper from request handler
from javdb.infra.request import ProxyHelper, create_proxy_helper_from_config
from javdb.integrations.qb.config import (
    qb_allow_insecure_http,
    qb_base_url_candidates,
    qb_verify_tls,
)
from javdb.integrations.qb.client import (
    QBittorrentClient as _SharedQBittorrentClient,
    remove_completed_torrents_keep_files as _shared_remove_completed,
)

QB_ALLOW_INSECURE_HTTP = qb_allow_insecure_http(QB_ALLOW_INSECURE_HTTP)

# Global proxy pool instance
global_proxy_pool = None

# Global proxy helper instance
global_proxy_helper = None

# Categories to process (from config)
CATEGORIES = [TORRENT_CATEGORY, TORRENT_CATEGORY_ADHOC, "顶级"]
PIKPAK_HISTORY_FILE = os.path.join(REPORTS_DIR, "pikpak_bridge_history.csv")


# --------------------------
# Proxy Helper Functions
# --------------------------
def get_proxies_dict(module_name, use_proxy_flag):
    """
    Get proxies dictionary for requests if module should use proxy.
    Delegated to global_proxy_helper.
    """
    if global_proxy_helper is None:
        logger.warning(f"[{module_name}] Proxy helper not initialized")
        return None
    
    return global_proxy_helper.get_proxies_dict(module_name, use_proxy_flag)


def initialize_proxy_helper(proxy_override):
    """Initialize global proxy pool and proxy helper."""
    global global_proxy_pool, global_proxy_helper
    
    if proxy_override is False:
        global_proxy_pool = None
        # When use_proxy=False, don't pass proxy configs to ensure no proxy is used
        global_proxy_helper = create_proxy_helper_from_config(
            proxy_pool=None,
            proxy_modules=PROXY_MODULES,
            proxy_mode=PROXY_MODE,
            proxy_http=None,
            proxy_https=None
        )
        return
    
    # Check if we have PROXY_POOL configuration
    if PROXY_POOL and len(PROXY_POOL) > 0:
        if PROXY_MODE == 'pool':
            logger.info(f"Initializing proxy pool with {len(PROXY_POOL)} proxies...")
            global_proxy_pool = create_proxy_pool_from_config(
                PROXY_POOL,
                max_failures=PROXY_POOL_MAX_FAILURES
            )
            logger.info("Proxy pool initialized successfully")
        elif PROXY_MODE == 'single':
            logger.info("Initializing single proxy mode (using first proxy from pool)...")
            global_proxy_pool = create_proxy_pool_from_config(
                [PROXY_POOL[0]],
                max_failures=PROXY_POOL_MAX_FAILURES
            )
            logger.info(f"Single proxy initialized: {PROXY_POOL[0].get('name', 'Main-Proxy')}")
    elif PROXY_HTTP or PROXY_HTTPS:
        logger.info("Using legacy PROXY_HTTP/PROXY_HTTPS configuration")
        legacy_proxy = {
            'name': 'Legacy-Proxy',
            'http': PROXY_HTTP,
            'https': PROXY_HTTPS
        }
        global_proxy_pool = create_proxy_pool_from_config(
            [legacy_proxy],
            max_failures=PROXY_POOL_MAX_FAILURES
        )
    else:
        logger.warning("Proxy enabled but no proxy configuration found")
        global_proxy_pool = None
    
    # Create proxy helper with the initialized pool
    global_proxy_helper = create_proxy_helper_from_config(
        proxy_pool=global_proxy_pool,
        proxy_modules=PROXY_MODULES,
        proxy_mode=PROXY_MODE,
        proxy_http=PROXY_HTTP,
        proxy_https=PROXY_HTTPS
    )
    logger.info("Proxy helper initialized successfully")


# --------------------------
# qBittorrent Client
# --------------------------
class QBittorrentClient(_SharedQBittorrentClient):
    """Backwards-compatible alias of the shared ``QBittorrentClient``.

    The pikpak_bridge historically owned this class; it now lives in
    ``javdb.integrations.qb.client``. This subclass keeps
    the module-level import path working and wires the proxy helper that
    pikpak_bridge uses ('pikpak' module)."""

    def __init__(
        self,
        base_urls,
        username,
        password,
        use_proxy=False,
        request_timeout=None,
    ):
        # Default to the module's REQUEST_TIMEOUT when the caller didn't
        # pass one explicitly, so qB/proxy HTTP calls don't hang forever
        # on flaky networks. Keep ``None`` as an opt-out (requests' own
        # default).
        if request_timeout is None:
            request_timeout = cfg('REQUEST_TIMEOUT', 30)
        super().__init__(
            base_urls,
            username,
            password,
            use_proxy=use_proxy,
            proxies_getter=lambda flag=use_proxy: get_proxies_dict('pikpak', flag),
            request_timeout=request_timeout,
        )


def remove_completed_torrents_keep_files(
    qb_client, categories, dry_run=False, qb_label="qBittorrent"
):
    """Thin wrapper around the shared cleanup implementation, kept here so
    existing callers and tests that import it from ``pikpak_bridge``
    continue to work. See
    ``javdb.integrations.qb.client.remove_completed_torrents_keep_files``
    for the canonical implementation."""
    return _shared_remove_completed(
        qb_client, categories, dry_run=dry_run, qb_label=qb_label
    )


# --------------------------
# PikPak API (using pikpakapi)
# --------------------------
def _normalize_pikpak_path_segment(name):
    """Sanitize a single PikPak path segment.

    PikPak ``path_to_id`` splits on ``/``, so embedded slashes in a category
    name would be interpreted as additional folder levels. Strip whitespace
    and collapse any path separators to ``_`` so the resulting folder name
    matches the qBittorrent category 1:1.
    """
    if name is None:
        return ''
    seg = str(name).strip()
    if not seg:
        return ''
    return seg.replace('/', '_').replace('\\', '_')


def _build_pikpak_target_path(root_folder, category):
    """Compose ``{root_folder}/{category}`` with sane defaults.

    - Empty/missing root_folder falls back to ``PIKPAK_ROOT_FOLDER_DEFAULT``.
    - Empty/missing category lands directly under the root folder.
    - Leading slashes are normalized so callers can pass either ``foo`` or
      ``/foo`` for the root.
    """
    root = (root_folder or PIKPAK_ROOT_FOLDER_DEFAULT).strip() or PIKPAK_ROOT_FOLDER_DEFAULT
    if not root.startswith('/'):
        root = '/' + root
    root = root.rstrip('/') or '/'

    seg = _normalize_pikpak_path_segment(category)
    if not seg:
        return root
    if root == '/':
        return f"/{seg}"
    return f"{root}/{seg}"


def _magnet_log_identifier(magnet, category=None):
    digest = hashlib.sha256(magnet.encode("utf-8")).hexdigest()[:12]
    if category:
        return f"category='{category}', magnet_sha256={digest}"
    return f"magnet_sha256={digest}"


async def _resolve_pikpak_parent_id(client, target_path, cache):
    """Resolve the PikPak folder id for ``target_path``, creating folders
    as needed. Results are memoised in ``cache`` keyed by the full path so a
    batch run only pays the lookup/create cost once per category.

    Returns ``None`` (root) when resolution fails so the caller can still
    upload the magnet — the caller logs the failure.
    """
    if not target_path or target_path == '/':
        return None
    if target_path in cache:
        return cache[target_path]
    try:
        path_ids = await client.path_to_id(target_path, create=True)
        if not path_ids:
            logger.warning(
                f"PikPak path_to_id returned empty result for '{target_path}', "
                f"falling back to account root"
            )
            return None
        parent_id = path_ids[-1].get('id')
        if not parent_id:
            logger.warning(
                f"PikPak path_to_id returned no folder id for '{target_path}', "
                f"falling back to account root"
            )
            return None
        cache[target_path] = parent_id
        logger.info(f"Resolved PikPak folder '{target_path}' -> id={parent_id}")
        return parent_id
    except Exception as e:
        logger.error(
            f"Failed to resolve/create PikPak folder '{target_path}': {e}. "
            f"Falling back to account root."
        )
        return None


async def _log_pikpak_quota(client):
    try:
        quota = (await client.get_quota_info()).get('quota') or {}
        gib = lambda key: int(quota.get(key) or 0) / 1024**3
        logger.warning(
            "PikPak quota: %.1f / %.1f GiB used (%.1f GiB in trash)",
            gib('usage'), gib('limit'), gib('usage_in_trash'),
        )
    except Exception as e:
        logger.warning(f"Could not read PikPak quota: {e}")


async def process_pikpak_batch(
    magnets,
    email,
    password,
    delay_between_requests=3,
    root_folder=None,
    magnet_to_category=None,
):
    """
    Process PikPak offline downloads in batch with delay between requests to avoid rate limiting.

    Returns ``(submitted, failed)``: ``submitted`` is a list of
    ``(magnet, task_id, phase)`` for accepted offline tasks (the download may
    still be running — only ``phase == PIKPAK_PHASE_COMPLETE`` means done);
    ``failed`` is a list of ``(magnet, error)``, including tasks PikPak
    reported as ``PHASE_TYPE_ERROR`` right away.

    Args:
        magnets: List of magnet URIs to download
        email: PikPak email
        password: PikPak password
        delay_between_requests: Delay in seconds between each download request (default: 3)
        root_folder: PikPak root folder under which all torrents are stored.
            Defaults to ``PIKPAK_ROOT_FOLDER`` from config (``/Javdb_AutoSpider``).
        magnet_to_category: Optional mapping ``magnet -> category`` so each
            torrent is placed under ``{root_folder}/{category}``. Magnets
            missing from the map (or with empty category) land directly under
            ``root_folder``.
    """
    if not magnets:
        return [], []

    client = PikPakApi(username=email, password=password)
    await client.login()
    await client.refresh_access_token()

    effective_root = root_folder or PIKPAK_ROOT_FOLDER or PIKPAK_ROOT_FOLDER_DEFAULT
    magnet_to_category = magnet_to_category or {}
    folder_id_cache: dict = {}

    success_magnets = []
    failed_magnets = []
    storage_full_streak = 0

    logger.info(
        f"Starting batch upload of {len(magnets)} torrents to PikPak "
        f"as {mask_email(email)} (root='{effective_root}')..."
    )

    for i, magnet in enumerate(magnets):
        try:
            category = magnet_to_category.get(magnet)
            magnet_id = _magnet_log_identifier(magnet, category)
            target_path = _build_pikpak_target_path(effective_root, category)
            parent_id = await _resolve_pikpak_parent_id(
                client, target_path, folder_id_cache
            )

            logger.info(
                "Processing magnet %d/%d -> '%s' (%s)",
                i + 1, len(magnets), target_path, magnet_id,
            )
            result = await client.offline_download(magnet, parent_id=parent_id)
            task = (result or {}).get('task') or {}
            task_id = task.get('id')
            phase = task.get('phase') or ''
            if not task_id:
                raise RuntimeError("PikPak returned no offline task id")
            if phase == PIKPAK_PHASE_ERROR:
                raise RuntimeError(
                    f"PikPak offline task {task_id} failed: {task.get('message') or phase}"
                )

            logger.info(
                "Submitted magnet to PikPak ('%s') (%s, task=%s, phase=%s)",
                target_path, magnet_id, task_id, phase or 'unknown',
            )
            success_magnets.append((magnet, task_id, phase))
            storage_full_streak = 0

            if i < len(magnets) - 1:
                logger.debug(f"Waiting {delay_between_requests} seconds before next request...")
                await asyncio.sleep(delay_between_requests)

        except Exception as e:
            magnet_id = _magnet_log_identifier(magnet, magnet_to_category.get(magnet))
            logger.error("Failed to add magnet (%s), Error: %s", magnet_id, e)
            failed_magnets.append((magnet, str(e)))
            if PIKPAK_STORAGE_FULL_ERROR in str(e).lower():
                storage_full_streak += 1
            else:
                storage_full_streak = 0
            if storage_full_streak >= PIKPAK_STORAGE_FULL_STOP_AFTER:
                # Unattempted magnets get no history row and stay in qB, so
                # the next run retries them.
                logger.warning(
                    "PikPak storage is full (%d consecutive rejections); skipping %d "
                    "remaining torrents, they stay in qBittorrent for the next run",
                    storage_full_streak, len(magnets) - i - 1,
                )
                await _log_pikpak_quota(client)
                break

            # Still add delay even after failed requests to be respectful
            if i < len(magnets) - 1:
                logger.debug(f"Waiting {delay_between_requests} seconds before next request...")
                await asyncio.sleep(delay_between_requests)

    logger.info(f"Batch upload completed: {len(success_magnets)} successful, {len(failed_magnets)} failed")
    return success_magnets, failed_magnets


async def process_pikpak_single(magnet, email, password, root_folder=None, category=None):
    """
    Process a single PikPak offline download (for backward compatibility).

    Optional ``root_folder`` / ``category`` route the upload into the same
    ``{root_folder}/{category}`` subfolder used by batch mode.
    """
    magnet_to_category = {magnet: category} if category else None
    return await process_pikpak_batch(
        [magnet],
        email,
        password,
        root_folder=root_folder,
        magnet_to_category=magnet_to_category,
    )


async def fetch_pikpak_task_phases(email, password):
    """Return ``{task_id: (phase, message)}`` for every offline task on the PikPak account."""
    client = PikPakApi(username=email, password=password)
    await client.login()
    await client.refresh_access_token()

    phases = {}
    page_token = None
    while True:
        page = await client.offline_list(
            next_page_token=page_token, phase=_PIKPAK_ALL_PHASES,
        ) or {}
        for task in page.get('tasks') or []:
            if task.get('id'):
                phases[task['id']] = (task.get('phase') or '', task.get('message') or '')
        page_token = page.get('next_page_token')
        if not page_token:
            return phases


# --------------------------
# PikPak History Management
# --------------------------
def save_to_pikpak_history(torrent_info, transfer_status, error_msg=None,
                           session_id: Optional[str] = None):
    """Save torrent transfer information to PikPak history.

    ``session_id`` (ADR-046 P5) tags the PikpakHistory row with the active
    workflow session as provenance (rollback keeps PikpakHistory: it records
    qB deletes and PikPak tasks that really happened). PikpakHistory has a
    NULLABLE SessionId, so a session-less standalone call (``None``) persists
    the row untagged. Returns False when a write failed; never raises.
    """
    from javdb.infra.config import use_sqlite, use_csv

    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    record = {
        'torrent_hash': torrent_info['hash'],
        'torrent_name': torrent_info['name'],
        'category': torrent_info.get('category', 'Unknown'),
        'magnet_uri': torrent_info['magnet_uri'],
        'added_to_qb_date': datetime.fromtimestamp(torrent_info['added_on']).strftime("%Y-%m-%d %H:%M:%S"),
        'deleted_from_qb_date': current_time if transfer_status == 'success' else '',
        'uploaded_to_pikpak_date': current_time if transfer_status in ['success', 'failed_but_deleted'] else '',
        'transfer_status': transfer_status,
        'error_message': error_msg or ''
    }

    ok = True
    if use_sqlite():
        try:
            from javdb.storage.db import init_db
            from javdb.storage.repos.operations_repo import OperationsRepo
            init_db()
            # ADR-046 P5: bind the explicit session on the repo (the process
            # global is never read). None → untagged row (nullable SessionId).
            OperationsRepo(session_id=session_id).append_pikpak_history(
                record,
            )
        except Exception as e:
            logger.warning(f"Failed to write pikpak history to db backend: {e}")
            ok = False

    if use_csv():
        try:
            os.makedirs(os.path.dirname(PIKPAK_HISTORY_FILE), exist_ok=True)
            file_exists = os.path.exists(PIKPAK_HISTORY_FILE)
            with open(PIKPAK_HISTORY_FILE, 'a', newline='', encoding='utf-8-sig') as f:
                fieldnames = [
                    'torrent_hash', 'torrent_name', 'category', 'magnet_uri', 'added_to_qb_date',
                    'deleted_from_qb_date', 'uploaded_to_pikpak_date', 'transfer_status', 'error_message'
                ]
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                if not file_exists:
                    writer.writeheader()
                writer.writerow(record)
        except Exception as e:
            # Reported as a failed write, so callers take their recovery path
            # (a raise here would abort the batch and strand paused torrents).
            logger.warning(f"Failed to write pikpak history CSV: {e}")
            ok = False

    logger.info(f"Saved to PikPak history: {torrent_info['name']} - {transfer_status}")
    return ok


def _latest_pikpak_history_rows():
    """Return ``{torrent_hash: latest PikpakHistory row}``, or ``None`` when
    the history cannot be read. ed2k rows (ADR-066) are left out: they have no
    torrent in qBittorrent."""
    from javdb.infra.config import use_sqlite

    try:
        if use_sqlite():
            from javdb.storage.repos.operations_repo import OperationsRepo
            rows = sorted(OperationsRepo().load_pikpak_history(), key=lambda r: r.get('Id') or 0)
        elif os.path.exists(PIKPAK_HISTORY_FILE):
            # CSV mode: rows are appended in order, so the last one per hash wins.
            with open(PIKPAK_HISTORY_FILE, newline='', encoding='utf-8-sig') as f:
                rows = [
                    {'TorrentHash': r.get('torrent_hash'),
                     'TransferStatus': r.get('transfer_status'),
                     'ErrorMessage': r.get('error_message')}
                    for r in csv.DictReader(f)
                ]
        else:
            rows = []
    except Exception as e:
        logger.warning(f"Failed to load PikPak history: {e}")
        return None

    latest = {}
    for row in rows:
        if row.get('TorrentHash') and not (row.get('MagnetUri') or '').startswith('ed2k://'):
            latest[row['TorrentHash']] = row
    return latest


def load_submitted_pikpak_tasks():
    """Return ``{torrent_hash: (task_id, submitted_at)}`` for torrents whose
    latest PikpakHistory row is still ``submitted`` (PikPak task not yet
    finalized). ``submitted_at`` is a naive local ``datetime`` or ``None``.

    Best effort: on any read failure returns ``{}``, so the paused torrent is
    simply re-submitted — never deleted without a confirmed completion.
    """
    latest = _latest_pikpak_history_rows()
    if latest is None:
        return {}
    tasks = {}
    for h, row in latest.items():
        if row.get('TransferStatus') != PIKPAK_STATUS_SUBMITTED or not row.get('ErrorMessage'):
            continue
        task_id, _, ts = row['ErrorMessage'].partition(_SUBMITTED_AT_SEP)
        try:
            submitted_at = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            submitted_at = None
        tasks[h] = (task_id, submitted_at)
    return tasks


def load_expired_pikpak_hashes():
    """Return hashes whose latest PikpakHistory row is a ``failed`` deadline
    expiry with a confirmed unfinished (pending/running) phase, or a ``failed``
    task whose file was deleted on PikPak or, in DB mode, that PikPak could not
    connect to (ADR-068: another torrent replaces it). Such a torrent stays in qB and is not
    submitted again: an expired one would be paused again every ~8 days, a
    deleted one would fill the PikPak drive a second time.

    Any other expiry phase is not counted: ``unknown`` (task list unreadable) or
    an empty phase means the task may be complete. Returns ``None`` when the
    history cannot be read: the caller must not submit anything new then.
    """
    from javdb.infra.config import use_sqlite

    latest = _latest_pikpak_history_rows()
    if latest is None:
        return None
    db_mode = use_sqlite()
    return {
        h for h, row in latest.items()
        if row.get('TransferStatus') == 'failed'
        and (
            (row.get('ErrorMessage') or '').lower().endswith(_FILE_DELETED_SUFFIX)
            or (db_mode and _CONNECTION_TIMEOUT_MARKER in (row.get('ErrorMessage') or ''))
            or (_EXPIRED_MARKER in (row.get('ErrorMessage') or '')
                and any(f"(phase={p})" in row['ErrorMessage'] for p in _PIKPAK_UNFINISHED_PHASES))
        )
    }


def _delete_replaced_dead_torrents(scanned_copies, dry_run):
    """Delete dead torrents from qB once a later torrent of the movie is stored elsewhere (ADR-068 D7).

    *scanned_copies* are the ``(client, torrent)`` pairs of unfinished torrents.
    Best effort: whatever cannot be checked or deleted stays for the next run.
    """
    from javdb.infra.config import use_sqlite
    from javdb.storage.repos.acquisition_outcome_repo import DEAD_AFTER_DAYS

    if not use_sqlite():
        return
    dead_since = (datetime.now() - timedelta(days=DEAD_AFTER_DAYS)).timestamp()
    try:
        with open_outcome_repo() as repo:
            dead = repo.list_dead_torrents()
            obtained = repo.obtained_by_video_code(
                dead[t['hash']] for _, t in scanned_copies if t['hash'] in dead
            )
    except Exception as e:
        logger.warning(f"Could not check for replaced dead torrents: {e}")
        return
    for client, scanned in scanned_copies:
        queued_at = obtained.get(dead.get(scanned['hash']))
        if not queued_at:
            continue
        replaced_at = datetime.fromisoformat(queued_at.replace('Z', '+00:00')).timestamp()
        try:
            # Asked again: the copy may have finished or been replaced since the scan.
            # The hash can be dead because of an older copy on the other qB instance.
            for torrent in client.get_torrents_by_hashes([scanned['hash']]):
                if torrent.get('progress', 1) >= 1 or torrent['added_on'] >= min(replaced_at, dead_since):
                    continue
                logger.info(
                    f"{'[Dry-Run] Would delete' if dry_run else 'Deleting'} dead torrent "
                    f"{torrent['name']}: another torrent of the movie is stored"
                )
                if not dry_run:
                    # With nothing downloaded, a file at its path belongs to another torrent.
                    client.delete_torrents(
                        [torrent['hash']], delete_files=torrent.get('completed', 0) > 0)
        except Exception as e:
            logger.warning(f"Failed to delete dead torrent {scanned['name']}: {e}")


def _close_submitted_history(submissions, session_id):
    """Record ``success`` for ``(hash, ErrorMessage)`` submitted rows; returns the rows added.

    shortcut: DB backend only, the CSV history keeps the 'submitted' rows; also
    write them there if CSV-only mode ever needs it.
    """
    from javdb.infra.config import use_sqlite

    if not use_sqlite():
        return 0
    from javdb.storage.repos.operations_repo import OperationsRepo
    return OperationsRepo(session_id=session_id).close_submitted_pikpak_history(submissions)


# --------------------------
# Main Logic
# --------------------------
def pikpak_bridge(days, dry_run, batch_mode=True, use_proxy=None, from_pipeline=False,
                  session_id=None, root_folder=None):
    # ADR-046 P5: thin pass-through. ``session_id`` is threaded explicitly to
    # the PikpakHistory writes (no ambient process-global set/clear).
    return _pikpak_bridge_impl(
        days, dry_run, batch_mode, use_proxy, from_pipeline,
        session_id=session_id, root_folder=root_folder,
    )


def _pikpak_bridge_impl(days, dry_run, batch_mode=True, use_proxy=None, from_pipeline=False,
                        session_id=None, root_folder=None):
    cutoff_date = (datetime.now() - timedelta(days=days)).date()
    logger.info(f"Processing torrents older than {days} days (before {cutoff_date})")

    effective_root = (root_folder or PIKPAK_ROOT_FOLDER or PIKPAK_ROOT_FOLDER_DEFAULT)
    logger.info(f"PikPak target root folder: '{effective_root}' (categorised by qB torrent category)")
    
    # Initialize proxy helper
    initialize_proxy_helper(use_proxy)
    
    proxy_active = should_proxy_module('pikpak', use_proxy, PROXY_MODULES, proxy_mode=PROXY_MODE)
    logger.info(f"Proxy policy for PikPak: {describe_proxy_override(use_proxy)}")

    if proxy_active:
        if global_proxy_helper is not None:
            stats = global_proxy_helper.get_statistics()
            
            if PROXY_MODE == 'pool':
                logger.info(f"PROXY POOL MODE for PikPak bridge: {stats['total_proxies']} proxies with automatic failover")
            elif PROXY_MODE == 'single':
                logger.info("SINGLE PROXY MODE for PikPak bridge: Using main proxy only")
                if stats['total_proxies'] > 0 and stats['proxies']:
                    main_proxy_name = stats['proxies'][0]['name']
                    logger.info(f"Main proxy: {main_proxy_name}")
        else:
            logger.warning("PROXY ENABLED: But no proxy configured")
    else:
        logger.info("Proxy disabled for PikPak requests")

    qb = QBittorrentClient(
        qb_base_url_candidates(),
        QB_USERNAME,
        QB_PASSWORD,
        use_proxy,
    )
    primary_cleanup_stats = remove_completed_torrents_keep_files(
        qb, CATEGORIES, dry_run=dry_run, qb_label="Primary QB"
    )
    if not dry_run:
        _apply_cleanup_completed(primary_cleanup_stats)
    torrents = qb.get_torrents_multiple_categories(CATEGORIES)
    logger.info(f"Found {len(torrents)} torrents across categories {CATEGORIES} (primary QB)")

    # Tag each torrent with the set of QB clients that hold a copy — when
    # both the primary and adhoc QB have the same hash we need to delete
    # from *every* client after a successful PikPak upload, otherwise the
    # leftover copy keeps seeding stale files.
    torrent_qb_map: dict = {}  # torrent_hash -> set[QBittorrentClient]
    for t in torrents:
        torrent_qb_map.setdefault(t['hash'], set()).add(qb)
    scanned_copies = [(qb, t) for t in torrents]

    # Scan adhoc QB instance if configured
    qb_adhoc = None
    if QB_URL_ADHOC:
        try:
            adhoc_candidates = qb_base_url_candidates(
                QB_URL_ADHOC,
                allow_insecure_http=QB_ALLOW_INSECURE_HTTP,
            )
            qb_adhoc = QBittorrentClient(
                adhoc_candidates,
                QB_USERNAME_ADHOC,
                QB_PASSWORD_ADHOC,
                use_proxy,
            )
        except Exception as e:
            logger.warning(f"Failed to connect to adhoc qBittorrent: {e}")
            logger.warning("Continuing with primary QB only")
        else:
            adhoc_categories = list(dict.fromkeys([TORRENT_CATEGORY_ADHOC, "顶级"]))
            try:
                adhoc_cleanup_stats = remove_completed_torrents_keep_files(
                    qb_adhoc, adhoc_categories, dry_run=dry_run, qb_label="Adhoc QB"
                )
            except Exception as e:
                logger.warning(f"Failed to cleanup completed adhoc qBittorrent torrents: {e}")
                adhoc_cleanup_stats = {}
            if not dry_run:
                try:
                    _apply_cleanup_completed(adhoc_cleanup_stats)
                except Exception as e:
                    logger.warning(f"Failed to apply adhoc cleanup outcomes: {e}", exc_info=True)

            try:
                adhoc_torrents = qb_adhoc.get_torrents_multiple_categories(adhoc_categories)
            except Exception as e:
                logger.warning(f"Failed to scan adhoc qBittorrent: {e}")
                logger.warning("Continuing with primary QB only")
                adhoc_torrents = []
            else:
                logger.info(f"Found {len(adhoc_torrents)} torrents in category {adhoc_categories} (adhoc QB)")

            # Deduplicate by hash — adhoc torrents that already exist in
            # primary are *not* re-added to ``torrents`` (to avoid double
            # processing), but their adhoc QB is still tracked so deletion
            # after upload cleans up both copies.
            scanned_copies += [(qb_adhoc, t) for t in adhoc_torrents]
            existing_hashes = {t['hash'] for t in torrents}
            for t in adhoc_torrents:
                torrent_qb_map.setdefault(t['hash'], set()).add(qb_adhoc)
                if t['hash'] not in existing_hashes:
                    torrents.append(t)
                    # Track the hash so any repeat within ``adhoc_torrents``
                    # itself (defensive — the adhoc QB API shouldn't return
                    # duplicates, but nothing guarantees it) is collapsed
                    # instead of appended a second time.
                    existing_hashes.add(t['hash'])
                else:
                    logger.debug(f"Skipping duplicate torrent from adhoc QB: {t['name']}")

    _delete_replaced_dead_torrents(scanned_copies, dry_run)

    # Torrents this bridge paused for a PikPak task are polled by hash: a
    # stopped torrent may fall outside the 'downloading' filter on some qB
    # builds, and must still reach the completion / failure / deadline checks.
    submitted_tasks = load_submitted_pikpak_tasks()
    # Hashes PikPak already had 7 days for, or whose PikPak file was deleted,
    # stay in qB (disjoint from submitted_tasks: a hash has one latest row).
    expired_hashes = load_expired_pikpak_hashes()
    if expired_hashes:
        logger.info(f"{len(expired_hashes)} hashes had a PikPak task expire, its file deleted or no connection; they stay in qBittorrent")

    def _is_re_added(t):
        """Added to qB after the hash was submitted: not that task's copy."""
        submitted_at = submitted_tasks.get(t['hash'], (None, None))[1]
        return submitted_at is not None and datetime.fromtimestamp(t['added_on']) >= submitted_at

    re_added: dict = {}  # torrent_hash -> set[QBittorrentClient]
    for client, t in scanned_copies:
        if _is_re_added(t):
            torrent_qb_map[t['hash']].discard(client)
            re_added.setdefault(t['hash'], set()).add(client)
    has_newer_copy = set(re_added)
    unscanned = set()  # hashes with a newer copy only the lookup found
    replaced = set()  # hashes whose scanned copy was replaced before the lookup
    # Every instance is asked for every submitted hash: a copy paused on one
    # instance must be resumed too. If any lookup fails, no submitted task may
    # be finalized as 'failed' this run (a paused copy could be left behind).
    # A configured adhoc qB that could not be reached counts as unchecked too.
    submitted_lookup_failed = bool(QB_URL_ADHOC) and qb_adhoc is None
    for client in ([qb] + ([qb_adhoc] if qb_adhoc else [])) if submitted_tasks else []:
        try:
            found = client.get_torrents_by_hashes(list(submitted_tasks))
        except Exception as e:
            submitted_lookup_failed = True
            logger.warning(f"Failed to look up submitted PikPak torrents by hash: {e}")
            continue
        for t in found:
            if _is_re_added(t):
                has_newer_copy.add(t['hash'])
                if client not in re_added.get(t['hash'], ()):
                    unscanned.add(t['hash'])
                if client in torrent_qb_map.get(t['hash'], ()):
                    torrent_qb_map[t['hash']].discard(client)
                    replaced.add(t['hash'])
                continue
            if t.get('hash') not in torrent_qb_map:
                torrents.append(t)
            torrent_qb_map.setdefault(t['hash'], set()).add(client)

    for h in has_newer_copy & torrent_qb_map.keys():
        if torrent_qb_map[h]:
            continue
        if submitted_lookup_failed or h in replaced:
            # The unchecked instance may still hold the task's paused copy, or
            # the scan is stale: keep the task and leave the newer copies alone
            # this run.
            logger.warning(f"Skipping re-added torrent {h} this run: its qB copies could not be confirmed")
            torrents = [t for t in torrents if t['hash'] != h]
        else:
            # Only newer copies are left: treat them like any new torrent.
            logger.info(f"Torrent {h} was added again after its PikPak submission; ignoring the old task")
            torrent_qb_map[h] = re_added[h]
            if h not in unscanned:
                has_newer_copy.discard(h)  # this run handles every copy
            del submitted_tasks[h]

    old_torrents = [
        t for t in torrents
        if t['hash'] in submitted_tasks
        or (datetime.fromtimestamp(t['added_on']).date() <= cutoff_date
            and t['hash'] not in (expired_hashes or ()))
    ]
    logger.info(f"Filtered {len(old_torrents)} torrents older than {days} days")

    # Submitted tasks with no qB copy left on any instance: an earlier run deleted
    # it but could not record the success. Not trusted when a lookup failed.
    without_copy = [] if submitted_lookup_failed else [
        h for h, (_, submitted_at) in submitted_tasks.items()
        if submitted_at and h not in torrent_qb_map and h not in has_newer_copy
    ]

    if not old_torrents and not without_copy:
        logger.info("No torrents to process.")
        return {
            'total_torrents': len(torrents),
            'filtered_old': 0,
            'successful_count': 0,
            'failed_count': 0,
            'uploaded_count': 0,
            'delete_failed_count': 0,
        }

    if dry_run:
        logger.info(f"[Dry-Run] Would process {len(old_torrents)} torrents:")
        for torrent in old_torrents:
            target_path = _build_pikpak_target_path(effective_root, torrent.get('category', ''))
            logger.info(
                f"[Dry-Run] {torrent['name']} -> '{target_path}' "
                f"(added: {datetime.fromtimestamp(torrent['added_on']).strftime('%Y-%m-%d %H:%M:%S')})"
            )
        
        # Dry-run summary with category breakdown
        category_counts = {}
        for torrent in old_torrents:
            category = torrent.get('category', 'Unknown')
            category_counts[category] = category_counts.get(category, 0) + 1
        
        logger.info("")
        logger.info("=" * 60)
        logger.info("PIKPAK BRIDGE DRY-RUN SUMMARY")
        logger.info("=" * 60)
        logger.info(f"Categories found: {list(category_counts.keys())}")
        logger.info(f"Total torrents found (older than {days} days): {len(old_torrents)}")
        
        # Per-category breakdown
        for category, count in category_counts.items():
            logger.info(f"Category '{category}': {count} torrents would be processed")
        
        logger.info(f"Would be uploaded to PikPak: {len(old_torrents)}")
        logger.info(f"Would be deleted from qBittorrent: {len(old_torrents)}")
        logger.info("")
        logger.info("Note: This was a dry-run. No actual transfers were performed.")
        logger.info("=" * 60)
        return {
            'total_torrents': len(torrents),
            'filtered_old': len(old_torrents),
            'successful_count': 0,
            'failed_count': 0,
            'uploaded_count': 0,
            'delete_failed_count': 0,
        }

    successfully_transferred = []
    failed_transfers = []
    awaiting_pikpak = []  # submitted to PikPak, not finished: paused in qB
    just_submitted = []  # (torrent, task_id, submitted_at) of this run's unfinished tasks
    delete_failed_count = 0
    # Systemic failures (PikPak login/token, task list unreadable, unexpected
    # batch error, PikpakHistory read or write failure) -> exit 1. Per-magnet
    # rejections are only counted as failed transfers.
    errors = []
    
    def _clients_for(torrent):
        # Every QB instance that holds this hash (primary + adhoc can both).
        return torrent_qb_map.get(torrent['hash']) or {qb}

    def _save_history(torrent, status, error_msg=None, session_id=None):
        # A history write never legitimately fails: surface it as an error.
        if save_to_pikpak_history(torrent, status, error_msg, session_id=session_id):
            return True
        errors.append(f"PikpakHistory '{status}' write failed for {torrent['name']}")
        return False

    def _mark_failed(torrent, error_msg):
        """Record a failure and hand the torrent back to qB. An earlier run may
        have paused it for a PikPak task, and start is idempotent, so always
        resume: no torrent is left paused without a pending PikPak task."""
        resumed = True
        for client in _clients_for(torrent):
            try:
                client.start_torrents([torrent['hash']])
            except Exception as e:
                resumed = False
                logger.warning(f"Failed to resume qBittorrent torrent {torrent['name']}: {e}")
        failed_transfers.append((torrent, error_msg))
        if submitted_lookup_failed and torrent['hash'] in submitted_tasks:
            resumed = False  # another instance may still hold a paused copy
        if not resumed:
            # Keep any 'submitted' row (no terminal 'failed'), so the next run
            # finds this torrent again and retries the resume.
            logger.warning(f"Not recording '{torrent['name']}' as failed until it is resumed in qB")
            return
        _save_history(torrent, 'failed', error_msg, session_id=session_id)

    def _finalize_completed(torrent):
        """PikPak finished the task: only now drop the qB copy with its files.

        The AcquisitionOutcome becomes 'offloaded', not 'completed': a
        PikPak-only copy is not in the library, so a pending dedup purge waits
        for the replacement to land in the rclone inventory.

        Returns False (task left 'submitted') when a qB delete failed or a qB
        instance could not be checked, so a later run retries.
        """
        nonlocal delete_failed_count
        delete_errors = []
        for client in _clients_for(torrent):
            try:
                client.delete_torrents([torrent['hash']], delete_files=True)
            except Exception as delete_error:
                delete_errors.append(delete_error)
                logger.error(
                    f"Failed to delete from one qBittorrent instance "
                    f"after successful PikPak upload: {torrent['name']}, "
                    f"Error: {delete_error}"
                )
        if not delete_errors and submitted_lookup_failed and torrent['hash'] in submitted_tasks:
            # An instance whose lookup failed may still hold a paused copy:
            # keep the task 'submitted' so the next run cleans that one too.
            logger.warning(
                f"Keeping PikPak task for {torrent['name']} pending: not every qB "
                f"instance could be checked for leftover copies"
            )
            return False
        if not delete_errors:
            logger.info(f"Successfully deleted from qBittorrent: {torrent['name']}")
            # The transfer happened either way; a failed write leaves the row
            # 'submitted' (with the task id) and fails the run.
            _save_history(torrent, 'success', session_id=session_id)
            # With the qB copy gone, an earlier completion of this hash must not
            # license a dedup purge. mark_offloaded falls back to revoking it
            # (the D1 CHECK rejects 'offloaded' until its migration is applied);
            # only a failed revoke is systemic. CSV-only mode has no
            # AcquisitionOutcome (nor a DB purge gate), like save_to_pikpak_history.
            # A newer copy still in qB owns the row now, so leave it alone.
            from javdb.infra.config import use_sqlite
            if (use_sqlite() and torrent['hash'] not in has_newer_copy
                    and not _mark_offloaded(torrent['hash'])):
                errors.append(
                    f"AcquisitionOutcome completion revoke failed for {torrent['name']}"
                )
            successfully_transferred.append(torrent)
            return True
        # PikPak holds the content; only the qB cleanup failed. No terminal row:
        # the task stays 'submitted' (paused) so the next run retries the delete.
        delete_failed_count += 1
        logger.warning(
            f"Keeping PikPak task for {torrent['name']} pending: qB delete failed "
            f"({'; '.join(str(e) for e in delete_errors)}), will retry next run"
        )
        return False

    def _pause(torrent):
        for client in _clients_for(torrent):
            try:
                client.stop_torrents([torrent['hash']])
            except Exception as e:
                logger.warning(f"Failed to pause qBittorrent torrent {torrent['name']}: {e}")

    def _handle_submission(torrent, task_id, phase):
        """PikPak accepted the task. Record it as ``submitted`` first, so
        every qB pause or delete has a prior row holding the task id. Then
        delete from qB only if it already completed; otherwise pause (never
        delete) so a later run can finalize it."""
        submitted_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # Untagged: the row tracks a live PikPak task and a paused qB torrent.
        if not _save_history(
            torrent, PIKPAK_STATUS_SUBMITTED, f"{task_id}{_SUBMITTED_AT_SEP}{submitted_at}",
            session_id=None,
        ):
            # Without the 'submitted' row no later run would find this task:
            # hand the torrent back to qB instead of leaving it paused.
            for client in _clients_for(torrent):
                try:
                    client.start_torrents([torrent['hash']])
                except Exception as e:
                    logger.error(
                        f"PikPak task {task_id} for {torrent['name']} is unrecorded and the "
                        f"torrent could not be resumed; resume it manually: {e}"
                    )
            failed_transfers.append((torrent, "could not record the PikPak submission"))
            return
        if phase == PIKPAK_PHASE_COMPLETE and _finalize_completed(torrent):
            return
        logger.info(
            f"PikPak task {task_id} for {torrent['name']} not finalized yet "
            f"(phase={phase or 'unknown'}); pausing qBittorrent torrent"
        )
        _pause(torrent)
        awaiting_pikpak.append(torrent)
        if phase != PIKPAK_PHASE_COMPLETE:
            just_submitted.append((torrent, task_id, submitted_at))

    def _added_again(torrent, submitted_at):
        """True unless every qB copy is known to be older than the submission."""
        since = datetime.strptime(submitted_at, "%Y-%m-%d %H:%M:%S").timestamp()
        try:
            return any(
                t['added_on'] >= since
                for client in [qb] + ([qb_adhoc] if qb_adhoc else [])
                for t in client.get_torrents_by_hashes([torrent['hash']])
            )
        except Exception as e:
            logger.warning(f"Could not check the qB copy of {torrent['name']}, the next run will: {e}")
            return True

    # Finalize torrents submitted by earlier runs before uploading anything new.
    to_upload = [t for t in old_torrents if t['hash'] not in submitted_tasks]
    if to_upload and expired_hashes is None:
        logger.error("PikpakHistory is unreadable; submitting nothing new to PikPak this run")
        errors.append("PikpakHistory unreadable")
        to_upload = []
    awaiting_check = [t for t in old_torrents if t['hash'] in submitted_tasks]
    if awaiting_check or without_copy:
        logger.info(f"Checking {len(awaiting_check)} previously submitted PikPak tasks...")
        try:
            task_phases = asyncio.run(fetch_pikpak_task_phases(PIKPAK_EMAIL, PIKPAK_PASSWORD))
        except Exception as e:
            logger.error(f"Failed to query PikPak offline tasks; keeping torrents paused: {e}")
            errors.append(f"PikPak offline task list unreadable: {e}")
            task_phases = None
        for torrent in awaiting_check:
            task_id, submitted_at = submitted_tasks[torrent['hash']]
            phase, message = (
                task_phases.get(task_id, (None, '')) if task_phases is not None else ('unknown', '')
            )
            expired = (
                submitted_at is not None
                and datetime.now() - submitted_at > PIKPAK_SUBMITTED_DEADLINE
            )
            if phase == PIKPAK_PHASE_COMPLETE:
                logger.info(f"PikPak task {task_id} completed: {torrent['name']}")
                if not _finalize_completed(torrent):
                    awaiting_pikpak.append(torrent)  # still 'submitted': retried next run
            elif phase is None or phase == PIKPAK_PHASE_ERROR or expired:
                # Task failed, vanished or timed out: hand the torrent back to qB.
                if expired and phase not in (None, PIKPAK_PHASE_ERROR):
                    error_msg = (
                        f"PikPak offline task {task_id}{_EXPIRED_MARKER}"
                        f"{PIKPAK_SUBMITTED_DEADLINE.days} days (phase={phase})"
                    )
                    logger.warning(f"{error_msg}: {torrent['name']}; resuming in qBittorrent")
                else:
                    error_msg = f"PikPak offline task {task_id} {'failed' if phase else 'not found'}"
                    if message:
                        error_msg += f": {message}"
                    logger.error(f"{error_msg}: {torrent['name']}; resuming in qBittorrent")
                _mark_failed(torrent, error_msg)
            else:
                logger.info(f"PikPak task {task_id} still {phase}: {torrent['name']}")
                _pause(torrent)  # re-pause in case an earlier pause failed
                awaiting_pikpak.append(torrent)
        if without_copy and task_phases is not None:
            completed = [
                (h, f"{task_id}{_SUBMITTED_AT_SEP}{submitted_at:%Y-%m-%d %H:%M:%S}")
                for h in without_copy
                for task_id, submitted_at in [submitted_tasks[h]]
                if task_phases.get(task_id, ('',))[0] == PIKPAK_PHASE_COMPLETE
            ]
            try:
                closed = _close_submitted_history(completed, session_id) if completed else 0
                logger.info(
                    f"{len(without_copy)} submitted PikPak tasks have no qBittorrent copy: "
                    f"{closed} completed ones recorded as success, "
                    f"{len(without_copy) - len(completed)} not confirmed by PikPak and left as is"
                )
            except Exception as e:
                logger.error(f"Failed to record completed PikPak tasks: {e}")
                errors.append(f"PikpakHistory success backfill failed: {e}")

    if batch_mode:
        logger.info("Using batch mode: uploading all torrents in one session")
        
        # Collect all magnet URIs for batch processing
        magnets_to_upload = [torrent['magnet_uri'] for torrent in to_upload]
        torrent_by_magnet = {torrent['magnet_uri']: torrent for torrent in to_upload}
        magnet_to_category = {
            torrent['magnet_uri']: torrent.get('category', '') or ''
            for torrent in to_upload
        }

        logger.info(f"Starting batch upload of {len(magnets_to_upload)} torrents to PikPak...")

        try:
            # Batch upload all magnets to PikPak, routed by qB category
            success_magnets, failed_magnets = asyncio.run(
                process_pikpak_batch(
                    magnets_to_upload,
                    PIKPAK_EMAIL,
                    PIKPAK_PASSWORD,
                    delay_between_requests=PIKPAK_REQUEST_DELAY,
                    root_folder=effective_root,
                    magnet_to_category=magnet_to_category,
                )
            )
            
            # Process accepted uploads
            for magnet, task_id, phase in success_magnets:
                torrent = torrent_by_magnet[magnet]
                logger.info(f"Submitted to PikPak: {torrent['name']}")
                _handle_submission(torrent, task_id, phase)

            # Process failed uploads
            for magnet, error_msg in failed_magnets:
                torrent = torrent_by_magnet[magnet]
                logger.error(f"Failed to upload to PikPak: {torrent['name']}, Error: {error_msg}")
                _mark_failed(torrent, error_msg)

        except Exception as e:
            logger.error(f"Unexpected error during batch processing: {e}")
            errors.append(f"PikPak batch upload failed: {e}")
            # If batch processing fails completely, mark all uploads as failed
            for torrent in to_upload:
                _mark_failed(torrent, str(e))
    else:
        logger.info("Using individual mode: processing each torrent separately")
        
        # Process each torrent individually (original logic)
        for torrent in to_upload:
            logger.info(f"Processing torrent: {torrent['name']}")
            
            try:
                # Try to upload to PikPak first (with configurable delay between requests)
                success_magnets, failed_magnets = asyncio.run(
                    process_pikpak_single(
                        torrent['magnet_uri'],
                        PIKPAK_EMAIL,
                        PIKPAK_PASSWORD,
                        root_folder=effective_root,
                        category=torrent.get('category', '') or '',
                    )
                )
                
                if success_magnets:  # Upload accepted
                    _, task_id, phase = success_magnets[0]
                    logger.info(f"Submitted to PikPak: {torrent['name']}")
                    _handle_submission(torrent, task_id, phase)

                else:  # Upload failed
                    error_msg = failed_magnets[0][1] if failed_magnets else "Unknown error"
                    logger.error(f"Failed to upload to PikPak: {torrent['name']}, Error: {error_msg}")
                    _mark_failed(torrent, error_msg)

            except Exception as e:
                logger.error(f"Unexpected error processing torrent {torrent['name']}: {e}")
                errors.append(f"PikPak upload failed for {torrent['name']}: {e}")
                _mark_failed(torrent, str(e))
            
            # Add a small delay between processing different torrents to be respectful
            if torrent != to_upload[-1]:  # Don't sleep after the last torrent
                logger.debug(f"Waiting {PIKPAK_REQUEST_DELAY} seconds before processing next torrent...")
                time.sleep(PIKPAK_REQUEST_DELAY)
    
    if just_submitted:
        # Only COMPLETE is acted on; anything else is left to the next run.
        logger.info(f"Checking {len(just_submitted)} PikPak tasks submitted in this run...")
        time.sleep(PIKPAK_FINISH_WAIT)
        try:
            task_phases = asyncio.run(fetch_pikpak_task_phases(PIKPAK_EMAIL, PIKPAK_PASSWORD))
        except Exception as e:
            logger.warning(f"Could not check them now, the next run will: {e}")
            task_phases = {}
        for torrent, task_id, submitted_at in just_submitted:
            if (task_phases.get(task_id, ('',))[0] == PIKPAK_PHASE_COMPLETE
                    and not _added_again(torrent, submitted_at)
                    and _finalize_completed(torrent)):
                awaiting_pikpak.remove(torrent)

    # Detailed Summary
    total_processed = len(old_torrents)
    successful_count = len(successfully_transferred)
    failed_count = len(failed_transfers)
    
    # Category breakdown
    category_stats = {}
    for torrent in old_torrents:
        category = torrent.get('category', 'Unknown')
        if category not in category_stats:
            category_stats[category] = {'total': 0, 'successful': 0, 'failed': 0}
        category_stats[category]['total'] += 1
        
        if torrent in successfully_transferred:
            category_stats[category]['successful'] += 1
        elif any(torrent == t[0] for t in failed_transfers):
            category_stats[category]['failed'] += 1
    
    logger.info("=" * 60)
    logger.info("PIKPAK BRIDGE TRANSFER SUMMARY")
    logger.info("=" * 60)
    logger.info(f"Processed categories: {list(category_stats.keys())}")
    logger.info(f"Total torrents found (older than {days} days): {total_processed}")
    
    # Per-category stats
    for category, stats in category_stats.items():
        logger.info(f"Category '{category}': {stats['total']} total, {stats['successful']} successful, {stats['failed']} failed")
    
    logger.info(f"Overall: {successful_count} successful, {failed_count} failed")
    if awaiting_pikpak:
        logger.info(f"Awaiting PikPak completion (paused in qBittorrent): {len(awaiting_pikpak)}")
    
    if successful_count > 0:
        logger.info(f"Success rate: {(successful_count/total_processed)*100:.1f}%")
    
    if successfully_transferred:
        logger.info("")
        logger.info("✓ Successfully transferred torrents:")
        for torrent in successfully_transferred:
            logger.info(f"  - {torrent['name']}")
    
    if failed_transfers:
        logger.info("")
        logger.warning("✗ Failed transfers:")
        for torrent, error in failed_transfers:
            logger.warning(f"  - {torrent['name']}: {error}")
    
    logger.info("")
    logger.info(f"PikPak transfer history saved to: {PIKPAK_HISTORY_FILE}")
    logger.info("=" * 60)

    if session_id and not dry_run:
        # ``save_pikpak_stats`` internally re-checks the session id and
        # ``use_sqlite()`` before touching the backend; the outer ``not
        # dry_run`` guard preserves the legacy "never persist in dry-run"
        # behavior.
        sink = save_pikpak_stats(session_id, PikPakStats(
            threshold_days=days,
            total_torrents=len(torrents),
            filtered_old=len(old_torrents),
            successful_count=successful_count,
            failed_count=failed_count,
            uploaded_count=successful_count + delete_failed_count,
            delete_failed_count=delete_failed_count,
        ))
        if sink.saved:
            logger.info(f"PikPak stats saved to {sink.backend} backend (session_id={session_id})")
        elif sink.error:
            logger.warning(f"Failed to save pikpak stats to db backend: {sink.error}")

    # Git commit pikpak results (only if credentials are available).
    # ``commit_workflow_outputs`` re-checks credentials and flushes log
    # handlers internally before committing; we keep the legacy ``not
    # dry_run`` guards and log lines around it.
    if not dry_run and has_git_credentials(GIT_USERNAME, GIT_PASSWORD):
        logger.info("Committing PikPak bridge results...")
        commit_message = f"Auto-commit: PikPak bridge results {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        git_result = commit_workflow_outputs(GitCommitRequest(
            files_to_add=['logs/', REPORTS_DIR],
            commit_message=commit_message,
            from_pipeline=from_pipeline,
            git_username=GIT_USERNAME,
            git_password=GIT_PASSWORD,
            git_repo_url=GIT_REPO_URL,
            git_branch=GIT_BRANCH,
        ))
        if not git_result.committed and git_result.error:
            logger.warning(
                "Failed to publish PikPak bridge results to Git: %s",
                mask_sensitive_info(git_result.error),
            )
    elif not dry_run:
        logger.info("Skipping git commit - no credentials provided (commit will be handled by workflow)")

    if errors:
        # Fixed wording, read by the email's analyze_pikpak_log.
        logger.error("PikPak bridge failed: %d error(s); see above", len(errors))

    return {
        'total_torrents': len(torrents),
        'filtered_old': len(old_torrents),
        'successful_count': successful_count,
        'failed_count': failed_count,
        'uploaded_count': successful_count + delete_failed_count,
        'delete_failed_count': delete_failed_count,
        'errors': errors,
    }


def run_bridge(options: PikPakBridgeOptions) -> PikPakBridgeResult:
    """Run the PikPak bridge for the given options.

    Thin wrapper over :func:`pikpak_bridge` (the programmatic entry point used
    by the REST layer). ``pikpak_bridge`` returns a stats dict (or ``None`` if
    nothing ran); its ``errors`` (systemic failures only) make
    ``PikPakBridgeResult.exit_code`` 1.

    An exception escaping the bridge (e.g. primary qB login) is logged with the
    same fixed marker, so a non-fatal workflow step still reports FAILED.
    """
    try:
        stats = pikpak_bridge(
            options.days,
            options.dry_run,
            options.batch_mode,
            options.proxy_override,
            options.from_pipeline,
            session_id=options.session_id,
            root_folder=options.root_folder,
        ) or {}
    except Exception as e:
        logger.exception("PikPak bridge failed: unexpected error: %s", e)
        return PikPakBridgeResult(dry_run=options.dry_run, errors=(str(e),))
    return PikPakBridgeResult(
        dry_run=options.dry_run,
        total_torrents=stats.get('total_torrents', 0),
        filtered_old=stats.get('filtered_old', 0),
        successful_count=stats.get('successful_count', 0),
        failed_count=stats.get('failed_count', 0),
        uploaded_count=stats.get('uploaded_count', 0),
        delete_failed_count=stats.get('delete_failed_count', 0),
        errors=tuple(stats.get('errors', ())),
    )
