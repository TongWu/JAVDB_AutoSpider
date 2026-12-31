"""Reconcile service — the sole writer of AcquisitionOutcome (ADR-033 D4/D10)."""

from __future__ import annotations

import contextlib
import json as _json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone

from javdb.pipeline.events import emit as _emit_event  # ADR-036 Phase 2

from javdb.integrations.qb.client import extract_hash_from_magnet
from javdb.ops.reconcile.collectors import QbCollector
from javdb.ops.reconcile.models import (
    AcquisitionOutcomeRecord,
    ReconcileOptions,
    ReconcileResult,
    utc_now_iso,
)
from javdb.ops.reconcile.persistence import open_outcome_repo
from javdb.pipeline.policies import is_ltx_magnet
from javdb.spider.contracts import LTX_CATEGORY_SUFFIX

logger = logging.getLogger(__name__)

_SUPPORTED_SOURCES = frozenset({"qb"})


@contextlib.contextmanager
def _repo_ctx(repo):
    """Use an injected repo as-is, else open the operations DB repo."""
    if repo is not None:
        yield repo
    else:
        with open_outcome_repo() as opened:
            yield opened


def _age_days(iso_ts: str | None) -> float:
    if not iso_ts:
        return 0.0
    try:
        parsed = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.astimezone(timezone.utc)
        return (datetime.now(timezone.utc) - parsed).total_seconds() / 86400.0
    except (TypeError, ValueError):
        return 0.0


def _validate_options(options: ReconcileOptions) -> list[str]:
    errors: list[str] = []
    sources = tuple(options.sources)
    if not sources:
        errors.append("at least one source is required")
    for source in sorted(set(sources) - _SUPPORTED_SOURCES):
        errors.append(f"unsupported source: {source}")
    if options.stalled_after_days < 1:
        errors.append("stalled_after_days must be >= 1")
    return errors


def record_queued(torrent: dict, session_id: str | None, *, repo=None) -> bool:
    """Write a queued row for a torrent just added to qB; never raises.

    The write also resets an earlier completion credential of the same hash,
    so a failed write is handed to the session commit to retry (BFR-052, see
    :mod:`javdb.storage.sessions.queued_retry`). Returns False only when the
    row could neither be written nor handed off, so the caller can fail.
    """
    qb_hash = extract_hash_from_magnet(torrent.get("magnet", ""))
    if not qb_hash:
        logger.debug("record_queued: unparseable magnet, skipping")
        return True

    category = torrent.get("type") or None
    if category and is_ltx_magnet(torrent["magnet"]):
        category += LTX_CATEGORY_SUFFIX
    now = utc_now_iso()
    record = AcquisitionOutcomeRecord(
        qb_hash=qb_hash,
        href=torrent.get("href") or "",
        video_code=torrent.get("video_code") or None,
        category=category,
        state="queued",
        queued_at=now,
        last_seen_at=now,
        session_id=session_id,
        state_changed_at=now,
    )
    try:
        with _repo_ctx(repo) as r:
            conn = getattr(r, "_conn", None)
            failures_before = getattr(conn, "d1_failure_count", 0)
            r.upsert(record)
            if getattr(conn, "d1_failure_count", 0) > failures_before:
                raise RuntimeError("D1 rejected the queued-outcome write")
        return True
    except Exception:
        logger.warning("record_queued: failed to persist queued outcome", exc_info=True)
    if not session_id:
        logger.error("record_queued: no session to hand %s off to", qb_hash)
        return False
    try:
        from dataclasses import asdict
        from javdb.storage.sessions.queued_retry import record_failed_queued
        path = record_failed_queued(session_id, asdict(record))
    except Exception:
        logger.error("record_queued: could not hand %s off to the session commit",
                     qb_hash, exc_info=True)
        return False
    logger.warning("record_queued: handed %s to the session commit: %s", qb_hash, path)
    return True


