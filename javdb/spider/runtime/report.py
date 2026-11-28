"""Summary reporting for spider results."""

import os
import sys
import logging

from javdb.infra.logging import (
    get_logger,
    log_section,
    log_summary_block,
)

import javdb.spider.runtime.state as state
from javdb.spider.fetch.page_scan import POLICY_DERIVED_STOP_REASONS, STOP_FLOOR
from javdb.spider.runtime.config import (
    PROXY_MODE, REPORTS_DIR, PARSED_MOVIES_CSV,
    INCLUDE_DOWNLOADED_IN_REPORT,
)

logger = get_logger(__name__)


def _torrent_type_pairs(rows):
    """Render torrent-type counts as ordered (label, value) pairs.

    Centralised so the per-phase block and the overall block stay in
    sync (and so future torrent types only need to be added once).
    """
    n = len(rows)
    if n == 0:
        return []
    sub = sum(1 for r in rows if r['subtitle'])
    hsub = sum(1 for r in rows if r['hacked_subtitle'])
    hnosub = sum(1 for r in rows if r['hacked_no_subtitle'])
    nosub = sum(1 for r in rows if r['no_subtitle'])
    pct = lambda v: f"{v} ({v / n * 100:.1f}%)"
    return [
        ('subtitle',           pct(sub)),
        ('hacked_subtitle',    pct(hsub)),
        ('hacked_no_subtitle', pct(hnosub)),
        ('no_subtitle',        pct(nosub)),
    ]


def log_phase_summary(phase_name: str, phase_rows: list) -> None:
    """Log torrent-type statistics for a single processing phase."""
    pairs = [('entries', str(len(phase_rows)))]
    pairs.extend(_torrent_type_pairs(phase_rows))
    log_summary_block(
        logger,
        f"{phase_name} SUMMARY",
        pairs,
        emoji='🎬',
    )


