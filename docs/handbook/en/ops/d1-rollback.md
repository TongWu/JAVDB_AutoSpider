# D1 Workflow Rollback (Pending mode)

For backup recoverability checks in isolated disposable D1 targets, see [D1 backup restore rehearsals](d1-rehearsal.md).

This document is the operator's reference for rolling back partial Cloudflare D1 (and SQLite) writes after a pipeline run fails midway. It covers:

- The **pending** write path, now the only supported history write mode.
- What each table looks like after the migration.
- The automatic `cleanup-on-failure` job in `DailyIngestion.yml` / `AdHocIngestion.yml`.
- The manual `RollbackD1.yml` workflow.
- A "Re-run failed jobs" safety matrix telling you when GitHub's native retry button is safe to press without first running a rollback.
- Direct CLI usage and retired audit-mode historical context.
- Phase 3 alerting + ADR-006 **alert-and-pause** (`pending_session_verify`, Health Snapshot, `pipeline_paused_until`). The legacy audit auto-fallback was retired by ADR-006 PR-D on 2026-05-16; critical alerts now pause the pipeline instead of degrading to audit mode.
- The 6-step pre-promotion validation playbook.
- **Appendix A** — archived legacy audit context. Audit Mode, audit tables, and AuditArchive tooling are retired by ADR-005.

> ADR-005 retirement (2026-05-22): the `WriteMode='audit'` write path, `MovieHistoryAudit` / `TorrentHistoryAudit` tables, audit replay branch, and AuditArchive tooling are removed. Legacy `audit` requests fall back to `pending`.

> Ingestion Perfect Rollback — `MovieHistory` / `TorrentHistory` are only mutated at commit time. Spider / detail / qb_uploader / pikpak_bridge stage every write into `PendingMovieHistoryWrites` / `PendingTorrentHistoryWrites`; a successful run drains those rows into the live tables in one pass; a failure deletes the staged rows instead of replaying them.

> Every workflow run that performs D1 writes is now logically tied to a single `ReportSessions.Id` — the **session_id** — *and* a `(RunId, RunAttempt)` pair derived from `GITHUB_RUN_ID` / `GITHUB_RUN_ATTEMPT`. Rollback can be addressed by either; the run identity is the primary lookup path because it finds every session of the run even when the spider never printed its session id. It reads `ReportSessions`, so a session whose row is already gone is not found again.

## Table of Contents