def apply_cleanup_completed(stats: dict, *, repo=None) -> ReconcileResult:
    """Push completed state for hashes removed by qB cleanup."""
    result = ReconcileResult()
    hashes = [h for h in (stats or {}).get("hashes", []) if h]
    if not hashes:
        return result

    now = utc_now_iso()
    with _repo_ctx(repo) as r:
        for qb_hash in hashes:
            try:
                # Never regress an 'offloaded' row (terminal, no purge credential).
                # 'in_library' stays writable: a replacement the landing pass
                # promoted while queued gets its only completed_at from here.
                if not r.mark_state(
                    qb_hash,
                    "completed",
                    completed_at=now,
                    last_seen_at=now,
                    state_changed_at=now,
                    keep_states=("offloaded",),
                    # Re-queued after the qB scan: a newer download of this
                    # hash is running, the removed entry says nothing about it.
                    queued_by=stats.get("observed_at"),
                ):
                    continue
                result.marked_completed += 1
            except Exception as exc:
                logger.warning(
                    "apply_cleanup_completed: persist failed for %s",
                    qb_hash,
                    exc_info=True,
                )
                result.errors.append(str(exc))
                continue
            # ADR-036 Phase 2: best-effort TorrentCompleted emit (outside the
            # mark_state try/except so a broken emit cannot taint result.errors).
            try:
                _row = r.get(qb_hash)
                _session_id = (_row.session_id or "") if _row else ""
            except Exception:
                _session_id = ""
            with contextlib.suppress(Exception):  # emit is best-effort
                _emit_event(
                    "TorrentCompleted",
                    session_id=_session_id,
                    entity_type="torrent",
                    entity_id=qb_hash,
                    payload=_json.dumps({"completed_at": now}),
                )
    return result


def mark_offloaded(qb_hash: str, *, repo=None) -> bool:
    """Mark a torrent moved to PikPak and deleted from qB as 'offloaded'.

    Not a completion (no completed_at, no TorrentCompleted event): a PikPak-only
    copy does not license a dedup purge. When the mark fails or does not land
    (until the D1 'offloaded' migration is applied the CHECK rejects it),
    revoke the row's completion credential instead. Returns False only when that also failed:
    a surviving completion would then license a purge.
    """
    now = utc_now_iso()
    try:
        with _repo_ctx(repo) as r:
            failures_before = getattr(r._conn, "d1_failure_count", 0)
            r.mark_state(qb_hash, "offloaded", last_seen_at=now, state_changed_at=now)
            # Non-strict dual mode only logs D1's CHECK rejection as drift while SQLite
            # applies the write, so the counter is checked as well as D1's own row.
            if getattr(r._conn, "d1_failure_count", 0) > failures_before:
                raise RuntimeError("'offloaded' mark was rejected by D1")
            row = r.get(qb_hash, authoritative=True)
            if row is None or row.state != "offloaded":
                raise RuntimeError(f"'offloaded' did not land (read back {row and row.state!r})")
        return True
    except Exception:
        logger.warning(
            "mark_offloaded: 'offloaded' mark failed for %s; revoking its completion instead",
            qb_hash, exc_info=True,
        )
    try:
        with _repo_ctx(repo) as r:
            r.revoke_completion(qb_hash, now)
    except Exception:
        logger.error("mark_offloaded: completion revoke failed for %s", qb_hash, exc_info=True)
        return False
    return True


def _collect_qb_observations(client, categories, observations) -> None:
    """Merge qB observations incrementally; callers still treat any error as incomplete."""
    get_torrents = getattr(client, "get_torrents", None)
    if callable(get_torrents):
        for category in categories:
            for torrent in get_torrents(category, torrent_filter="all"):
                for observation in QbCollector().collect((torrent,)):
                    _merge_observation(observations, observation)
        return
    for torrent in client.get_torrents_multiple_categories(
        list(categories), torrent_filter="all"
    ):
        for observation in QbCollector().collect((torrent,)):
            _merge_observation(observations, observation)


def _qb_clients(qb_client):
    """Return labelled qB clients, preserving the legacy single-client seam."""
    if qb_client is None:
        return _build_qb_clients().items()
    if isinstance(qb_client, Mapping):
        return qb_client.items()
    return (("primary", qb_client),)


def _merge_observation(observations, observation) -> None:
    """Keep one hash observation, preferring its non-regressive completed state."""
    previous = observations.get(observation.qb_hash)
    if previous is None or observation.state == "completed":
        observations[observation.qb_hash] = observation


# A row's own add lands within seconds of its queued_at (clock skew aside); a
# re-add after a PikPak offload or a removal comes days later.
_RE_ADD_MARGIN_HOURS = 12