def generate_summary_report(
    *, runtime=None, phase_mode, parse_all, start_page, end_page, max_consecutive_empty,
    effective_end_page=None, page_scan_stop_reason=None,
    phase1_rows, phase2_rows, rows,
    use_history_for_loading, ignore_history,
    skipped_history_count, failed_count, no_new_torrents_count,
    csv_path, dry_run, use_history_for_saving,
    use_proxy, any_proxy_banned, any_proxy_banned_phase2,
    exit_on_failure=True,
    dedup_csv_path=None,
) -> None:
    """Log the final summary report, proxy stats, and check exit conditions.

    *effective_end_page* is the last page the ADR-057 dynamic scan actually
    reached; it replaces the configured *end_page* in the reported range so a
    run that extended past its floor does not report the floor.
    """
    reported_end_page = effective_end_page if effective_end_page is not None else end_page
    if phase_mode in ['1', 'all']:
        log_phase_summary("PHASE 1", phase1_rows)
    if phase_mode in ['2', 'all']:
        log_phase_summary("PHASE 2", phase2_rows)

    total_discovered = len(rows) + skipped_history_count + no_new_torrents_count + failed_count

    overall_pairs = []
    if parse_all:
        pages_value = f"{start_page} to last page with results"
    else:
        pages_value = f"{start_page}-{reported_end_page}"
    # A reason the policy derived says nothing under --all, where the rule never
    # ran. One forced by the fetch layer cut the run short regardless, and
    # "to last page with results" would otherwise read as a completed sweep.
    if page_scan_stop_reason and page_scan_stop_reason != STOP_FLOOR:
        if not (parse_all and page_scan_stop_reason in POLICY_DERIVED_STOP_REASONS):
            pages_value = f"{pages_value} ({page_scan_stop_reason})"
    overall_pairs.append(('pages', pages_value))
    overall_pairs.extend([
        ('found',   total_discovered),
        ('parsed',  len(rows)),
        ('skipped', skipped_history_count if (use_history_for_loading and not ignore_history) else 0),
        ('no_new',  no_new_torrents_count),
        ('failed',  failed_count),
    ])
    overall_pairs.extend(_torrent_type_pairs(rows))
    if not dry_run:
        overall_pairs.append(('csv', csv_path))
        if use_history_for_saving:
            overall_pairs.append(('history', os.path.join(REPORTS_DIR, PARSED_MOVIES_CSV)))

    log_summary_block(logger, "OVERALL SUMMARY", overall_pairs, emoji='📊')

    if not dry_run:
        # Machine-readable footer for the GitHub Actions workflow / shell
        # parent.  Kept as plain ``print`` (not logging) so it stays on
        # stdout regardless of the log style and is easy for ``$(...)``
        # capture in shell.  The ``SPIDER_STAT_*`` lines are consumed by
        # the workflow's step-summary writer to populate the run's
        # Markdown summary panel.
        print(f"SPIDER_OUTPUT_CSV={csv_path}")
        if dedup_csv_path:
            print(f"SPIDER_DEDUP_CSV={dedup_csv_path}")
        page_range = (
            f"{start_page}-*" if parse_all else f"{start_page}-{reported_end_page}"
        )
        print(f"SPIDER_STAT_PAGES={page_range}")
        # ADR-057 D9: a shell parent reading these lines must be able to tell a
        # run that may have been truncated from one that finished cleanly. Kept
        # as its own line so SPIDER_STAT_PAGES stays a bare page range.
        if page_scan_stop_reason:
            print(f"SPIDER_STAT_PAGE_SCAN_STOP_REASON={page_scan_stop_reason}")
        print(f"SPIDER_STAT_FOUND={total_discovered}")
        print(f"SPIDER_STAT_PARSED={len(rows)}")
        print(f"SPIDER_STAT_SKIPPED={skipped_history_count}")
        print(f"SPIDER_STAT_FAILED={failed_count}")
        print(f"SPIDER_STAT_NO_NEW={no_new_torrents_count}")

    runtime = runtime or state.get_active_runtime()
    if ignore_history:
        logger.info("History reading was disabled (--ignore-history); results still saved to history")
    parsed_links = (
        runtime.detail.parsed_links
        if runtime is not None
        else state.get_legacy_parsed_links()
    )
    logger.debug("Current parsed links in memory: %d", len(parsed_links))

    proxy_pool = (
        runtime.services.proxy_pool
        if runtime is not None
        else state.get_legacy_proxy_pool()
    )

    if use_proxy and PROXY_MODE in ('pool', 'single') and proxy_pool is not None:
        # ``log_statistics`` itself emits a one-line INFO summary;
        # per-proxy detail rows are at DEBUG so a healthy run prints a
        # single proxy-pool row.  Operators who want forensic detail
        # flip ``LOG_LEVEL=DEBUG`` and get every proxy on its own line.
        proxy_pool.log_statistics(level=logging.INFO)

        ban_summary = proxy_pool.get_ban_summary(include_ip=False)
        if ban_summary and ban_summary.strip() and 'No proxies' not in ban_summary:
            log_section(logger, "PROXY BAN STATUS", emoji='🛡')
            logger.info(ban_summary)

    proxy_ban_html_files = (
        runtime.proxy.proxy_ban_html_files
        if runtime is not None
        else state.get_legacy_proxy_ban_html_files()
    )
    if proxy_ban_html_files:
        log_section(logger, "PROXY BAN HTML FILES", emoji='🛡')
        logger.info("Saved %d proxy ban HTML file(s) for debugging:", len(proxy_ban_html_files))
        for html_file in proxy_ban_html_files:
            logger.info("  - %s", html_file)
        print(f"PROXY_BAN_HTML_FILES={','.join(proxy_ban_html_files)}")

    proxies_were_banned = False
    if phase_mode in ['1', 'all']:
        proxies_were_banned = proxies_were_banned or any_proxy_banned
    if phase_mode in ['2', 'all']:
        proxies_were_banned = proxies_were_banned or any_proxy_banned_phase2

    if proxies_were_banned:
        log_section(logger, "PROXY BAN DETECTED DURING THIS RUN", emoji='⚠', level=logging.WARNING)
        logger.warning(
            "One or more proxies were marked BANNED — IP may be blocked by JavDB; check ban status."
        )
        if len(rows) > 0:
            logger.info(
                "Spider completed successfully with %d results despite proxy ban(s) — "
                "remaining workers finished the job.",
                len(rows),
            )
        else:
            logger.error(
                "Spider produced NO results and proxy ban(s) were detected — all proxies may be blocked."
            )
            if exit_on_failure:
                sys.exit(2)

    if len(rows) == 0 and use_proxy:
        log_section(logger, "WARNING: No entries found while using proxy", emoji='⚠', level=logging.WARNING)
        logger.warning("This might indicate proxy issues or CF bypass service problems.")

        site_challenge_seen = (
            runtime.proxy.site_challenge_seen if runtime is not None else False
        )
        # Entries that failed are not evidence the run produced anything: a
        # healthy index fetch followed by wall-to-wall challenged detail
        # fetches leaves ``failed_count`` positive, which would keep
        # ``total_discovered`` non-zero and wave the run through. Only rows,
        # history skips and no-new-torrent hits count as real work.
        legitimate_discovered = total_discovered - failed_count
        if site_challenge_seen and legitimate_discovered == 0:
            # A site-wide Cloudflare challenge no longer bans the pool, so the
            # ban branch above cannot catch this. Without an explicit failure
            # the run would exit 0 with a header-only CSV and look like a
            # legitimately empty day.
            logger.error(
                "Spider produced ZERO usable entries (%d discovered entries all "
                "failed) and every fetch hit a Cloudflare challenge — the site "
                "walled off all proxies. Failing the run so this is not mistaken "
                "for an empty day.",
                failed_count,
            )
            if exit_on_failure:
                sys.exit(2)
