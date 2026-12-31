"""Spider runtime orchestration service."""

from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
import sys

from typing import Any, Optional

import requests
from datetime import datetime

from javdb.infra.logging import (
    get_logger,
    log_section,
)
from javdb.storage.history_manager import load_parsed_movies_history, validate_history_file
from javdb.storage.repos.stats_repo import StatsRepo
from javdb.pipeline.events import emit as _emit_event  # ADR-036 event spine
from javdb.infra.git_helper import git_commit_and_push, flush_log_handlers, has_git_credentials
from javdb.spider.filename_helper import generate_output_csv_name
from javdb.infra.paths import ensure_dated_dir
from javdb.infra.csv_writer import ensure_csv_exists, set_active_session
from javdb.proxy.policy import (
    describe_proxy_override,
    resolve_proxy_override,
    should_proxy_module,
)

import javdb.spider.runtime.state as state
from javdb.spider.runtime.config import (
    REPORTS_DIR, DAILY_REPORT_DIR, AD_HOC_DIR, PARSED_MOVIES_CSV,
    CF_BYPASS_ENABLED, CF_BYPASS_SERVICE_PORT,
    PROXY_MODE, PROXY_POOL, PROXY_MODULES,
    PHASE2_MIN_RATE, PHASE2_MIN_COMMENTS,
    GIT_USERNAME, GIT_PASSWORD, GIT_REPO_URL, GIT_BRANCH,
    RCLONE_INVENTORY_CSV, DEDUP_CSV, DEDUP_DIR,
    ENABLE_REDOWNLOAD, REDOWNLOAD_SIZE_THRESHOLD,
)
from javdb.spider.runtime.context import SpiderRuntime
from javdb.spider.services.dead_torrents import (
    MAX_MOVIES_PER_RUN,
    load_dead_torrents,
    release_dead_torrents,
)
from javdb.spider.services.dedup_store import load_rclone_inventory
from javdb.spider.app.cli import parse_arguments, OUTPUT_CSV
from javdb.spider.app.options import SpiderRunOptions, spider_options_from_args
from javdb.spider.runtime.sleep import ensure_sleep_runtime, movie_sleep_mgr
from javdb.spider.fetch.index import fetch_all_index_pages, href_file_index_result
from javdb.spider.fetch.page_scan import (
    POLICY_DERIVED_STOP_REASONS,
    STOP_END_OF_CONTENT,
    STOP_FLOOR,
    STOP_PROXIES_EXHAUSTED,
    STOP_UNREADABLE,
)
from javdb.spider.detail.parallel_mode import build_parallel_detail_backend
from javdb.spider.detail.runner import load_content_filter_rules, process_detail_entries
from javdb.spider.detail.sequential_mode import build_sequential_detail_backend
from javdb.spider.runtime.report import generate_summary_report
from javdb.spider.fetch.fallback import AdhocLoginFailedError
from javdb.spider.app.result import (
    SpiderRunResult,
    SpiderRunStats,
    utc_now_iso,
    write_spider_result_atomic,
)

logger = get_logger(__name__)

# A run that attempts at least this many detail pages without a single magnet
# fails instead of reporting success (BFR-051: 74 silent days).
ZERO_MAGNET_ALERT_MIN_DETAILS = 10


def _detail_health_failure(
    *, parsed: int, failed: int, with_magnets: int, filter_data_missing: int,
) -> str | None:
    """failure_reason when the detail phase extracted nothing usable, else None.

    - No magnet from >= 10 attempted (parsed + failed) pages: markup change,
      or detail pages walled / unreachable (BFR-051, BFR-052 #8).
    - >= 10 parsed pages and every one lacked the data a content-filter rule
      needs: a parser regression hidden by fail-open rules (BFR-052 #6). A
      strict rule dropping on real data never counts here.
    """
    if parsed + failed >= ZERO_MAGNET_ALERT_MIN_DETAILS and with_magnets == 0:
        return 'detail_fetch_failed' if parsed == 0 else 'zero_magnets_extracted'
    if parsed >= ZERO_MAGNET_ALERT_MIN_DETAILS and filter_data_missing == parsed:
        return 'content_filter_data_missing'
    return None



def _index_failure_reason(
    idx_result: dict, *, parse_all: bool, adhoc: bool = False,
) -> str | None:
    """Why an index scan must fail the run before any detail fetch (BFR-052).

    Checked in this order so the reason names the root cause. Keys missing
    from *idx_result* mean "not measured" (empty range, page 1 not in the
    scan) and skip their check. *adhoc* covers ad-hoc and href-file runs, whose
    range can legitimately run past the last page: they fail only when no page
    at all could be read, which no longer shows up as a proxy ban (BFR-055).
    A valid empty page counts as read.
    """
    stop_reason = idx_result.get('page_scan_stop_reason')
    if adhoc:
        if (
            idx_result.get('unread_pages')
            and not idx_result.get('last_valid_page')
            and stop_reason != STOP_END_OF_CONTENT
        ):
            return 'index_pages_unread'
        return None
    # --all ends on an empty or unreadable page by design, but an unread page
    # followed by a readable one is a gap in the sweep, not its end.
    if parse_all:
        if idx_result.get('unread_pages_before_last_valid'):
            return 'index_pages_unread'
    else:
        if idx_result.get('unread_pages') or stop_reason in (STOP_UNREADABLE, STOP_PROXIES_EXHAUSTED):
            return 'index_pages_unread'
        # The homepage has far more pages than PAGE_SCAN_MAX, so a daily scan
        # never legitimately reaches the end of the listing.
        if stop_reason == STOP_END_OF_CONTENT:
            return 'index_end_of_content'
    fresh = idx_result.get('page1_fresh')
    if fresh is None:
        return None
    # Page 1 lists the newest magnet additions: no today/yesterday badge at all
    # means badge, tag or card markup drift, never a quiet day.
    if fresh == 0:
        return 'index_page1_not_fresh'
    # A fresh badge means the card just gained a magnet, so it should carry
    # 含磁鏈/DL, 含中字磁鏈/CnSub DL or 含LTX磁鏈/LTX DL; a renamed subtitle label leaves those
    # cards with no known label. Evidence (2026-11-22): no observed fresh card
    # lacks one (fixture tests/fixtures/parser/index_edge_cases.html; ADR-057
    # probe, 40/40 fresh, Today/DL). The 30 scheduled DailyIngestion logs of
    # 2026-10/11 show 0-31 fresh subtitle cards on page 1, so a quarter catches
    # a rename on days with >= 10 of them. The rule is unverified, hence a
    # share well above the ~0 expected rather than any single card, with a
    # floor of 3 so one or two odd cards on a low-fresh day (warn-only) pass.
    unlabeled = idx_result.get('page1_fresh_unlabeled', 0)
    if unlabeled >= 3 and unlabeled * 4 >= fresh:
        return 'index_page1_magnet_labels_missing'
    return None