def _requeue_re_added(r, observations, now: str, result: ReconcileResult) -> None:
    """Re-queue a 'completed' / 'in_library' row whose torrent qB re-added later (BFR-052).

    The uploader's 'queued' write resets such a row on a re-add; if that write
    and its hand-off were lost (e.g. with a failed run's runner), the older
    completion would keep licensing a dedup purge. qB's ``added_on`` then
    postdates the stored ``queued_at``: move ``queued_at`` up to it, so only a
    completion of the re-added copy counts again.
    """
    try:
        credentialed = r.list_credentialed(observations)
    except Exception as exc:
        logger.warning("run: re-queue lookup failed", exc_info=True)
        result.errors.append(str(exc))
        return
    for rec in credentialed:
        obs = observations[rec.qb_hash]
        if not obs.added_on or not rec.queued_at:
            continue
        gap = _age_days(rec.queued_at) - _age_days(obs.added_on)
        if gap * 24 < _RE_ADD_MARGIN_HOURS:
            continue
        previous = (rec.state, rec.completed_at, rec.last_seen_at)
        rec.queued_at = obs.added_on
        rec.last_seen_at = now
        if obs.state == "completed":
            rec.completed_at = now
        elif rec.state == "completed":
            rec.state, rec.state_changed_at = "downloading", now
        try:
            if r.upsert(rec, expected_state=previous[0], expected_completed_at=previous[1],
                        expected_last_seen_at=previous[2]):
                result.outcomes_updated += 1
                logger.info("run: re-queued %s (qB re-added it at %s)", rec.qb_hash, obs.added_on)
        except Exception as exc:
            logger.warning("run: re-queue failed for %s", rec.qb_hash, exc_info=True)
            result.errors.append(str(exc))


def run(options: ReconcileOptions, *, repo=None, qb_client=None) -> ReconcileResult:
    """Reconcile active outcomes against live sources."""
    result = ReconcileResult()
    validation_errors = _validate_options(options)
    if validation_errors:
        result.errors.extend(validation_errors)
        return result

    now = utc_now_iso()

    with _repo_ctx(repo) as r:
        active = {rec.qb_hash: rec for rec in r.list_active()}

        observations = {}
        complete_qb_snapshot = True
        if "qb" in options.sources:
            clients = tuple(_qb_clients(qb_client))
            label_instance_errors = qb_client is None or isinstance(qb_client, Mapping)
            if not clients:
                complete_qb_snapshot = False
                result.errors.append("no qB instances configured")
            for instance, client in clients:
                try:
                    if qb_client is None:
                        client = client()
                    _collect_qb_observations(client, options.categories, observations)
                except Exception as exc:
                    complete_qb_snapshot = False
                    logger.warning(
                        "run: %s qB read/collect failed; disabling absence inference",
                        instance,
                        exc_info=True,
                    )
                    if label_instance_errors:
                        result.errors.append(f"{instance} qB read failed: {exc}")
                    else:
                        result.errors.append(str(exc))
        result.observed = len(observations)

        for qb_hash, rec in active.items():
            obs = observations.get(qb_hash)
            previous_state, previous_completed_at = rec.state, rec.completed_at
            previous_last_seen_at = rec.last_seen_at
            new_state = None
            extra = {}
            counter_name = None

            if obs is not None:
                if obs.state == "completed" and rec.state != "completed":
                    new_state, extra = "completed", {"completed_at": now}
                    counter_name = "marked_completed"
                elif obs.state == "downloading" and rec.state != "downloading":
                    new_state, extra = "downloading", {}
                    counter_name = "marked_downloading"
                else:
                    new_state, extra = rec.state, {}
                rec.last_seen_at = now
            else:
                if not options.infer_absent or not complete_qb_snapshot:
                    continue
                age = _age_days(rec.last_seen_at or rec.queued_at)
                if age >= 2 * options.stalled_after_days:
                    new_state, extra = "failed", {}
                    counter_name = "marked_failed"
                elif age >= options.stalled_after_days:
                    new_state, extra = "stalled", {}
                    counter_name = "marked_stalled"
                else:
                    continue

            if new_state is None or options.dry_run:
                continue

            rec.state = new_state
            if new_state != previous_state:
                # Date the transition, not the last live observation. Guarded on
                # an actual change because the absent branch re-derives 'stalled'
                # on every pass until the 2x window opens; re-stamping there
                # would walk the transition date forward day by day.
                rec.state_changed_at = now
            for attr, value in extra.items():
                setattr(rec, attr, value)
            try:
                # Compare-and-set on the row read above: the PikPak bridge or a
                # cleanup may have moved it (e.g. to 'offloaded') or revoked its
                # completion since then (a revoke always stamps last_seen_at).
                if not r.upsert(
                    rec, expected_state=previous_state,
                    expected_completed_at=previous_completed_at,
                    expected_last_seen_at=previous_last_seen_at,
                ):
                    continue  # lost the compare-and-set: nothing written
                result.outcomes_updated += 1
                if counter_name is not None:
                    setattr(result, counter_name, getattr(result, counter_name) + 1)
                if new_state == "completed":
                    # ADR-036 Phase 2: completions found by the regular reconcile
                    # pass (not just cleanup) also emit TorrentCompleted, so the
                    # shadow projection can track them. Best-effort.
                    with contextlib.suppress(Exception):
                        _emit_event(
                            "TorrentCompleted",
                            session_id=(rec.session_id or ""),
                            entity_type="torrent",
                            entity_id=qb_hash,
                            payload=_json.dumps({"completed_at": now}),
                        )
            except Exception as exc:
                logger.warning("run: upsert failed for %s", qb_hash, exc_info=True)
                result.errors.append(str(exc))

        if observations and not options.dry_run:
            _requeue_re_added(r, observations, now, result)

    # This pass deliberately does NOT delete from qB. `missingFiles` is
    # ambiguous — qB cannot distinguish "files genuinely gone" from "disk
    # temporarily unavailable" — so deleting on the strength of a state
    # snapshot can destroy content that is still on disk once the mount
    # returns. Deletion is owned solely by
    # `javdb.integrations.qb.purge_missing_files`, which stops each torrent,
    # forces a recheck, inspects per-file presence, keeps anything it cannot
    # verify, and only considers torrents that completed >= min_age_hours ago.
    # It runs daily via PurgeMissingFiles.yml over every missingFiles torrent,
    # a superset of the AcquisitionOutcome-tracked ones seen here.
    return result


