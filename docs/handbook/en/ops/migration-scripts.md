# Migration Scripts

Tools for upgrading database schemas, cleaning up history data, and converting between formats.

## Primary Migration Entry Point

```bash
python3 -m javdb.migrations.migrate_to_current --help
```

`migrate_to_current.py` is the main entry point for SQLite schema upgrades. It supports optional datetime normalization and actor backfill. Run with `--help` to see all available options.

## One-Off and Legacy Helpers

The `javdb/migrations/tools/` directory contains one-off migration scripts for specific upgrade tasks.

### cleanup_history_priorities.py

Removes duplicate entries from the history file.

- Ensures data integrity
- Safe to run multiple times (idempotent)

```bash
python3 javdb/migrations/tools/cleanup_history_priorities.py
```

### update_history_format.py

Migrates old history format to the new format.

- Converts `parsed_date` to `create_date` / `update_date`
- Automatic backward compatibility

```bash
python3 javdb/migrations/tools/update_history_format.py
```

### rename_columns_add_last_visited.py

Renames date columns and adds the `last_visited_datetime` field.

- Required when upgrading to support the new history format

```bash
python3 javdb/migrations/tools/rename_columns_add_last_visited.py
```

### migrate_reports_to_dated_dirs.py

Migrates flat report files into `YYYY/MM/` dated subdirectories.

- Required when upgrading to the new reports directory structure
- Supports `--dry-run` to preview changes without moving files

```bash
# Preview changes first
python3 javdb/migrations/tools/migrate_reports_to_dated_dirs.py --dry-run

# Apply
python3 javdb/migrations/tools/migrate_reports_to_dated_dirs.py
```

### reclassify_c_hacked_torrents.py

Reclassifies torrents with specific naming patterns.

- Updates torrent type classification
- Useful after classification rule changes

```bash
python3 javdb/migrations/tools/reclassify_c_hacked_torrents.py
```

### backfill_torrent_quality (BFR-052)

Until BFR-052 the Rust magnet categorizer did not return resolution or file count. Every TorrentHistory row written by a run with the Rust wheel installed (all GitHub Actions runs) therefore has `ResolutionType` NULL and `FileCount` 0, and `MovieHistory.HiResIndicator` was never set. `apps.cli.ops.backfill_torrent_quality` repairs those rows by re-fetching each movie's detail page.

- **What it reads:** movies with at least one TorrentHistory row where `ResolutionType IS NULL` or `FileCount = 0`, in `MovieHistory.Id` order after `--after-id`. `--since` limits this to rows last written on or after a date (`DateTimeUpdated`, else `DateTimeCreated`; for example the day the Rust wheel went live), so it also catches older rows that a Rust-era run rewrote. Without it, every such row is scanned.
- **How it fetches:** through the spider's detail backend. With the spider proxy on (`PROXY_MODULES`, `--use-proxy` / `--no-proxy`) and `PROXY_MODE = 'pool'` with more than one proxy, it fetches in parallel over the pool; otherwise sequentially.
- **What it writes:** each row's magnet is matched to the page by info-hash. Only a missing `ResolutionType` / `FileCount` is filled; a value set meanwhile by another writer is kept. With `--apply`, `MovieHistory.HiResIndicator` is recomputed for every fetched movie, even when no row changes. The flag is written before the rows, so if a row write fails the movie stays a candidate and the next run fixes both. After the rows it is recomputed once more from the stored values, so it never claims a 4K row that a concurrent writer replaced. Magnets without an info-hash never match. No other column is changed (not even `DateTimeUpdated`). Writes go through `get_db`, so they land on D1 under `STORAGE_BACKEND=d1`.
- **Dry run by default:** without `--apply` it fetches and logs what would change, and writes nothing.
- **Resumable:** each run handles at most `--limit` movies, `--batch-size` at a time, then prints `count=` and `next_after_id=` (also appended to `$GITHUB_OUTPUT`). Pass `next_after_id` as the next `--after-id`; `count=0` means the scan is done.

Procedure:

1. Check the size on D1 (read-only): `SELECT COUNT(DISTINCT MovieHistoryId) FROM TorrentHistory WHERE ResolutionType IS NULL OR COALESCE(FileCount, 0) = 0;`
2. Preview one small batch: `python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 20`.
3. Apply in batches, feeding `next_after_id` back as `--after-id` and `requests_per_proxy` as `--requests-so-far` until `count=0`. A `stop_reason=` line means the tool stopped early under the [bulk job rules](../self-hoster/configuration.md#bulk-jobs), even when `count=0`.
4. Movies whose fetch failed are skipped by the cursor. The summary prints `fetch_failed=` and, when any failed, `fetch_failed_ids=` with their MovieHistory Ids. Re-run exactly those ids with `--movie-ids <ids> --apply` (comma-separated, same `--since`; not combinable with `--after-id`). Do not use `--after-id <id - 1> --limit 1`: when the target is no longer a candidate it selects the next movie instead. Do not restart from `--after-id 0`: rows that legitimately stay NULL / 0 (no resolution in the magnet name or tags, or a page that reports 0 files) still match, so that pass would re-fetch nearly everything again.
5. A failed write is reported, not skipped silently: the summary prints `write_failed_ids=` and the tool exits 1. The cursor still moves past those movies, so fix the cause, then:
   - Re-run the failed ids with `--movie-ids <ids> --apply` and the same `--since`. This fills rows a failed write left empty and recomputes the flag. If every row of a movie is already filled (for example the failure hit the final `HiResIndicator` recompute after a concurrent writer kept a non-4K value), the main mode no longer selects it and simply skips it.
   - Then always run `--recompute-hires --movie-ids <ids> --apply` with the same `--since`, whatever the previous step printed. Do not decide from `count=`:
     - `--recompute-hires` fetches nothing. It walks movies that own a TorrentHistory row written since `--since` (same `DateTimeUpdated`, else `DateTimeCreated` filter, and the same `--movie-ids` or `--after-id` / `--limit` / `--batch-size` selection) and sets `HiResIndicator` from the stored rows wherever it disagrees (`ResolutionType >= 2560`).
     - Dry run unless `--apply`; it prints `flags_fixed=`. It is idempotent and safe to retry, and it works the same on SQLite and D1.

The re-runs in steps 4 and 5 fetch through the same proxies. Within 24 hours, pass the request count on to them too, and use the count they print when you resume step 3. `--recompute-hires` fetches nothing and needs no count. A re-run of more ids than `--batch-size` can also stop early: run it again with only the listed ids above the `next_after_id` it prints, plus any ids it reports as failed.

`BackfillTorrentQuality.yml` (manual dispatch, self-hosted runner, `STORAGE_BACKEND=d1`) runs steps 2-3 for you: it runs up to `max_batches` batches of `limit` movies, feeding each `next_after_id` into the next, and stops at `count=0`, at the first non-zero exit (a failed write), or when a [bulk job rule](../self-hoster/configuration.md#bulk-jobs) applies. In that last case the summary says "Stopped early" and the scan is not done. The job summary lists every batch, and the `after_id` and `requests_so_far` to resume with. Leave `requests_so_far` at `0` when the previous run ended more than 24 hours ago. It is a dry run unless `dry_run=false` and `confirm_production=I-UNDERSTAND`. Steps 4-5 (`--movie-ids`, `--recompute-hires`) stay manual.

Rows stay unresolved (`rows_unresolved=`) when their magnet is no longer on the detail page, and `ResolutionType` stays NULL when neither the magnet name nor its tags name a resolution.

```bash
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 20
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 500 --apply
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.backfill_torrent_quality --recompute-hires --since 2026-09-01 --after-id 0 --limit 5000 --apply
```

## When to Run Migration Scripts

Run migration scripts when:

- Upgrading from older versions of the project
- The history file shows duplicate entries
- Format changes have been introduced in a new release
- Data cleanup is needed after a bug fix or classification change

## Important Notes

- **Always back up first**: Before running any migration script, back up your `reports/parsed_movies_history.csv` and SQLite databases (`reports/history.db`, `reports/reports.db`, `reports/operations.db`).
- **Run from repository root**: All scripts expect to be run from the project root directory.
- **Use `--dry-run` when available**: Scripts that support `--dry-run` should be previewed before applying changes.
- **Idempotent where possible**: Most cleanup scripts are safe to run multiple times, but always verify with a dry run first.

## WeeklyDedup follow-up alignment

`WeeklyDedup.yml` runs the reusable `Migration.yml` inventory-history alignment after a successful dedup job. A manual WeeklyDedup preview keeps `dry_run=true` in that child and disables the child's default qBittorrent upgrade enqueue, so no database/history mutation or qB enqueue can occur, although preview artifacts (including result CSV/JSON files) may still be written. A manual real run must set `dry_run=false` and provide `confirm_production=I-UNDERSTAND`; the acknowledgement is forwarded to the child. The scheduled weekly run remains an intentional real run and supplies its workflow-owned acknowledgement because scheduled runs have no operator inputs.
