"""Shared runner helpers for spider detail-page orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json as _json
from threading import Event
from typing import List, Optional, Set, Tuple
from urllib.parse import urljoin

from javdb.infra.logging import get_logger
from javdb.infra.config import cfg, use_db_storage, use_sqlite
from javdb.storage import db as _db
from javdb.storage.db import get_db
from javdb.storage.history_manager import (
    save_parsed_movie_to_history,
    batch_update_last_visited,
)
from javdb.storage.repos.content_filter_repo import ContentFilterRepo
from javdb.storage.repos.history_repo import HistoryRepo
from javdb.storage.repos.metadata_repo import MetadataRepo
from javdb.infra.csv_writer import write_csv
from javdb.integrations.pikpak.ltx_ed2k import queue_ltx_ed2k
from javdb.proxy.coordinator.movie_claim_client import (
    DEFAULT_CLAIM_TTL_MS,
    MovieClaimUnavailable,
    current_shard_date,
)
import javdb.spider.runtime.state as state
from javdb.pipeline.models import ParsedMovie
from javdb.pipeline.planner import build_spider_ingestion_plan
from javdb.pipeline.policies import (
    has_complete_subtitles,
    should_skip_recent_today_release,
    should_skip_recent_yesterday_release,
)
from javdb.spider.services.content_filter import Rule, evaluate
from javdb.spider.services.dead_torrents import drop_dead_magnets
from javdb.spider.services.dedup_query import should_skip_from_rclone
from javdb.spider.services.dedup_store import append_dedup_record
from javdb.spider.services.dedup_types import DedupRecord
from javdb.spider.fetch.backend import FetchBackend
from javdb.spider.fetch.fetch_engine import AllProxiesBannedError, EngineTask
from javdb.spider.runtime.config import BASE_URL, BLACKLIST_ACTOR_NAMES
from javdb.pipeline.events import emit as _emit_event  # ADR-036 Phase 2
from javdb.quality.probe_queue import maybe_capture_runner_ups

logger = get_logger(__name__)


def _capture_runner_ups_for_result(
    result: dict,
    *,
    href: str,
    video_code,
    repo,
    enabled: bool,
    k: int,
    global_cap: int,
    enqueued_at: str,
) -> int:
    """ADR-024 IMP-10: additively enqueue Top-K runner-ups for a parsed result.

    Reads the raw magnet list from ``result['movie_detail']`` (the production
    selection result is untouched). Safe no-op when capture is disabled or the
    detail object is missing/odd. Never raises into the persistence path.
    """
    if not enabled:
        return 0
    detail = result.get("movie_detail")
    getter = getattr(detail, "get_magnets_as_legacy", None)
    if getter is None:
        return 0
    try:
        magnets = getter() or []
        return maybe_capture_runner_ups(
            magnets,
            context={"movie_href": href, "video_code": video_code},
            repo=repo, enabled=True, k=k, global_cap=global_cap,
            enqueued_at=enqueued_at,
        )
    except Exception:  # noqa: BLE001 - shadow capture must never break ingestion
        logger.warning("Runner-up capture failed for %s", href, exc_info=True)
        return 0


def _dedup_record_field(record: object, *names: str) -> str:
    for name in names:
        if isinstance(record, dict) and name in record:
            return str(record.get(name) or "")
        value = getattr(record, name, None)
        if value is not None:
            return str(value)
    return ""


def _dedup_log_variant_label(record: DedupRecord | object) -> str:
    """Return a compact variant label for DEDUP operator logs."""
    sensor = _dedup_record_field(
        record, "existing_sensor", "ExistingSensor",
    ).strip()
    subtitle = _dedup_record_field(
        record, "existing_subtitle", "ExistingSubtitle",
    ).strip()
    if sensor and subtitle:
        return f"{sensor}-{subtitle}"
    return sensor or subtitle or "unknown"


def _load_content_filter_rules() -> list[Rule]:
    # Resolve REPORTS_DB_PATH at call time so pytest's path monkeypatch is
    # honoured (BFR-016).
    with get_db(_db.REPORTS_DB_PATH) as conn:
        return ContentFilterRepo(conn).load_rules()


def _hardcoded_actor_blacklist_rules() -> list[Rule]:
    """Synthetic exclude rules for the hardcoded actor-name blacklist.

    No DB/env var — negative ids keep these out of the ContentFilterRule id
    space so they never collide with operator-authored rules.
    """
    return [
        Rule(id=-(index + 1), dimension='actor', mode='exclude', value=name, enabled=True)
        for index, name in enumerate(sorted(BLACKLIST_ACTOR_NAMES))
    ]


def load_content_filter_rules() -> list[Rule]:
    """Load content filter rules for public callers.

    Always includes the hardcoded actor-name blacklist on top of whatever
    DB-backed rules load (or an empty list if the DB is unavailable), so the
    blacklist applies even when content-filter storage fails.
    """
    try:
        rules = _load_content_filter_rules()
    except Exception:
        logger.info(
            "Content filter rules unavailable; continuing without filtering",
            exc_info=True,
        )
        rules = []
    return rules + _hardcoded_actor_blacklist_rules()


def _resolve_runtime(runtime=None):
    return runtime or state.get_active_runtime()


def _detail_state(runtime=None):
    runtime = _resolve_runtime(runtime)
    if runtime is not None:
        return runtime.detail
    return state.get_legacy_detail_context()


def _movie_claim_client(runtime=None):
    runtime = _resolve_runtime(runtime)
    if runtime is None:
        return state.get_legacy_movie_claim_client()
    return runtime.movie_claim.client_public


def _work_distributor_client(runtime=None):
    runtime = _resolve_runtime(runtime)
    if runtime is None:
        return state.get_legacy_work_distributor_client()
    return runtime.services.work_distributor_client


def _holder_id(runtime=None) -> str:
    runtime = _resolve_runtime(runtime)
    if runtime is not None:
        return runtime.runner_registry.holder_id
    return state.get_legacy_runtime_holder_id()


def _claim_detail_candidates(
    candidates: List["DetailEntryCandidate"],
    *,
    runtime=None,
    session_id: Optional[str] = None,
) -> Tuple[List["DetailEntryCandidate"], int, int, Optional[str], Set[str]]:
    """Acquire MovieClaim leases for *candidates* before submitting fetches.

    P1-B integration point: when the runtime movie-claim client is
    configured, every candidate is run through ``claim_movie`` so peer
    runners observe one of the three exhaustive outcomes from
    :class:`ClaimResult`:

    1. ``acquired=True`` → keep the candidate; it will be fetched by this
       runner and ``complete``/``release`` will be called from the result
       loop.  The href is added to ``leased_hrefs`` so the result loop
       knows to issue the symmetric ``complete``/``release``.
    2. ``acquired=False, already_completed=True`` → another runner has
       already finished the href in this shard.  Drop locally, count as
       skipped (so the phase report stays accurate) and add to
       the runtime parsed-links set to short-circuit subsequent same-run
       calls.
    3. ``acquired=False, already_completed=False`` → another runner is
       *currently* working on it.  Drop locally and skip (the back-off is
       implicit: if the peer runner fails / releases, this runner will
       see the href again on the next ingestion pass).

    On any :class:`MovieClaimUnavailable`, on a missing client, or on any
    unexpected exception, the candidate is **kept but NOT added to
    ``leased_hrefs``** — fail-open keeps the spider's pre-P1-B behaviour
    (worst case: two runners independently fetch the same detail page,
    exactly as today) and prevents spurious ``complete``/``release``
    calls for hrefs we never actually leased.

    Returns:
        ``(kept, skipped_already_completed, skipped_contention,
        shard_date, leased_hrefs)`` where ``shard_date`` is the per-day
        key the claims were registered under (or ``None`` when no
        client was active), and ``leased_hrefs`` is the subset of kept
        hrefs that returned ``acquired=True``.  The same ``shard_date``
        MUST be passed back to ``complete``/``release`` for symmetric ops.
    """
    runtime = _resolve_runtime(runtime)
    detail_ctx = _detail_state(runtime)
    client = _movie_claim_client(runtime)
    if client is None or not candidates:
        return list(candidates), 0, 0, None, set()

    shard_date = current_shard_date()
    holder = _holder_id(runtime)
    # Phase-1 — thread the active ReportSessions.Id through every claim
    # call so the DO can scope ``staged_complete`` skips to the same
    # session.  Falls back to an empty string when the session context
    # is not yet set (e.g. legacy callers, dry-runs, or test harnesses);
    # the Worker treats that as "legacy claim with no session affinity".
    session_id_str = str(session_id) if session_id is not None else ""
    kept: List["DetailEntryCandidate"] = []
    leased: Set[str] = set()
    skipped_completed = 0
    skipped_contention = 0
    for candidate in candidates:
        try:
            result = client.claim(
                candidate.href,
                holder,
                ttl_ms=DEFAULT_CLAIM_TTL_MS,
                date=shard_date,
                session_id=session_id_str or None,
            )
        except MovieClaimUnavailable:
            # Fail-open: surface as an INFO so ops can correlate, but
            # never block the candidate.  Do NOT add to ``leased`` —
            # we have no DO lease to release/complete later.
            logger.info(
                "MovieClaim unavailable for %s — falling back to local dedup",
                candidate.href,
            )
            kept.append(candidate)
            continue
        except Exception:  # noqa: BLE001 — claim is never allowed to break the run
            logger.warning(
                "Unexpected MovieClaim error for %s — keeping candidate",
                candidate.href, exc_info=True,
            )
            kept.append(candidate)
            continue

        if result.acquired:
            kept.append(candidate)
            leased.add(candidate.href)
            continue
        if result.already_completed:
            logger.info(
                "[%s] Skipping %s — already completed by peer runner in shard %s",
                candidate.entry_index, candidate.entry.get("video_code") or candidate.href,
                shard_date,
            )
            skipped_completed += 1
            detail_ctx.parsed_links.add(candidate.href)
            continue
        # acquired=False, already_completed=False → live contention
        logger.info(
            "[%s] Skipping %s — currently held by %s in shard %s",
            candidate.entry_index,
            candidate.entry.get("video_code") or candidate.href,
            result.current_holder_id or "<unknown>",
            shard_date,
        )
        skipped_contention += 1

    return kept, skipped_completed, skipped_contention, shard_date, leased


def _release_movie_claim(
    href: str,
    shard_date: Optional[str],
    *,
    runtime=None,
) -> None:
    """Best-effort release of a MovieClaim lease.  Never raises."""
    client = _movie_claim_client(runtime)
    if client is None or shard_date is None or not href:
        return
    try:
        client.release(href, _holder_id(runtime), date=shard_date)
    except MovieClaimUnavailable:
        logger.debug("MovieClaim release unavailable for %s — ignoring", href)
    except Exception:  # noqa: BLE001
        logger.warning("Unexpected MovieClaim release error for %s", href, exc_info=True)


def _stage_complete_movie_claim(
    href: str,
    shard_date: Optional[str],
    session_id: str,
    *,
    runtime=None,
) -> bool:
    """Best-effort Phase-1 stage of a successful detail fetch.

    Replaces the legacy ``complete_movie`` call: writes into the DO's
    ``staged_complete{}`` map keyed by the active ``ReportSessions.Id``
    (``session_id``).  The downstream session-end CLI then either
    promotes the stage to committed
    (:meth:`MovieClaimClient.commit_completed_movies` from
    ``apps.cli.db.commit_session``) or drops it
    (:meth:`MovieClaimClient.rollback_staged_movies` from
    ``apps.cli.db.rollback``).

    Returns ``True`` only when the coordinator explicitly confirmed the
    stage (``StageCompleteResult.staged=True``); ``False`` on any error
    path **or** when the Worker returned ``staged=False`` — that latter
    case happens when the active claim has already been re-leased by
    another runner (stale-holder mismatch).  In every ``False`` branch
    the lease is still attributed to this runner on the Worker side, so
    the caller MUST follow up with :func:`_release_movie_claim` before
    dropping the href from ``held_claims``; otherwise peer runners stay
    blocked until the default 30-minute TTL expires.

    When *session_id* is empty (no active session context), the call
    falls back to legacy ``complete_movie`` semantics so the spider
    keeps working in code paths where the session id is not propagated
    (notably dry-runs, test harnesses, and one-off CLIs).  The legacy
    path commits the href immediately; rollback safety only applies in
    the new staged path.
    """
    client = _movie_claim_client(runtime)
    if client is None or shard_date is None or not href:
        return False
    if not session_id:
        # Legacy fallback so non-session-aware callers (dry-run, tests,
        # CLIs that bypass run_service) keep working unchanged.  The
        # downside is no rollback safety — those paths typically don't
        # need it.
        try:
            result = client.complete(
                href, _holder_id(runtime), date=shard_date,
            )
        except MovieClaimUnavailable:
            logger.debug(
                "MovieClaim complete unavailable for %s — falling back to release",
                href,
            )
            return False
        except Exception:  # noqa: BLE001
            logger.warning(
                "Unexpected MovieClaim complete error for %s — falling back to release",
                href, exc_info=True,
            )
            return False
        return bool(getattr(result, "completed", False))

    try:
        result = client.stage_complete(
            href,
            _holder_id(runtime),
            session_id,
            date=shard_date,
        )
    except MovieClaimUnavailable:
        logger.debug(
            "MovieClaim stage_complete unavailable for %s — falling back to release",
            href,
        )
        return False
    except Exception:  # noqa: BLE001
        logger.warning(
            "Unexpected MovieClaim stage_complete error for %s — falling back to release",
            href, exc_info=True,
        )
        return False
    return bool(getattr(result, "staged", False))


def _classify_fetch_error_kind(error: Optional[str]) -> str:
    """Map a fetch-engine error string to a coarse cooldown taxonomy.

    The Worker's cooldown ladder is purely a function of ``fail_count`` —
    ``error_kind`` is diagnostic (surfaced in ``StatusResult`` and op
    logs) so we only need a short, stable string.  Keeping this list
    short avoids unbounded cardinality in DO storage and gives ops a
    handful of buckets they can grep in logs.
    """
    if not error:
        return "unknown"
    e = error.lower()
    if "timeout" in e or "timed out" in e:
        return "timeout"
    if "login" in e or "auth" in e:
        return "login_required"
    if "cf" in e or "cloudflare" in e or "challenge" in e:
        return "cf_bypass"
    if "proxy" in e:
        return "proxy_error"
    if "404" in e or "not found" in e:
        return "not_found"
    return "fetch_error"


def _report_movie_claim_failure(
    href: str,
    shard_date: Optional[str],
    *,
    error_kind: str = "",
    runtime=None,
) -> bool:
    """Best-effort P2-A failure report for a MovieClaim lease.

    On success the DO bumps ``fail_count`` and releases the active claim
    (so peer runners see the slot as free without an extra
    :func:`_release_movie_claim` call).  On any error path — client not
    configured, DO unavailable, malformed response, etc. — we still want
    the lease to be released; the caller arranges that by calling
    :func:`_release_movie_claim` as the fallback in those branches.

    Returns ``True`` when ``report_failure`` succeeded (and therefore
    the DO already released the lease); ``False`` when the caller
    should fall back to a plain ``release`` call.  Never raises.
    """
    client = _movie_claim_client(runtime)
    if client is None or shard_date is None or not href:
        return False
    try:
        client.report_failure(
            href,
            _holder_id(runtime),
            error_kind=error_kind or "",
            date=shard_date,
        )
        return True
    except MovieClaimUnavailable:
        logger.debug(
            "MovieClaim report_failure unavailable for %s — falling back to release",
            href,
        )
        return False
    except Exception:  # noqa: BLE001
        logger.warning(
            "Unexpected MovieClaim report_failure error for %s — falling back to release",
            href, exc_info=True,
        )
        return False


@dataclass(frozen=True)
class DetailEntryCandidate:
    """A detail-page entry that passed pre-fetch filtering."""

    entry: dict
    href: str
    page_num: int
    entry_index: str


@dataclass
class DetailPersistOutcome:
    """Result of persisting one parsed detail page."""

    status: str
    skipped_history: int = 0
    no_new_torrents: int = 0
    row: Optional[dict] = None
    visited_href: Optional[str] = None
    actor_update: Optional[Tuple[str, str, str, str, str]] = None


def process_detail_entries(
    *,
    runtime=None,
    backend: FetchBackend,
    entries: List[dict],
    phase: int,
    history_data: dict,
    history_file: str,
    csv_path: str,
    fieldnames: list,
    dry_run: bool,
    use_history_for_saving: bool,
    is_adhoc_mode: bool,
    rclone_inventory: Optional[dict] = None,
    rclone_filter: bool = True,
    enable_dedup: bool = False,
    dedup_csv_path: str = '',
    enable_redownload: bool = False,
    redownload_threshold: float = 0.30,
    include_recent_release_filters: bool = False,
    log_duplicate_skips: bool = False,
    cancel_event: Event | None = None,
    content_filter_rules: Optional[list[Rule]] = None,
    session_id: Optional[str] = None,
    dead_torrents: Optional[dict] = None,
) -> dict:
    """Run the shared detail pipeline against a concrete fetch backend.

    *session_id* is the explicit run session (ADR-046 D2 — never ambient). It
    is threaded into the MovieClaim affinity, the ``stage_complete`` calls, and
    the history write path. ``None`` keeps the legacy no-session-affinity
    behaviour (dry-runs, tests).
    """
    runtime = _resolve_runtime(runtime)
    holder_id = _holder_id(runtime)

    # ADR-024 IMP-10: runner-up capture config. Only parse the int knobs when the
    # feature is ON, and fail safe (disable capture) on a bad value — a malformed
    # QUALITY_PROBE_* setting must never crash the core ingestion run.
    _capture_enabled = bool(cfg("TORRENT_QUALITY_EVIDENCE_ENABLED", False))
    _capture_topk = 2
    _capture_cap = 50
    if _capture_enabled:
        try:
            _capture_topk = int(cfg("QUALITY_PROBE_TOPK", 2) or 2)
            _capture_cap = int(cfg("QUALITY_PROBE_GLOBAL_CAP", 50) or 50)
        except (TypeError, ValueError):
            logger.warning(
                "Invalid QUALITY_PROBE_TOPK / QUALITY_PROBE_GLOBAL_CAP; "
                "disabling runner-up capture for this run"
            )
            _capture_enabled = False

    _queue_ltx_ed2k = bool(cfg("LTX_ED2K_ENABLED", False)) and not dry_run and use_db_storage()

    total_entries = len(entries)
    if cancel_event is not None and cancel_event.is_set():
        logger.info("Phase %d detail processing cancelled before dispatch", phase)
        raise SystemExit(124)

    prepared_entries, skipped_history = prepare_detail_entries(
        entries,
        runtime=runtime,
        history_data=history_data,
        is_adhoc_mode=is_adhoc_mode,
        rclone_inventory=rclone_inventory,
        rclone_filter=rclone_filter,
        enable_dedup=enable_dedup,
        enable_redownload=enable_redownload,
        include_recent_release_filters=include_recent_release_filters,
        log_duplicate_skips=log_duplicate_skips,
    )
    if content_filter_rules is None:
        content_filter_rules = load_content_filter_rules()
    actor_age_resolver = None
    has_enabled_age_rule = any(
        getattr(r, 'enabled', False) and getattr(r, 'dimension', '') == 'age'
        for r in (content_filter_rules or [])
    )
    if has_enabled_age_rule:
        try:
            from javdb.spider.services.actor_age import build_default_resolver
            actor_age_resolver = build_default_resolver()
        except Exception:
            logger.info(
                "Actor-age resolver unavailable; age rules will be skipped",
                exc_info=True,
            )
            actor_age_resolver = None

    # P1-B: filter through the cross-runner MovieClaim mutex.  Returns the
    # candidates this runner won the lease on; peer-completed and
    # peer-contended hrefs are dropped.  Pinned ``shard_date`` MUST be
    # carried into ``stage_complete``/``release`` to avoid re-fragmenting
    # across midnight (see :func:`movie_claim_client.current_shard_date`).
    (
        prepared_entries,
        skipped_completed,
        skipped_contention,
        shard_date,
        leased_hrefs,
    ) = _claim_detail_candidates(
        prepared_entries, runtime=runtime, session_id=session_id,
    )
    # Phase-1 — the explicit ReportSessions.Id (ADR-046 D2) is carried into
    # every ``stage_complete`` call below so they share the same session
    # affinity.  Empty string when no DB session is active (dry-runs,
    # tests, etc.); ``_stage_complete_movie_claim`` falls back to legacy
    # ``complete_movie`` semantics in that case.
    _session_id_str = str(session_id) if session_id is not None else ""
    # ADR-036 Phase 2: emit MovieSelected for each candidate entering detail fetch.
    # Best-effort — never raises; dry-run and no-session paths return None silently.
    for _candidate in prepared_entries:
        _emit_event(
            "MovieSelected",
            session_id=_session_id_str,
            entity_type="movie",
            entity_id=getattr(_candidate, "href", None),
            payload=_json.dumps({
                "video_code": (getattr(_candidate, "entry", None) or {}).get("video_code"),
                "phase": phase,
                "page_num": getattr(_candidate, "page_num", None),
            }),
        )
    skipped_history += skipped_completed
    if skipped_contention:
        logger.info(
            f"Phase {phase}: {skipped_contention} detail tasks deferred "
            "(currently held by other runners)"
        )
    # Track which hrefs still hold an active lease so we can release them
    # on early exit / unexpected shutdown.  Only hrefs that actually
    # returned ``acquired=True`` enter this set — fail-open candidates
    # (claim raised Unavailable) are NOT included since we never received
    # a lease to release.
    held_claims: Set[str] = set(leased_hrefs)

    # W6.C (W5.2) — opt-in WorkDistributor producer + pull-based consumer.
    # When the queue is enabled, this runner:
    #   1. Enqueues its filtered survivor hrefs (idempotent on key).
    #   2. Pulls from the shared queue, leases each pulled item to
    #      itself, and submits tasks for items it has local metadata
    #      for (skips peer-enqueued hrefs we didn't scan).
    # Tasks dispatched via the queue path are tracked in
    # ``queue_held_hrefs`` so the results loop below can fire
    # ``complete``/``release`` per-task — symmetric with the existing
    # MovieClaim ack flow. MovieClaim continues running as
    # defence-in-depth per the W5.2 plan.
    #
    # When the queue is disabled (default), the existing local-loop
    # dispatch path runs unchanged — zero behavioural drift.
    work_client = _work_distributor_client(runtime)
    queue_held_hrefs: Set[str] = set()
    # Gate the entire producer + consumer path on `prepared_entries`:
    # an empty survivor list means there's nothing to enqueue AND we
    # don't have local metadata for anything peers might have queued.
    # Skipping cleanly avoids a network round-trip in the no-op case.
    if work_client is not None and not prepared_entries:
        work_client = None
    if work_client is not None:
        try:
            keys = [c.href for c in prepared_entries if c.href]
            enqueue_result = work_client.enqueue(keys)
            logger.info(
                "Phase %d: W5.2 enqueued %d hrefs to WorkDistributor "
                "(queue_size=%d, %d duplicates ignored)",
                phase, len(enqueue_result.enqueued),
                enqueue_result.queue_size, len(enqueue_result.duplicates),
            )
        except Exception:  # noqa: BLE001 — queue is best-effort
            logger.warning(
                "Phase %d: WorkDistributor enqueue failed; falling back to local dispatch",
                phase, exc_info=True,
            )
            work_client = None  # disable consumer side for this phase

    if work_client is not None:
        # Consumer path: pull from queue and dispatch only the items
        # this runner is allowed to process (each item carries a
        # visibility lease tied to the runtime holder id).
        prepared_by_href = {c.href: c for c in prepared_entries}
        pull_batch_size = max(10, min(50, len(prepared_entries) or 10))
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    logger.info("Phase %d detail queue pull cancelled", phase)
                    raise SystemExit(124)

                pull = work_client.pull(
                    holder_id,
                    max_items=pull_batch_size,
                    visibility_timeout_ms=30 * 60 * 1000,
                )
                if not pull.items:
                    break
                for item in pull.items:
                    candidate = prepared_by_href.get(item.key)
                    if candidate is None:
                        # Peer-enqueued href we don't have local metadata
                        # for — release back so a peer with the entry
                        # picks it up. Worker dedup makes this rare.
                        try:
                            work_client.release(holder_id, [item.key])
                        except Exception:  # noqa: BLE001
                            pass
                        continue
                    queue_held_hrefs.add(item.key)
                    detail_url = urljoin(BASE_URL, candidate.href)
                    backend.submit_task(
                        EngineTask(
                            url=detail_url,
                            entry_index=candidate.entry_index,
                            meta={
                                'entry': candidate.entry,
                                'phase': phase,
                                'video_code': candidate.entry.get('video_code', ''),
                            },
                        )
                    )
        except Exception:  # noqa: BLE001 — pull failure is fail-open
            logger.warning(
                "Phase %d: WorkDistributor pull failed; "
                "remaining %d candidates will run via local dispatch",
                phase, len(prepared_entries) - len(queue_held_hrefs),
                exc_info=True,
            )
            # Fall through to the local-dispatch loop below for any
            # candidates not yet submitted via the queue.

    # Local-dispatch path (default; also the fallback after a queue
    # outage). Skips candidates already dispatched via the queue.
    for candidate in prepared_entries:
        if cancel_event is not None and cancel_event.is_set():
            logger.info("Phase %d detail dispatch cancelled", phase)
            raise SystemExit(124)

        if candidate.href in queue_held_hrefs:
            continue
        detail_url = urljoin(BASE_URL, candidate.href)
        logger.debug(
            f"[{candidate.entry_index}] [Page {candidate.page_num}] "
            f"Queued {candidate.entry.get('video_code') or candidate.href}"
        )
        backend.submit_task(
            EngineTask(
                url=detail_url,
                entry_index=candidate.entry_index,
                meta={
                    'entry': candidate.entry,
                    'phase': phase,
                    'video_code': candidate.entry.get('video_code', ''),
                },
            )
        )

    runtime_state = backend.runtime_state()
    if not prepared_entries:
        logger.info(f"Phase {phase}: No detail tasks to process (all filtered)")
        return {
            'rows': [],
            'skipped_history': skipped_history,
            'failed': 0,
            'failed_movies': [],
            'no_new_torrents': 0,
            'details_parsed': 0,
            'details_with_magnets': 0,
            'details_filter_data_missing': 0,
            'use_proxy': runtime_state.use_proxy,
            'use_cf_bypass': runtime_state.use_cf_bypass,
        }

    phase_rows: list = []
    visited_hrefs: dict = {}  # href -> video_code, so visit-only stages carry it
    actor_updates: List[tuple] = []
    failed = 0
    failed_movies: list = []
    no_new_torrents = 0
    # Parser health: a run where every parsed detail page yields zero magnet
    # rows means the page markup changed (BFR-051), not that nothing is new.
    details_parsed = 0
    details_with_magnets = 0
    # Pages where a content-filter rule could not read its data (BFR-052 #6).
    details_filter_data_missing = 0
    content_filtered = 0
    previous_runtime_state = runtime_state

    # ADR-024 IMP-10: open ONE probe repo for the run (gated; no-op when disabled).
    # ExitStack lets us conditionally enter the get_db context manager without
    # restructuring the existing try/finally below.
    import contextlib
    from javdb.storage.repos.torrent_probe_repo import TorrentProbeRepo
    _probe_repo = None
    _probe_enqueued_at = datetime.now(timezone.utc).isoformat()
    _captured_total = 0  # run-wide running count, enforces _capture_cap across all movies
    _probe_stack = contextlib.ExitStack()
    if _capture_enabled:
        try:
            _probe_conn = _probe_stack.enter_context(get_db(_db.REPORTS_DB_PATH))
            _probe_repo = TorrentProbeRepo(_probe_conn)
        except Exception:  # noqa: BLE001 — capture setup must never break ingestion
            logger.warning("Runner-up probe repo setup failed; capture disabled for this run", exc_info=True)
            _capture_enabled = False
            _probe_stack.close()

    try:
        try:
            backend.start()
        except AllProxiesBannedError as exc:
            # Return a clean failed phase instead of a traceback so the caller still
            # writes the CSV, saves stats and fails the run with a named reason.
            logger.error("Phase %d: %s; none of its %d detail tasks ran", phase, exc, len(prepared_entries))
            return {
                'rows': [],
                'skipped_history': skipped_history,
                'failed': len(prepared_entries),
                'failed_movies': [
                    {
                        'video_code': c.entry.get('video_code', '?'),
                        'url': urljoin(BASE_URL, c.href),
                        'phase': phase,
                    }
                    for c in prepared_entries
                ],
                'no_new_torrents': 0,
                'details_parsed': 0,
                'details_with_magnets': 0,
                'details_filter_data_missing': 0,
                'use_proxy': runtime_state.use_proxy,
                'use_cf_bypass': runtime_state.use_cf_bypass,
                'all_proxies_banned': True,
            }
        backend.mark_done()

        logger.info(
            f"Phase {phase}: Started {backend.worker_count} workers for "
            f"{len(prepared_entries)} detail tasks ({skipped_history} skipped by history)"
        )

        for result in backend.results():
            if cancel_event is not None and cancel_event.is_set():
                logger.info("Phase %d detail result collection cancelled", phase)
                raise SystemExit(124)

            entry = result.task.meta['entry']
            href = entry['href']
            page_num = entry['page']
            idx_str = result.task.entry_index

            worker_tag = f"[{result.worker_name}] " if result.worker_name else ""

            if not result.success:
                detail_url = urljoin(BASE_URL, href)
                logger.error(
                    f"[{idx_str}] {worker_tag}[Page {page_num}] Failed: "
                    f"{entry.get('video_code', '?')} ({detail_url})"
                )
                failed += 1
                failed_movies.append(
                    {
                        'video_code': entry.get('video_code', '?'),
                        'url': detail_url,
                        'phase': phase,
                    }
                )
                # P2-A: report the failure so the DO bumps fail_count and
                # computes the next cooldown_until (peer runners are then
                # blocked from retrying the same href until the cooldown
                # expires).  ``report_failure`` also releases the active
                # claim on the Worker side, so we do NOT need a paired
                # ``release`` call when it succeeds.  On Unavailable or
                # legacy Workers, fall back to a plain release so the
                # slot still frees up promptly (P1-B parity).
                if href in held_claims:
                    error_kind = _classify_fetch_error_kind(result.error)
                    if not _report_movie_claim_failure(
                        href, shard_date, error_kind=error_kind, runtime=runtime,
                    ):
                        _release_movie_claim(href, shard_date, runtime=runtime)
                    held_claims.discard(href)
                # W5.2 — failed task → release queue lease so a peer
                # (or this runner on retry) can re-pull. We deliberately
                # do NOT call complete on failure: the queue dedup
                # treats released items as still-pending.
                if href in queue_held_hrefs and work_client is not None:
                    try:
                        work_client.release(holder_id, [href])
                    except Exception:  # noqa: BLE001 — fail-open
                        logger.debug(
                            "WorkDistributor release(%s) failed", href,
                            exc_info=True,
                        )
                    queue_held_hrefs.discard(href)
                current_runtime_state = backend.runtime_state()
                result.acknowledge(
                    'failed',
                    runtime_state_changed=(
                        current_runtime_state != previous_runtime_state
                    ),
                )
                previous_runtime_state = current_runtime_state
                continue

            cf_tag = " +CF" if result.used_cf else ""
            logger.info(f"[{idx_str}] {worker_tag}Parsed {entry.get('video_code', '')}{cf_tag}")

            data = result.data or {}
            movie_detail = data.get('movie_detail')
            # Counted before the content filter: a filtered page is still a
            # parsed page for the parser-health guards (BFR-052 #6).
            details_parsed += 1
            if getattr(movie_detail, 'magnets', None) or any((data.get('magnet_links') or {}).values()):
                details_with_magnets += 1
            if content_filter_rules and movie_detail is not None:
                actor_ages = None
                if actor_age_resolver is not None:
                    try:
                        actor_ages = actor_age_resolver.ages_for(movie_detail)
                    except Exception:
                        logger.debug(
                            "actor-age resolution failed for %s",
                            entry.get('video_code', '?'), exc_info=True,
                        )
                        actor_ages = None
                decision = evaluate(movie_detail, content_filter_rules, actor_ages)
                if decision.missing_data:
                    details_filter_data_missing += 1
                if not decision.keep:
                    content_filtered += 1
                    logger.info(
                        "[%s] %s filtered by content rules: %s",
                        idx_str,
                        entry.get('video_code', '?'),
                        '; '.join(decision.reasons) or 'no reasons',
                    )
                    if href in held_claims:
                        _release_movie_claim(href, shard_date, runtime=runtime)
                        held_claims.discard(href)
                    if href in queue_held_hrefs and work_client is not None:
                        try:
                            work_client.complete(holder_id, [href])
                        except Exception:  # noqa: BLE001 — fail-open
                            logger.debug(
                                "WorkDistributor complete(%s) failed", href,
                                exc_info=True,
                            )
                        queue_held_hrefs.discard(href)
                    current_runtime_state = backend.runtime_state()
                    result.acknowledge(
                        'content_filtered',
                        runtime_state_changed=(
                            current_runtime_state != previous_runtime_state
                        ),
                    )
                    previous_runtime_state = current_runtime_state
                    continue

            magnet_links = drop_dead_magnets(
                data['magnet_links'], movie_detail, dead_torrents, idx_str,
            )
            outcome = persist_parsed_detail_result(
                entry=entry,
                phase=phase,
                entry_index=idx_str,
                worker_name=result.worker_name,
                history_data=history_data,
                history_file=history_file,
                csv_path=csv_path,
                fieldnames=fieldnames,
                dry_run=dry_run,
                use_history_for_saving=use_history_for_saving,
                is_adhoc_mode=is_adhoc_mode,
                rclone_inventory=rclone_inventory,
                enable_dedup=enable_dedup,
                dedup_csv_path=dedup_csv_path,
                enable_redownload=enable_redownload,
                redownload_threshold=redownload_threshold,
                actor_info=data['actor_info'],
                actor_gender=data['actor_gender'],
                actor_link=data['actor_link'],
                supporting_actors=data['supporting'],
                magnet_links=magnet_links,
                movie_detail=movie_detail,
                session_id=session_id,
                rclone_filter=rclone_filter,
            )
            skipped_history += outcome.skipped_history
            no_new_torrents += outcome.no_new_torrents

            if outcome.visited_href:
                visited_hrefs[outcome.visited_href] = entry.get('video_code') or ''
            if outcome.actor_update:
                actor_updates.append(outcome.actor_update)
            if outcome.row is not None:
                phase_rows.append(outcome.row)

            # ADR-066: independent of the magnet outcome above; never raises.
            if _queue_ltx_ed2k and movie_detail is not None:
                queue_ltx_ed2k(movie_detail, entry.get('video_code') or '', session_id)

            # ADR-024 IMP-10: additive runner-up capture (gated; never raises into ingestion path).
            # global_cap is a RUN-WIDE budget: pass the remaining headroom each movie
            # and accumulate, so the cap bounds the whole run rather than per-movie.
            if _capture_enabled and _probe_repo is not None and _captured_total < _capture_cap:
                _captured_total += _capture_runner_ups_for_result(
                    data, href=href,
                    video_code=entry.get('video_code', ''),
                    repo=_probe_repo, enabled=True,
                    k=_capture_topk, global_cap=_capture_cap - _captured_total,
                    enqueued_at=_probe_enqueued_at,
                )

            # Phase-1 success path — stage the claim instead of jumping
            # straight to ``completed_committed``.  Subsequent claim
            # attempts inside the SAME session_id observe
            # ``already_completed=true`` (idempotent skip), while peer
            # sessions are not blocked — that's the whole point of the
            # rollback-safety split.  Only fires if we actually leased
            # this href (``claim`` returned ``acquired=True``); fail-
            # open candidates skip this.  Idempotent on the Worker side.
            #
            # Bug fix carried over from P1-B: when stage_complete fails
            # (timeout / Unavailable / unexpected error) OR the Worker
            # returns ``staged=false`` (stale-holder), the lease is
            # still attributed to this runner on the Worker side.
            # Discarding the href from ``held_claims`` without releasing
            # would skip the ``finally:`` cleanup below and force peers
            # to wait for the 30-minute TTL.  Fall back to an explicit
            # ``release`` so the slot frees up promptly.
            if href in held_claims:
                if not _stage_complete_movie_claim(
                    href, shard_date, _session_id_str, runtime=runtime,
                ):
                    _release_movie_claim(href, shard_date, runtime=runtime)
                held_claims.discard(href)

            # W5.2 — successful task → mark the queue item complete so
            # the Worker removes it from the visible pool. Fail-open: a
            # complete failure leaves the lease in place; the visibility
            # timeout (30 min, set at pull time) is the safety net.
            if href in queue_held_hrefs and work_client is not None:
                try:
                    work_client.complete(holder_id, [href])
                except Exception:  # noqa: BLE001 — fail-open
                    logger.debug(
                        "WorkDistributor complete(%s) failed", href,
                        exc_info=True,
                    )
                queue_held_hrefs.discard(href)

            current_runtime_state = backend.runtime_state()
            result.acknowledge(
                outcome.status,
                runtime_state_changed=(
                    current_runtime_state != previous_runtime_state
                ),
            )
            previous_runtime_state = current_runtime_state
    finally:
        # P1-B: any claims still held at this point belong to tasks that
        # never returned a result (e.g. early shutdown, unhandled
        # exception, or backend-level failure).  Release them so peer
        # runners do not have to wait for the TTL — the Worker's GC
        # alarm will eventually mop up either way, but a prompt release
        # tightens the recovery window from minutes to milliseconds.
        for stuck_href in list(held_claims):
            _release_movie_claim(stuck_href, shard_date, runtime=runtime)
        held_claims.clear()
        # W5.2 — same recovery for queue leases. Releasing all at once
        # in a single API call keeps shutdown latency bounded.
        if queue_held_hrefs and work_client is not None:
            try:
                work_client.release(
                    holder_id, list(queue_held_hrefs),
                )
            except Exception:  # noqa: BLE001 — fail-open on shutdown
                logger.debug(
                    "WorkDistributor bulk release on shutdown failed",
                    exc_info=True,
                )
            queue_held_hrefs.clear()
        # ADR-024 IMP-10: close the probe DB connection (no-op when disabled).
        _probe_stack.close()
        backend.shutdown()

    finalize_detail_phase(
        use_history_for_saving=use_history_for_saving,
        dry_run=dry_run,
        history_file=history_file,
        visited_hrefs=visited_hrefs,
        actor_updates=actor_updates,
        session_id=_session_id_str or None,
    )

    logger.info(
        f"Phase {phase} completed: {total_entries} movies discovered, "
        f"{len(phase_rows)} processed, {skipped_history} skipped (history), "
        f"{no_new_torrents} no new torrents, {failed} failed, "
        f"{content_filtered} content-filtered"
    )
    runtime_state = backend.runtime_state()
    return {
        'rows': phase_rows,
        'skipped_history': skipped_history,
        'failed': failed,
        'failed_movies': failed_movies,
        'no_new_torrents': no_new_torrents,
        'details_parsed': details_parsed,
        'details_with_magnets': details_with_magnets,
        'details_filter_data_missing': details_filter_data_missing,
        'use_proxy': runtime_state.use_proxy,
        'use_cf_bypass': runtime_state.use_cf_bypass,
    }


def prepare_detail_entries(
    entries: List[dict],
    *,
    runtime=None,
    history_data: dict,
    is_adhoc_mode: bool,
    rclone_inventory: Optional[dict] = None,
    rclone_filter: bool = True,
    enable_dedup: bool = False,
    enable_redownload: bool = False,
    include_recent_release_filters: bool = False,
    log_duplicate_skips: bool = False,
) -> tuple[List[DetailEntryCandidate], int]:
    """Filter raw entries into detail-page candidates for fetching."""
    runtime = _resolve_runtime(runtime)
    detail_ctx = _detail_state(runtime)

    total_entries = len(entries)
    prepared: List[DetailEntryCandidate] = []
    local_parsed_links: set[str] = set()
    skipped_history = 0

    for i, entry in enumerate(entries, 1):
        href = entry['href']
        page_num = entry['page']

        if href in detail_ctx.parsed_links or href in local_parsed_links:
            if log_duplicate_skips:
                logger.info(
                    f"[{i}/{total_entries}] [Page {page_num}] "
                    "Skipping duplicate entry in current run"
                )
            continue

        local_parsed_links.add(href)

        if has_complete_subtitles(href, history_data):
            skip_complete = True
            if enable_redownload and not is_adhoc_mode:
                is_today = entry.get('is_today_release', False)
                is_yesterday = entry.get('is_yesterday_release', False)
                if not (
                    should_skip_recent_today_release(href, history_data, is_today)
                    or should_skip_recent_yesterday_release(
                        href,
                        history_data,
                        is_yesterday,
                    )
                ):
                    skip_complete = False
                    logger.debug(
                        f"[{i}/{total_entries}] [Page {page_num}] "
                        f"{entry['video_code']} has complete subtitles but "
                        "re-download check enabled"
                    )
            if skip_complete:
                logger.info(
                    f"[{i}/{total_entries}] [Page {page_num}] "
                    f"Skipping {entry['video_code']} - already has subtitle "
                    "and hacked_subtitle in history"
                )
                skipped_history += 1
                continue

        if (
            rclone_filter
            and rclone_inventory
            and should_skip_from_rclone(
                entry.get('video_code', ''),
                rclone_inventory,
                enable_dedup,
            )
        ):
            logger.info(
                f"[{i}/{total_entries}] [Page {page_num}] "
                f"Skipping {entry['video_code']} - already exists in "
                "rclone inventory with 中字 in both 有码 and 无码"
            )
            skipped_history += 1
            continue

        if (
            include_recent_release_filters
            and not is_adhoc_mode
            and should_skip_recent_yesterday_release(
                href,
                history_data,
                entry.get('is_yesterday_release', False),
            )
        ):
            logger.info(
                f"[{i}/{total_entries}] [Page {page_num}] "
                f"Skipping {entry['video_code']} - yesterday release, "
                "recently updated in history"
            )
            skipped_history += 1
            continue

        if (
            include_recent_release_filters
            and not is_adhoc_mode
            and should_skip_recent_today_release(
                href,
                history_data,
                entry.get('is_today_release', False),
            )
        ):
            logger.info(
                f"[{i}/{total_entries}] [Page {page_num}] "
                f"Skipping {entry['video_code']} - today release, "
                "already visited today"
            )
            skipped_history += 1
            continue

        prepared.append(
            DetailEntryCandidate(
                entry=entry,
                href=href,
                page_num=page_num,
                entry_index=f"{i}/{total_entries}",
            )
        )

    detail_ctx.parsed_links.update(local_parsed_links)
    return prepared, skipped_history


def persist_parsed_detail_result(
    *,
    entry: dict,
    phase: int,
    entry_index: str = '',
    worker_name: str = '',
    history_data: dict,
    history_file: str,
    csv_path: str,
    fieldnames: list,
    dry_run: bool,
    use_history_for_saving: bool,
    is_adhoc_mode: bool,
    rclone_inventory: Optional[dict] = None,
    enable_dedup: bool = False,
    dedup_csv_path: str = '',
    enable_redownload: bool = False,
    redownload_threshold: float = 0.30,
    actor_info: str = '',
    actor_gender: str = '',
    actor_link: str = '',
    supporting_actors: str = '',
    magnet_links: Optional[dict] = None,
    movie_detail: Optional[object] = None,
    session_id: Optional[str] = None,
    rclone_filter: bool = False,
) -> DetailPersistOutcome:
    """Build ingestion plan, write outputs, and return outcome metadata.

    *session_id* is the explicit run session (ADR-046 D2 — never ambient),
    forwarded to the history write so the staged rows are tagged with the
    owning session.
    """

    href = entry['href']
    if not entry.get('video_code') and getattr(movie_detail, 'video_code', ''):
        # --href-file entry without a code: the pre-fetch rclone check could
        # not run, so take the code from the detail page and run it now.
        entry['video_code'] = movie_detail.video_code
        if (
            rclone_filter
            and rclone_inventory
            and should_skip_from_rclone(entry['video_code'], rclone_inventory, enable_dedup)
        ):
            logger.info(
                f"[{entry_index}] Skipping {entry['video_code']} - already exists in "
                "rclone inventory with 中字 in both 有码 and 无码"
            )
            return DetailPersistOutcome(status='skipped', skipped_history=1, visited_href=href)
    video_code = entry['video_code']
    page_num = entry['page']
    actor_info = actor_info or ''
    actor_gender = actor_gender or ''
    actor_link = actor_link or ''
    supporting_actors = supporting_actors or ''
    magnet_links = magnet_links or {}

    outcome = DetailPersistOutcome(
        status='reported',
        visited_href=href,
        actor_update=(
            href,
            actor_info,
            actor_gender,
            actor_link,
            supporting_actors,
        ),
    )

    parsed_movie = ParsedMovie(
        href=href,
        video_code=video_code,
        page_num=page_num,
        actor_name=actor_info,
        actor_gender=actor_gender,
        actor_link=actor_link,
        supporting_actors=supporting_actors,
        magnet_links=magnet_links,
        entry=entry,
    )

    rclone_entries = []
    if rclone_inventory and video_code:
        rclone_entries = rclone_inventory.get(video_code.upper(), [])

    plan = build_spider_ingestion_plan(
        parsed_movie,
        history_data=history_data,
        phase=phase,
        rclone_entries=rclone_entries,
        enable_dedup=enable_dedup,
        enable_redownload=enable_redownload and not is_adhoc_mode,
        redownload_threshold=redownload_threshold,
    )

    if plan.should_skip:
        if entry_index:
            logger.debug(
                f"[{entry_index}] [Page {page_num}] "
                f"Skipping based on ingestion plan: {plan.skip_reason}"
            )
        outcome.status = 'skipped'
        outcome.skipped_history = 1
        return outcome

    worker_tag = f"[{worker_name}] " if worker_name else ""
    for rec in plan.dedup_records:
        if not dry_run and dedup_csv_path:
            append_dedup_record(dedup_csv_path, rec, session_id=session_id)
        if entry_index:
            variant = _dedup_log_variant_label(rec)
            logger.info(
                f"[{entry_index}] {worker_tag}DEDUP: {rec.video_code} "
                f"[{variant}] - {rec.deletion_reason}"
            )

    row = plan.report_row
    if row is None:
        outcome.status = 'no_row'
        outcome.no_new_torrents = 1
        return outcome

    if plan.should_include_in_report:
        write_csv([row], csv_path, fieldnames, dry_run, append_mode=True)
        outcome.row = row
        # ADR-036 Phase 2: emit TorrentSelected for each new magnet link.
        # Best-effort — any extraction failure falls back to href; _emit_event never raises.
        if plan.new_magnet_links and session_id:
            _emit_session_id = str(session_id)
            for _torrent_href, _magnet in plan.new_magnet_links.items():
                try:
                    from javdb.integrations.qb.client import (
                        extract_hash_from_magnet as _extract_hash,
                    )
                    _qb_hash = _extract_hash(_magnet)
                except Exception:
                    _qb_hash = None
                _emit_event(
                    "TorrentSelected",
                    session_id=_emit_session_id,
                    entity_type="torrent",
                    entity_id=_qb_hash if _qb_hash else _torrent_href,
                    payload=_json.dumps({
                        "category": getattr(plan, "category", None),
                        "href": href,
                        "video_code": video_code,
                    }),
                )
        if (
            use_history_for_saving
            and not dry_run
            and plan.has_new_torrents
            and plan.new_magnet_links
        ):
            save_parsed_movie_to_history(
                history_file,
                href,
                phase,
                video_code,
                plan.new_magnet_links,
                size_links=plan.new_sizes,
                file_count_links=plan.new_file_counts,
                resolution_links=plan.new_resolutions,
                actor_name=actor_info,
                actor_gender=actor_gender,
                actor_link=actor_link,
                supporting_actors=supporting_actors,
                session_id=session_id,
            )
        # ADR-022: persist rich metadata outside the session flow
        if movie_detail is not None and not dry_run:
            try:
                MetadataRepo().upsert(href, movie_detail)
            except Exception:
                logger.debug(
                    "MovieMetadata upsert failed for %s — will retry on next scrape",
                    href,
                    exc_info=True,
                )
        return outcome

    outcome.status = 'not_included'
    outcome.no_new_torrents = 1
    return outcome


def finalize_detail_phase(
    *,
    use_history_for_saving: bool,
    dry_run: bool,
    history_file: str,
    visited_hrefs: dict,
    actor_updates: list,
    session_id: Optional[str],
) -> None:
    """Flush shared per-phase side effects after detail processing completes.

    ``session_id`` is the explicit run session (ADR-046 D2); it is bound onto
    the write repo rather than read from a process-global.
    """

    if use_history_for_saving and not dry_run and visited_hrefs:
        if use_sqlite() and actor_updates:
            HistoryRepo(session_id=session_id).batch_update_movie_actors(actor_updates)
        batch_update_last_visited(history_file, visited_hrefs, session_id=session_id)
