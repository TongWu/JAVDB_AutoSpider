"""Mark in-progress ReportSessions rows as ``committed`` after a successful run.

Called by the ``mark-sessions-as-committed`` step at the end of
``run-pipeline`` once Spider + Uploader + PikPak Bridge all succeed. A
session in ``Status='committed'`` is permanently shielded from any
future ``apps.cli.db.rollback`` cleanup pass — even the manual workflow
will refuse to touch it without the explicit ``--force`` flag.

Two lookup modes:

* ``--session-id <id>``: highest priority; flips that one row.
* ``--run-started-at <ISO>`` (the workflow's setup-job output): flips
  every ``Status='in_progress'`` session created on or after that
  timestamp **and stamped with this workflow run's identity**. This
  catches the (rare) case where the spider finishes a Phase but the
  surrounding job records the session id in a way that isn't visible to
  this step (e.g. Phase 2 creates additional sessions).

  The ``RunId`` restriction is load-bearing: AdHocIngestion deliberately
  carries no ``concurrency:`` group, so two ingestions overlap routinely.
  A bare time-window scan makes whichever run finishes first commit the
  *other* run's still-live session mid-spider — everything staged after
  that point never drains, and the owning run's own commit step reports
  a harmless-looking ``already_committed`` while the rows rot in
  ``PendingMovie/TorrentHistoryWrites``. Seen in production on
  2026-07-26 (run 30195210787 committed run 30195386608's session,
  255 residual rows). Local runs leave ``RunId`` NULL and have no
  concurrent peers, so the scan stays unrestricted there.

Both flags are accepted simultaneously; the union of the two sets is
committed.

Exit codes
----------
* 0 — at least one row updated, or no in_progress rows in the window
  (success).
* 1 — DB connection failed.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any, Dict, List, Optional, Set

from javdb.storage.sessions.lifecycle_helpers import (
    attach_run_identity,
    fanout_movie_claim,
    normalize_run_started_at,
    read_session_pre_state,
    write_github_output,
)
from javdb.storage.drift_io import append_jsonl_record
from javdb.storage.sessions.pending_verify import (
    F_COMMIT_ATTEMPTS,
    F_PENDING_APPLIED_COUNT,
    F_PENDING_RESIDUAL_COUNT,
    build_pending_verify_record,
)
from javdb.storage.db import (
    close_db,
    init_db,
)
from javdb.storage.repos.history_repo import HistoryRepo
from javdb.storage.repos.session_lifecycle_repo import SessionLifecycleRepo
from javdb.storage.sessions.lifecycle import transition
from javdb.storage.sessions.queued_retry import retry_failed_queued
from javdb.storage.sessions.unstage_retry import retry_failed_unstages
from javdb.pipeline.events import emit as _emit_event  # ADR-036 event spine
from javdb.ops.sentinel.service import (  # ADR-035 site-contract gate
    evaluate_session as _sentinel_evaluate,
    mark_committed as _sentinel_mark_committed,
)
from javdb.infra.logging import (
    get_logger,
    setup_logging,
)


logger = get_logger(__name__)


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="apps.cli.db.commit_session",
        description=(
            "Flip Status='in_progress' → 'committed' for the given session "
            "and/or every in-progress session created on or after "
            "--run-started-at. Idempotent."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--session-id",
        type=str,
        default=None,
        help="Specific ReportSessions.Id to commit (e.g. the spider's "
             "primary session). Optional.",
    )
    parser.add_argument(
        "--run-started-at",
        type=str,
        default=None,
        help="ISO timestamp of the workflow run start. Used to commit "
             "every in_progress session created on or after this point — "
             "covers all sessions belonging to this run.",
    )
    parser.add_argument(
        "--shard-date",
        type=str,
        default=None,
        help="YYYY-MM-DD (Asia/Singapore) shard date for the MovieClaim "
             "coordinator's commit_completed_movies call. Defaults to today; "
             "long-running sessions that crossed midnight should pass the "
             "date the spider used at task dispatch time.",
    )
    parser.add_argument(
        "--no-claim-commit",
        action="store_true",
        default=False,
        help="Skip the MovieClaim coordinator's commit_completed_movies "
             "call (for tests / one-off CLIs that don't have a coordinator "
             "configured).  The DB-side commit is unaffected.",
    )
    parser.add_argument(
        "--shadow-audit",
        action="store_true",
        default=None,
        help="Force shadow-audit drift comparison ON for pending sessions "
             "(Phase 2 verify path).  Default reads the JAVDB_PENDING_"
             "SHADOW_AUDIT env var (1=on).  Phase 3 keeps this flag-gated "
             "so the comparison can be ramped down once 1 week of clean "
             "drift data is on file.",
    )
    parser.add_argument(
        "--no-shadow-audit",
        action="store_true",
        default=False,
        help="Force shadow-audit drift comparison OFF, overriding the "
             "JAVDB_PENDING_SHADOW_AUDIT env var.",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    return parser.parse_args(argv)


def _shadow_audit_enabled(args: argparse.Namespace) -> bool:
    """Resolve whether the Phase 2 shadow-audit comparison should run.

    Precedence: explicit ``--no-shadow-audit`` > explicit ``--shadow-audit``
    > ``JAVDB_PENDING_SHADOW_AUDIT`` env var > default off.

    The shadow comparison is NOT cheap (it walks every Href in the
    session and recomputes the audit-path derived indicators), so the
    default-off posture is intentional.  Phase 2 runs it explicitly
    via the env var on TestIngestion; Phase 3 disables it once the
    drift baseline holds at zero for a full week.
    """
    if getattr(args, "no_shadow_audit", False):
        return False
    if getattr(args, "shadow_audit", None):
        return True
    raw = os.environ.get("JAVDB_PENDING_SHADOW_AUDIT", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _shadow_audit_drift(
    session_id: str,
    drain: Dict[str, Any],
) -> Dict[str, Any]:
    """Compare the live derived indicators against an audit-path replay.

    Returns ``{"derived_recompute_drift": int, "derived_drift_samples":
    [hrefs]}``.  The implementation walks every Href that appears in
    this session's pending tables (or in the drain dict, when the
    pending rows have already been deleted), and for each one re-runs
    the audit-path derived-indicator computation in-process.  Any Href
    whose recomputed (PerfectMatchIndicator, HiResIndicator) differs
    from the value that ``_commit_one_movie`` actually wrote to live
    counts as a drift sample.

    The comparison is best-effort: any exception is downgraded to
    drift=0 with the error captured in ``derived_drift_error`` so the
    metric still emits.
    """
    from javdb.storage.db import (
        get_db,
        HISTORY_DB_PATH,
    )

    drift = 0
    samples: List[str] = []
    error: Optional[str] = None
    try:
        with get_db(HISTORY_DB_PATH) as conn:
            try:
                rows = conn.execute(
                    "SELECT mh.Id AS Id, mh.Href AS Href, "
                    "       mh.PerfectMatchIndicator AS pmi, "
                    "       mh.HiResIndicator AS hri "
                    "FROM MovieHistory mh "
                    "WHERE mh.SessionId=?",
                    (session_id,),
                ).fetchall()
            except Exception as exc:  # noqa: BLE001
                return {
                    "derived_recompute_drift": 0,
                    "derived_drift_samples": [],
                    "derived_drift_error": (
                        f"shadow_audit_select_failed: {exc}"
                    ),
                }
            for row in rows:
                movie_id = int(row["Id"])
                want_perfect = bool(
                    conn.execute(
                        "SELECT 1 FROM TorrentHistory t1 "
                        "JOIN TorrentHistory t2 "
                        "  ON t1.MovieHistoryId=t2.MovieHistoryId "
                        "WHERE t1.MovieHistoryId=? "
                        "AND t1.SubtitleIndicator=1 "
                        "AND t1.CensorIndicator=0 "
                        "AND t2.SubtitleIndicator=1 "
                        "AND t2.CensorIndicator=1",
                        (movie_id,),
                    ).fetchone()
                )
                want_hires = bool(
                    conn.execute(
                        "SELECT 1 FROM TorrentHistory "
                        "WHERE MovieHistoryId=? AND ResolutionType >= 2560",
                        (movie_id,),
                    ).fetchone()
                )
                got_perfect = bool(int(row["pmi"] or 0))
                got_hires = bool(int(row["hri"] or 0))
                if want_perfect != got_perfect or want_hires != got_hires:
                    drift += 1
                    if len(samples) < 5:
                        samples.append(row["Href"])
    except Exception as exc:  # noqa: BLE001
        error = f"shadow_audit_failed: {exc}"

    out: Dict[str, Any] = {
        "derived_recompute_drift": drift,
        "derived_drift_samples": samples,
    }
    if error is not None:
        out["derived_drift_error"] = error
    return out


def _append_commit_pending_verify_record(
    session_id: str,
    *,
    drain: Optional[Dict[str, Any]],
    final_status: Optional[str],
    write_mode: str,
    commit_attempts: int,
    commit_duration_ms: Optional[int],
    shadow_audit: bool,
) -> Dict[str, Any]:
    stats_read_error = False
    try:
        stats = HistoryRepo().pending_session_stats(session_id)
    except Exception:
        logger.warning(
            "Failed to read pending stats for session %s; "
            "emitting pending verify record with stats_read_error=true.",
            session_id,
            exc_info=True,
        )
        stats = {}
        stats_read_error = True
    shadow_audit_result = (
        _shadow_audit_drift(session_id, drain or {})
        if shadow_audit and final_status == "committed"
        else None
    )
    record = build_pending_verify_record(
        session_id,
        source="commit_session",
        write_mode=write_mode,
        final_status=final_status,
        drain=drain,
        stats=stats,
        commit_attempts=commit_attempts,
        commit_duration_ms=commit_duration_ms,
        shadow_audit_enabled=shadow_audit,
        shadow_audit_result=shadow_audit_result,
        stats_read_error=stats_read_error,
    )
    attach_run_identity(record, session_id)
    append_jsonl_record(record)
    write_github_output(
        pending_residual_count=record[F_PENDING_RESIDUAL_COUNT],
        pending_applied_count=record[F_PENDING_APPLIED_COUNT],
        commit_attempts=record[F_COMMIT_ATTEMPTS],
    )
    return record


def _own_run_sessions() -> Optional[Set[str]]:
    """Session ids stamped with *this* workflow run's identity.

    Returns ``None`` when no run identity is available (local dev —
    sessions are created with ``RunId`` NULL and there are no concurrent
    peer runs to defend against), which callers read as "don't restrict".

    Lookup failures **propagate**. An empty set means "this run genuinely
    owns no other session" and legitimately skips the whole window; a
    failed lookup means we don't know, and silently collapsing the two
    would drop this run's own sibling sessions on the floor — they'd sit
    ``in_progress`` until the 48h stale sweep rolled them back. The
    caller decides how loud that is.
    """
    run_id = os.environ.get("GITHUB_RUN_ID") or None
    if not run_id:
        return None
    raw_attempt = os.environ.get("GITHUB_RUN_ATTEMPT")
    try:
        attempt = int(raw_attempt) if raw_attempt else None
    except ValueError:
        attempt = None
    return {
        str(sid)
        for sid in SessionLifecycleRepo().find_sessions_by_run(run_id, attempt)
    }


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    setup_logging(log_level=args.log_level)

    logger.info(
        "Commit-session CLI invoked: session_id=%s run_started_at=%s",
        args.session_id, args.run_started_at,
    )

    try:
        init_db()
    except Exception as e:
        logger.error("Failed to init DB: %s", e)
        return 1

    targets: Set[int] = set()
    ownership_lookup_failed = False
    if args.session_id is not None:
        targets.add(args.session_id)

    since = normalize_run_started_at(args.run_started_at)
    if since:
        # Resolve run ownership FIRST: it answers "which sessions are
        # this run's" directly, by identity, where the window scan only
        # approximates it by creation time. That ordering also gives the
        # window scan something to fall back on.
        #
        # A failed ownership lookup always ends in a non-zero exit — an
        # ERROR line inside a green run protects nothing, and the sibling
        # sessions we could not identify stay ``in_progress`` until the
        # (now genuinely applying) 48h stale sweep rolls them back. With an
        # explicit ``--session-id`` we still commit that one first: a
        # ``committed`` session is shielded from the failure cleanup, so
        # its writes land even though the step goes red.
        try:
            own = _own_run_sessions()
        except Exception as e:
            logger.error(
                "Failed to look up this run's sessions (RunId=%s): %s. "
                "Cannot tell which in-window sessions belong to this run; "
                "any sibling session is left in_progress and will be rolled "
                "back by the 48h stale sweep unless committed manually.",
                os.environ.get("GITHUB_RUN_ID"), e,
            )
            if args.session_id is None:
                close_db()
                return 1
            ownership_lookup_failed = True
            own = set()

        # commit_session has stricter window-scan semantics than the
        # shared session helper: a DB hiccup with no
        # explicit ``--session-id`` is a hard error (exit 1) so an
        # operator notices, but with an explicit id we still try to
        # commit it. Call find_in_progress_sessions directly so the
        # helper's "swallow-and-warn" default doesn't downgrade the
        # no-explicit-id error path.
        try:
            window_sessions = SessionLifecycleRepo().find_in_progress_sessions(
                since=since,
            )
        except Exception as e:
            if args.session_id is not None:
                # Don't fall back to the explicit session alone: this run's
                # other sessions would be left in_progress for the 48h stale
                # sweep to roll back, losing their staged writes. Ownership
                # already told us exactly which sessions those are, and the
                # per-session logic below no-ops on the committed ones.
                window_sessions = sorted(own) if own else []
                logger.warning(
                    "Failed to look up in-progress sessions since %s: %s; "
                    "falling back to this run's %d session(s) by RunId "
                    "(explicit session_id=%s)",
                    since, e, len(window_sessions), args.session_id,
                )
            else:
                logger.error(
                    "Failed to look up in-progress sessions since %s: %s",
                    since, e,
                )
                close_db()
                return 1
        for sid in window_sessions:
            if own is not None and str(sid) not in own:
                logger.info(
                    "Skipping session %s found in the --run-started-at "
                    "window: it belongs to another workflow run "
                    "(GITHUB_RUN_ID=%s). Committing another run's live "
                    "session strands everything it stages afterwards.",
                    sid, os.environ.get("GITHUB_RUN_ID"),
                )
                continue
            targets.add(sid)

    if not targets:
        logger.info(
            "No in-progress sessions to commit (none provided and none "
            "found in window since %s)", since,
        )
        close_db()
        return 0

    committed: List[int] = []
    skipped: List[int] = []
    failed_commits: List[int] = []
    pending_drains: List[dict] = []
    for sid in sorted(targets):
        # Ingestion Perfect Rollback (Phase 2): pending-mode sessions
        # need their staged rows promoted into the live MovieHistory /
        # TorrentHistory tables BEFORE the Status flip; otherwise the
        # downstream rollback CLI sees a 'committed' row with leftover
        # PendingMovie/TorrentHistoryWrites and the live tables miss
        # all of this session's writes.  ``db_commit_session_history``
        # itself walks in_progress → finalizing → committed and is
        # idempotent, so calling it on an already-committed pending
        # session is a no-op.  Audit-mode sessions skip the call so
        # the legacy upsert + audit log path is unaffected.
        pre = read_session_pre_state(sid)
        if pre.read_failed:
            # Unknown WriteMode must not take the no-drain path: flipping a
            # pending session to 'committed' without draining strands its
            # Pending*HistoryWrites behind rollback / stale-cleanup shields.
            logger.error(
                "Cannot read pre-commit state of session %s; refusing commit",
                sid,
            )
            failed_commits.append(sid)
            _emit_event("SessionFailed", session_id=str(sid),
                        entity_type="session", entity_id=str(sid))  # ADR-036
            continue
        write_mode = pre.write_mode
        sess_status = pre.status
        # ADR-035 site-contract gate: refuse to commit on critical parser drift.
        # Fail-open: a sentinel error must never block the commit pipeline.
        try:
            _verdict = _sentinel_evaluate(str(sid))
        except Exception:
            logger.warning(
                "Site-contract sentinel evaluation failed for session %s; "
                "treating as non-critical (fail-open).", sid, exc_info=True,
            )
            _verdict = None
        if _verdict is not None and _verdict.critical:
            logger.error(
                "Site-contract drift gate: critical drift for session %s "
                "(%d finding(s)); refusing commit (FailureReason=site_drift).",
                sid, len(_verdict.findings),
            )
            failed_commits.append(sid)
            _emit_event("SessionFailed", session_id=str(sid),
                        entity_type="session", entity_id=str(sid))  # ADR-036
            if write_mode == 'pending':
                _append_commit_pending_verify_record(
                    sid,
                    final_status='finalizing',
                    drain=None,
                    write_mode=write_mode,
                    commit_attempts=1,
                    commit_duration_ms=None,
                    shadow_audit=_shadow_audit_enabled(args),
                )
            continue
        drain: Optional[Dict[str, Any]] = None
        commit_started_at: Optional[float] = None
        commit_duration_ms: Optional[int] = None
        drained_pending_session = False
        if write_mode == 'pending' and sess_status != 'committed':
            try:
                # Rejected torrents the uploader could not unstage (BFR-052 #12).
                retry_failed_unstages(str(sid))
                # Acquisition 'queued' rows the uploader could not write (BFR-052).
                retry_failed_queued(str(sid))
                commit_started_at = time.monotonic()
                drain = HistoryRepo().commit_session(sid)
                drained_pending_session = True
                commit_duration_ms = int(
                    (time.monotonic() - commit_started_at) * 1000,
                )
                drain['session_id'] = sid
                pending_drains.append(drain)
                if drain.get("residual_cleanup"):
                    logger.info(
                        "Pending session cleanup (already committed): id=%s "
                        "residual_deleted=%d",
                        sid, drain.get("pending_deleted", 0),
                    )
                else:
                    logger.info(
                        "Pending session committed: id=%s mode=%s drain=%s",
                        sid, write_mode, drain,
                    )
            except Exception as e:
                logger.error(
                    "db_commit_session_history failed for pending session "
                    "%s: %s", sid, e,
                )
                failed_commits.append(sid)
                _emit_event("SessionFailed", session_id=str(sid),
                            entity_type="session", entity_id=str(sid))  # ADR-036
                # Phase 2 verify: emit a verify line on failure too so the
                # email pipeline knows commit attempted but did not finish.
                if write_mode == 'pending':
                    _append_commit_pending_verify_record(
                        sid,
                        drain=None,
                        final_status='finalizing',
                        write_mode=write_mode,
                        commit_attempts=1,
                        commit_duration_ms=(
                            int((time.monotonic() - commit_started_at) * 1000)
                            if commit_started_at else None
                        ),
                        shadow_audit=_shadow_audit_enabled(args),
                    )
                continue
        try:
            n = transition(sid, "committed")
        except Exception as e:
            logger.error("Failed to commit session %s: %s", sid, e)
            failed_commits.append(sid)
            _emit_event("SessionFailed", session_id=str(sid),
                        entity_type="session", entity_id=str(sid))  # ADR-036
            if write_mode == 'pending':
                _append_commit_pending_verify_record(
                    sid,
                    drain=drain,
                    final_status='finalizing',
                    write_mode=write_mode,
                    commit_attempts=1,
                    commit_duration_ms=commit_duration_ms,
                    shadow_audit=_shadow_audit_enabled(args),
                )
            continue
        if n > 0 or drained_pending_session:
            committed.append(sid)
            _emit_event("SessionCommitted", session_id=str(sid),
                        entity_type="session", entity_id=str(sid))  # ADR-036
        else:
            # Already committed — that's fine, idempotent.
            skipped.append(sid)
        # ADR-035: commit went through — this run's fills are now
        # baseline-eligible.  Best-effort; never fail the commit on this.
        try:
            _sentinel_mark_committed(str(sid))
        except Exception:
            logger.warning(
                "Site-contract sentinel mark_committed failed for %s",
                sid, exc_info=True,
            )
        if write_mode == 'pending':
            # Phase 2 verify: emit one line per pending session whose
            # commit actually went through (committed or no-op idempotent).
            _append_commit_pending_verify_record(
                sid,
                drain=drain,
                final_status='committed',
                write_mode=write_mode,
                commit_attempts=1,
                commit_duration_ms=commit_duration_ms,
                shadow_audit=_shadow_audit_enabled(args),
            )

    # Phase-1 — promote each session's MovieClaim stages to committed
    # AFTER the DB row flips.  Run for the union of (committed,
    # skipped == already_committed) so a re-invocation of this CLI on
    # a partially-committed run still tidies up the coordinator side.
    claim_commit_summaries: List[dict] = []
    if not args.no_claim_commit:
        claim_commit_summaries = fanout_movie_claim(
            sorted(set(committed) | set(skipped)),
            operation="commit",
            shard_date=args.shard_date,
        )

    summary = {
        "run_started_at": args.run_started_at,
        "session_id": args.session_id,
        "committed": committed,
        "already_committed_or_missing": skipped,
        "failed_commits": failed_commits,
        "movie_claim_commits": claim_commit_summaries,
        "pending_session_drains": pending_drains,
        "ownership_lookup_failed": ownership_lookup_failed,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    logger.info(
        "Commit done: committed=%d already_committed_or_missing=%d failed=%d "
        "claim_commits=%d",
        len(committed), len(skipped), len(failed_commits),
        len(claim_commit_summaries),
    )

    close_db()
    if failed_commits:
        return 1
    if ownership_lookup_failed:
        # The explicit session is committed (and thus shielded from the
        # failure cleanup), but we never established which other sessions
        # this run owns. Go red so an operator looks before the stale
        # sweep silently rolls the unidentified ones back.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