def reset_live_failed(*, apply: bool = False, repo=None, qb_client=None) -> dict:
    """One-off repair: reset 'failed' outcomes whose hash is live in qB to 'stalled'.

    Before reconcile scanned every category, torrents in 顶级 / custom AdHoc
    categories were inferred absent and walked to terminal 'failed'. A live
    hash is positive evidence, so a partial qB read still repairs what it saw;
    the next regular pass moves the row on. Writes nothing unless *apply*.
    """
    result = {"failed_live": 0, "reset": 0, "errors": []}
    observations = {}
    for instance, client in _qb_clients(qb_client):
        try:
            if qb_client is None:
                client = client()
            _collect_qb_observations(client, (None,), observations)
        except Exception as exc:
            logger.warning("reset_live_failed: %s qB read failed", instance, exc_info=True)
            result["errors"].append(f"{instance} qB read failed: {exc}")

    now = utc_now_iso()
    with _repo_ctx(repo) as r:
        for rec in r.list_failed():
            if rec.qb_hash not in observations:
                continue
            result["failed_live"] += 1
            if not apply:
                continue
            try:
                if r.mark_state(
                    rec.qb_hash, "stalled", last_seen_at=now, state_changed_at=now,
                    expected_state="failed",
                ):
                    result["reset"] += 1
            except Exception as exc:
                logger.warning("reset_live_failed: reset failed for %s", rec.qb_hash, exc_info=True)
                result["errors"].append(str(exc))
    return result


def _build_qb_clients():
    """Return labelled factories so each qB login is isolated by ``run``."""
    from javdb.infra.config import cfg
    from javdb.integrations.qb.client import QBittorrentClient
    from javdb.integrations.qb.config import qb_base_url_candidates

    def build_primary():
        return QBittorrentClient(
            qb_base_url_candidates(),
            cfg("QB_USERNAME", ""),
            cfg("QB_PASSWORD", ""),
            False,
            request_timeout=cfg("REQUEST_TIMEOUT", 30),
        )

    clients = {"primary": build_primary}
    adhoc_url = cfg("QB_URL_ADHOC", "")
    if adhoc_url:
        def build_adhoc():
            return QBittorrentClient(
                qb_base_url_candidates(adhoc_url),
                cfg("QB_USERNAME_ADHOC", "") or cfg("QB_USERNAME", ""),
                cfg("QB_PASSWORD_ADHOC", "") or cfg("QB_PASSWORD", ""),
                False,
                request_timeout=cfg("REQUEST_TIMEOUT", 30),
            )

        clients["adhoc"] = build_adhoc
    return clients