def _report_index_guard(idx_result: dict, reason: str | None) -> None:
    """Log the page-1 counts, warn on a stale page 1, and exit 1 on *reason*."""
    cards = idx_result.get('page1_cards')
    fresh = idx_result.get('page1_fresh')
    counts = (
        f"page 1: {cards} cards, {fresh} fresh, "
        f"{idx_result.get('page1_fresh_unlabeled')} fresh without a magnet label; "
        f"{idx_result.get('unread_pages')} unread page(s); "
        f"stop reason {idx_result.get('page_scan_stop_reason')}"
    )
    if reason is not None:
        logger.error("Index guard: %s (%s) - failing before any detail fetch", reason, counts)
        sys.exit(1)
    if fresh is None:
        return
    logger.info("Index guard passed (%s)", counts)
    if fresh * 2 < cards:
        warning = (
            f"Index guard warning: only {fresh} of {cards} page-1 cards carry a "
            "today/yesterday badge - possible badge drift"
        )
        logger.warning(warning)
        summary = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            try:
                with open(summary, 'a', encoding='utf-8') as f:
                    f.write(f"\n> [!WARNING]\n> {warning}\n")
            except OSError as e:
                logger.debug("Could not write step summary: %s", e)


_load_content_filter_rules = load_content_filter_rules


@dataclass
class _SpiderResultContext:
    result_json: str | None = None
    started_at: str | None = None
    csv_path: str | None = None
    session_id: str | None = None
    dedup_csv_path: str | None = None
    mode: str = "daily"
    url: str | None = None
    phase: str = "all"
    page_range: str | None = None


_result_context: ContextVar[_SpiderResultContext] = ContextVar(
    "spider_result_context",
)


