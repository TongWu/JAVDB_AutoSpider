# BFR-052: Production-chain audit — NULL-magnet history rows and other data-loss paths

**Status**: Fixed
**Date**: 2026-11-22
**Severity**: Critical
**Affected**: `javdb/storage/history_manager.py`, `javdb/pipeline/subscription_monitor.py`, `javdb/storage/repos/acquisition_outcome_repo.py`, `javdb/integrations/pikpak/bridge/service.py`, `javdb/storage/rollback/core.py`, `apps/cli/db/commit_session.py`, `javdb/migrations/tools/align_inventory_with_moviehistory.py`
**Related**: [BFR-051](../BFR-051-JavDB-Redesign-Silent-Zero-Output/BFR-051-javdb-redesign-silent-zero-output.md)

---

## Symptom

After BFR-051 we audited the whole production chain for the same bug classes. The chain covers:

- login, index and detail parsing, and movie selection;
- spider and rclone dedup, magnet extraction and the qB upload;
- the PikPak bridge, rclone and qB maintenance, and session commit and rollback.

The audit used one finder per subsystem and two independent refuters per finding.

- **Findings.** 26 were upheld unanimously, 4 were split, 1 came from the completeness pass and 5 were refuted.
- **The worst finding was live in D1.** On 2026-11-22, `TorrentHistory` held **5,424 rows with `MagnetUri IS NULL`** out of 59,043. They cover 5,422 movies, and the first appeared in 2026-05.
  - All of them are `hacked_no_subtitle` (0,0) or `no_subtitle` (0,1) rows.
  - About 4,530 were created as NULL ("phantom" rows).
  - The rest were updated after creation. Some are real rows that a later run overwrote with NULL, but the original value cannot be proven, so they are left as they are.

## Root Cause

### NULL-magnet rows (the live bug)

`save_parsed_movie_to_history` still ran a legacy CSV-era fill-in. In each family (hacked, censored), when the subtitle variant was not new, it added the no-subtitle variant with `magnet_links.get(..., '')`.

The stage loop skipped only `None`, so `''` was staged. The commit then turned it into `MagnetUri NULL`.

- **Phantom row.** A movie whose first pick was `subtitle` also gets a `hacked_no_subtitle` row. `get_missing_torrent_types` treats that category as owned. A 破解无字 release that appears later is therefore never downloaded.
- **Overwrite.** A movie that already had a real `no_subtitle` row and later gains `hacked_subtitle` has its real magnet, `Size`, `FileCount` and `ResolutionType` replaced with NULL or empty values. The redownload-upgrade size check then skips that category for good.

Every run stayed green, because a NULL magnet is never validated anywhere.

### Other verified data-loss paths

| Key | Where | What is lost |
| --- | --- | --- |
| B | `javdb/pipeline/subscription_monitor.py` | The SubscriptionMonitor cron commits the spider's pending history, but nothing uploads to qB. Followed actors' movies are recorded as downloaded and Daily never picks them up. |
| C | `acquisition_outcome_repo.py` `has_accepted_since` | A dedup purge is licensed once the replacement is merely queued in qB. If the replacement then stalls, the library has no copy. |
| D | `pikpak/bridge/service.py` | The qB torrent and its partial files are deleted as soon as PikPak accepts the offline task. The task phase is never checked. |
| E | `rollback/core.py` `_resolve_target_sessions` | The run-started-at window fallback has no RunId filter. Cleanup-on-failure can therefore roll back a concurrent run's live session. |
| F | `apps/cli/db/commit_session.py` | When the pre-state read hits a D1 transient error, it falls back to `audit`. The session is marked committed without draining its pending rows. |
| G | `align_inventory_with_moviehistory.py` | The alignment purge runs even when qB accepted none of the replacement torrents. |
| H | `rclone/manager/service.py` (split verdict) | An inventory dedup keeper is never checked for content before the loser is purged. |

## Fix

- **NULL-magnet rows**:
  - `save_parsed_movie_to_history` skips every category whose magnet is empty (`if not magnet: continue`).
  - Regression tests in `tests/unit/test_history_manager.py` cover two cases: no phantom row, and an existing magnet that is not wiped.