# --- ADR-033 Phase 2: Ownership truth ---------------------------------------

from javdb.ops.reconcile.collectors import (  # noqa: E402
    GdriveOwnershipCollector,
    NasOwnershipCollector,
    PikpakOwnershipCollector,
    QbOwnershipCollector,
)
from javdb.ops.reconcile.models import (  # noqa: E402
    LANDING_STATES,
    OWNERSHIP_SOURCES,
    PERSISTENT_OWNERSHIP_SOURCES,
    OwnershipLedgerRecord,
    OwnershipOptions,
    OwnershipResult,
)
from javdb.ops.reconcile.persistence import open_ledger_repo  # noqa: E402

# Sources whose snapshots drive a present=0 sweep of absent rows. pikpak is
# monotonic (append-only history); nas is a stub that returns []. Both are
# excluded so an empty/partial snapshot never wipes durable rows (D-P2-5).
_SWEPT_OWNERSHIP_SOURCES = frozenset({"gdrive", "qb"})


@contextlib.contextmanager
def _ledger_ctx(repo):
    if repo is not None:
        yield repo
    else:
        with open_ledger_repo() as opened:
            yield opened


@contextlib.contextmanager
def _outcome_ctx(repo):
    if repo is not None:
        yield repo
    else:
        with open_outcome_repo() as opened:
            yield opened


def _load_gdrive_inventory():
    from javdb.storage.repos.operations_repo import OperationsRepo
    from javdb.parsing.common import normalise_code
    from javdb.spider.services.dedup_types import RcloneEntry

    raw = OperationsRepo().load_rclone_inventory()
    inventory: dict = {}
    for code, entries in raw.items():
        ncode = normalise_code(code)
        inventory.setdefault(ncode, []).extend(
            RcloneEntry(
                video_code=normalise_code(e.get("VideoCode", e.get("video_code", ncode))),
                sensor_category=e.get("SensorCategory", e.get("sensor_category", "")),
                subtitle_category=e.get("SubtitleCategory", e.get("subtitle_category", "")),
                folder_path=e.get("FolderPath", e.get("folder_path", "")),
                folder_size=int(e.get("FolderSize", e.get("folder_size", 0)) or 0),
                file_count=int(e.get("FileCount", e.get("file_count", 0)) or 0),
                scan_datetime=e.get("DateTimeScanned", e.get("scan_datetime", "")),
            )
            for e in entries
        )
    return inventory


def _collect_source(source, *, rclone_inventory, qb_outcomes, pikpak_rows):
    if source == "gdrive":
        return GdriveOwnershipCollector().collect(rclone_inventory)
    if source == "qb":
        return QbOwnershipCollector().collect(qb_outcomes)
    if source == "pikpak":
        return PikpakOwnershipCollector().collect(pikpak_rows)
    if source == "nas":
        return NasOwnershipCollector().collect()
    return []


