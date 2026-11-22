# BFR-052: Production-chain audit — NULL-magnet history rows and other data-loss paths

**Status**: Open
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
- **B–H**: still open. They are tracked in Follow-Up and each will land in its own PR.

## Side Effects

- A movie can now commit a `MovieHistory` row with fewer `TorrentHistory` rows than before. That is the intended state, because history now only lists categories that were actually picked.
- Deleting the phantom rows makes their categories "missing" again. A movie that still carries a today/yesterday badge may get a 破解无字 or 无字 pick it was wrongly denied.

## Follow-Up

- [x] A: stop staging empty-magnet categories
- [ ] A: D1 repair (delete phantom rows)
- [ ] B: SubscriptionMonitor uploads to qB before committing history
- [ ] C: dedup purge waits for the replacement to complete or land
- [ ] D: PikPak bridge keeps the qB copy until the PikPak task completes
- [ ] E: rollback window fallback filtered by RunId
- [ ] F: commit_session fails closed on a pre-state read error
- [ ] G: alignment purge limited to codes whose replacement qB accepted
- [ ] H: inventory dedup keeper must hold content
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