- [TL;DR](#tldr)
- [D1 Recovery Outbox](#d1-recovery-outbox)
- [Transient D1 outage handling (circuit breaker)](#transient-d1-outage-handling-circuit-breaker)
- [Strategy summary (Pending only)](#strategy-summary-pending-only)
  - [Why audit tables for history? *(historical only)*](#why-audit-tables-for-history-historical-only)
  - [SessionId generation (2026-05-08+)](#sessionid-generation-2026-05-08)
  - [Rollback CLI lookup precedence](#rollback-cli-lookup-precedence)
  - [Pending cleanup on commit](#pending-cleanup-on-commit)
  - [Smoke-test cleanup strategy](#smoke-test-cleanup-strategy)
  - [`(RunId, RunAttempt, CsvFilename)` invariant](#runid-runattempt-csvfilename-invariant)
- [Session lifecycle](#session-lifecycle)
- [Automatic cleanup-on-failure](#automatic-cleanup-on-failure)
- [Manual rollback workflow (`RollbackD1.yml`)](#manual-rollback-workflow-rollbackd1yml)
- ["Re-run failed jobs" safety matrix](#re-run-failed-jobs-safety-matrix)
- [Direct CLI usage](#direct-cli-usage)
  - [Incident-response tooling (one-shot scripts)](#incident-response-tooling-one-shot-scripts)
  - [Marking a session committed manually](#marking-a-session-committed-manually)
- [Retired audit table forensics](#retired-audit-table-forensics)
- [Drift handling](#drift-handling)
  - [ADR-009 drift diagnosis and guarded apply](#adr-009-drift-diagnosis-and-guarded-apply)
- [Schema migration](#schema-migration)
- [Pending mode (current default)](#pending-mode-current-default)
  - [Pending state machine](#pending-state-machine)
  - [Cleanup dispatch matrix (Phase 3)](#cleanup-dispatch-matrix-phase-3)
  - [Pending mode metrics (`pending_session_verify`)](#pending-mode-metrics-pending_session_verify)
  - [Email Pending Mode Verification + Health Snapshot](#email-pending-mode-verification--health-snapshot)
  - [Alert + pause (`.publish-config.yml`) — ADR-006 PR-D](#alert--pause-publish-configyml--adr-006-pr-d)
  - [Operator recovery SOP](#operator-recovery-sop)
- [Validation playbook (dev branch — Phase 3, 6 steps)](#validation-playbook-dev-branch--phase-3-6-steps)
- [File pointers](#file-pointers)
- [Appendix A — Retired legacy audit fallback](#appendix-a--retired-legacy-audit-fallback)
  - [A.1 Timeline](#a1-timeline)
  - [A.2 What "deprecated" means in practice](#a2-what-deprecated-means-in-practice)

## TL;DR

- **Failed run?** Don't touch anything. The `cleanup-on-failure` job runs automatically on `DailyIngestion` / `AdHocIngestion` and undoes uncommitted D1 writes for that run.
- **Need to manually clean up?** Run the `Rollback D1 Session` workflow with `dry_run=true` to preview, then re-run with `dry_run=false`.
- **Lost the session_id?** Pass `run_id` + `attempt` (the failed run's GitHub identity) — the rollback CLI's primary lookup path finds every session of that run whose `ReportSessions` row still carries its `RunId`/`RunAttempt`. The RollbackD1 workflow also needs `run_started_at` when `session_id` is blank. `run_started_at` is still accepted as a fallback time-window scan: without `--include-orphaned` it is used only when `session_id` / `run_id` found nothing, and then keeps only that run's sessions (RunId-less sessions are skipped; target them with `session_id`). `--include-orphaned` makes the scan unconditional and unfiltered (the legacy sweep is opt-in to avoid clobbering sibling sessions).
- **Cross-day reject:** the CLI refuses any candidate session whose `DateTimeCreated` predates `--run-started-at` by more than one hour. This prevents the 2026-05-08 incident class where a stale `--session-id` accidentally pointed at a session from a prior day. Pass `--force` to override.
- **Successful runs are protected.** Any session marked `Status='committed'` is refused for rollback unless `force=true` is set. If pending-table residue remains after a crash, `db_resume_finalizing_session` / `db_commit_session_history` cleans it without re-running live-table upserts.
- **Stale-session cron:** [`StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml) runs daily at 02:00 UTC and unwinds any session stuck `in_progress` for more than 48h, tagging them `FailureReason='stale_timeout'`. The same job now also calls `apps.cli.db.sweep_claim_stages` to clean up Phase-1 orphaned `staged_complete{}` entries on the MovieClaim Durable Object (cutoff 6h by default, server-floored to ≥ 1h). Its 90-day configuration-snapshot retention deletion targets Operations D1 only: it applies on the schedule and on manual `all` or `operations` apply runs; manual `history` and `reports` scopes only preview snapshot expiry and do not mutate Operations D1.
- **MovieClaim cross-session rollback safety (Phase 1):** detail-page completions are now staged per-session on the MovieClaim DO before they enter the permanent `completed_committed[]` list. `apps.cli.db.commit_session` promotes the stage on success; `apps.cli.db.rollback` calls `rollback_staged_movies` (up to 3 attempts in total, `--claim-rollback-attempts`) after the DB rollback, for the sessions whose rollback did not fail (with `--apply` and without `--no-claim-rollback`). A failed peer session no longer blocks an ad-hoc retry on the same href in another session — only `completed_committed[]` does. See [`docs/handbook/zh/self-hoster/proxy-coordinator.md` §15.2](../../zh/self-hoster/proxy-coordinator.md) for the protocol and `JAVDB_AutoSpider.wiki/Cross-Runner-State.md` §2.3 for the runtime semantics.

For a structured advisory before deciding whether rollback is safe, run the ADR-026 diagnosis assistant:

```bash
python3 -m apps.cli.ops.diagnose_run --run-id <run_id> --attempt <attempt> --session-id <session_id> --workflow-result failure --json
```

The assistant is read-only and does not replace the rollback safety matrix.

ADR-026 remediation proposals may point to this rollback SOP, but they do not replace the safety matrix. An `approved` proposal means an operator accepted the recommendation; it does not mean rollback has run or that the rollback CLI can skip its own checks.

---

## D1 Recovery Outbox

ADR-010 adds `reports/D1/d1_recovery_outbox.jsonl` for safe, recoverable D1 write failures. In `STORAGE_BACKEND=d1`, queued outbox work is diagnostic only: the write still fails. In `STORAGE_BACKEND=dual`, safe operations may queue for recovery, but the related session cannot be committed until its `history:SESSION_ID` ordering key drains. If the outbox entry itself cannot be written durably, the write or commit still fails. Dead-lettered work also blocks its ordering key.

This diagnostic-only-but-commit-gating behavior is the operator-facing form of ADR-042's write-class boundary: a recovery record can **block** an authoritative commit, but it never **upgrades** a failed write into a success. See [ADR-042](../../../design/_archive/ADR-042-D1-Atomic-Commit-Boundaries/ADR-042-d1-atomic-commit-boundaries.md).

Inspect pending work:

```bash
python3 -m apps.cli.db.d1_recovery inspect
```

Replay one ordering key:

```bash
python3 -m apps.cli.db.d1_recovery replay --ordering-key 'history:SESSION_ID'
```

Replay every non-dead-lettered key:

```bash
python3 -m apps.cli.db.d1_recovery replay --all
```

Compact replayed work:

```bash
python3 -m apps.cli.db.d1_recovery compact
```

### Journal concurrency and durability boundary

The recovery outbox is safe for concurrent local producers and compactors only
when every writer uses the supported recovery helpers or the recovery CLI.
`append_event` and compaction take an exclusive POSIX advisory lock on the
stable sidecar `d1_recovery_outbox.jsonl.lock`; compaction holds it from the
active-file snapshot through the processed-history append and active-file
replacement. A successful append is acknowledged only after its JSONL data is
flushed and synchronized to disk, so an acknowledged queued event cannot be
omitted by a concurrent supported compaction and continues to block its
ordering key.

This boundary is per outbox on a filesystem with reliable POSIX `flock`, atomic
rename, and file/directory synchronization (the supported macOS and GitHub
Actions Linux local filesystems). It does not turn separate runner filesystems
into one shared journal. Do not edit, copy over, or truncate either JSONL while
replay or compaction is running; use the recovery CLI instead. Readers can
observe the complete active journal immediately before or after replacement,
never a partially written replacement. Where `flock` is unavailable (Windows),
the helpers lock the same sidecar with a one-byte `msvcrt` range lock and skip
directory synchronization; that platform is outside this documented boundary,
and a platform with neither lock primitive refuses the append.

If a process is interrupted before active-file replacement, pending work stays
in the active journal and is not reported as replayed. The processed history
can contain duplicate completed history from an interrupted compaction; inspect
the active outbox and resume through the CLI rather than deleting journal data.

### Startup Replay

`D1_STARTUP_REPLAY_ENABLED=1` drains non-dead-lettered recovery work when the process first opens a D1 or Dual connection. Automatic startup replay is bounded by [`D1_STARTUP_REPLAY_MAX_ORDERING_KEYS=25`](../../../../javdb/storage/db/_db_connection.py#L108) and [`D1_STARTUP_REPLAY_MAX_EVENTS_PER_KEY=100`](../../../../javdb/storage/db/_db_connection.py#L109) in `javdb/storage/db/_db_connection.py` (`_STARTUP_REPLAY_MAX_ORDERING_KEYS_DEFAULT` / `_STARTUP_REPLAY_MAX_EVENTS_PER_KEY_DEFAULT`). The same behavior can be run manually:

```bash
python3 -m apps.cli.db.d1_recovery startup-drain
```

Startup replay is opt-in and bounded by the recovery outbox state. If replay sends an event to `dead_lettered`, leave the workflow stopped, inspect the ordering key, and repair or abandon that event before retrying the session commit.

## Transient D1 outage handling (circuit breaker)

ADR-056 wraps every D1 database connection in a per-endpoint circuit breaker. The breaker absorbs transient 5xx brownouts without crashing a run and fails fast when D1 does not recover within the configured window.

**How it trips:**
- Each D1 database (keyed by endpoint URL) has its own breaker.
- `D1_BREAKER_TRIP_THRESHOLD` (default `3`) consecutive transient 5xx responses trip the breaker **OPEN**.
- Permanent errors (non-retriable status codes) are not counted — they pass through immediately.

**While OPEN — pause, probe, resume:**
- All D1 callers for that database pause and wait.
- One elected prober issues a `SELECT 1` health check every `D1_BREAKER_PROBE_INTERVAL_SEC` (default `5.0` s).
- After `D1_BREAKER_HALF_OPEN_SUCCESSES` (default `1`) successful probes the breaker closes and all waiting callers resume automatically.

**Fail-fast after timeout:**
- If D1 does not recover within `D1_BREAKER_MAX_OPEN_SEC` (default `900` s / 15 min), the breaker raises a terminal `D1CircuitOpenError`.
- This error crashes the run into the existing `cleanup-on-failure` rollback — same terminal semantics as before, just resilient to short brownouts.
- `D1CircuitOpenError` is deliberately **not** a `D1TransientError`, so it bypasses the recovery outbox and does not worsen [BFR-020](../../../design/BFR-020-D1-Recovery-Outbox-Replay-After-Rollback/BFR-020-d1-recovery-outbox-replay-after-rollback.md).
- A one-shot run (spider / CLI / Actions) exits on the terminal raise, so the breaker is effectively permanent there. A long-lived process (e.g. the `apps/api` backend on D1) survives the raise: its cached breaker re-arms to CLOSED automatically after one more `D1_BREAKER_MAX_OPEN_SEC` cooldown, so a recovered D1 is retried instead of the process self-locking until restart.

**Operational note — recovery/cleanup workflows:**
`RollbackD1.yml`, `StaleSessionCleanup.yml`, and the DailyIngestion `cleanup-on-failure` step set `D1_BREAKER_MAX_OPEN_SEC` from the repository variable `D1_BREAKER_MAX_OPEN_SEC_RECOVERY` (default `120` s) so a failed run surfaces quickly. Ingestion jobs keep the 900 s default (they have a 6-hour headroom window).

**Environment variables:**

| Env var | Type | Default | Description |
|---|---|---|---|
| `D1_CIRCUIT_BREAKER_ENABLED` | `bool` | `true` | Master on/off switch (parsed by `_env_bool`; accepts `1`/`true`/`yes`/`on`). Read at breaker construction time; set `false` to disable entirely. |
| `D1_BREAKER_TRIP_THRESHOLD` | `int` | `3` | Consecutive transient 5xx responses required to trip the breaker OPEN. |
| `D1_BREAKER_PROBE_INTERVAL_SEC` | `float` | `5.0` | Interval in seconds between `SELECT 1` health-check probes while OPEN. |
| `D1_BREAKER_MAX_OPEN_SEC` | `int` | `900` | Maximum seconds the breaker stays OPEN before raising `D1CircuitOpenError` (15 min). Recovery/cleanup workflows override this to `120` via `D1_BREAKER_MAX_OPEN_SEC_RECOVERY`. |
| `D1_BREAKER_HALF_OPEN_SUCCESSES` | `int` | `1` | Number of successful probes required to close the breaker and resume normal traffic. |
| `D1_INTERNAL_ERROR_FLOOR_SEC` | `float` | `2.0` | Minimum backoff floor (seconds) for inner-retry delays on D1 code-7500 internal errors. |

See [ADR-056](../../../design/ADR-056-D1-Transport-Circuit-Breaker/ADR-056-d1-transport-circuit-breaker.md) for design rationale and [BFR-020](../../../design/BFR-020-D1-Recovery-Outbox-Replay-After-Rollback/BFR-020-d1-recovery-outbox-replay-after-rollback.md) for the recovery-outbox interaction.

## Strategy summary (Pending only)

The original X3 audit hybrid plan in `.cursor/plans/d1_workflow_rollback_plan_*.plan.md` is preserved for reference; Phase 3 (`.cursor/plans/ingestion_perfect_rollback_2152bae2.plan.md`) layered the Pending write path on top — that path is now the **default** for `MovieHistory` / `TorrentHistory`.  Each table is rolled back the way that's cheapest for it:

| Table family | Rollback technique | Schema additions |
|---|---|---|
| `ReportMovies`, `ReportTorrents`, `ReportSessions`, `SpiderStats`, `UploaderStats`, `PikpakStats` | Cascade-delete by `SessionId` (these four FK children declare `REFERENCES ReportSessions(Id)`); refuse to delete `ReportSessions` rows whose `Status='committed'` | `ReportSessions.Status TEXT DEFAULT 'in_progress'`; `CommittedAt TEXT` is stamped on successful commit; Phase 3 added `WriteMode` and the `finalizing` value to `Status` |
| `MovieHistory`, `TorrentHistory` (Pending mode — Phase 3 default) | All writes stage into `PendingMovie/TorrentHistoryWrites` first; commit recomputes derived fields once and UPSERTs live in one pass; rollback `DELETE`s the staged rows for `Status='in_progress'` and `db_resume_finalizing_session` for `Status='finalizing'`. No audit replay needed. | `PendingMovieHistoryWrites` and `PendingTorrentHistoryWrites` tables (each with explicit application-generated snowflake `Seq`, `ApplyState`, `SessionId` / `RunId` / `RunAttempt`) |
| `MovieHistory`, `TorrentHistory` (retired audit fallback) | Retired by ADR-005. `JAVDB_HISTORY_WRITE_MODE=audit` no longer enables audit replay; it falls back to pending. | Audit tables and archive/cleanup tooling removed. |
| `DedupRecords`, `InventoryAlignNoExactMatch` | Delete session-scoped rows. `DedupRecords` soft-delete/orphan updates first snapshot their pre-image into `DedupRecordsRollback_<session_id>`, so rollback restores pre-existing rows and deletes rows created by the failed session | `SessionId` on each table; per-session `DedupRecordsRollback_<session_id>` backup table |
| `RcloneInventory` | Per-session staging table → atomic D1 batch swap. A failed scan drops staging; the live table never sees a half-written scan | `RcloneInventoryStaging_<session_id>` (created/dropped per run) |
| `PipelineEvent`, `RunEventSummary`, `RunEventSummaryAppliedEvent`, `ParseRunFieldFill`, `OpsIncidents`, `AcquisitionOutcome`, `EmailNotificationHistory`, `PikpakHistory` | **NOT rolled back** — their session id is *provenance*, not an ownership pointer. Cascading a rollback into these would be a bug: it would drop the failed run's own record or orphan a live external resource from its tracker. `PipelineEvent` (ADR-036) records the `SessionFailed` event itself; `RunEventSummary` and its `RunEventSummaryAppliedEvent` idempotency ledger are replay-rebuildable projections; `ParseRunFieldFill` is ADR-035 enrichment off the Pending→Commit path; `OpsIncidents` is the run's own failure diagnosis; `AcquisitionOutcome` (ADR-033 D10 — *bypasses session/rollback*) is keyed by `qb_hash`, so the torrent really sits in qB and the reconcile loop must keep tracking it; `EmailNotificationHistory` logs emails actually sent; `PikpakHistory` records PikPak tasks and qB deletes (with files) that really happened, including the `submitted` rows that track a live PikPak task and a paused qB torrent (never delete those by hand). None carry an FK to `ReportSessions`, so they never violate `foreign_key_check`. The coverage guard `tests/unit/test_rollback_table_coverage.py` forces every new session-tagged table into either this row or a cascade row | `*.session_id` / `*.SessionId` (provenance only) |

### Why audit tables for history? *(historical only)*

`MovieHistory` and `TorrentHistory` are upserted (a row may be touched many times across many runs). Plain `DELETE WHERE SessionId=...` is wrong — it would erase rows another run is correctly maintaining.

The audit tables capture, *before* every write:

- `Action` — `INSERT`, `UPDATE`, or `DELETE`
- `OldRowJson` — full JSON snapshot of the previous row state (for `UPDATE` / `DELETE`)
- `SessionId` — the run that performed the change
- `RunId` / `RunAttempt` (added 2026-05-08) — the GitHub Actions workflow run that owns the audit row, so rollback can address by run identity even if the `ReportSessions` row is missing.

Replaying these in reverse `Id` order (highest first) cleanly unwinds every change made by a single session, while leaving rows that were last modified by other sessions alone (logged as `drift_skipped`).

ADR-005 obsoletes this approach: the Pending write path recomputes derived fields at commit time inside a single transaction, removing the need for a per-mutation audit trail. The audit tables and replay path are no longer part of the current schema.

### SessionId generation (2026-05-08+)

`ReportSessions.Id` is **no longer** allocated by the per-backend AUTOINCREMENT counter. The application generates the id itself via [`generate_session_id()`](../../../../javdb/storage/db/_db_session.py):

```python
# Format: YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS
# (UTC, microsecond precision, per-process random 16-bit tag, monotonic 16-bit counter)
dt = datetime.fromtimestamp(us / 1_000_000, tz=timezone.utc)
ts = dt.strftime("%Y%m%dT%H%M%S") + f".{us % 1_000_000:06d}Z"
candidate = f"{ts}-{tag_hex}-{counter:04x}"
```

The same TEXT id is INSERTed explicitly on both backends. Why:

- Under `STORAGE_BACKEND=dual`, SQLite and D1 each maintain their own AUTOINCREMENT counter; any past asymmetric INSERT (one side committed, the other failed) leaves them permanently out of sync.
- `DualCursor.lastrowid` returns whichever backend the cursor wraps. Trusting it as `SessionId` for downstream tables is what caused the 2026-05-08 incident: the SQLite-side allocated `Id=332`, but on D1 `Id=332` was a stale row from a 2026-05-07 workflow, and the spider tagged its history writes with `SessionId=332`. The rollback CLI later saw 145 audit rows spanning 35 hours and refused to roll most of them back as drift.
- See [`javdb/migrations/d1/2026_05_08_sessionid_decouple.md`](../../../../javdb/migrations/d1/2026_05_08_sessionid_decouple.md) for the migration writeup.

A guard in [`javdb/storage/dual_connection.py`](../../../../javdb/storage/dual_connection.py) (`DualCursor.for_write`) raises `DualWriteIdMismatchError` if any future code path attempts to INSERT into a guarded table (`APPLICATION_GENERATED_ID_TABLES`) without supplying an explicit Id and the two backends disagree on `lastrowid`.

### Rollback CLI lookup precedence

The CLI ([`apps/cli/db/rollback.py`](../../../../apps/cli/db/rollback.py)) walks three sources in order, unioning the results:

1. **`--session-id`** (most specific). Targets that one session and **does not expand** into a window scan unless `--include-orphaned` is set.
2. **`--run-id` + `--attempt`** (primary path for run-aware lookups). Calls `db_find_sessions_by_run` against `ReportSessions`.
3. **`--run-started-at` window scan** (legacy fallback). Only consulted when `--include-orphaned` is set OR when no other source yielded any session id. In that implicit fallback, when `--run-id` is given, only in-window sessions whose `RunId` matches this run (and `--attempt`, if given) are targeted — it re-finds this run's own sessions when the by-run lookup failed quietly. A concurrent run's session and RunId-less sessions (created without `GITHUB_RUN_ID`, e.g. a local run) are skipped; target them with `--session-id` or `--include-orphaned`. This is the same own-RunId rule `commit_session` applies. `--include-orphaned` keeps the unfiltered window.

Cross-day sanity filter: every candidate session's `DateTimeCreated` is checked against `--run-started-at`. Sessions older than `run_started_at - 1h` are refused (`exit code 2`) unless `--force` is set.

### Pending cleanup on commit

Once `db_mark_session_committed` or `db_finish_commit_session` flips a session to `Status='committed'`, it also stamps `CommittedAt` for duration reporting, and the rollback CLI refuses to roll it back (without `--force`). If a crash leaves pending-table rows behind after the status flip, the committed-session branch only deletes pending-table residue and does not re-run live-table upserts.

For an intentional `drop_pending` commit:

- Delete both staged history table families through the history storage boundary before marking `ReportSessions` committed through the reports storage boundary.
- D1-capable connections submit those deletes as one history batch. If that deletion fails, the reports status is left unchanged and the same session can be retried.
- In non-strict dual mode, a newly recorded D1 failure from this authoritative history batch aborts the local mirror transaction and refuses the reports transition.
- In D1-only and dual mode, a history-delete response returned after a transport retry also fails closed: the first attempt may have committed, so its exact deleted count is unknown. Reports stays at its legal prestate, and the SQLite history transaction rolls back. A later explicit retry can converge the mirror with scoped no-op D1 deletes and report its own truthful `pending_dropped: 0`; it cannot recover the previous call's lost count. Ordinary response-bearing deletes still report authoritative D1 counts. Once the session is committed, replay preserves late Pending rows and the original commit timestamp.
- After history deletion succeeds, `commit_session` also requires the reports status transition to land on authoritative D1. A newly recorded reports D1 failure rolls back that SQLite status update to `in_progress` or `finalizing`; retry sees the already-deleted history rows, performs scoped no-op deletes, and attempts the reports transition again.
- SQLite is only a mirror in D1 or dual mode and is never the authority for this decision.

### Smoke-test cleanup strategy

`TestIngestion.yml` runs the spider on every push/PR and **must** exercise the full dual-write path (otherwise it can't catch D1 / SQLite drift, schema-migration regressions, `DualWriteIdMismatchError` triggers, etc. before they reach the production DailyIngestion / AdHocIngestion runs). To prevent mock rows from accumulating in production, every TestIngestion run is paired with a guaranteed cleanup:

* **Spider runs in dual mode** (same `STORAGE_BACKEND` / `STORAGE_MODE` as production). It does **not** auto-commit — the spider entrypoint never calls `db_mark_session_committed`, so all sessions it creates stay `Status='in_progress'`.
* **`always()`-runs cleanup step** at the end of the job calls `apps.cli.db.rollback --run-id $GITHUB_RUN_ID --attempt $GITHUB_RUN_ATTEMPT --run-started-at "$RUN_STARTED_AT" --scope all --failure-reason "$ROLLBACK_REASON" --apply`. The rollback CLI uses the `(RunId, RunAttempt)` query to find every sibling session created by this run (TestIngestion runs both Daily and AdHoc spiders, each with a distinct CSV → distinct session, both rolled back together) and deletes pending rows or resumes finalizing sessions. Only if that query finds nothing does the `--run-started-at` window fallback run, keeping only this run's own sessions (RunId-less sessions are skipped).
* **Verification steps** run after the rollback (also `always()`) and **fail the workflow** if any row tagged to this `(RunId, RunAttempt)` remains unresolved in the current tables. A leftover row means the rollback machinery has a bug; surfacing it fast is the whole point of TestIngestion.

The `JAVDB_FORBID_DB_WRITES=1` kill switch in `config_helper.py` (`db_writes_forbidden()` → forces `storage_backend='sqlite'` / `storage_mode='csv'`, plus a `RuntimeError` guard inside `db_create_report_session`) remains available as opt-in infrastructure for any unit test or local script that genuinely needs zero-DB execution. **TestIngestion does not engage it** because doing so would skip the very D1 / dual-write code paths the smoke test is supposed to exercise.

### `(RunId, RunAttempt, CsvFilename)` invariant

A partial UNIQUE index `uq_reportsessions_runidentity_csv` on `ReportSessions(RunId, RunAttempt, CsvFilename) WHERE Status='in_progress' AND RunId IS NOT NULL` enforces the real invariant at the DB layer: **no two in-progress sessions can share the same CSV in the same workflow run**. Any path that tries to double-INSERT (re-entry, dual-write `lastrowid` drift, manual SQL) fails with `sqlite3.IntegrityError`. Resolved (committed/failed) sessions are intentionally excluded so the same CSV can be re-ingested in a future attempt; legacy rows where `RunId IS NULL` are also excluded for backwards compatibility. The application-layer helper `db_find_in_progress_session_ids_for_run_csv` is now defence-in-depth — it surfaces a structured error message before the INSERT, and it covers the local-dev `RunId IS NULL` case the index intentionally skips. Sibling sessions in the same `(RunId, RunAttempt)` with **different CSV filenames** are fully legitimate (DailyIngestion runs the TodayTitle spider and an AdHoc URL spider in sequence); `cleanup-on-failure` rolls all siblings back together via `--run-id`.

---

## Session lifecycle

```text
db_create_report_session()       →  Status='in_progress'  (every D1 write tagged)
              │
              ▼
       (workflow runs)
              │
       ┌──────┴──────┐
       │             │
   success        failure
       │             │
       ▼             ▼
 db_mark_session_   db_rollback_session()
 committed()        ├─ Status='failed' (non-committed)
       │            ├─ DELETE … WHERE SessionId=?
       ▼            ├─ DELETE Pending*HistoryWrites (finalizing → resume)
  Status='committed' └─ DROP staging table
```

- cleanup-on-failure / RollbackD1 roll back `Status='in_progress'` sessions, resume pending `finalizing` sessions to `committed`, and touch `committed` sessions only with `--force`.
- `Status='committed'` rows are immutable (`db_rollback_session` raises `ValueError` unless `force=True`).
- `Status='failed'` is a debug breadcrumb — for non-committed sessions, it's set by `db_rollback_session` *before* the deletes so a partially-failed rollback leaves the row in a recognisable state for follow-up.

---

## Automatic cleanup-on-failure

Each ingestion workflow now has a job:

```yaml
cleanup-on-failure:
  needs: [setup, run-pipeline]
  if: ${{ always() && needs.setup.outputs.paused != 'true' && (needs.run-pipeline.result == 'failure' || needs.run-pipeline.result == 'cancelled') }}
  steps:
    - name: Roll back uncommitted D1 writes
      run: |
        python3 -m apps.cli.db.rollback \
          --run-id "${{ github.run_id }}" \
          --attempt "${{ github.run_attempt }}" \
          --run-started-at "${{ needs.setup.outputs.pipeline_workflow_run_started_at }}" \
          --scope all \
          --apply \
          --session-id "${{ needs.run-pipeline.outputs.session_id }}"   # if known
```

What it does:

1. Resolves the target sessions. `--session-id` and `--run-id` are used first. The `--run-started-at` window (`Status='in_progress'` and `DateTimeCreated >= run_started_at`) is scanned when `--include-orphaned` is set or when neither of them yielded a session, so without `--include-orphaned` an explicit `--session-id` is never unioned with the window. In that implicit fallback, `--run-id` keeps only sessions whose `RunId` matches (and `--attempt`, if given); a concurrent run's session and RunId-less sessions (created without `GITHUB_RUN_ID`, e.g. a local run) are skipped — target them with `--session-id` or `--include-orphaned`. With `--include-orphaned` the window is always scanned, unioned with the explicit targets, and not filtered by run identity — so preview with `--dry-run` before `--apply`.
2. For each session, runs the rollback orchestration (reports → operations → history).
3. Flags each `in_progress` session `Status='failed'` (with `FailureReason`) before its rows are deleted; pending `finalizing` sessions are resumed to `committed` instead.
4. Uploads `logs/rollback.log` (artifact: `rollback-log`, retention: 14 days).

If the spider failed before `db_create_report_session` returned an id, the session row may still exist: the INSERT can reach D1 before a later step fails, and a D1 rollback cannot undo an applied request. That row carries this run's `RunId`, so the `--run-id` lookup normally finds and rolls it back, but a lookup can miss it (e.g. in dual mode a failed D1 read falls back to SQLite, and a CLI run with no targets exits 0). Only when that lookup finds nothing does the window fallback run; with `--run-id` it re-finds only this run's own in-window sessions (it covers a by-run lookup that failed quietly), and RunId-less sessions need `--session-id` or `--include-orphaned`. Check `rollback.log`, and confirm on D1 that no `in_progress` session with this run's `RunId`/`RunAttempt` is left.

> **Safety guarantee:** the cleanup job uploads a separate `rollback-log` artifact and never touches `Status='committed'` sessions, so a parallel run that just succeeded is never disturbed and operators can reliably locate rollback evidence.

The companion **Mark sessions as committed** step runs at the end of `run-pipeline`'s success path (`if: ${{ success() }}`), after `spider`, `qb_uploader`, `qb_file_filter`, `pikpak_bridge`, and `dedup` have had their turn. The optional `qb_file_filter` / `pikpak_bridge` / `dedup` steps keep `continue-on-error: true`, so their failures do not prevent the session from being protected once the required steps (`spider`, `qb_uploader`) have succeeded. Their outcomes still reach the run email while the run stays green:

- A failed `pikpak_bridge` step (exit 1 = systemic failure) marks the email `FAILED`.
- A failed `qb_file_filter` or `dedup` step (non-zero exit) makes the subject `⚠ DEGRADED` with a header naming the step.
- Nothing to filter, nothing pending, or a lease held elsewhere exits 0 and stays `✓ SUCCESS`.

---

## Manual rollback workflow (`RollbackD1.yml`)

For incident response, ad-hoc cleanup, or rolling back a specific session you know about, dispatch the **Rollback D1 Session** workflow from the Actions tab.

**Inputs:**

| Input | Default | Notes |
|---|---|---|
| `session_id` | (blank) | Pass `ReportSessions.Id` to include a specific run. |
| `run_id`, `attempt` | (blank) | Passed to the CLI as `--run-id` / `--attempt`: finds that run's sessions whose `ReportSessions` row still carries its `RunId`, and restricts the `run_started_at` window fallback to that run. |
| `run_started_at` | (blank) | ISO timestamp lower bound; scans in-progress sessions in that window only when `session_id` and `run_id` found no session (with `run_id`, only that run's sessions are kept; RunId-less sessions are skipped). It is never unioned with an explicit `session_id`; this workflow does not pass `--include-orphaned`. |
| `scope` | `all` | One of `all`, `reports`, `operations`, `history`. |
| `dry_run` | `true` | **Always preview first.** |
| `force` | `false` | Set only when you really need to roll back a `Status='committed'` session. Logs a `::warning::`. |
| `log_level` | `INFO` | `DEBUG` is useful when debugging a rollback. |
| `runner` | `self-hosted` | `ubuntu-latest` for CF-hosted SQLite-only runs. |

**Standard SOP:**

```text
1. Open Actions → Rollback D1 Session → Run workflow.
2. Fill in either:
   - session_id  (preferred — exact target), or
   - run_started_at  (e.g. 2026-05-04T19:30:00Z; everything in_progress
     after this point is rolled back).
3. Leave dry_run=true on the first run. Inspect the JSON summary in the
   "Run rollback" step + the rollback-log artifact.
4. If the diff matches expectations, dispatch again with dry_run=false.
5. Confirm via Actions logs that drift_total=0 (no concurrent-run drift).
   If drift_total>0, see "Drift handling" below.
```

The workflow's **concurrency group** is `rollback-d1`, so two operators can't accidentally run rollbacks in parallel.

---

## "Re-run failed jobs" safety matrix

GitHub's native **Re-run failed jobs** button is convenient, but only safe for steps that are idempotent or which run *after* a successful cleanup. Use this matrix before clicking it:

| Pipeline step | Safe to re-run directly? | Why |
|---|---|---|
| `setup` | ✅ Yes | Pure config bootstrap; no DB writes. |
| `run-pipeline` → Step 1 (spider) | ⚠️ Only after cleanup | Spider stages `MovieHistory` / `TorrentHistory` writes (Pending tables) and writes `ReportSessions/Movies/Torrents`. Re-running without rollback creates a duplicate session and double-writes. |
| `run-pipeline` → Step 2 (qb_uploader) | ⚠️ Only after cleanup | Adds torrents to qBittorrent (external side-effect) and writes `UploaderStats` keyed by `SessionId`. Without cleanup you'll re-upload already-added torrents and duplicate stats rows. |
| `run-pipeline` → Step 2.5 (qb_file_filter) | ✅ Yes | `continue-on-error: true`, idempotent qB pause/delete operations. |
| `run-pipeline` → Step 3 (pikpak_bridge) | ⚠️ Only after cleanup | Calls PikPak API (external side-effect) and appends `PikpakHistory` / `PikpakStats`. Rollback keeps `PikpakHistory`. Re-running is safe: a torrent already moved to PikPak is gone from qB, and a pending task is found again through its `submitted` row. |
| `run-pipeline` → Step 4 (rclone_dedup) | ✅ Mostly | `continue-on-error: true`; rclone purge is idempotent on already-deleted paths (an rclone `directory not found` counts as purged, logged at WARNING, but only when every rclone error line is `directory not found`; the executor first confirms the `RCLONE_FOLDER_PATH` folder exists on the remote as a folder and exits 1 without purging when it does not). Rollback now restores pre-existing `DedupRecords` rows that were soft-deleted by the failed session and deletes newly-created rows. |
| `Mark sessions as committed` | ✅ Yes | Idempotent UPDATE; second run is a no-op. |
| `cleanup-on-failure` | ✅ Safe; check the target | Re-running only this job keeps `run-pipeline`'s outputs from the previous attempt. If that attempt output a `session_id`, the re-run passes it as `--session-id` and targets that one session only. The `--run-id`/`--attempt` lookup and the `--run-started-at` fallback use the *new* `(RunId, RunAttempt)`, so any other session from the previous attempt (or every session, when no `session_id` was output) is not targeted, and the job can exit 0. After the re-run, check `rollback.log`, then query D1 directly for `in_progress`/`finalizing` sessions with the previous attempt's `RunId` and `RunAttempt`. If any remain, run **Rollback D1 Session** with `run_id=<id>`, `attempt=<previous attempt>` and `run_started_at=<previous attempt's start time or earlier>` (or an explicit `session_id`), dry-run first. A later `run_started_at` makes the cross-day guard refuse sessions created more than 1 hour before it. |
| `email-notification` / `commit-results` | ✅ Yes | No DB writes. |

**Rule of thumb:** if Re-run failed jobs would re-execute Step 1, 2, or 3, run **Rollback D1 Session** first (or wait for the automatic `cleanup-on-failure` job), *then* re-run.

---

## Direct CLI usage

When operating from a developer machine or a terminal session on the runner:

```bash
# Dry-run preview (no DB writes):
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001

# Apply the rollback:
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --apply

# Roll back by GitHub run identity (preferred — works without the session id):
python3 -m apps.cli.db.rollback --run-id 12345 --attempt 1 --apply

# Time-window scan: with only --run-started-at it already runs (unfiltered, no run identity);
# --include-orphaned also scans when --session-id/--run-id are given and unions the results:
python3 -m apps.cli.db.rollback --run-started-at 2026-05-04T00:00:00Z --include-orphaned --apply

# Partial scope (history only: delete Pending* rows, or resume a finalizing session):
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --scope history --apply

# Force rollback of a committed session (DANGEROUS):
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --force --apply

# Override cross-day reject for a deliberately ancient session:
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --run-started-at 2026-05-04T00:00:00Z --force --apply
```

**Exit codes:**

- `0` — success / dry-run completed cleanly
- `2` — refused: session has `Status='committed'` and `--force` was not passed, OR a pending `finalizing` session under `--no-auto-resume-finalizing` (only refused when `--scope` is `reports`, `history` or `all`), OR a candidate session predates `--run-started-at` by more than 1 hour (cross-day reject — pass `--force` to override), OR `--run-started-at` could not be parsed
- `3` — could not connect to D1 / SQLite
- `4` — partial failure or rollback drift, or refusals of different kinds in one run (a committed / `finalizing` refusal plus a cross-day reject); inspect the JSON summary and logs

The CLI prints a JSON summary at the end with per-table counts; pipe it to `jq` for inspection. Drift / orphan_pruned counters are also appended to `reports/D1/d1_drift.jsonl` and (under GitHub Actions) `$GITHUB_OUTPUT` so downstream steps and email notifications can react.

### Incident-response tooling (one-shot scripts)

For the rare situation where history tables are corrupted or D1 and SQLite need reconciliation:

```bash
# 1. Pull every business table from D1 down into local sqlite (default dry-run):
python3 -m apps.cli.db.sync_d1_to_sqlite           # report what would change
python3 -m apps.cli.db.sync_d1_to_sqlite --apply   # actually overwrite reports/*.db

# Retired audit cleanup/archive scripts were removed by ADR-005 PR-4.
```

`sync_d1_to_sqlite` is a manual incident-response tool (don't wire into cron). The recurring stale-session cleanup lives in [`StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml) and uses [`apps.cli.db.cleanup_stale_in_progress`](../../../../apps/cli/db/cleanup_stale_in_progress.py).

### Marking a session committed manually

If a session legitimately succeeded but the workflow died in a non-DB-writing post-step (e.g. email step), you can flip `Status` manually:

```bash
python3 -m apps.cli.db.commit_session --session-id 20260504T193000.123456Z-0001-0001
```

`commit_session` is idempotent and ignores already-committed rows.

---

## Retired audit table forensics

> Phase 4 contract: the audit tables are **historical-session forensics only**. No new sessions append rows to them — the Pending write path is the default. Since ADR-005 the tables themselves are gone (see [Appendix A](#appendix-a--retired-legacy-audit-fallback)), so audit rows can only be queried on a pre-retirement backup; the retired `apps/cli/db/audit_archive.py` cron pruned anything > 30 days old every Monday.

The `MovieHistoryAudit` and `TorrentHistoryAudit` tables were dropped by ADR-005 (migration `v14`); `db_rollback_session` no longer replays or deletes audit rows. The audit queries below only work against a pre-retirement backup.

```sql
-- What did session 20260504T193000.123456Z-0001-0001 do to MovieHistory?
SELECT Id, TargetId, Action, DateTimeCreated, OldRowJson
FROM MovieHistoryAudit
WHERE SessionId = '20260504T193000.123456Z-0001-0001'
ORDER BY Id;

-- All sessions still pending rollback:
SELECT Id, ReportType, ReportDate, DateTimeCreated, Status
FROM ReportSessions
WHERE Status = 'in_progress'
ORDER BY DateTimeCreated;

-- Per-session write volume (audit-row count):
SELECT SessionId, COUNT(*) AS movie_changes
FROM MovieHistoryAudit
GROUP BY SessionId
ORDER BY movie_changes DESC;
```

`OldRowJson` is the full pre-write row state as JSON (column → value). For `Action='INSERT'` it's `NULL` (nothing existed before). For `UPDATE` and `DELETE` it's the pre-image used during rollback restore.

---

## Drift handling

A "drift" event was logged by the retired audit replay whenever rollback couldn't safely undo a change because another run had since touched the same row. Pending-mode history rollback only deletes the session's own `Pending*` rows (or resumes a `finalizing` session) and reports no drift, so `drift_total` is expected to stay `0`. The historical causes were:

- A concurrent ingestion run upserted the same `MovieHistory.Href` after the failed run did.
- A manual SQL fix changed the row's `SessionId` after the audit row was written.
- The audit row references a row that was already deleted by a different rollback.

When `drift_total > 0`:

1. Read the warning lines from the rollback log — they include the table name and the conflicting row's `Id`.
2. Decide whether the concurrent run's data is more recent (usually yes — leave the drift in place).
3. Do not expect a re-run of `apps.cli.db.rollback --scope history --session-id <id> --apply` to undo the concurrent run: it only deletes this session's `Pending*` rows or resumes a `finalizing` session, and no longer replays audit rows.

The CLI exits with code `4` to surface partial failures so an operator notices.

### ADR-009 drift diagnosis and guarded apply

Use `drift_diagnose` when `pending_session_verify`, rollback logs, or email alerts report pending-table residue after a committed session. Diagnose mode is read-only by default:

```bash
python3 -m apps.cli.db.drift_diagnose --since 24
python3 -m apps.cli.db.drift_diagnose --since 24 --json
```

Only a `SAFE_TO_APPLY` verdict allows manual apply. The apply path re-runs diagnosis at execution time, refuses every non-`SAFE_TO_APPLY` state, and is allowed to delete only orphan pending rows scoped by this predicate:

```sql
SessionId = ? AND ApplyState = 'pending'
```

After confirming the session id and current verdict, run:

```bash
python3 -m apps.cli.db.drift_diagnose --apply --session-id <SessionId>
```

- **Prohibition:** Do not invoke `--apply` automatically from GitHub Actions, email notification, or alert-handling code.
- **Allowed behavior:** Actions and email may report the suggested operator command, but must not execute it.
- **Gate conditions:** Require manual diagnosis and approval before any operator command mutates data.

---

## Schema migration

If you upgraded from a pre-X3 build, run the bundled migrations to add the new columns and audit tables (migration `v14` later dropped the audit tables):

```bash
# Local SQLite — migration is automatic on db init (forward-compat ALTERs).
python3 -m apps.cli.db.migration --backup

# Cloudflare D1 — apply the SQL bundle:
wrangler d1 execute history    --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_history.sql
wrangler d1 execute reports    --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_reports.sql
wrangler d1 execute operations --file=javdb/migrations/d1/2026_05_04_add_rollback_columns_operations.sql

# 2026-05-08 follow-up: add (RunId, RunAttempt, FailureReason) columns
# so rollback can address sessions by GitHub run identity. See
# javdb/migrations/d1/2026_05_08_sessionid_decouple.md for the rationale.
wrangler d1 execute reports --file=javdb/migrations/d1/2026_05_08_add_run_identity_columns_reports.sql
wrangler d1 execute history --file=javdb/migrations/d1/2026_05_08_add_run_identity_columns_history.sql
```

After migration, `db.SCHEMA_VERSION == 14`. The `_ensure_rollback_columns` helper inside `init_db` adds the columns on subsequent boots if a partial migration occurred.

---

## Pending mode (current default)

`ReportSessions.WriteMode` (added 2026-05-09) selects the dispatch path for cleanup-on-failure and the stale-session cron. The default is **`pending`**, and ADR-005 retired the legacy audit path. `JAVDB_HISTORY_WRITE_MODE=audit` is treated as a legacy request and falls back to pending. See [ADR-006](../../../design/_archive/ADR-006-Pending-Mode-Rollout/ADR-006-pending-mode-default-rollout.md) for the design rationale.

### Pending state machine

```
in_progress ─(db_begin_finalize)─▶ finalizing ─(db_finish_commit)─▶ committed
     │                                  │
     │                                  └─(idempotent resume)─▶ finalizing ─▶ committed
     │
     └─(rollback DELETE pending)─▶ failed
```

- `db_stage_history_write` writes to `PendingMovie/TorrentHistoryWrites` instead of `MovieHistory` / `TorrentHistory`.
- `db_load_history_snapshot` reads `committed live + this session's pending overlay` so the in-progress process always sees its own writes without polluting other concurrent sessions.
- `db_commit_session_history` walks every distinct `Href` in the session, locks per-`Href`, recomputes `PerfectMatchIndicator` / `HiResIndicator`, UPSERTs the live row, and finally `DELETE`s every applied pending row.
- `db_resume_finalizing_session` is the idempotent re-entry: a workflow that crashed mid-finalize is driven to `committed` rather than rolled back.

### Cleanup dispatch matrix (Phase 3)

| `WriteMode` | `Status` | Cleanup-on-failure action | Stale-session cron action |
|---|---|---|---|
| `pending` | `in_progress` | `DELETE FROM PendingMovie/TorrentHistoryWrites WHERE SessionId=?`, no audit replay | Same |
| `pending` | `finalizing` | **`db_resume_finalizing_session`** drives session to `committed` (default `--auto-resume-finalizing`) | Scheduled run passes `--no-resume-finalizing`: not resumed, reported as `needs_manual_review`. A manual dispatch resumes it only with `apply=true` (the default `apply=false` is a dry-run). Never rolled back |
| `pending` | `committed` | Refused — re-runs / retries skip these | Skipped (only `in_progress`/`finalizing` candidate) |

### Pending mode metrics (`pending_session_verify`)

Both `apps.cli.db.commit_session` (every pending-mode commit) and `apps.cli.db.rollback` (every pending-mode rollback / resume) emit one `pending_session_verify` JSONL record to `reports/D1/d1_drift.jsonl` per session they handle. Fields:

- `session_id`, `run_id`, `run_attempt`, `write_mode`, `final_status`, `source` (`commit_session` or `rollback`).
- `pending_staged_count` (how many rows ever entered the pending tables for this session).
- `pending_applied_count` (how many converted to live).
- `pending_residual_count` (rows still `ApplyState='pending'` after the run — **must be 0**).
- `commit_attempts` (1 for first-pass; ≥ 2 if any resume_commit happened).
- `commit_duration_ms`, `hrefs_processed`, `movies_upserted`, `torrents_upserted`, `torrents_deleted`.
- `derived_recompute_drift` + `derived_drift_samples` (only populated when `JAVDB_PENDING_SHADOW_AUDIT=1` — Phase 2 toggle, kept gated in Phase 3 so the comparison can be ramped down once a clean week is on file).
- `cleanup_path_mismatch_count`, `staged_claim_orphan_count`. MovieClaim rollback failures are not in this record; see the `movie_claim_rollback_failures` row in the [operator recovery SOP](#operator-recovery-sop).
- `stats_read_error` (true when the commit / rollback verifier could not read pending-table stats; treated as data unavailable, not as confirmed zero residue).

The same file also receives `stale_session_cleanup` and `rollback_summary` records; downstream consumers filter by `kind`.

### Email Pending Mode Verification + Health Snapshot

The email step ([`javdb/integrations/notify/email.py`](../../../../javdb/integrations/notify/email.py)) now reads `reports/D1/d1_drift.jsonl`, restricts to `pending_session_verify` records owned by `$GITHUB_RUN_ID` / `$GITHUB_RUN_ATTEMPT`, and renders a **Pending Mode Verification** body block listing every pending session's counts. Any threshold violation flags the row inline (`[CRITICAL]` / `[ALERT]`) and prefixes the email subject:

- **Soft alert** (subject `[PENDING-ALERT] (...)`) — `commit_attempts > Phase3_max`, `staged_claim_orphan_count > 0`, or `final_status='finalizing'`.
- **Critical alert** (subject `[PENDING-PAUSE] (...)`, was `[PENDING-ROLLBACK-AUTO]` pre-ADR-006) — `pending_residual_count > 0`, `derived_recompute_drift > 0`, `cleanup_path_mismatch_count > 0`, or `stats_read_error=true`. Also engages the [alert + pause](#alert--pause-publish-configyml--adr-006-pr-d) below.

A **Health Snapshot** block follows the per-session table when [`apps/cli/db/pending_health.py`](../../../../apps/cli/db/pending_health.py) has produced `reports/D1/pending_health_24h.json`. Both DailyIngestion and AdHocIngestion call this aggregator before `Run Email Notification` so the snapshot covers the trailing 24h of pending sessions, plus stale-cron resume successes / failures.

Phase 2 thresholds remain available via the env var `JAVDB_PENDING_ALERT_PHASE=2` — useful for the TestIngestion canary while it warms up.

### Alert + pause (`.publish-config.yml`) — ADR-006 PR-D

A **critical** pending alert in DailyIngestion / AdHocIngestion runs the `Alert + pause on critical pending alert (ADR-006)` step in the email job. It calls [`apps/cli/db/pending_alert.py`](../../../../apps/cli/db/pending_alert.py) which writes (or extends):

```yaml
# ADR-006 pause marker — written by apps/cli/db/pending_alert.py.
pipeline_paused_until: '2026-05-17T07:00:00+00:00'
pipeline_paused_reason: 'DailyIngestion run 12345: pending_residual_count=2 session=67890'
```

into `.publish-config.yml`, then commits + pushes the change. The **next** scheduled or manually-dispatched ingestion run hits the new `Pipeline pause gate (ADR-006)` step in the `setup` job, sees the marker is still in the future, and short-circuits: every downstream job (`run-pipeline`, `cleanup-on-failure`, `email-notification`, `commit-results`) gates on `needs.setup.outputs.paused != 'true'` and is skipped. The workflow exits cleanly so cron doesn't perma-flag it as failing.

**Why pause instead of fallback?** Per [ADR-006](../../../design/_archive/ADR-006-Pending-Mode-Rollout/ADR-006-pending-mode-default-rollout.md) §D3, the legacy audit auto-fallback silently degraded Pending Mode failures into a working-but-different state, removing pressure to fix the underlying bug. Pausing forces an operator to acknowledge and investigate before the pipeline resumes — incidents stay visible.

The window is 24h. To resume:

1. Investigate the alert (root cause is in `reports/D1/d1_drift.jsonl` for that run).
2. Fix the underlying bug.
3. Delete the `# ADR-006 pause marker` block from `.publish-config.yml` (or `git revert` the auto-commit that engaged it).
4. Commit + push. The next run picks up normally.

If left untouched, the marker auto-expires after 24h and the pipeline resumes — but only do this if the root cause is verifiably resolved, since the next run will re-trigger the same alert.

### Operator recovery SOP

| Symptom | Look for | Fix |
|---|---|---|
| Email subject `[PENDING-ALERT]` only | `commit_attempts`, `staged_claim_orphan_count`, or finalizing flag in body | Inspect `reports/D1/d1_drift.jsonl`; usually transient (Worker lease timeout). No automatic action. |
| Email subject `[PENDING-PAUSE]` (was `[PENDING-ROLLBACK-AUTO]` pre-ADR-006) | `pending_residual_count`, `derived_recompute_drift`, `cleanup_path_mismatch_count`, `stats_read_error` | Pipeline paused for 24h via `pipeline_paused_until` in `.publish-config.yml`. Investigate the root cause in `reports/D1/d1_drift.jsonl`, fix it, then delete the pause marker (or `git revert` the auto-commit). Letting the marker expire without fixing the bug just queues the same alert for the next run. |
| Session reported `needs_manual_review` by StaleSessionCleanup | A `finalizing` pending session older than `--max-age-hours`. The cron deliberately does **not** resume these: the resume replays a ≥48h-old payload over the live tables and can overwrite rows a later run has since re-scraped | Check for conflicts first (see the `pending_residual_count > 0` row above), then resume by hand, one session at a time: `python3 -m apps.cli.db.commit_session --session-id <id> --shadow-audit --log-level DEBUG`. Resist dispatching StaleSessionCleanup with `apply` ticked as a shortcut — it takes no session id, so it resumes every eligible stale session at once (only the scheduled run passes `--no-resume-finalizing`), replaying any you have not conflict-checked. If 3 attempts still fail, stop and investigate: the rollback CLI cannot abandon a `finalizing` session — `python3 -m apps.cli.db.rollback --session-id <id> --no-auto-resume-finalizing --apply` only refuses it (listed in `failed_sessions`, exit `2`) and leaves it `finalizing`. |
| MovieClaim rollback failed (`MovieClaim rollback gave up for session=…` ERROR line in the `rollback-log` artifact; locally, non-empty `movie_claim_rollback_failures` in the `rollback_summary` record — CI does not persist that record) | Rollback CLI couldn't reach MovieClaim coordinator | Check coordinator health; the daily StaleSessionCleanup orphan sweep (02:00 UTC, stages older than 6h) will reconcile them. |
| `pending_residual_count > 0` on a `committed` session | Writes not confirmed applied — **drain, never delete** | ⚠ Never clear these rows. Both a manual `DELETE` and `db_commit_session_history` on a `committed` session take the committed-session branch, which deletes `ApplyState IN ('pending','applied')` **without applying anything** — unrecoverable if the writes never landed. Recover instead: `UPDATE ReportSessions SET Status='finalizing', CommittedAt=NULL WHERE Id=? AND Status='committed'`, then `python3 -m apps.cli.db.commit_session --session-id <id> --no-claim-commit`. Resume **one session at a time with `--session-id`** — do not reach for a manual StaleSessionCleanup dispatch instead: that workflow takes no session id, so ticking `apply` resumes *every* eligible stale session, replaying the ones you have not checked. **Two things `pending_residual_count` does *not* tell you.** (1) It is not proof the writes never landed: `_commit_session_bulk` UPSERTs the live tables in one batch and only marks `ApplyState='applied'` in a later one, so a failure between the two leaves applied data with `'pending'` rows. `'pending'` means *unconfirmed*, which is why deleting is never right — but the drain is a **replay**, and on an already-applied row it re-UPSERTs the old payload, overwriting `SessionId`, `DateTimeVisited`, actor fields and the torrent's `MagnetUri`/`Size`/`FileCount`/`ResolutionType`. (2) It counts only `ApplyState='pending'`, while the drain replays more than that — `_pending_distinct_hrefs` selects `ApplyState IN ('pending','applied')` from **both** pending tables, so `applied` residue is re-UPSERTed too, and `pending_marked_applied` in the drain output is measured against that larger set, not against `pending_residual_count`. **Mirror the drain's own scope in every pre-drain check.** Before draining a session more than a run or two old, check whether a later session has taken over any of the rows the drain will touch: `SELECT COUNT(*) FROM (SELECT Href FROM PendingMovieHistoryWrites WHERE SessionId=? AND ApplyState IN ('pending','applied') UNION SELECT Href FROM PendingTorrentHistoryWrites WHERE SessionId=? AND ApplyState IN ('pending','applied')) p JOIN MovieHistory m ON m.Href=p.Href WHERE m.SessionId<>?` (same session id for all three parameters). Narrowing this to one table, or to `ApplyState='pending'` alone, returns a false zero and sends you straight into the clobbering drain. Joining `MovieHistory` alone *is* enough on the live side, though: `TorrentHistory` has no `Href` column — it hangs off `MovieHistoryId … REFERENCES MovieHistory(Id)` — and the drain stamps `MovieHistory.SessionId` unconditionally for every `Href` it touches, torrent-only ones included, so a later session cannot take over the torrents without moving that column. Non-zero means the replay will regress those rows to this session's older payload — drain anyway only if that is acceptable (a re-scrape restores them), otherwise recover the affected `Href`s by re-scraping instead. Do **not** classify by whether the pending `Href`s exist in `MovieHistory`: that table is keyed by `Href` globally, so re-scraped movies are already present and the check returns a false "all applied". |

---

## Validation playbook (dev branch — Phase 3, 6 steps)

Before promoting Phase 3 to `main`, exercise every dispatch path once on `dev`:

1. **Happy path** — Dispatch `Daily Ingestion Pipeline` on `dev` with default settings. Expected outcomes:
   - Spider runs, every history write goes through `db_stage_history_write` (verify by querying `PendingMovieHistoryWrites WHERE SessionId=<sid>`).
   - `Mark sessions as committed` step runs `db_commit_session_history`; the session ends `Status='committed'`, `pending_residual_count=0`.
   - Email subject has **no** `PENDING-ALERT` prefix; the **Pending Mode Verification** block lists every metric green.
2. **In-progress fail** — In a dev workflow file, inject `exit 1` after `Step 1 - Run Spider`. Re-dispatch. Expected outcomes:
   - `cleanup-on-failure` job triggers; the rollback CLI dispatches via `_rollback_pending_in_progress` (visible in the JSON summary as `mode='rollback_pending'`).
   - `pending_staged_count > 0` and `pending_residual_count = 0` in the verify line.
   - Email body shows `final_status='failed'`, no critical alert.
3. **Finalizing fail** — In a dev workflow file, inject `kill -9` against the `Mark sessions as committed` step's Python process mid-run (or temporarily monkey-patch `db_finish_commit_session` to raise). Re-dispatch. Expected outcomes:
   - `cleanup-on-failure` discovers the session in `Status='finalizing'`, dispatches `db_resume_finalizing_session`, drives it to `committed`.
   - The `rollback-log` artifact shows the resume (`mode='resume_commit'`). Its verify record (`commit_attempts=2`) is written to `reports/D1/d1_drift.jsonl` on the `cleanup-on-failure` runner only; `email-notification` does not wait for that job, so this run's email does not show it.
4. **Soft alert does not pause** — Check locally (no workflow run needed): `pytest tests/unit/test_email_notification_p0.py -k resume_commit_attempts`. Expected outcomes:
   - `commit_attempts=2 > Phase3_max (1)` gives one `soft` alert (`[PENDING-ALERT]`).
   - `has_critical` is false, so **no** pause marker is written (soft alerts only annotate the subject).
5. **Forced critical alert (ADR-006 pause path)** — Temporarily monkey-patch `_commit_one_movie` on `dev` to write a wrong `PerfectMatchIndicator`, ensure `JAVDB_PENDING_SHADOW_AUDIT=1`. Re-dispatch. Expected outcomes:
   - Email subject prefixed `[PENDING-PAUSE]`.
   - `.publish-config.yml` gains a `pipeline_paused_until` block via the email job's `Alert + pause on critical pending alert (ADR-006)` step.
   - Re-dispatch immediately: `Pipeline pause gate (ADR-006)` in `setup` sees the future timestamp, emits `paused=true`, and every downstream job is skipped. The workflow run shows green with no spider/uploader/pikpak work performed.
6. **Manual recovery** — `git revert` the pause commit (or delete the `# ADR-006 pause marker` block manually) and dispatch once more. Expected outcomes:
   - `Pipeline pause gate (ADR-006)` reports `paused=false`; downstream jobs run normally.
   - Verify line is clean; email has no alert prefix.

If any of these six steps deviates from the expected outcome, **do not** promote Phase 3 to `main`. Capture the failing run's verify line + rollback log and open an issue.

> Legacy audit-mode validation is retired; Appendix A is retained only as historical context.

---

## File pointers

- CLI: [`apps/cli/db/rollback.py`](../../../../apps/cli/db/rollback.py), [`apps/cli/db/commit_session.py`](../../../../apps/cli/db/commit_session.py), [`apps/cli/db/cleanup_stale_in_progress.py`](../../../../apps/cli/db/cleanup_stale_in_progress.py)
- Core helpers: [`javdb/storage/db/__init__.py`](../../../../javdb/storage/db/__init__.py), [`_db_history_write.py`](../../../../javdb/storage/db/_db_history_write.py), [`_db_rollback.py`](../../../../javdb/storage/db/_db_rollback.py), [`_db_reports.py`](../../../../javdb/storage/db/_db_reports.py), [`_db_session.py`](../../../../javdb/storage/db/_db_session.py)
- Phase 3 scripts: [`apps/cli/db/pending_health.py`](../../../../apps/cli/db/pending_health.py), [`apps/cli/db/pending_alert_decision.py`](../../../../apps/cli/db/pending_alert_decision.py), [`apps/cli/db/pending_alert.py`](../../../../apps/cli/db/pending_alert.py) *(replaced the retired `pending_mode_auto_fallback.py` in ADR-006 PR-D)*
- Email integration: [`javdb/integrations/notify/email.py`](../../../../javdb/integrations/notify/email.py) (`_format_pending_verify_section`, `_evaluate_pending_alerts`, `_format_health_snapshot_section`)
- Workflows: [`.github/workflows/DailyIngestion.yml`](../../../../.github/workflows/DailyIngestion.yml), [`.github/workflows/AdHocIngestion.yml`](../../../../.github/workflows/AdHocIngestion.yml), [`.github/workflows/RollbackD1.yml`](../../../../.github/workflows/RollbackD1.yml), [`.github/workflows/StaleSessionCleanup.yml`](../../../../.github/workflows/StaleSessionCleanup.yml)
- Migrations: [`javdb/migrations/d1/2026_05_04_add_rollback_columns_*.sql`](../../../../javdb/migrations/d1/), [`javdb/migrations/d1/2026_05_09_add_pending_history_tables.sql`](../../../../javdb/migrations/d1/)
- Plan reference: `.cursor/plans/ingestion_perfect_rollback_2152bae2.plan.md` (historical, not in repo)

---

## Appendix A — Retired legacy audit fallback

> **Status** — retired by [ADR-005](../../../design/_archive/ADR-005-Db-Py-Retirement/ADR-005-db-py-retirement-and-repo-pattern.md) PR-4/PR-5 on 2026-05-22. `JAVDB_HISTORY_WRITE_MODE=audit` falls back to pending, the audit replay path is gone, and `MovieHistoryAudit` / `TorrentHistoryAudit` are no longer part of the current schema.

### A.1 Timeline

| Date | Event |
|---|---|
| 2026-05-04 | X3 audit hybrid lands on `main` as the default rollback strategy. |
| 2026-05-09 | Phase 0 / 1 / 2 — `PendingMovie/TorrentHistoryWrites` schema + pending-mode write path shipped behind `JAVDB_HISTORY_WRITE_MODE`. |
| 2026-05-11 | Phase 3 — Daily / AdHoc / TestIngestion default flips to `WriteMode='pending'`; audit fallback retained for emergency dispatch. |
| **2026-05-13** | **Phase 4 — Audit deprecation announced.** `db_upsert_history` emits `DeprecationWarning`; `JAVDB_AUDIT_WRITES_DISABLED` kill switch becomes available; `apps/cli/db/cleanup_stale_session_audits.py` flips to read-only; `apps/cli/db/audit_archive.py` cron starts running. |
| **2026-05-16** | **ADR-006 lands.** PR-A flips the Python `_resolve_write_mode` default from `'audit'` to `'pending'`. PR-C removes `audit` from `workflow_dispatch` input options on Daily / AdHoc. PR-D replaces the audit auto-fallback with an alert-and-pause gate (renames script, switches `.publish-config.yml` key from `pending_mode_disabled_until` to `pipeline_paused_until`). 30-day bake period begins. |
| *bake + ~30 days* | **ADR-005 D10 sign-off.** If bake metrics stay green (audit session count = 0, no orphan audits, pause-script trigger count ≤ 1/month), ADR-005 PR-1 starts. |
| *after ADR-005 PR-5* | **Hard retirement.** `_resolve_write_mode('audit')` logs a warning and falls back to `'pending'`; rollback CLI's audit-replay branch removed; audit tables dropped from new SQLite + D1 schemas (`MovieHistoryAudit` / `TorrentHistoryAudit` drop via migration `v14`). |

### A.2 What "deprecated" means in practice

- `db_upsert_history()` emitted `DeprecationWarning` on every call during the deprecation window (it has since been removed with the audit path) — direct callers must migrate to `save_parsed_movie_to_history` (which auto-stages under `WriteMode='pending'`; an explicit `audit` request now falls back to `pending`).
- The `JAVDB_AUDIT_WRITES_DISABLED=1` env var (added 2026-05-13 in the retired `javdb/storage/db/db.py`) turns every audit-row INSERT into a no-op while still letting `MovieHistory` / `TorrentHistory` UPSERTs land. Default is `0` because the audit fallback still needs audit rows during the deprecation window; flip to `1` once every workflow has been verified to run pending-only.
- `MovieHistoryAudit` / `TorrentHistoryAudit` were dropped (migration `v14`), and rollback no longer replays audit rows: for a legacy session whose `WriteMode` is not `pending`, `apps.cli.db.rollback --scope history` logs a warning and skips the history scope (`mode='skipped'`, `reason='audit_retired'`).
- The destructive cleanup helper `apps/cli/db/cleanup_stale_session_audits.py` is now strictly read-only — passing `--apply` logs a deprecation warning and silently degrades to dry-run.

### A.3 Audit-archive cron (`AuditArchive.yml`, retired)

Runs every Monday at 04:00 UTC (12:00 Asia/Singapore). Default mode is dry-run; an operator promotes to `apply=true` through `workflow_dispatch` once a week's worth of dry-run reports look sane.

The cron prunes audit rows whose owning `ReportSessions` row is older than `--older-than-days` (default 30) and falls into one of three buckets:

1. `committed_expired` — owning session is `Status='committed'` (the inline prune in `db_mark_session_committed` failed to fire, usually due to a transient D1 error during the success-path step).
2. `failed_expired` / `in_progress_expired` / `finalizing_expired` — owning session is in a non-committed state but is past the archival window. The stale-session cron has already had several chances to drive it to a resolved state, so the audit rows can be reaped.
3. `orphan_session` — owning `ReportSessions.Id` no longer exists. These are the canonical "phantom" rows the 2026-05-08 incident produced; the archival window guarantees no legitimate cleanup workflow is still asking for them.

```bash
# Dry-run weekly artifact:
python3 -m scripts.audit_archive  # --target both --older-than-days 30

# Manual apply with a shorter window (incident response):
python3 -m scripts.audit_archive --apply --older-than-days 7 --target sqlite
```

### A.4 Legacy audit-mode validation playbook (kept for fallback)

The pre-Phase-3 5-step audit playbook applied when an operator forced `WriteMode='audit'` for a run before the 2026-05-22 retirement:

1. Push the rollback wiring to `dev`. Confirm `cleanup-on-failure`, `Mark sessions as committed`, and `RollbackD1.yml` are present.
2. Smoke the success path. Dispatch DailyIngestion / AdHocIngestion with `write_mode_override=audit`. Confirm `Mark sessions as committed` flips `Status` to `committed` and the `MovieHistoryAudit` rows for that session are pruned.
3. Smoke the failure path. Inject `exit 1` after `Step 1 - Run Spider`. Watch `cleanup-on-failure` run, the rollback log report `mode='audit_replay'`, and the verify line emit `pending_staged_count=0`.
4. Smoke the manual workflow. Dispatch `Rollback D1 Session` with `dry_run=true` and the just-rolled-back session id. Confirm zero counts.
5. Revert the injected failure before promoting.

> Since the 2026-05-22 retirement this playbook is not runnable — an `audit` request logs a warning and falls back to `pending`. Pending-mode is the only supported path. Byte-for-byte historical reconstruction needs a pre-retirement backup restored by hand; `apps/cli/db/sync_d1_to_sqlite.py` cannot do it, because it only copies the current D1 database into local SQLite.
- Tests: [`tests/unit/test_rollback.py`](../../../../tests/unit/test_rollback.py), [`tests/unit/test_rollback_pending_mode.py`](../../../../tests/unit/test_rollback_pending_mode.py)