def run_ownership(
    options: OwnershipOptions,
    *,
    repo=None,
    outcome_repo=None,
    rclone_inventory=None,
    qb_outcomes=None,
    pikpak_rows=None,
) -> OwnershipResult:
    """Reconcile OwnershipLedger against all sources. Sole writer of the Ledger."""
    result = OwnershipResult()
    sources = [s for s in options.sources if s in OWNERSHIP_SOURCES]
    if not sources:
        result.errors.append("no valid ownership sources requested")
        return result

    now = utc_now_iso()
    # Lazily load real source data only when a source is requested and no
    # injection was provided (mirrors Phase-1 run()'s lazy qB client build).
    if rclone_inventory is None and "gdrive" in sources:
        rclone_inventory = _load_gdrive_inventory()
    if qb_outcomes is None and "qb" in sources:
        # qb snapshot = outcomes still in the active acquisition pipeline
        # (queued/downloading/completed). Once a video reaches in_library or
        # failed it leaves this snapshot; its qb Ledger row is then swept to
        # present=0 (the qB→archive handoff, D-P2-5).
        with _outcome_ctx(outcome_repo) as o:
            qb_outcomes = [vars(r) for r in o.list_pending_landing()]
    if pikpak_rows is None and "pikpak" in sources:
        from javdb.storage.repos.operations_repo import OperationsRepo
        pikpak_rows = OperationsRepo().load_pikpak_history()

    with _ledger_ctx(repo) as r:
        for source in sources:
            try:
                observations = _collect_source(
                    source,
                    rclone_inventory=rclone_inventory or {},
                    qb_outcomes=qb_outcomes or [],
                    pikpak_rows=pikpak_rows or [],
                )
            except Exception as exc:
                logger.warning("run_ownership: collect failed for %s", source, exc_info=True)
                result.errors.append(str(exc))
                continue
            result.observed += len(observations)
            if options.dry_run:
                continue

            # Delta: load existing rows for this source and only write changes.
            existing = {
                (rec.video_code, rec.category): rec
                for rec in r.list_by_source(source, authoritative=True)
            }
            changed: list[OwnershipLedgerRecord] = []
            unchanged_keys: list[tuple[str, str, str]] = []
            present_keys: set[tuple[str, str]] = set()
            for obs in observations:
                present_keys.add((obs.video_code, obs.category))
                new_rec = OwnershipLedgerRecord(
                    video_code=obs.video_code, source=obs.source, category=obs.category,
                    path=obs.path, size=obs.size, present=1, observed_at=now,
                )
                old = existing.get((obs.video_code, obs.category))
                if old is not None and old.present == 1 and old.path == obs.path and old.size == obs.size:
                    unchanged_keys.append((obs.video_code, source, obs.category))
                    continue
                changed.append(new_rec)

            if changed:
                try:
                    result.upserted += r.upsert_batch(changed)
                except Exception as exc:
                    logger.warning("run_ownership: batch upsert failed for %s", source, exc_info=True)
                    result.errors.append(str(exc))

            # Refresh observed_at for unchanged rows (ADR-033 D10 freshness).
            if unchanged_keys:
                try:
                    r.touch_observed_at_batch(unchanged_keys, now)
                except Exception as exc:
                    logger.warning("run_ownership: touch_observed_at failed for %s", source, exc_info=True)
                    result.errors.append(str(exc))

            if source in _SWEPT_OWNERSHIP_SOURCES:
                try:
                    result.swept_absent += r.mark_absent(source, present_keys)
                except Exception as exc:
                    logger.warning("run_ownership: sweep failed for %s", source, exc_info=True)
                    result.errors.append(str(exc))

        # Final step: derive in_library from the now-current persistent sources.
        if options.derive_in_library and not options.dry_run:
            result.marked_in_library += _derive_in_library(r, outcome_repo, now)

    return result


def _derive_in_library(ledger_repo, outcome_repo, now: str) -> int:
    """Promote AcquisitionOutcome rows to in_library when their video_code has a
    present gdrive/nas Ledger entry (D-P2-8). 'failed' rows are left untouched
    (not in LANDING_STATES); 'offloaded' rows may land, but promotion clears
    their completed_at, and in_library without one does not license a dedup
    purge.

    Both sides are NFKC+upper normalized before comparison: Ledger gdrive codes
    are stored normalized, but AcquisitionOutcome.video_code is stored verbatim
    from the uploader (e.g. 'n0656', full-width), so a raw compare would never
    match and the row would never land (Codex review on PR #179)."""
    from javdb.parsing.common import normalise_code
    owned = {
        normalise_code(c)
        for c in ledger_repo.list_present_video_codes(PERSISTENT_OWNERSHIP_SOURCES, authoritative=True)
    }
    if not owned:
        return 0
    with _outcome_ctx(outcome_repo) as o:
        to_promote = [
            rec.qb_hash
            for rec in o.list_pending_landing(LANDING_STATES)
            if rec.video_code and normalise_code(rec.video_code) in owned
        ]
        if to_promote:
            return o.mark_in_library_batch(to_promote, landed_at=now)
    return 0


# --- ADR-033 Phase 3: Consumption signal ------------------------------------