- **D1 data repair** (run once, after the fix merged): **delete phantom rows only**.
  - A row is deleted only when all four of these hold:
    - it was created NULL;
    - it was never updated;
    - it is absent from every committed report;
    - its `SessionId` is an application session (`YYYYMMDDTHHMMSS.ffffffZ-…`).
  - Rows without an application session id are kept. That covers rows from the v5→v6 migration and legacy snowflake ids.
  - **Every other NULL row stays NULL.** A report row cannot prove that qB ever accepted a magnet, so overwritten rows are not restored from `ReportTorrents`.
  - Those rows keep counting their category as owned, as they do today. Only their `Size`, `FileCount` and `ResolutionType` stay empty, so the redownload-upgrade size check keeps skipping them.
- **D1 repair result** (2026-11-22, after #343 merged): 4,529 phantom rows were deleted. 895 NULL rows remain, all kept on purpose.
- **B — SubscriptionMonitor** (`javdb/pipeline/subscription_monitor.py`, `SubscriptionMonitor.yml`):
  - Each actor's spider CSV goes through `apps.cli.qb.uploader --mode adhoc --session-id …` before `commit_spider_session`, so rejected magnets are unstaged first.
  - If the upload fails, the session is rolled back and the run fails.
- **C — dedup purge gate** (`acquisition_outcome_repo.has_completed_since`, `rclone/manager/service.py`):
  - A spider replacement licenses a purge only once it has **completed**. Before this, any state except `failed` counted, so merely queued was enough.
  - `in_library` alone no longer counts, because the hourly landing pass promotes rows by video code using the very folder being replaced.
  - Held rows are re-checked every run.
- **D — PikPak bridge** (`pikpak/bridge/service.py`):
  - The returned task phase is checked. An `ERROR` phase leaves qB untouched.
  - Accepted tasks are recorded as PikpakHistory `submitted`; the task id and the submission time go in `ErrorMessage`, so no schema change is needed. The qB torrent is **paused**, not deleted.
  - Later runs poll `offline_list`:
    - `COMPLETE`: delete the qB copy and record `success`. The AcquisitionOutcome is **not** marked `completed` (user decision: a PikPak-only copy is not in the library), so a pending dedup purge waits until the replacement appears in the rclone inventory and is confirmed on the remote.
    - `ERROR`, the task has vanished, or it is still not complete after 7 days: resume the qB torrent and record `failed`. A torrent whose latest row is such a 7-day expiry is never offloaded again and stays in qB (`load_expired_pikpak_hashes`), unless the expiry was recorded without a confirmed pending/running phase (task list unreadable, `phase=unknown`, or an empty phase); that one is submitted once more.
  - Every failure path resumes the torrent. If a resume fails, no terminal `failed` row is written, so the next run retries it.
  - Submitted torrents are looked up by hash, so a paused torrent outside qB's `downloading` filter is still polled.
  - The `submitted` row is written without a `SessionId`, so a session rollback keeps it. A rollback cannot undo the PikPak task or the pause, and without the row the paused torrent would fall outside every later scan.
  - A history write that fails, CSV included, counts as a failed write: the torrent is resumed instead of the exception aborting the batch.
- **E — rollback window fallback** (`rollback/core.py`): the implicit `--run-started-at` fallback keeps only sessions of this RunId and attempt; RunId-less sessions are skipped (follow-up). `--include-orphaned` keeps its old, unfiltered meaning.
- **F — commit pre-state read** (`lifecycle_helpers.SessionPreState.read_failed`, `apps/cli/db/commit_session.py`): a failed status read now counts as a commit failure (non-zero exit, no transition). It no longer falls back to the retired `audit` mode, which used to skip the drain.
- **G — alignment purge** (`align_inventory_with_moviehistory.py`):
  - `--execute-delete` requires `--enqueue-qb`.
  - Only codes whose upgrade qB accepted are kept. Their purges are **scheduled** as pending DedupRecords and are not run inline.
  - Each enqueued torrent gets an AcquisitionOutcome `queued` row, so the daily dedup executor releases the purge under the same gate as C. Either the replacement has **completed**, or a superseding non-empty copy is in the inventory and confirmed on the remote. `in_library` alone never counts.
- **H — inventory dedup keeper** (`rclone/manager/service.py`): an inventory-originated record is purged only if the fresh RcloneInventory scan still has another, non-empty folder of the same code that is not itself scheduled for deletion. Right before the purge, that keeper must also be non-empty on the remote (`rclone size`), because the scan may be stale. Otherwise the record is held.

## Side Effects

- A movie can now commit a `MovieHistory` row with fewer `TorrentHistory` rows than before. That is the intended state, because history now only lists categories that were actually picked.
- Deleting the phantom rows makes their categories "missing" again. A movie that still carries a today/yesterday badge may get a 破解无字 or 无字 pick it was wrongly denied.

## Follow-Up

- [x] A: stop staging empty-magnet categories
- [x] A: D1 repair (delete phantom rows)
- [x] B: SubscriptionMonitor uploads to qB before committing history
- [x] C: dedup purge waits for the replacement to complete (or for a superseding copy confirmed on the remote)
- [x] D: PikPak bridge keeps the qB copy until the PikPak task completes
- [x] E: rollback window fallback filtered by RunId
- [x] F: commit_session fails closed on a pre-state read error
- [x] G: alignment purge scheduled through the dedup gate, only for codes whose replacement qB accepted
- [x] H: inventory dedup keeper must hold content
- [x] Follow-up from the B–H review: a PikPak-only copy no longer counts as completed for the dedup gate (the bridge no longer marks the AcquisitionOutcome).
- [x] Add an `offloaded` AcquisitionOutcome state for PikPak transfers. It is terminal: never walked to stalled/failed, never satisfies `has_completed_since`, and can still be promoted to `in_library` without licensing a purge. Migration `javdb/migrations/d1/2026_11_22_acquisition_outcome_offloaded_state.sql` is **not applied yet**. Until then `mark_offloaded` fails the CHECK on D1 with a warning (or, in non-strict dual mode, does not land, which the read-back of the mark catches) and falls back to revoking the row's completion credential (`completed_at` cleared; a `completed` row becomes `failed`), so the deleted qB copy's old completion cannot license a purge; other rows keep the old stalled→failed walk. Only a failed revoke is a systemic bridge failure (exit 1).
- [x] Backstop for a finalize where both the `offloaded` mark and the revoke fail (D1 unreachable after the qB copy is deleted, so no later bridge run can retry): `has_completed_since` also ignores any hash whose latest `PikpakHistory` row is `submitted` or `success` (the 'submitted' row is written before any qB pause/delete). A later `failed` row means the torrent was resumed in qB, so it counts again, unless the hash ever reached `success`: that qB copy was deleted, so a completion still on the row may predate the offload. The lookup is served by the `idx_pikpak_history_hash` index (`PikpakHistory(TorrentHash, Id)`). Known limits: a hash re-queued in qB after an offload stays withheld and waits for the rclone landing check; in non-strict dual mode a failed D1 write of the `submitted` row is only logged as drift and dual reads come from D1, so the backstop does not cover that case: if the `offloaded` mark and the revoke also failed there, the dedup gate could release and purge the old GDrive copy while the replacement exists only in PikPak. This path exists only in dual mode, which is for migration validation; production runs `STORAGE_BACKEND=d1`, and real purges must not run in dual mode. A re-queue resets the credential (`state` back to `queued`, a fresh `queued_at` newer than the old `completed_at`). A failed `record_queued` write is handed off to `<REPORTS_DIR>/D1/queued_retry/<session_id>.json`. The rclone dedup executor, which runs before the commit, retries those files first and releases no purge on an acquisition completion while one is left; the session commit retries them before draining and refuses to commit if the retry fails too. The uploader exits `1` when the row can be neither written nor handed off (or there is no session to hand it to); the inventory-alignment tool, whose session is already committed when it enqueues, retries its hand-off right away and exits `1` if that fails. The hand-off file lives on the runner, so a failed run loses it; reconcile covers that: a `completed` / `in_library` row whose torrent qB re-added at least 12 hours after its `queued_at` gets `queued_at` moved up to qB's `added_on`, so only the re-added copy's own completion counts. Until that reconcile pass runs, a later run's dedup executor can still see the stale completion. The executor's hold also covers only hand-off files in its own workspace: an executor on another runner (WeeklyDedup, RcloneManager, the other ingestion workflow) cannot see a run's pending file before that run commits. Both windows only matter for a still-pending dedup record detected no later than the re-queued hash's old `queued_at`. Writers and retriers of these files hold one cross-process lock on the directory, so an executor and a commit in one workspace never interleave: a second retrier waits for the first, a row handed off during a retry lands in a new file, and the lock is released if its holder dies. A retry never moves a stored `queued_at` back.
- [x] Applied the `offloaded` migration and `2026_11_22_add_pikpak_history_hash_index.sql` to D1 (2026-11-23). The `AcquisitionOutcome` rebuild was applied with wrangler because the migration runner refuses `DROP TABLE`, so the web UI may list that migration as unrecorded.
- [ ] Run `python3 -m apps.cli.db.sync_d1_to_sqlite --apply --force-overwrite-all` on the host that keeps the local SQLite mirror.
- [ ] Land the TS backend change (states list, summary SQL, golden fixture, generated types) in `javdb-autospider-web` (#59) as the linked ADR-017 PR. It is approved; only its e2e job is red, because Playwright cannot run on the ubuntu26.04 runner image (`main` is red the same way).
- [x] Follow-up from the B–H review: a PikPak task that expires after 7 days was re-submitted on the next run, so the torrent alternated between paused and resumed. Fixed: the bridge skips hashes whose latest `PikpakHistory` row is a 7-day expiry with a confirmed pending/running phase (an expiry with `phase=unknown` or an empty phase still gets one more submission).
- Known limit, accepted (not fixed): an alignment upgrade torrent that was already in qB before the run keeps its older `queued_at`, so its scheduled purge waits for the 中字 copy to land in the inventory instead of the completion signal. This is only a delay: the gate's `queued_at >= detected_at` filter can exclude the old row, never admit it, and every alignment purge pair is a 无字 folder replaced by 中字 of the same family. The 无字 folder stays until the 中字 copy lands on GDrive.
- [x] AcquisitionOutcome reads that decide a write or a purge read D1 itself through `execute_authoritative`: under a `DualConnection` a failed D1 read raises instead of being answered from the lagging SQLite mirror. This covers `revoke_completion`'s loop read and final landing check, the `mark_offloaded` read-back, `has_completed_since` (the dedup purge gate), the reconcile list reads (`list_active`, `list_credentialed`, `list_failed`, `list_pending_landing`) and the `_wrote` read-back. Display and best-effort reads stay plain. Dual mode only; under `STORAGE_BACKEND=d1` reads already raise. In dual mode a D1 read failure now fails closed: the dedup gate holds the row, `mark_offloaded` returns False and the PikPak bridge exits `1`, reconcile `run()` raises, and `run_ownership` aborts all sources (its `list_pending_landing` call is outside any try); the reconcile CLI reports the error.
- [x] OwnershipLedgerRepo reads in reconcile that decide a write read D1 itself: `list_by_source` (the delta write), `list_present_video_codes` (gates `mark_in_library_batch`) and the `mark_absent` sweep read raise on a failed D1 read under a `DualConnection` instead of being answered from the SQLite mirror. The dedup-side reads stay plain: a purge still has to pass `has_completed_since`, which reads D1.
- [x] Rollback: RunId-less sessions are excluded from the implicit `--run-started-at` fallback when `--run-id` is given. `--include-orphaned`, and a pure `--run-started-at` without `--run-id`, stay unfiltered.
- [x] P1 silent-failure findings (green runs that did nothing):
  - [x] Index validator "end of content" heuristic: the >20KB rule is removed in Rust and Python. A new daily index guard runs before the session and the detail stage, and exits 1 in four cases: unread pages, an end-of-content stop, a page 1 with no today/yesterday cards, or at least 3 (and at least a quarter) fresh page-1 cards with no known magnet label. When fewer than half of page-1 cards are fresh, it only warns. Ad-hoc and `--href-file` runs are exempt.
  - [x] Index/detail failures now affect the exit code. Index pages left unread after the full fallback exit 1. A run fails when at least 10 detail pages were attempted and none produced a magnet.
  - [x] Parallel ad-hoc login: a task that gives up on login fails the run (`AdhocLoginFailedError`). Parked login tasks are released when the lease frees up or after one lease TTL without progress. During a login cooldown with no peer, the task fails fast unless a peer cookie was already published.
  - [x] PikPak exit code: exit 1 only on systemic failures (login/token, unreadable task list, unexpected batch error or crash, PikpakHistory write). The step is `continue-on-error`, and the email shows FAILED. `submitted` is recorded before any qB pause or delete. Rollback keeps `PikpakHistory`.
  - [x] `continue-on-error` dedup/file-filter steps: a failure now sends a `⚠ DEGRADED` email, and the run stays green.
  - [x] File filter on an unreadable qB list: exit 1.
  - [x] Content filter hiding a parser regression: missing filter data fails open per movie. A run fails when every one of at least 10 parsed pages lacked filter data.
- [x] P2 findings:
  - [x] Yesterday-skip cutoff: a 昨日 movie is skipped only if it was visited today (Python and Rust). Cost: about 140 more detail fetches per day.
  - [x] `has_complete_subtitles` derives completeness from TorrentHistory types. A read-only D1 count found zero stale PerfectMatch/HiRes drift (45,219 movies), so no data repair is needed.
  - [x] File filter: a torrent whose wanted files are all small is left untouched, with a WARNING. A completed cleanup is recorded in AcquisitionOutcome.
  - [x] A failed unstage of a rejected torrent is retried at session commit (`unstage_retry/<session_id>.json`). The commit refuses to proceed if the retry fails.
  - [x] A failed AcquisitionOutcome `queued` write is retried the same way (`queued_retry/<session_id>.json`), and first by the dedup executor, which trusts no completion while a hand-off is pending. Reconcile re-queues a credentialed row whose torrent qB re-added later, for a hand-off lost with a failed run.
  - [x] Default qB category follows the action: `Daily Ingestion` for daily runs, `Ad Hoc` for ad-hoc runs.
  - [x] Reconcile scans every qB category, including 顶级. One-off `--repair-failed-live` resets `failed` rows whose hash is live in qB to `stalled`; it is a dry run unless `--apply`.
  - [x] Rust categorizer emits resolution and file count. One-off `apps.cli.ops.backfill_torrent_quality` re-fetches detail pages for rows written with NULL/0. It is a dry run by default.
  - [x] rclone: `--root-path` must match `RCLONE_FOLDER_PATH`. Purge executors first confirm the configured root exists on the remote. `directory not found` then counts as already purged.
  - [x] DailyIngestion concurrency is split by trigger when `STORAGE_BACKEND=d1` (sqlite / dual keep one group: they commit whole `reports/*.db` snapshots). A manual run writes its own `Javdb_Manual_<time>.csv`.
  - [x] Removed the dead soft alerts `worker_stage_rollback_failed` and `d1_request_count_audit_baseline_ratio`, and stale audit-mode references.
- [x] rclone inventory scan sessions carry `GITHUB_RUN_ID` / `GITHUB_RUN_ATTEMPT` (both the CLI and API creators in `rclone/manager/service.py`), so `StaleSessionCleanup` rolls a stuck one back after 48h and drops its `RcloneInventoryStaging_<sid>` table. Local and Docker API scans without those env vars stay RunId-less and need a manual `--session-id` rollback. Side effect: a scan whose swap succeeded but whose `mark_session_committed` failed is also rolled back by the cron, which deletes its ReportSessions row; the live `RcloneInventory` is untouched, so a `stale_timeout` cleanup of an `rclone_inventory` session does not mean the scan failed.
- [x] Operator actions:
  - `ReconcileLibrary` `repair_failed_live=dry-run`: 0 rows to reset, so no apply was needed.
  - `backfill_torrent_quality`: running through `BackfillTorrentQuality.yml` in batches (dry run first, then `--apply`).
  - `vars.RCLONE_FOLDER_PATH` is set to the library folder (`gdrive:/剧集/不可以色色/JAV-Sync`).
  - rclone inventory scan sessions stuck `in_progress` from before RunId stamping: D1 had none (26 committed, 1 failed) and no `RcloneInventoryStaging_*` table, so nothing to roll back.
- [x] Report-only items (now fixed):
  - [x] The dead drift/orphan_pruned exit-4 path in rollback: removed. Exit 4 now means only that a session's rollback raised, or that one run had refusals of different kinds; a unit test pins that path.
  - [x] commit_session on a missing ReportSessions row: the CLI (IllegalTransition, exit 1) and the library (LookupError) were already fail-closed. The silent case was the shared drain and resume primitives (`db_commit_session_history` / `db_resume_finalizing_session`), which returned zero counts. They now raise `LookupError`, so inventory alignment, the stale-session resume and the rollback auto-resume fail instead of reporting an empty drain as committed. Rows go missing mainly because rollback deletes `ReportSessions`.
- Investigated, not a bug: PikpakHistory has had no new rows since 2026-09-10 because no torrent stayed downloading past the 3-day cutoff. About 2,000 torrents added on 2026-11-21 reach the cutoff on 2026-11-24, so expect one long bridge run.