def _derive_phase1_history(history_data: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return the history view used by phase 1 pre-skip checks."""
    return {
        href: record
        for href, record in history_data.items()
        if str(record.get("phase", "")) != "2"
    }


def _get_result_context() -> _SpiderResultContext | None:
    try:
        return _result_context.get()
    except LookupError:
        return None


def _fetch_index_for_runtime(*, runtime: SpiderRuntime, **kwargs: Any) -> dict[str, Any]:
    return fetch_all_index_pages(runtime=runtime, **kwargs)


def resolve_page_range(
    start_page: int,
    end_page: int,
    parse_all: bool,
    *,
    effective_end_page: int | None = None,
    page_scan_stop_reason: str | None = None,
) -> str:
    """The page range to report, reconciled with what the scan actually did.

    ADR-057 lets the daily scan reach past its configured end, so the reported
    range has to follow the scan rather than the configuration — the workflows
    read this out of the result JSON. A non-`floor` stop reason is appended as a
    label so a capped (possibly truncated) run is visible where operators look.

    Only ``None`` means "no dynamic scan ran". A scan cut down to nothing still
    has a reason worth reporting, so the label is applied even when there is no
    effective end page to report with it — otherwise a run killed by a dead
    proxy pool reads as a clean pass over the configured range.
    """
    label = ""
    if page_scan_stop_reason and page_scan_stop_reason != STOP_FLOOR:
        # D7 disables the extension under --all, so a reason the rule derived
        # describes a decision that was never taken there. One forced by the
        # fetch layer — a dead proxy pool — cut the run short all the same, and
        # dropping it would let a truncated --all run report a full sweep.
        if not (parse_all and page_scan_stop_reason in POLICY_DERIVED_STOP_REASONS):
            label = f" ({page_scan_stop_reason})"
    if parse_all or effective_end_page is None or effective_end_page < start_page:
        return f"{_page_range(start_page, end_page, parse_all)}{label}"
    return f"{_page_range(start_page, effective_end_page, parse_all)}{label}"


def _page_range(start_page: int, end_page: int, parse_all: bool) -> str:
    return f"{start_page}-*" if parse_all else f"{start_page}-{end_page}"


def _failure_exit_code(exc: BaseException) -> int | None:
    if not isinstance(exc, SystemExit):
        return 1
    if exc.code is None:
        return None
    if isinstance(exc.code, int):
        return exc.code if exc.code != 0 else None
    return 1


def _failure_reason(exc: BaseException, exit_code: int) -> str:
    if isinstance(exc, SystemExit):
        return f"exit code {exit_code}"
    return str(exc)[:1000]


def _write_result_sidecar(result: SpiderRunResult, result_json: str | None) -> None:
    if result_json:
        write_spider_result_atomic(result_json, result)


def _cancel_requested(options: SpiderRunOptions) -> bool:
    cancel_event = options.cancel_event
    return cancel_event is not None and cancel_event.is_set()


def _write_failure_result_sidecar(exc: BaseException) -> None:
    exit_code = _failure_exit_code(exc)
    if exit_code is None:
        return
    ctx = _get_result_context()
    if ctx is None:
        return
    _write_result_sidecar(
        SpiderRunResult(
            csv_path=str(ctx.csv_path) if ctx.csv_path else None,
            session_id=str(ctx.session_id) if ctx.session_id else None,
            dedup_csv_path=str(ctx.dedup_csv_path) if ctx.dedup_csv_path else None,
            stats=None,
            mode="adhoc" if ctx.mode == "adhoc" else "daily",
            url=ctx.url,
            phase=str(ctx.phase),
            page_range=ctx.page_range,
            started_at=ctx.started_at,
            finished_at=utc_now_iso(),
            exit_code=exit_code,
            failure_reason=_failure_reason(exc, exit_code),
        ),
        ctx.result_json,
    )


def create_detail_backend(
    *,
    runtime=None,
    use_parallel: bool,
    use_cookie: bool,
    is_adhoc_mode: bool,
    session,
    use_proxy: bool,
    use_cf_bypass: bool,
):
    """Create the detail backend chosen by the current runtime mode."""

    if use_parallel:
        return build_parallel_detail_backend(
            runtime=runtime,
            use_cookie=use_cookie,
            use_proxy=use_proxy,
            use_cf_bypass=use_cf_bypass,
        )

    return build_sequential_detail_backend(
        session,
        runtime=runtime,
        use_cookie=use_cookie,
        is_adhoc_mode=is_adhoc_mode,
        use_proxy=use_proxy,
        use_cf_bypass=use_cf_bypass,
    )


def _sleep_manager(runtime=None):
    runtime = runtime or state.get_active_runtime()
    if runtime is not None:
        return ensure_sleep_runtime(runtime).movie_sleep_mgr
    return movie_sleep_mgr


def _run_spider_main_body(options: SpiderRunOptions) -> SpiderRunResult:
    result_context = _get_result_context()
    if result_context is None:
        result_context = _SpiderResultContext()
    started_at = utc_now_iso()

    start_page = options.start_page
    end_page = options.end_page
    phase_mode = options.phase
    custom_url = options.url
    dry_run = options.dry_run
    ignore_history = options.ignore_history
    use_history = options.use_history
    parse_all = options.parse_all
    ignore_release_date = options.ignore_release_date
    proxy_override = resolve_proxy_override(options.use_proxy, options.no_proxy)
    use_proxy = should_proxy_module('spider', proxy_override, PROXY_MODULES, proxy_mode=PROXY_MODE)
    use_cf_bypass = False
    always_bypass_time = options.always_bypass_time
    max_movies_phase1 = options.max_movies_phase1
    max_movies_phase2 = options.max_movies_phase2
    sequential = options.sequential
    enable_dedup = options.enable_dedup
    rclone_filter = not options.no_rclone_filter
    enable_redownload = (
        options.enable_redownload
        if options.enable_redownload is not None
        else ENABLE_REDOWNLOAD
    )
    redownload_threshold = options.redownload_threshold if options.redownload_threshold is not None else REDOWNLOAD_SIZE_THRESHOLD
    page_range = _page_range(start_page, end_page, parse_all)
    result_json = options.result_json
    actual_mode = "adhoc" if custom_url else "daily"

    if _cancel_requested(options):
        logger.info("Spider run cancelled before startup")
        sys.exit(124)

    result_context.result_json = result_json
    result_context.started_at = started_at
    result_context.mode = actual_mode
    result_context.url = custom_url
    result_context.phase = str(phase_mode)
    result_context.page_range = page_range

    if always_bypass_time is not None and always_bypass_time < 0:
        logger.error("--always-bypass-time must be >= 0")
        sys.exit(2)

    runtime = state.get_active_runtime()
    if runtime is not None:
        runtime.login.dry_run = bool(dry_run)
        runtime.proxy.always_bypass_time = always_bypass_time
        state.sync_legacy_globals_from_runtime(runtime)
    else:
        state.set_legacy_always_bypass_time(always_bypass_time)

    if options.disable_all_filters:
        ignore_history = True
        use_history = False
        ignore_release_date = True
        rclone_filter = False

    state.setup_proxy_pool(use_proxy)
    state.initialize_request_handler()

    # Determine output directory and filename
    if options.url:
        output_dated_dir = state.ensure_report_dated_dir(AD_HOC_DIR)
        if options.output_file:
            output_csv = options.output_file
        else:
            output_csv = generate_output_csv_name(custom_url, use_proxy=use_proxy)
        csv_path = os.path.join(output_dated_dir, output_csv)
        use_history_for_loading = use_history
        use_history_for_saving = True
    else:
        output_dated_dir = state.ensure_report_dated_dir(DAILY_REPORT_DIR)
        output_csv = options.output_file if options.output_file else OUTPUT_CSV
        csv_path = os.path.join(output_dated_dir, output_csv)
        use_history_for_loading = not options.disable_all_filters
        use_history_for_saving = True
    result_context.csv_path = str(csv_path) if csv_path else None

    log_section(logger, "START · JavDB spider", emoji='▶')
    if options.disable_all_filters:
        logger.warning("ALL FILTERS DISABLED: history, rclone inventory, release date filters all bypassed")
    logger.info(f"Arguments: start_page={start_page}, end_page={end_page}, phase={phase_mode}")
    if custom_url:
        logger.info(f"Custom URL: {custom_url}")
        if use_history:
            logger.info("AD HOC MODE: History filter ENABLED (--use-history) - will skip entries already in history")
        else:
            logger.info("AD HOC MODE: Will process all entries (history filter disabled by default)")
    if dry_run:
        logger.info("DRY RUN MODE: No CSV file will be written")
    if ignore_history and not custom_url:
        logger.info("IGNORE HISTORY: Will scrape all pages without checking history (but still save to history)")
    if parse_all:
        logger.info("PARSE ALL MODE: Will continue until empty page is found")
    if ignore_release_date:
        logger.info("IGNORE RELEASE DATE: Will process all entries regardless of today/yesterday tags")

    logger.info(f"Proxy policy for spider: {describe_proxy_override(proxy_override)}")
    if use_proxy:
        logger.info("MODE: Proxy (CF bypass available as automatic fallback)")
    else:
        logger.info("MODE: Direct (CF bypass available as automatic fallback)")
    if CF_BYPASS_ENABLED:
        logger.info(f"CF Bypass: Enabled as fallback (service port: {CF_BYPASS_SERVICE_PORT})")
        if always_bypass_time is None:
            logger.info("CF Bypass sticky mode: disabled (always direct-first)")
        elif always_bypass_time == 0:
            logger.info("CF Bypass sticky mode: enabled for full runtime when fallback succeeds")
        else:
            logger.info(
                f"CF Bypass sticky mode: enabled for {always_bypass_time} minute(s) when fallback succeeds"
            )
    else:
        logger.info("CF Bypass: Globally disabled via CF_BYPASS_ENABLED=False in config.py")

    if use_proxy:
        runtime = state.get_active_runtime()
        proxy_pool = (
            runtime.services.proxy_pool
            if runtime is not None
            else state.get_legacy_proxy_pool()
        )
        if proxy_pool is not None:
            stats = proxy_pool.get_statistics()
            if PROXY_MODE == 'pool':
                logger.info(f"PROXY POOL MODE: {stats['total_proxies']} proxies configured with automatic failover")
            elif PROXY_MODE == 'single':
                logger.info("SINGLE PROXY MODE: Using main proxy only (no automatic failover)")
                if stats['total_proxies'] > 0:
                    main_proxy_name = stats['proxies'][0]['name']
                    logger.info(f"Main proxy: {main_proxy_name}")
            if not PROXY_MODULES:
                logger.warning("PROXY ENABLED: But PROXY_MODULES is empty - no modules will use proxy")
            elif 'all' in PROXY_MODULES:
                logger.info("PROXY ENABLED: Using proxy for ALL modules")
            else:
                logger.info(f"PROXY ENABLED: Using proxy for modules {PROXY_MODULES}")
        else:
            logger.warning("PROXY ENABLED: But no proxy configured in config.py")

    use_parallel = (
        use_proxy
        and not sequential
        and PROXY_MODE == 'pool'
        and PROXY_POOL
        and len(PROXY_POOL) > 1
    )
    if use_parallel:
        logger.info(f"PARALLEL MODE: {len(PROXY_POOL)} workers (one per proxy) for detail page processing")
    elif use_proxy and PROXY_MODE == 'pool' and sequential:
        logger.info("SEQUENTIAL MODE: Parallel disabled by --sequential flag")

    state.ensure_reports_dir()

    history_file = os.path.join(REPORTS_DIR, PARSED_MOVIES_CSV)
    parsed_movies_history_phase1 = {}
    parsed_movies_history_phase2 = {}

    if use_history_for_loading:
        if os.path.exists(history_file):
            logger.info("Validating history file integrity...")
            if not validate_history_file(history_file):
                logger.warning("History file validation failed - duplicates may be present")
        if not os.path.exists(history_file):
            with open(history_file, 'w', encoding='utf-8-sig', newline='') as f:
                f.write('href,phase,video_code,parsed_date,torrent_type\n')
            logger.info(f"Created new history file: {history_file}")
        if ignore_history:
            parsed_movies_history_phase1 = {}
            parsed_movies_history_phase2 = {}
        else:
            parsed_movies_history_phase2 = load_parsed_movies_history(history_file, phase=None)
            parsed_movies_history_phase1 = _derive_phase1_history(parsed_movies_history_phase2)
    else:
        if use_history_for_saving and not os.path.exists(history_file):
            with open(history_file, 'w', encoding='utf-8-sig', newline='') as f:
                f.write('href,phase,video_code,parsed_date,torrent_type\n')
            logger.info(f"Created new history file for ad hoc mode: {history_file}")

    # Load rclone inventory as additional skip data source
    rclone_inventory_path = os.path.join(REPORTS_DIR, RCLONE_INVENTORY_CSV)
    if enable_dedup:
        dedup_dated_dir = ensure_dated_dir(DEDUP_DIR)
        dedup_filename = f"Dedup_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        dedup_csv_path = os.path.join(dedup_dated_dir, dedup_filename)
    else:
        dedup_csv_path = os.path.join(REPORTS_DIR, DEDUP_CSV)
    result_context.dedup_csv_path = str(dedup_csv_path) if enable_dedup and dedup_csv_path else None
    rclone_inventory = load_rclone_inventory(rclone_inventory_path)
    if rclone_inventory:
        logger.info(f"Loaded rclone inventory: {len(rclone_inventory)} unique video codes")
    else:
        logger.info("No rclone inventory data available - rclone skip/dedup disabled")

    # The phase 1 history holds the same records, so both views are released.
    dead_torrents = load_dead_torrents()
    dead_entries = release_dead_torrents(
        parsed_movies_history_phase2, dead_torrents, rclone_inventory,
    )

    if rclone_filter:
        logger.info("RCLONE FILTER: Enabled - will skip entries already in rclone inventory with 中字")
    else:
        logger.info("RCLONE FILTER: Disabled - all entries will be processed regardless of rclone inventory")

    if enable_dedup:
        logger.info("DEDUP MODE: Enabled – will detect upgrade opportunities against rclone inventory")
    else:
        logger.info("DEDUP MODE: Disabled")

    if enable_redownload:
        logger.info(f"RE-DOWNLOAD (洗版): Enabled – threshold {redownload_threshold * 100:.0f}%")
    else:
        logger.info("RE-DOWNLOAD (洗版): Disabled")

    session = requests.Session()
    logger.info("Initialized requests session")

    all_index_results_phase1 = []
    rows = []
    phase1_rows = []
    phase2_rows = []
    fieldnames = [
        'href', 'video_code', 'page', 'actor', 'rate', 'comment_number',
        'hacked_subtitle', 'hacked_no_subtitle', 'subtitle', 'no_subtitle',
    ]

    max_consecutive_empty = 3
    any_proxy_banned = False
    any_proxy_banned_phase2 = False

    skipped_history_count = 0
    failed_count = 0
    failed_movies_list = []
    no_new_torrents_count = 0
    details_parsed_count = 0
    details_with_magnets_count = 0
    details_filter_data_missing_count = 0
    total_entries_phase1 = 0

    # ======================================================================
    # Fetch all index pages
    # ======================================================================
    try:
        if options.href_file:
            idx_result = href_file_index_result(
                options.href_file, csv_path, use_proxy, use_cf_bypass, end_page,
            )
        else:
            idx_result = _fetch_index_for_runtime(
                runtime=state.get_active_runtime(),
                session=session, start_page=start_page, end_page=end_page,
                parse_all=parse_all, phase_mode=phase_mode, custom_url=custom_url,
                ignore_release_date=ignore_release_date, use_proxy=use_proxy,
                use_cf_bypass=use_cf_bypass, max_consecutive_empty=max_consecutive_empty,
                output_csv=output_csv, output_dated_dir=output_dated_dir,
                csv_path=csv_path, user_specified_output=bool(options.output_file),
                parsed_movies_history_phase1=parsed_movies_history_phase1,
                parsed_movies_history_phase2=parsed_movies_history_phase2,
                use_parallel=use_parallel,
                cancel_event=options.cancel_event,
            )
    except AdhocLoginFailedError as e:
        logger.error(f"ADHOC SPIDER FAILED: Login failed during index page fetch — {e}")
        logger.error("Aborting spider run. Please check your session cookie or login credentials.")
        sys.exit(1)

    if _cancel_requested(options):
        logger.info("Spider run cancelled after index fetch")
        sys.exit(124)

    all_index_results_phase1 = idx_result['all_index_results_phase1']
    all_index_results_phase2 = idx_result['all_index_results_phase2']
    any_proxy_banned = idx_result['any_proxy_banned']
    use_proxy = idx_result['use_proxy']
    use_cf_bypass = idx_result['use_cf_bypass']
    csv_path = idx_result['csv_path']
    result_context.csv_path = str(csv_path) if csv_path else None

    # ADR-057: the scan may have reached past the configured end, so report where
    # it actually stopped. This has to land on the result object, not just the
    # log summary: the workflows read stats.pages out of the result JSON (via
    # run_result_outputs), not the SPIDER_STAT_PAGES stdout line.
    effective_end_page = idx_result.get('effective_end_page')
    page_scan_stop_reason = idx_result.get('page_scan_stop_reason')
    page_range = resolve_page_range(
        start_page, end_page, parse_all,
        effective_end_page=effective_end_page,
        page_scan_stop_reason=page_scan_stop_reason,
    )
    result_context.page_range = page_range

    # BFR-052: a broken daily index fails here, before the report session and
    # any detail fetch exist, so nothing is staged and a rerun starts clean.
    # Ad-hoc listings (actors, makers, series) rarely carry fresh badges, so
    # only the nothing-could-be-read check applies to them.
    adhoc = custom_url is not None or bool(options.href_file)
    index_failure = _index_failure_reason(idx_result, parse_all=parse_all, adhoc=adhoc)
    if index_failure or not adhoc:
        _report_index_guard(idx_result, index_failure)

    if options.replace_dead_torrents:
        listed = {e['href'] for e in all_index_results_phase1 + all_index_results_phase2}
        dead_entries = [e for e in dead_entries if e['href'] not in listed][:MAX_MOVIES_PER_RUN]
        if dead_entries:
            logger.info(
                f"Fetching {len(dead_entries)} movies again to replace dead torrents: "
                f"{', '.join(e['video_code'] for e in dead_entries)}"
            )
            all_index_results_phase1 = all_index_results_phase1 + dead_entries

    # Create a report session in DB-backed storage (when enabled)
    _session_id = None
    db_storage_enabled = False
    try:
        from javdb.infra.config import use_db_storage
        db_storage_enabled = use_db_storage()
    except Exception as e:
        logger.warning(f"Failed to evaluate use_db_storage: {e}")

    if db_storage_enabled:
        try:
            from javdb.storage.db import (
                init_db,
                verify_d1_schema_versions,
            )
            from javdb.storage.repos.session_lifecycle_repo import (
                SessionLifecycleRepo,
            )
            from javdb.spider.url_helper import detect_url_type, extract_url_identifier
            init_db(force=True)
            verify_d1_schema_versions()
            report_type = 'adhoc' if custom_url else 'daily'
            report_date = datetime.now().strftime('%Y%m%d')
            url_type = None
            display_name = None
            if custom_url:
                try:
                    url_type = detect_url_type(custom_url)
                    display_name = extract_url_identifier(custom_url)
                except Exception:
                    pass
            # GitHub Actions identity — records the workflow run that
            # owns this session.  When unset (local dev) the columns
            # remain NULL and rollback CLI falls back to SessionId-only
            # lookup.
            run_id = os.environ.get('GITHUB_RUN_ID') or None
            run_attempt_raw = os.environ.get('GITHUB_RUN_ATTEMPT')
            run_attempt: Optional[int] = None
            if run_attempt_raw:
                try:
                    run_attempt = int(run_attempt_raw)
                except ValueError:
                    run_attempt = None

            # Self-check (2026-05-08 evening, root-cause fix):
            #   * Multiple in-progress sessions per (RunId, RunAttempt)
            #     are *legitimate* — DailyIngestion / AdHocIngestion run
            #     several spider invocations in the same GitHub run, each
            #     with its own CSV filename. So we no longer warn on
            #     siblings.
            #   * The true invariant ("no two in-progress sessions for
            #     the same CSV in the same run") is now enforced by the
            #     partial UNIQUE index ``uq_reportsessions_runidentity_csv``
            #     on ``ReportSessions(RunId, RunAttempt, CsvFilename)``.
            #     A re-entry / dual-write drift would fail with
            #     ``sqlite3.IntegrityError`` at INSERT time, regardless
            #     of which path called us.
            #   * This Python check stays as fail-fast defence-in-depth:
            #     it surfaces a clear, structured error message before
            #     the INSERT instead of a raw IntegrityError, and it
            #     handles the ``RunId IS NULL`` case (local dev) the
            #     index intentionally excludes.
            csv_basename = os.path.basename(csv_path) if csv_path else ''
            if run_id and csv_basename:
                dup_ids = SessionLifecycleRepo().find_in_progress_session_ids_for_run_csv(
                    run_id, run_attempt, csv_basename,
                )
                if dup_ids:
                    logger.error(
                        "Refusing to create a new report session: "
                        "GITHUB_RUN_ID=%s GITHUB_RUN_ATTEMPT=%s already "
                        "owns in-progress session(s) %s for the same "
                        "CSV %r. Roll back before retrying.",
                        run_id, run_attempt, dup_ids, csv_basename,
                    )
                    sys.exit(1)

            # Ingestion Perfect Rollback (Phase 2): resolve WriteMode
            # explicitly so we can both (a) log it and (b) propagate it
            # to the per-process active context that the write helpers
            # (`save_parsed_movie_to_history`, etc.) consult.  Falling
            # back to ``_resolve_write_mode`` keeps the env-var/default
            # behaviour aligned with ``db_create_report_session``.
            from javdb.storage.db import (
                _resolve_write_mode as _resolve_wm,
            )
            requested_write_mode = _resolve_wm(None)
            logger.info(
                "Resolved WriteMode for new session: requested=%s "
                "JAVDB_HISTORY_WRITE_MODE=%r",
                requested_write_mode,
                os.environ.get('JAVDB_HISTORY_WRITE_MODE', ''),
            )
            _session_id = SessionLifecycleRepo().create_report_session(
                report_type=report_type,
                report_date=report_date,
                csv_filename=os.path.basename(csv_path),
                url_type=url_type,
                display_name=display_name,
                url=custom_url,
                start_page=start_page,
                run_id=run_id,
                run_attempt=run_attempt,
                write_mode=requested_write_mode,
            )
            result_context.session_id = str(_session_id) if _session_id else None
            set_active_session(_session_id)
            # Tag every history / dedup / align write that follows in this
            # process with this session id so a downstream rollback can
            # surgically undo just our rows (X3 hybrid strategy).
            effective_write_mode = requested_write_mode
            try:
                from javdb.storage.db import (
                    set_active_run_identity as _set_active_run_identity,
                    set_active_write_mode as _set_active_write_mode,
                )
                from javdb.storage.db._db_reports import (
                    db_get_session_status as _db_get_session_status,
                )
                # ADR-035: the index fetch above filled the field-health
                # accumulator BEFORE this session existed (the CSV name, and
                # thus the session, can only be resolved from the fetch
                # result). Persist it now that the session id is known so
                # the commit gate can read this run's fills. Best-effort:
                # field_health.persist_run swallows its own errors.
                from javdb.ops.sentinel import field_health as _sentinel_fh
                _sentinel_fh.persist_run(session_id=result_context.session_id)
                _emit_event("RunStarted", session_id=str(_session_id),
                            entity_type="session", entity_id=str(_session_id),
                            run_id=run_id, run_attempt=run_attempt)  # ADR-036
                # ADR-036 Phase 2: emit MovieDiscovered for every scraped index entry.
                # Best-effort — _emit_event never raises; the pipeline is unaffected if it fails.
                for _phase, _idx_list in ((1, all_index_results_phase1), (2, all_index_results_phase2)):
                    for _entry in _idx_list:
                        _emit_event(
                            "MovieDiscovered",
                            session_id=str(_session_id),
                            entity_type="movie",
                            entity_id=_entry.get("href"),
                            payload=json.dumps({
                                "video_code": _entry.get("video_code"),
                                "phase": _phase,
                                "page": _entry.get("page"),
                                "rate": _entry.get("rate"),
                                "comment_number": _entry.get("comment_number"),
                            }),
                            run_id=run_id,
                            run_attempt=run_attempt,
                        )
                _set_active_run_identity(run_id, run_attempt)
                # Read back the row so the in-process WriteMode mirrors
                # whatever actually landed (defends against a downgrade
                # path injecting 'audit' on legacy schemas).
                _state = _db_get_session_status(_session_id)
                if _state and _state[0]:
                    effective_write_mode = _state[0]
                _set_active_write_mode(effective_write_mode)
            except Exception as _e:
                logger.warning(
                    f"Could not propagate session_id to db audit context: {_e}"
                )
            logger.info(
                "Created report session: id=%s run_id=%s run_attempt=%s "
                "write_mode=%s",
                _session_id, run_id, run_attempt, effective_write_mode,
            )
            # Phase-1 ADR-008 — surface session lifecycle to the Coordinator
            # so the dashboard's Sessions panel reflects live state. Best-
            # effort: never let a registry hiccup abort spider startup.
            try:
                from javdb.spider.runtime import state as _runtime_state
                _runtime_state.set_active_runner_session(
                    session_id=str(_session_id),
                    status="in_progress",
                    write_mode=str(effective_write_mode or "unknown"),
                    report_type=str(report_type or ""),
                )
            except Exception as _e:
                logger.debug(
                    "Coordinator session-state report skipped at create: %s",
                    _e,
                )
        except SystemExit:
            raise
        except Exception as e:
            logger.error(
                "Aborting after init_db/db_create_report_session failure under "
                "use_db_storage=True; downstream DB writes require a valid "
                "result_context.session_id: %s",
                e,
            )
            sys.exit(1)

    # ======================================================================
    # Process Phase 1 entries
    # ======================================================================
    content_filter_rules = _load_content_filter_rules()

    if phase_mode in ['1', 'all']:
        original_count_phase1 = len(all_index_results_phase1)
        if max_movies_phase1 is not None and max_movies_phase1 > 0 and original_count_phase1 > max_movies_phase1:
            all_index_results_phase1 = all_index_results_phase1[:max_movies_phase1]
            phase1_title = (
                f"PHASE 1 · {len(all_index_results_phase1)} subtitle "
                f"(capped from {original_count_phase1})"
            )
        elif custom_url is not None:
            phase1_title = f"PHASE 1 · {len(all_index_results_phase1)} subtitle (AD HOC)"
        else:
            phase1_title = f"PHASE 1 · {len(all_index_results_phase1)} subtitle"
        log_section(logger, phase1_title, emoji='🎬')

        total_entries_phase1 = len(all_index_results_phase1)

        p1_backend = create_detail_backend(
            runtime=state.get_active_runtime(),
            use_parallel=use_parallel,
            use_cookie=custom_url is not None,
            is_adhoc_mode=custom_url is not None,
            session=session,
            use_proxy=use_proxy,
            use_cf_bypass=use_cf_bypass,
        )
        p1_result = process_detail_entries(
            runtime=state.get_active_runtime(),
            backend=p1_backend,
            entries=all_index_results_phase1,
            phase=1,
            history_data=parsed_movies_history_phase1,
            history_file=history_file,
            csv_path=csv_path,
            fieldnames=fieldnames,
            dry_run=dry_run,
            use_history_for_saving=use_history_for_saving,
            is_adhoc_mode=custom_url is not None,
            rclone_inventory=rclone_inventory,
            rclone_filter=rclone_filter,
            enable_dedup=enable_dedup,
            dedup_csv_path=dedup_csv_path,
            enable_redownload=enable_redownload,
            redownload_threshold=redownload_threshold,
            include_recent_release_filters=use_parallel,
            log_duplicate_skips=not use_parallel,
            cancel_event=options.cancel_event,
            content_filter_rules=content_filter_rules,
            session_id=result_context.session_id,
            dead_torrents=dead_torrents,
        )
        use_proxy = p1_result['use_proxy']
        use_cf_bypass = p1_result['use_cf_bypass']

        phase1_rows = p1_result['rows']
        rows.extend(phase1_rows)
        skipped_history_count += p1_result['skipped_history']
        failed_count += p1_result['failed']
        failed_movies_list.extend(p1_result.get('failed_movies', []))
        no_new_torrents_count += p1_result['no_new_torrents']
        details_parsed_count += p1_result.get('details_parsed', 0)
        details_with_magnets_count += p1_result.get('details_with_magnets', 0)
        details_filter_data_missing_count += p1_result.get('details_filter_data_missing', 0)

        if _cancel_requested(options):
            logger.info("Spider run cancelled after Phase 1")
            sys.exit(124)

    # ======================================================================
    # Process Phase 2 entries
    # ======================================================================
    if phase_mode in ['2', 'all']:
        if phase_mode == 'all':
            if total_entries_phase1 > 0:
                t = _sleep_manager(runtime).sleep()
                logger.info("Phase transition cooldown: %.1fs before Phase 2", t)
            else:
                logger.info("Phase 1 had no entries to process, skipping phase transition cooldown")

        original_count_phase2 = len(all_index_results_phase2)
        if max_movies_phase2 is not None and max_movies_phase2 > 0 and original_count_phase2 > max_movies_phase2:
            all_index_results_phase2 = all_index_results_phase2[:max_movies_phase2]
            phase2_title = (
                f"PHASE 2 · {len(all_index_results_phase2)} entries "
                f"(capped from {original_count_phase2})"
            )
        elif custom_url is not None:
            phase2_title = f"PHASE 2 · {len(all_index_results_phase2)} entries (AD HOC)"
        else:
            phase2_title = (
                f"PHASE 2 · {len(all_index_results_phase2)} entries "
                f"(rate>{PHASE2_MIN_RATE}, cmt>{PHASE2_MIN_COMMENTS})"
            )
        log_section(logger, phase2_title, emoji='🎬')

        p2_backend = create_detail_backend(
            runtime=state.get_active_runtime(),
            use_parallel=use_parallel,
            use_cookie=custom_url is not None,
            is_adhoc_mode=custom_url is not None,
            session=session,
            use_proxy=use_proxy,
            use_cf_bypass=use_cf_bypass,
        )
        p2_result = process_detail_entries(
            runtime=state.get_active_runtime(),
            backend=p2_backend,
            entries=all_index_results_phase2,
            phase=2,
            history_data=parsed_movies_history_phase2,
            history_file=history_file,
            csv_path=csv_path,
            fieldnames=fieldnames,
            dry_run=dry_run,
            use_history_for_saving=use_history_for_saving,
            is_adhoc_mode=custom_url is not None,
            rclone_inventory=rclone_inventory,
            rclone_filter=rclone_filter,
            enable_dedup=enable_dedup,
            dedup_csv_path=dedup_csv_path,
            enable_redownload=enable_redownload,
            redownload_threshold=redownload_threshold,
            include_recent_release_filters=use_parallel,
            log_duplicate_skips=not use_parallel,
            cancel_event=options.cancel_event,
            content_filter_rules=content_filter_rules,
            session_id=result_context.session_id,
            dead_torrents=dead_torrents,
        )
        use_proxy = p2_result['use_proxy']
        use_cf_bypass = p2_result['use_cf_bypass']

        phase2_rows = p2_result['rows']
        rows.extend(phase2_rows)
        skipped_history_count += p2_result['skipped_history']
        failed_count += p2_result['failed']
        failed_movies_list.extend(p2_result.get('failed_movies', []))
        no_new_torrents_count += p2_result['no_new_torrents']
        details_parsed_count += p2_result.get('details_parsed', 0)
        details_with_magnets_count += p2_result.get('details_with_magnets', 0)
        details_filter_data_missing_count += p2_result.get('details_filter_data_missing', 0)

        if _cancel_requested(options):
            logger.info("Spider run cancelled after Phase 2")
            sys.exit(124)

    if not dry_run:
        ensure_csv_exists(csv_path, fieldnames)
        logger.info(f"CSV file written incrementally to: {csv_path}")

    # The proxy-exhaustion failure is raised below with its own reason and exit
    # code, after stats are saved; the report must not exit(2) first.
    all_proxies_banned = any(
        r.get('all_proxies_banned')
        for r in (locals().get('p1_result'), locals().get('p2_result')) if r
    )
    generate_summary_report(
        runtime=state.get_active_runtime(),
        phase_mode=phase_mode, parse_all=parse_all,
        start_page=start_page, end_page=end_page,
        effective_end_page=effective_end_page,
        page_scan_stop_reason=page_scan_stop_reason,
        max_consecutive_empty=max_consecutive_empty,
        phase1_rows=phase1_rows, phase2_rows=phase2_rows, rows=rows,
        use_history_for_loading=use_history_for_loading,
        ignore_history=ignore_history,
        skipped_history_count=skipped_history_count,
        failed_count=failed_count,
        no_new_torrents_count=no_new_torrents_count,
        csv_path=csv_path, dry_run=dry_run,
        use_history_for_saving=use_history_for_saving,
        use_proxy=use_proxy,
        any_proxy_banned=any_proxy_banned,
        any_proxy_banned_phase2=any_proxy_banned_phase2,
        exit_on_failure=not all_proxies_banned,
        dedup_csv_path=dedup_csv_path if enable_dedup else None,
    )

    detail_failure = _detail_health_failure(
        parsed=details_parsed_count,
        failed=failed_count,
        with_magnets=details_with_magnets_count,
        filter_data_missing=details_filter_data_missing_count,
    )
    if all_proxies_banned:
        detail_failure = 'all_proxies_banned'
        logger.error(
            "Every proxy was already banned when a detail phase started, so its "
            "%d tasks did not run. Unban with apps.cli.ops.proxy_unban once the "
            "proxies are verified healthy. Failing the run so it alerts.",
            failed_count,
        )
    elif detail_failure == 'content_filter_data_missing':
        logger.error(
            "All %d parsed detail pages lacked the tags / lead gender a content-filter "
            "rule needs: the detail parser has likely regressed (BFR-052). "
            "Failing the run so it alerts.",
            details_parsed_count,
        )
    elif detail_failure:
        logger.error(
            "No magnet extracted from %d detail pages (%d parsed, %d failed): the "
            "detail-page markup has changed or detail pages are walled "
            "(BFR-051/052). Failing the run so it alerts.",
            details_parsed_count + failed_count, details_parsed_count, failed_count,
        )

    # Save spider stats and end_page to SQLite (when session exists)
    if _session_id is not None:
        try:
            from javdb.storage.db import get_db, REPORTS_DB_PATH
            p1_discovered = len(all_index_results_phase1) if phase_mode in ('1', 'all') else 0
            p1_processed = len(phase1_rows)
            _p1 = p1_result if 'p1_result' in locals() else {}
            p1_skipped = _p1.get('skipped_history', 0) if _p1 else 0
            p1_no_new = _p1.get('no_new_torrents', 0) if _p1 else 0
            p1_failed = _p1.get('failed', 0) if _p1 else 0

            p2_discovered = len(all_index_results_phase2) if phase_mode in ('2', 'all') else 0
            p2_processed = len(phase2_rows)
            _p2 = p2_result if 'p2_result' in locals() else {}
            p2_skipped = _p2.get('skipped_history', 0) if _p2 else 0
            p2_no_new = _p2.get('no_new_torrents', 0) if _p2 else 0
            p2_failed = _p2.get('failed', 0) if _p2 else 0

            stats = {
                'phase1_discovered': p1_discovered, 'phase1_processed': p1_processed,
                'phase1_skipped': p1_skipped, 'phase1_no_new': p1_no_new, 'phase1_failed': p1_failed,
                'phase2_discovered': p2_discovered, 'phase2_processed': p2_processed,
                'phase2_skipped': p2_skipped, 'phase2_no_new': p2_no_new, 'phase2_failed': p2_failed,
                'total_discovered': p1_discovered + p2_discovered,
                'total_processed': p1_processed + p2_processed,
                'total_skipped': skipped_history_count,
                'total_no_new': no_new_torrents_count,
                'total_failed': failed_count,
                'failed_movies': failed_movies_list,
            }
            StatsRepo().save_spider_stats(_session_id, stats)

            # ADR-057: when the dynamic scan ran, record how far it actually
            # reached, so D1 — the canonical source — matches the run result
            # instead of stopping at the last page that happened to have content.
            last_page = (
                idx_result.get('effective_end_page')
                or idx_result.get('last_valid_page')
            )
            if last_page is not None:
                with get_db(REPORTS_DB_PATH) as conn:
                    conn.execute("UPDATE ReportSessions SET EndPage=? WHERE Id=?", (last_page, _session_id))
        except Exception as e:
            logger.warning(f"Failed to save spider stats: {e}")

        print(f"SPIDER_SESSION_ID={_session_id}")

        # Phase-1 ADR-008 — flush the final status now so the dashboard
        # reflects the run even if the process exits before the next
        # heartbeat tick. Idempotent on session_id. A detail-health failure
        # exits non-zero below, so the coordinator must see it as failed too.
        try:
            from javdb.spider.runtime import state as _runtime_state
            _runtime_state.set_active_runner_session(
                session_id=str(_session_id),
                status="failed" if detail_failure else "committed",
                write_mode=str(effective_write_mode or "unknown"),
                report_type=str(report_type or ""),
                failure_reason=detail_failure,
                flush_immediately=True,
            )
        except Exception:
            logger.debug("Coordinator committed-status flush skipped", exc_info=True)

    total_discovered = len(rows) + skipped_history_count + no_new_torrents_count + failed_count
    result = SpiderRunResult(
        csv_path=str(csv_path) if csv_path else None,
        session_id=str(_session_id) if _session_id else None,
        dedup_csv_path=str(dedup_csv_path) if enable_dedup and dedup_csv_path else None,
        stats=SpiderRunStats(
            pages=page_range,
            found=int(total_discovered),
            parsed=int(len(rows)),
            skipped=int(skipped_history_count),
            failed=int(failed_count),
            no_new=int(no_new_torrents_count),
        ),
        mode=actual_mode,
        url=options.url,
        phase=str(phase_mode),
        page_range=page_range,
        started_at=started_at,
        finished_at=utc_now_iso(),
        exit_code=1 if detail_failure else 0,
        failure_reason=detail_failure,
    )

    from_pipeline = options.from_pipeline

    if not dry_run and has_git_credentials(GIT_USERNAME, GIT_PASSWORD):
        logger.info("Committing spider results...")
        flush_log_handlers()
        files_to_commit = [REPORTS_DIR, 'logs/']
        commit_message = f"Auto-commit: Spider results {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        git_commit_and_push(
            files_to_add=files_to_commit,
            commit_message=commit_message,
            from_pipeline=from_pipeline,
            git_username=GIT_USERNAME,
            git_password=GIT_PASSWORD,
            git_repo_url=GIT_REPO_URL,
            git_branch=GIT_BRANCH,
        )
    elif not dry_run:
        logger.info("Skipping git commit - no credentials provided (commit will be handled by workflow)")

    return result


def _run_spider_impl(options: SpiderRunOptions) -> SpiderRunResult:
    """Execute the Spider run using the in-process options boundary."""
    return _run_spider_main_body(options)


def run_spider(options: SpiderRunOptions) -> SpiderRunResult:
    runtime = state.get_active_runtime()
    owns_runtime = runtime is None
    if owns_runtime:
        runtime = SpiderRuntime()
        state.bind_active_runtime(runtime)
    # When SpiderRunService already bound a runtime, owns_runtime is false:
    # run_spider uses it without closing or clearing the external owner.

    result_context = _SpiderResultContext(
        result_json=options.result_json,
        mode="adhoc" if options.url else "daily",
        url=options.url,
        phase=str(options.phase),
        page_range=(
            _page_range(options.start_page, options.end_page, options.parse_all)
            if options.start_page is not None and options.end_page is not None
            else None
        ),
    )
    token = _result_context.set(result_context)
    try:
        result = _run_spider_impl(options)
        if options.result_json and not _cancel_requested(options):
            write_spider_result_atomic(options.result_json, result)
        return result
    except BaseException as exc:
        try:
            if not _cancel_requested(options):
                _write_failure_result_sidecar(exc)
        except Exception:
            logger.debug("Spider result sidecar failure write skipped", exc_info=True)
        try:
            from javdb.spider.runtime import state as _runtime_state
            should_mark_failed = True
            if isinstance(exc, SystemExit):
                code = exc.code if exc.code is not None else 0
                should_mark_failed = code != 0
            if should_mark_failed:
                active_sess = result_context.session_id
                if active_sess is not None:
                    _runtime_state.set_active_runner_session(
                        session_id=str(active_sess),
                        status="failed",
                        failure_reason=str(exc)[:1000] if not isinstance(exc, SystemExit) else f"exit code {exc.code}",
                        flush_immediately=True,
                    )
        except Exception:
            logger.debug("Coordinator failed-status flush skipped", exc_info=True)
        raise
    finally:
        try:
            from javdb.storage.db import (
                set_active_run_identity as _set_active_run_identity,
                set_active_write_mode as _set_active_write_mode,
            )
            _set_active_run_identity(None, None)
            _set_active_write_mode(None)
        except Exception as _e:
            logger.warning(
                "Could not clear db audit run-identity/write-mode on exit: %s",
                _e,
            )
        _result_context.reset(token)
        if owns_runtime:
            try:
                runtime.close()
            finally:
                state.clear_active_runtime(runtime)


def main():
    options = spider_options_from_args(parse_arguments())
    from javdb.infra.config_snapshot_capture import capture_cli_start
    capture_cli_start(vars(options))
    result = run_spider(options)
    if result.exit_code != 0:
        raise SystemExit(result.exit_code)
    return None


def _main():
    """Compatibility wrapper for internal tests and legacy imports."""
    return main()


class SpiderRunService:
    """Application-service wrapper for the spider runtime."""

    def run(self):
        from javdb.spider.runtime import state as runtime_state

        runtime = SpiderRuntime()
        # SpiderRunService owns this runtime; run_spider detects the active
        # binding and leaves close/clear responsibility to this finally block.
        runtime_state.bind_active_runtime(runtime)
        try:
            return main()
        finally:
            try:
                runtime.close()
            finally:
                runtime_state.clear_active_runtime(runtime)


__all__ = ["SpiderRunService", "create_detail_backend", "main", "run_spider"]


if __name__ == "__main__":
    raise SystemExit(SpiderRunService().run())