from javdb.ops.reconcile.code_resolver import resolve_video_code  # noqa: E402
from javdb.ops.reconcile.collectors import MediaServerCollector  # noqa: E402
from javdb.ops.reconcile.models import (  # noqa: E402
    ConsumptionOptions,
    ConsumptionResult,
    ConsumptionSignalRecord,
    UnresolvedMediaItemRecord,
)
from javdb.ops.reconcile.persistence import (  # noqa: E402
    open_consumption_repo,
    open_unresolved_repo,
)

_CONFIDENCE_COUNTER = {
    "high": "resolved_high",
    "medium": "resolved_medium",
    "low": "resolved_low",
}


@contextlib.contextmanager
def _consumption_repo_ctx(repo):
    if repo is not None:
        yield repo
    else:
        with open_consumption_repo() as opened:
            yield opened


@contextlib.contextmanager
def _unresolved_repo_ctx(repo):
    if repo is not None:
        yield repo
    else:
        with open_unresolved_repo() as opened:
            yield opened


def run_consumption(
    options: ConsumptionOptions,
    *,
    repo=None,
    unresolved_repo=None,
    adapters=None,
) -> ConsumptionResult:
    """Pull watch signal from media servers and UPSERT ConsumptionSignal.

    Sole writer of ConsumptionSignal + UnresolvedMediaItem. Per-instance
    fail-open (ADR-033 D-P3-6): a dead instance logs a masked warning, records
    an error, and is skipped — the pass continues. Prior signal rows for an
    unobserved instance are left untouched."""
    result = ConsumptionResult()
    servers = list(options.servers)
    if not servers:
        logger.info("run_consumption: no MEDIA_SERVERS configured; nothing to do")
        return result

    now = utc_now_iso()
    with _consumption_repo_ctx(repo) as signal_repo, \
            _unresolved_repo_ctx(unresolved_repo) as unresolved:
        for cfg in servers:
            try:
                adapter = (adapters or {}).get(cfg.instance)
                if adapter is None:
                    from javdb.integrations.media_servers import build_adapter
                    adapter = build_adapter(cfg)
                items = MediaServerCollector(adapter).collect(options.since)
            except Exception as exc:
                logger.warning(
                    "run_consumption: instance %s failed (skipping)",
                    cfg.instance,
                    exc_info=True,
                )
                result.errors.append(f"{cfg.instance}: {exc}")
                continue

            result.instances_observed += 1
            result.items_observed += len(items)
            for item in items:
                video_code, confidence = resolve_video_code(item)
                if video_code is None:
                    result.marked_unresolved += 1
                    if not options.dry_run:
                        unresolved.upsert(UnresolvedMediaItemRecord(
                            instance=item.instance,
                            source_type=item.source_type,
                            library_id=item.library_id,
                            library_name=item.library_name,
                            item_id=item.item_id,
                            raw_title=item.title,
                            file_path=item.file_path,
                            observed_at=now,
                        ))
                    continue

                counter = _CONFIDENCE_COUNTER.get(confidence)
                if counter:
                    setattr(result, counter, getattr(result, counter) + 1)
                if options.dry_run:
                    continue
                signal_repo.upsert(ConsumptionSignalRecord(
                    video_code=video_code,
                    source_type=item.source_type,
                    instance=item.instance,
                    library_id=item.library_id,
                    library_name=item.library_name,
                    watched=item.watched,
                    progress_pct=item.progress_pct,
                    play_count=item.play_count,
                    rating=item.rating,
                    watched_at=item.watched_at,
                    resolved_confidence=confidence,
                    observed_at=now,
                ))
                result.signals_updated += 1
                # A server-side item that previously FAILED resolution left a row
                # in UnresolvedMediaItem. Now that it resolves, clear that row or
                # the consumption KPI keeps over-reporting it as unresolved — the
                # two tables share no key, so the read side can't filter it out
                # (Codex review on PR #198). Best-effort: a failed cleanup must
                # never undo the signal write above; deleting an absent row is a
                # no-op. Gated by the dry_run guard above (no writes on dry run).
                try:
                    unresolved.delete(item.instance, item.library_id, item.item_id)
                except Exception:
                    logger.warning(
                        "run_consumption: failed to clear unresolved row %s/%s/%s",
                        item.instance, item.library_id, item.item_id,
                        exc_info=True,
                    )
    return result
