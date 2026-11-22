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
    - `ERROR`, the task has vanished, or it is still not complete after 7 days: resume the qB torrent and record `failed`.
  - Every failure path resumes the torrent. If a resume fails, no terminal `failed` row is written, so the next run retries it.
  - Submitted torrents are looked up by hash, so a paused torrent outside qB's `downloading` filter is still polled.
  - The `submitted` row is written without a `SessionId`, so a session rollback keeps it. A rollback cannot undo the PikPak task or the pause, and without the row the paused torrent would fall outside every later scan.
  - A history write that fails, CSV included, counts as a failed write: the torrent is resumed instead of the exception aborting the batch.
- **E — rollback window fallback** (`rollback/core.py`): the implicit `--run-started-at` fallback keeps only sessions of this RunId and attempt, plus RunId-less orphans. `--include-orphaned` keeps its old meaning.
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
- [ ] Add an `offloaded` AcquisitionOutcome state for PikPak transfers (D1 table rebuild + API/openapi/TS backend sync).
- [ ] Follow-up from the B–H review: a PikPak task that expires after 7 days is re-submitted on the next run, so the torrent can alternate between paused and resumed; an alignment upgrade torrent that was already in qB before the run has an older `queued_at`, so its scheduled purge waits for the 中字 copy to land in the inventory instead of the completion signal.
- [ ] Rollback: the implicit `--run-started-at` fallback with `--run-id` still keeps RunId-less sessions, so a re-run `cleanup-on-failure` can roll back a concurrent local run's session without a preview. Decide whether to drop RunId-less sessions from the automatic fallback (CLI or `DailyIngestion.yml`).
- [ ] P1 silent-failure findings (green runs that did nothing):
  - index validator "end of content" heuristic;
  - no zero-selection guard;
  - index/detail failures not affecting the exit code;
  - parallel ad-hoc login;
  - PikPak exit code always 0;
  - `continue-on-error` dedup/file-filter steps;
  - file filter on an unreadable qB list;
  - content filter hiding a parser regression.
- [ ] P2 findings:
  - yesterday-skip cutoff;
  - file filter deselecting every file;
  - Reconcile missing the 顶级 category;
  - Rust categorizer dropping resolution and file count;
  - the rest of the audit report.
