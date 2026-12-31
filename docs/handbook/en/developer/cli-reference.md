# CLI Reference

Complete command-line reference for all JAVDB AutoSpider CLI tools.

Every CLI is invoked as a Python module from the repository root:

```bash
python3 -m apps.cli.<command> [options]
```

---

## Table of Contents

- [Spider CLI](#spider-cli) (`apps.cli.spider`)
- [Pipeline CLI](#pipeline-cli) (`apps.cli.pipeline`)
- [qBittorrent Uploader](#qbittorrent-uploader) (`apps.cli.qb.uploader`)
- [qBittorrent File Filter](#qbittorrent-file-filter) (`apps.cli.qb.file_filter`)
- [Purge Missing Files](#purge-missing-files) (`apps.cli.qb.purge_missing_files`)
- [Torrent Quality Evidence](#torrent-quality-evidence) (`apps.cli.qb.quality_evidence`)
- [PikPak Bridge](#pikpak-bridge) (`apps.cli.pikpak.bridge`)
- [LTX ed2k Links](#ltx-ed2k-links) (`apps.cli.pikpak.ltx_ed2k`)
- [aMule](#amule) (`apps.cli.amule.submit`, `apps.cli.amule.status`)
- [Migration CLI](#migration-cli) (`apps.cli.db.migration`)
- [Login CLI](#login-cli) (`apps.cli.login`)
- [Rollback CLI](#rollback-cli) (`apps.cli.db.rollback`)
- [Operations Diagnosis CLI](#operations-diagnosis-cli) (`apps.cli.ops.diagnose_run`)
- [Acquisition Reconcile CLI](#acquisition-reconcile-cli) (`apps.cli.ops.reconcile`)
- [Content Filter CLI](#content-filter-cli) (`apps.cli.ops.content_filter`)
- [Event Spine Consumer CLI](#event-spine-consumer-cli) (`apps.cli.ops.events`)
- [Site-Contract Sentinel CLI](#site-contract-sentinel-cli) (`apps.cli.ops.sentinel`)
- [Proxy Login Probe CLI](#proxy-login-probe-cli) (`apps.cli.ops.login_probe`)
- [Session Share Probe CLI](#session-share-probe-cli) (`apps.cli.ops.session_share_probe`)
- [CF Bypass Probe CLI](#cf-bypass-probe-cli) (`apps.cli.ops.cf_bypass_probe`)
- [Config Generator CLI](#config-generator-cli) (`apps.cli.ops.config_generator`)
- [Complete Spider Argument Reference](#complete-spider-argument-reference)

---

## Spider CLI

**Module:** `apps.cli.spider`

Extracts torrent links from javdb.com. Operates in two modes:

- **Daily mode** (default) — scrapes the main index pages for today/yesterday releases.
- **Ad-hoc mode** — activated by `--url`; scrapes an arbitrary URL (actor page, search query, etc.).
- **Backfill (href list)** — activated by `--href-file`; skips index pages and processes the listed detail pages under daily rules. See [Backfill](#backfill-href-list).

### Basic Options

```bash
# Dry run mode (no CSV file written)
python3 -m apps.cli.spider --dry-run

# Specify custom output filename
python3 -m apps.cli.spider --output-file my_results.csv

# Custom page range
python3 -m apps.cli.spider --start-page 3 --end-page 10

# Parse all pages until empty page is found
python3 -m apps.cli.spider --all
```

### Phase Control

The spider runs in two phases with configurable selection:

- **Phase 1** — subtitle entries + today/yesterday tags
- **Phase 2** — today/yesterday tags with quality filter

```bash
# Run only Phase 1
python3 -m apps.cli.spider --phase 1

# Run only Phase 2
python3 -m apps.cli.spider --phase 2

# Run both phases (default)
python3 -m apps.cli.spider --phase all
```

### History and Filter Control

```bash
# Ignore history for READING (scrape all pages) but still SAVE to history
# Note: ad-hoc mode already ignores history for reading by default
python3 -m apps.cli.spider --ignore-history

# Enable history filter in ad-hoc mode (ad-hoc ignores history by default)
python3 -m apps.cli.spider --url "https://javdb.com/actors/EvkJ" --use-history

# Custom URL scraping (enables ad-hoc mode; add ?page=x for paginated URLs)
python3 -m apps.cli.spider --url "https://javdb.com/?vft=2"

# Ignore today/yesterday release date tags and download all entries matching phase criteria
python3 -m apps.cli.spider --ignore-release-date

# Disable rclone inventory filter
python3 -m apps.cli.spider --no-rclone-filter

# Disable ALL filters (history, rclone inventory, release date)
python3 -m apps.cli.spider --disable-all-filters

# Enable rclone dedup detection
python3 -m apps.cli.spider --enable-dedup

# Enable torrent re-download when same-category torrent is significantly larger
python3 -m apps.cli.spider --enable-redownload

# Set a custom re-download size threshold (default: 30%)
python3 -m apps.cli.spider --enable-redownload --redownload-threshold 0.50
```

### Proxy Control

Proxy behaviour defaults to `PROXY_MODULES` in `config.py`. CLI flags override it for a single run.

```bash
# Follow proxy modules from config.py (default auto mode)
python3 -m apps.cli.spider

# Force-enable proxy for this run
python3 -m apps.cli.spider --use-proxy

# Force-disable proxy for this run
python3 -m apps.cli.spider --no-proxy

# Force sequential detail processing in proxy pool mode
python3 -m apps.cli.spider --sequential
```

`--use-proxy` and `--no-proxy` are mutually exclusive.

### Cloudflare Bypass

```bash
# Keep using CF bypass after fallback success for 30 minutes
python3 -m apps.cli.spider --always-bypass-time 30

# Keep using CF bypass for the entire session (omit value or pass 0)
python3 -m apps.cli.spider --always-bypass-time
```

### Testing Helpers

```bash
# Limit phase 1 movies (for testing)
python3 -m apps.cli.spider --max-movies-phase1 10

# Limit phase 2 movies (for testing)
python3 -m apps.cli.spider --max-movies-phase2 5

# Quick test run with limited pages
python3 -m apps.cli.spider --start-page 1 --end-page 3 --dry-run
```

### Backfill (href list)

`--href-file` skips the index pages and sends every listed movie straight to the detail stage as a phase-1 entry. Daily rules still apply: history filter, rclone filter and dedup. It cannot be combined with `--url`. The file has one movie per line, `<href><TAB><video_code>`. The video code may be left out (`<href>` alone): the spider then takes it from the detail page and applies the rclone filter after fetching the page instead of before. Blank lines and `#` comments are ignored.

`apps.cli.ops.backfill_hrefs` exports one batch of movies that own no TorrentHistory row (for example the 2026-09-07 – 2026-11-19 window, when the detail parser found no magnets). It reads them in `Id` order and prints `count=` and `next_after_id=`; `count=0` means the backfill is done.

```bash
# Export the first batch, then run it
python3 -m apps.cli.ops.backfill_hrefs --output hrefs.tsv --after-id 0 --limit 300 --since 2026-09-07
python3 -m apps.cli.spider --href-file hrefs.tsv --output-file Javdb_Backfill.csv --enable-dedup
```

In GitHub Actions, dispatch `DailyIngestion.yml` with `backfill_after_id` set instead (see the GitHub Actions setup guide).

`apps.cli.ops.backfill_torrent_quality` is a different one-off: it re-fetches detail pages only to fill TorrentHistory `ResolutionType` / `FileCount` (and `HiResIndicator`) left empty before BFR-052, and writes nothing else. Flags: `--apply` (default is a dry run), `--after-id`, `--movie-ids` (exact MovieHistory Ids > 0, comma-separated or repeated; an empty value is rejected; not with `--after-id`; raises `--limit` to fit every id), `--limit` (default 500), `--batch-size` (default 50), `--since`, `--use-proxy` / `--no-proxy`, `--github-output`, `--recompute-hires` (recovery mode: recompute `HiResIndicator` from stored rows, no fetch), `--requests-so-far` (requests per proxy that earlier runs of the same job used, from their `requests_per_proxy=` output). It follows the [bulk job rules](../self-hoster/configuration.md#bulk-jobs); a stop prints `stop_reason=` and exits 0. Exits 1 when a write fails (`write_failed_ids=`). See [Migration Scripts](../ops/migration-scripts.md#backfill_torrent_quality-bfr-052) for the procedure.

### Complete Examples

```bash
# Full scrape ignoring history
python3 -m apps.cli.spider --all --ignore-history

# Custom URL with specific output file
python3 -m apps.cli.spider --url "https://javdb.com/?vft=2" --output-file custom_results.csv

# Phase 1 only with custom page range
python3 -m apps.cli.spider --phase 1 --start-page 5 --end-page 15

# Download all subtitle entries regardless of release date
python3 -m apps.cli.spider --ignore-release-date --phase 1

# Download all high-quality entries regardless of release date
python3 -m apps.cli.spider --ignore-release-date --phase 2 --start-page 1 --end-page 10

# Ad-hoc: download specific actor's movies (skips already downloaded)
python3 -m apps.cli.spider --url "https://javdb.com/actors/EvkJ" --ignore-release-date

# Ad-hoc: re-download everything from an actor (ignores history)
python3 -m apps.cli.spider --url "https://javdb.com/actors/EvkJ" --ignore-history --ignore-release-date

# Combine: force proxy + custom URL + ignore release date
python3 -m apps.cli.spider --url "https://javdb.com/actors/EvkJ" --use-proxy --ignore-release-date

# Re-download with custom threshold (50% larger to trigger)
python3 -m apps.cli.spider --enable-redownload --redownload-threshold 0.50

# Disable all filters and process every entry from the index
python3 -m apps.cli.spider --disable-all-filters --start-page 1 --end-page 5
```

---

## Pipeline CLI

**Module:** `apps.cli.pipeline`

Runs the full automation workflow: spider, qBittorrent uploader, PikPak bridge, git commits, and email notification. Accepts all spider arguments and passes them through.

The pipeline **enables re-download by default** (unlike the spider, which does not). Use `--no-redownload` to opt out.

### Pipeline-Specific Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--pikpak-individual` | Use individual mode for PikPak Bridge (instead of batch) | `False` |
| `--no-redownload` | Disable torrent re-download; pipeline enables it by default | `False` |
| `--redownload-threshold` | Size increase threshold for re-download (uses spider default if omitted) | Spider default |
| `--enable-dedup` | Enable rclone dedup detection and execution | `False` |

All spider arguments (`--url`, `--start-page`, `--end-page`, `--all`, `--ignore-history`, `--phase`, `--output-file`, `--dry-run`, `--ignore-release-date`, `--use-proxy`, `--no-proxy`, `--always-bypass-time`) are also accepted and forwarded to the spider step.

### Examples

```bash
# Basic pipeline run (auto proxy mode from config.py)
python3 -m apps.cli.pipeline

# Pipeline with custom URL
python3 -m apps.cli.pipeline --url "https://javdb.com/actors/EvkJ"

# Pipeline with proxy override
python3 -m apps.cli.pipeline --use-proxy

# Pipeline ignoring release date tags
python3 -m apps.cli.pipeline --ignore-release-date --phase 1

# Pipeline with PikPak individual mode
python3 -m apps.cli.pipeline --pikpak-individual

# Pipeline with dedup enabled
python3 -m apps.cli.pipeline --enable-dedup

# Pipeline without re-download
python3 -m apps.cli.pipeline --no-redownload

# Pipeline with custom re-download threshold
python3 -m apps.cli.pipeline --redownload-threshold 0.50
```

### Pipeline Steps

The pipeline executes these steps in order:

1. Run the spider to extract data (with provided arguments)
2. Commit spider results to GitHub
3. Run the qBittorrent uploader to add torrents
4. Commit uploader results to GitHub
5. Run PikPak Bridge to handle old torrents (batch mode by default, individual with `--pikpak-individual`)
6. Final commit and push to GitHub
7. Analyze logs for critical errors
8. Send email notification with status

**Note:** By default the pipeline does not inject `--use-proxy` or `--no-proxy`; each step follows `config.py` via `PROXY_MODULES`. If you pass `--use-proxy` or `--no-proxy`, the override is forwarded to spider, qBittorrent uploader, and PikPak Bridge.

---

## qBittorrent Uploader

**Module:** `apps.cli.qb.uploader`

Uploads torrent magnet links from spider CSV output to qBittorrent.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--mode` | Upload mode: `adhoc` or `daily` | `daily` |
| `--input-file` | Input CSV file name (overrides default date-based name) | Auto-detected |
| `--use-proxy` | Force-enable proxy for qBittorrent API requests | Auto |
| `--no-proxy` | Force-disable proxy for qBittorrent API requests | Auto |
| `--category` | Override qBittorrent category | Mode-dependent default |
| `--from-pipeline` | Internal: running from pipeline | `False` |
| `--session-id` | Report session ID for saving uploader stats | `None` |

With `--session-id`, the staged history row of every torrent qBittorrent rejected is removed so the session commit does not record it as downloaded. If that removal fails, the uploader writes the `(category, magnet)` pair to `<REPORTS_DIR>/D1/unstage_retry/<session_id>.json` and stays green (a same-session re-run drops entries for torrents it got into qBittorrent); the session commit (`apps.cli.db.commit_session`, or the library commit used by the local pipeline and Subscription Monitor) retries those removals before draining and fails without committing if the retry fails too. Likewise, a failed AcquisitionOutcome `queued` write for an added torrent (the write that resets an older completion credential of the same hash) goes to `<REPORTS_DIR>/D1/queued_retry/<session_id>.json`, and the session commit retries it before draining under the same rule. The rclone dedup executor, which runs before the commit, retries the `queued_retry` files in its own workspace first and releases no purge on an acquisition completion while one is still pending (a dry run only checks for them). The uploader exits `1` when no add succeeded, or when either file cannot be written (or a `queued` write fails with no `--session-id` to hand it to).

### Examples

```bash
# Daily mode (default)
python3 -m apps.cli.qb.uploader

# Ad-hoc mode (for custom URL scraping results)
python3 -m apps.cli.qb.uploader --mode adhoc

# Specify input file
python3 -m apps.cli.qb.uploader --input-file my_results.csv

# Use proxy for qBittorrent API
python3 -m apps.cli.qb.uploader --use-proxy

# Override category
python3 -m apps.cli.qb.uploader --mode adhoc --category "Custom Category"
```

---

## qBittorrent File Filter

**Module:** `apps.cli.qb.file_filter`

Filters out small files from recently added torrents in qBittorrent. Sets unwanted files (below the size threshold) to "do not download" priority. For newly added torrents, the filter waits up to 90 seconds for qBittorrent metadata before processing so small files can be filtered before they download.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--min-size` | Minimum file size in MB; files smaller are skipped | `QB_FILE_FILTER_MIN_SIZE_MB` from config (100 if unset) |
| `--days` | Number of days to look back for recently added torrents | `2` |
| `--use-proxy` | Force-enable proxy for qBittorrent API requests | Auto |
| `--no-proxy` | Force-disable proxy for qBittorrent API requests | Auto |
| `--dry-run` | Show what would be filtered without making changes | `False` |
| `--category` | Filter only torrents in this category (deprecated; use `--categories`) | All categories |
| `--categories` | JSON array of categories to filter; overrides `--category` | All categories |
| `--delete-local-files` | Delete local files already downloaded but below the size threshold | `False` |

Behaviour notes:

- External subtitle files (`.srt`, `.ass`, `.ssa`, `.sub`, `.idx`, `.vtt`, `.smi`) are always kept, whatever their size: never deselected and never deleted by `--delete-local-files`. Subtitles inside archives (e.g. `.zip`, `.rar`) are not recognised.
- A torrent whose wanted files are all below the threshold is left untouched (a WARNING is logged), so it still downloads.
- With categories set, the run also removes completed torrents of those categories (files kept) and records their hashes as `completed` in AcquisitionOutcome, like the PikPak bridge.
- Exit code `1` when qBittorrent is unreachable, login fails, or the torrent list cannot be read. An empty list (nothing recent) exits `0`.

### Examples

```bash
# Default: use threshold from config
python3 -m apps.cli.qb.file_filter

# Override threshold (e.g. 50MB) and days
python3 -m apps.cli.qb.file_filter --min-size 50
python3 -m apps.cli.qb.file_filter --min-size 100 --days 3

# Dry run (preview without changes)
python3 -m apps.cli.qb.file_filter --dry-run

# Filter specific category only
python3 -m apps.cli.qb.file_filter --category "Daily Ingestion"

# Filter multiple categories
python3 -m apps.cli.qb.file_filter --categories '["Ad Hoc", "Daily Ingestion"]'

# With proxy
python3 -m apps.cli.qb.file_filter --use-proxy

# Delete already-downloaded small files
python3 -m apps.cli.qb.file_filter --delete-local-files
```

---

## Purge Missing Files

**Module:** `apps.cli.qb.purge_missing_files`

Cleans up torrents stuck in qBittorrent's `missingFiles` state across **all categories** of both the primary and adhoc qB instances. A torrent reaches `missingFiles` once its files are removed from disk (the normal end state after the content is uploaded to cloud).

qB exposes no live on-disk folder size and reports `progress=0` for every `missingFiles` torrent, so per torrent the command **stops** it, forces a **recheck** (qB re-verifies against disk), then reads the re-verified per-file progress. The entry is deleted **with its files** only when the content has shrunk below 50% of the original size *and* every still-present file is at most the `QB_FILE_FILTER_MIN_SIZE_MB` threshold (100MB). Disk presence is determined solely from that rechecked `size` and `progress`, never from download selection priority: a fully or partly present large `priority=0` file blocks deletion, while a rechecked-absent `priority=0` file does not. Incomplete or malformed file or total-size evidence also keeps the torrent. A torrent whose big file is actually still on disk is left alone (stopped, files intact). Only torrents that completed at least `--min-age-hours` ago are considered.

Stopping before the recheck prevents qB from re-seeding a torrent whose files turn out to be present. Note that even `--dry-run` performs the stop+recheck (that is how decisions are computed), so torrents transition out of `missingFiles` to `stopped`; this is non-destructive and reversible.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--min-age-hours` | Only consider torrents that completed at least this many hours ago | `22` |
| `--dry-run` | List decisions without deleting (still stops + rechecks) | `False` |
| `--json` | Emit the per-instance summary as JSON | `False` |

qB is reached directly (no proxy), the same way the reconcile pass connects. The adhoc instance is processed when `QB_URL_ADHOC` is configured; an unreachable adhoc qB is skipped without failing the run.

### Examples

```bash
# Preview decisions without deleting (still stops + rechecks)
python3 -m apps.cli.qb.purge_missing_files --dry-run --json

# Purge (delete entries; delete files only for genuinely-gone content)
python3 -m apps.cli.qb.purge_missing_files

# Widen the age gate to 7 days
python3 -m apps.cli.qb.purge_missing_files --min-age-hours 168
```

---

## Torrent Quality Evidence

**Module:** `apps.cli.qb.quality_evidence`

Collects ADR-024 Phase 1 shadow evidence for production-selected/recently added
torrents whose qBittorrent metadata is available. The collector is read-only
against qBittorrent and exits without running unless
`TORRENT_QUALITY_EVIDENCE_ENABLED=True` or `--force` is provided.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--days` | Number of days to look back for production torrents | `2` |
| `--categories` | JSON array of qBittorrent categories to scan | `TORRENT_QUALITY_CATEGORIES` |
| `--force` | Run even when evidence collection is disabled in config | `False` |
| `--use-proxy` | Force-enable proxy for qBittorrent API requests | Auto |
| `--no-proxy` | Force-disable proxy for qBittorrent API requests | Auto |

### Examples

```bash
python3 -m apps.cli.qb.quality_evidence --days 2 --categories '["Daily Ingestion"]'
python3 -m apps.cli.qb.quality_evidence --force --categories '["Daily Ingestion"]'
```

---

## PikPak Bridge

**Module:** `apps.cli.pikpak.bridge`

Transfers old torrents from qBittorrent to PikPak cloud storage.

Scans `TORRENT_CATEGORY`, `TORRENT_CATEGORY_ADHOC` and `顶级` on the primary qB, and `TORRENT_CATEGORY_ADHOC` and `顶级` on the adhoc qB when `QB_URL_ADHOC` is configured.

Completed torrents in these categories are removed from qBittorrent regardless of `--days`, including ones added outside this project. Their files are kept and are not transferred to PikPak, but they stop seeding.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--days` | Filter torrents older than N days | `3` |
| `--dry-run` | Test mode: no delete or PikPak add | `False` |
| `--individual` | Process torrents individually instead of batch mode | `False` (batch) |
| `--use-proxy` | Force-enable proxy for PikPak and qBittorrent requests | Auto |
| `--no-proxy` | Force-disable proxy for PikPak and qBittorrent requests | Auto |
| `--from-pipeline` | Internal: running from pipeline | `False` |
| `--session-id` | Report session ID for saving PikPak stats | `None` |
| `--root-folder` | PikPak root folder for uploads; each torrent goes under `{root}/{qB category}` | `PIKPAK_ROOT_FOLDER` from config |

### Examples

```bash
# Default: process torrents older than 3 days in batch mode
python3 -m apps.cli.pikpak.bridge

# Custom days threshold
python3 -m apps.cli.pikpak.bridge --days 7

# Dry run mode
python3 -m apps.cli.pikpak.bridge --dry-run

# Individual mode (one by one instead of batch)
python3 -m apps.cli.pikpak.bridge --individual

# With proxy
python3 -m apps.cli.pikpak.bridge --use-proxy

# Custom root folder
python3 -m apps.cli.pikpak.bridge --root-folder "/My Videos"

# Combine options
python3 -m apps.cli.pikpak.bridge --days 5 --dry-run --use-proxy
```

### Exit code

- `0`: normal runs, including a run with nothing to process, a dry run, tasks still running on PikPak, and single magnets that PikPak rejected (counted as failed; the torrent stays in qBittorrent and is retried next run). After 3 consecutive `Storage space is not enough` rejections the batch stops: the rest of the torrents are not attempted (no history row, left in qBittorrent for the next run), and the log shows a warning with the PikPak quota.
- `1`: a systemic failure — PikPak login or token refresh failed, the PikPak offline-task list could not be read, the batch upload hit an unexpected error, `PikpakHistory` could not be read (nothing new is submitted that run), a `PikpakHistory` row could not be written, or the bridge crashed (e.g. the primary qBittorrent login failed). The log ends with `PikPak bridge failed: N error(s)` (or `PikPak bridge failed: unexpected error: ...` for a crash), which marks the pipeline email as FAILED. In `DailyIngestion.yml` / `AdHocIngestion.yml` the step is `continue-on-error`, so the session is still committed. The local `apps.cli.pipeline` also commits the session and logs `PikPak Bridge failed (non-fatal): <reason>` for any bridge failure (non-zero exit, timeout, launch error); that line also marks the email as FAILED.

---

## LTX ed2k Links

**Module:** `apps.cli.pikpak.ltx_ed2k`

Submits LTX releases that JavDB lists only as `ed2k://` links to [aMule](#amule), and to PikPak offline download as a fallback. qBittorrent is not involved.

With `LTX_ED2K_ENABLED` on, the spider queues the link of each movie that has no LTX magnet. JavDB shows ed2k links only to logged-in visitors, so a page fetched without the login session queues nothing. `DailyIngestion.yml` runs this command after the PikPak Bridge when the repository variable `LTX_ED2K_ENABLED` is `true`.

Each run first records how earlier downloads ended, then submits up to 20 links, oldest first. aMule gets each link first. PikPak (`{root}/LTX ed2k`) takes it when aMule rejects it, or has received no data for it for 14 days. If aMule is not configured, PikPak gets every link. Links that were only sent by hand with `apps.cli.amule.submit`, and never queued by the spider, do not go to PikPak.

- While aMule cannot be reached, the links stay queued for the next run.
- A link that failed on PikPak is retried there after 7 days, 3 tries in all. A PikPak task that is still unfinished after 7 days counts as failed. Once another link of the same movie is queued, the failed one is not retried.
- When PikPak is full, the links stay queued for the next run.
- A link whose file was deleted on PikPak is not submitted again.

State is kept in `PikpakHistory` (statuses `queued`, `submitted`, `success`, `failed`; category `LTX ed2k`). aMule downloads use the `amule_*` statuses and category `aMule`.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--dry-run` | List what would be submitted; send and write nothing | `False` |
| `--session-id` | Report session ID recorded on the `PikpakHistory` rows | `None` |
| `--root-folder` | PikPak root folder; files go under `{root}/LTX ed2k` | `PIKPAK_ROOT_FOLDER` from config |

Exit code `1` means the history, aMule, the PikPak login or the PikPak task list failed. A single rejected link is only recorded. The log is `logs/ltx_ed2k.log`.

---

## aMule

**Modules:** `apps.cli.amule.submit`, `apps.cli.amule.status`

Sends `ed2k://` links to aMule and reads their state back. Needs `AMULE_API_URL`
and `AMULE_API_PASSWORD` ([configuration](../self-hoster/configuration.md#amule)).
The daily run submits through [LTX ed2k Links](#ltx-ed2k-links). For a single link in
GitHub Actions, use the manual workflow `AmuleLink.yml`.

```bash
# Read-only: connection state, free space, downloads
python3 -m apps.cli.amule.status

# Also record finished downloads as amule_success
python3 -m apps.cli.amule.status --save

# Send one link; quote it, it contains '|'
python3 -m apps.cli.amule.submit --video-code SNIS-170 --link 'ed2k://|file|...|/'
```

| Command | Argument | Description |
|---------|----------|-------------|
| `submit` | `--link` | ed2k file link (required) |
| `submit` | `--video-code` | Video code recorded with the link (required) |
| `status` | `--save` | Append an `amule_success` row for each submitted file aMule reports as complete |
| `status` | `--all` | Also list downloads this project did not add; by default only their number is shown |

`submit` prints one result:

| Result | Meaning | Exit code |
|--------|---------|-----------|
| `submitted` | aMule accepted the link | `0`, or `1` if its history row was not saved (run it again) |
| `duplicate` | aMule or PikPak already has it; nothing was sent | `0`, or `1` if its history row was not saved (run it again) |
| `rejected` | aMule refused the link, or it is not an ed2k file link | `1` |
| `failed` | Not sent, or the outcome is unknown; safe to run again | `1` |

- `status` shows a submitted file as `missing` when aMule no longer lists it (finished and moved away, or cancelled). It is not sent again.
- A file already recorded as `amule_success` stays listed as `completed`, even after aMule drops it.
- `STALLED` marks a submitted file that has received no data for 14 days. It is not set when aMule reports no timestamp. Nothing is paused or deleted.
- `status` exits `1` when aMule is not configured or cannot be read, or when `--save` is used without database storage.

---

## Migration CLI

**Module:** `apps.cli.db.migration`

Migrates SQLite databases to the current schema version. Also provides backfill and alignment sub-commands.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--history-db` | Path to history.db (for `--backfill-actors`) | From config |
| `--backup` | Backup DB files before migration | `False` |
| `--verify` | Verify schema version and MovieHistory actor columns | `False` |
| `--dry-run` | Schema: preview only. With `--backfill-actors`: fetch but do not UPDATE | `False` |
| `--skip-schema` | Skip schema init (use with `--backfill-actors` or `--normalize-datetimes` only) | `False` |
| `--normalize-datetimes` | Normalize DateTime TEXT columns (history / reports / operations) | `False` |
| `--backfill-actors` | Fill empty ActorName (and related columns) from live detail pages | `False` |
| `--limit` | Backfill: max rows (0 = all) | `0` |
| `--no-proxy` | Backfill: direct HTTP without proxy (debug) | `False` |
| `--use-cf-bypass` | Backfill: enable CF bypass on first fetch attempt | `False` |

#### Inventory-History Alignment Arguments

These arguments control the `--align-inventory-history` sub-command, which aligns inventory-only codes into MovieHistory with JavDB search/detail enrichment.

| Argument | Description | Default |
|----------|-------------|---------|
| `--align-inventory-history` | Run inventory-history alignment | `False` |
| `--align-limit` | Max missing codes to process (0 = all) | `0` |
| `--align-limit-per-worker` | Max completed tasks per proxy worker (0 = use `--align-limit` or all) | `0` |
| `--align-codes` | Comma-separated video codes override | `""` |
| `--align-no-proxy` | Direct HTTP without proxy (debug; proxy enabled by default) | `False` |
| `--align-no-login` | Skip movies requiring JavDB login instead of attempting authentication | `False` |
| `--align-shuffle` | Randomise processing queue to avoid consecutive failures on similar prefixes | `False` |
| `--align-enqueue-qb` | Enqueue upgrade magnets to qBittorrent | `False` |
| `--align-execute-delete` | Schedule purge-plan rows whose upgrade torrent qB accepted as pending dedup records; the daily `apps.cli.rclone.manager --execute` step purges each folder only once its replacement completes, or once the GDrive inventory holds a superseding non-empty copy of the same code (a 中字 copy of a 无字 folder, or a larger copy with the same subtitle state) that is confirmed non-empty on the remote (a PikPak transfer does not count as completion) (destructive; requires `--align-enqueue-qb`) | `False` |
| `--align-output-dir` | Output directory for generated reports/plan files | `""` |
| `--align-qb-category` | qBittorrent category override for upgrade enqueue | `""` |

### Examples

```bash
# Run schema migration
python3 -m apps.cli.db.migration

# Preview migration without changes
python3 -m apps.cli.db.migration --dry-run

# Backup before migration
python3 -m apps.cli.db.migration --backup

# Verify current schema version
python3 -m apps.cli.db.migration --verify

# Backfill actor names from JavDB (with limit)
python3 -m apps.cli.db.migration --backfill-actors --limit 100

# Backfill with CF bypass
python3 -m apps.cli.db.migration --backfill-actors --use-cf-bypass

# Normalize datetime columns
python3 -m apps.cli.db.migration --normalize-datetimes

# Align inventory with history
python3 -m apps.cli.db.migration --align-inventory-history --align-limit 50

# Align with shuffled queue and per-worker limit
python3 -m apps.cli.db.migration --align-inventory-history --align-shuffle --align-limit-per-worker 20
```

---

## Login CLI

**Module:** `apps.cli.login`

Logs into JavDB and extracts the session cookie. Updates `config.py` with the new `JAVDB_SESSION_COOKIE`. Required before using `--url` for custom URL scraping when the existing cookie has expired.

This CLI takes no arguments. It reads credentials from `config.py` (`JAVDB_USERNAME`, `JAVDB_PASSWORD`).

### Usage

```bash
python3 -m apps.cli.login
```

The script will:

1. Log in to JavDB with your credentials
2. Handle captcha (AI-based via GPT Vision API if configured)
3. Extract and update the session cookie in `config.py`
4. Verify the cookie works

### Prerequisites

- `JAVDB_USERNAME` and `JAVDB_PASSWORD` must be set in `config.py`
- Optional: `GPT_API_KEY` and `GPT_API_URL` for AI-based captcha solving

---

## Rollback CLI

**Module:** `apps.cli.db.rollback`

Undoes D1/SQLite writes from an in-progress or failed workflow run. Supports both automated cleanup-on-failure and manual targeted rollback.

**Default mode is dry-run.** Pass `--apply` to actually perform the rollback.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--session-id` | ReportSessions.Id to roll back | `None` |
| `--run-id` | GITHUB_RUN_ID of the failed run | `None` |
| `--attempt` | GITHUB_RUN_ATTEMPT (used with `--run-id`) | `None` |
| `--run-started-at` | ISO timestamp of the failed run's start. Window fallback (without `--include-orphaned`): scanned only when no `--session-id` was given AND (`--run-id` was not given OR it found no session); with `--run-id` it keeps only that run's sessions (RunId-less ones are skipped), without `--run-id` it is unfiltered | `None` |
| `--scope` | Limit cleanup to one logical DB: `reports`, `operations`, `history`, or `all` | `all` |
| `--include-orphaned` | Always scan the `--run-started-at` window, even when `--session-id`/`--run-id` matched, and union the results. This scan is unfiltered: it can include other runs' in_progress sessions, so preview before `--apply` | `False` |
| `--failure-reason` | Annotation persisted to ReportSessions.FailureReason | Auto-derived |
| `--dry-run` | Show what would be deleted (default) | `True` |
| `--apply` | Actually perform the rollback | `False` |
| `--force` | Allow rolling back a committed session | `False` |
| `--shard-date` | YYYY-MM-DD shard date for MovieClaim coordinator rollback | Today |
| `--no-claim-rollback` | Skip MovieClaim coordinator's rollback_staged_movies call | `False` |
| `--auto-resume-finalizing` | For pending-mode sessions in `finalizing` status, drive them to `committed` | `True` |
| `--no-auto-resume-finalizing` | Refuse to act on a pending `finalizing` session when `--scope` is `reports`, `history` or `all`; report it in `failed_sessions` (status unchanged) | `False` |
| `--claim-rollback-attempts` | Total attempts (not retries) for rollback_staged_movies on transient failures | `3` |
| `--log-level` | Logging level: `DEBUG`, `INFO`, `WARNING`, `ERROR` | `INFO` |

### Exit Codes

| Code | Meaning |
|------|---------|
| `0` | Success (or dry-run finished with no errors) |
| `2` | Session is committed (refused without `--force`), a pending `finalizing` session refused under `--no-auto-resume-finalizing`, cross-day reject, or an unparseable `--run-started-at` |
| `3` | Cannot connect to D1/SQLite |
| `4` | Partial failure (a session's rollback errored), refusals of different kinds in one run (committed / `finalizing` plus cross-day) |

### Examples

```bash
# Dry-run targeted rollback
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001

# Apply targeted rollback
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --apply

# Rollback by GitHub run identity
python3 -m apps.cli.db.rollback --run-id 12345 --attempt 1

# Cleanup-on-failure (automated, no specific session known)
python3 -m apps.cli.db.rollback \
  --run-id 12345 --attempt 1 \
  --run-started-at 2026-05-04T19:30:00Z

# Partial scope
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --scope history

# Force rollback of committed session
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 --apply --force

# Legacy sweep (include orphaned sessions in window)
python3 -m apps.cli.db.rollback --session-id 20260504T193000.123456Z-0001-0001 \
  --run-started-at 2026-05-04T19:30:00Z --include-orphaned
```

---

## Operations Diagnosis CLI

**Module:** `apps.cli.ops.diagnose_run`

Collects read-only evidence for a failed workflow run, session, D1 drift check,
or recovery investigation, then persists an `OpsIncidents` record. The command
prints a structured summary and is used by `DailyIngestion.yml` and
`AdHocIngestion.yml` before email notification.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--run-id` | GitHub Actions run ID to associate with the incident. Required unless `--session-id` is provided. | `None` |
| `--attempt` | GitHub Actions run attempt. Stored as `run_attempt`. | `None` |
| `--session-id` | Pipeline session ID in `YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS` format. Required unless `--run-id` is provided. | `None` |
| `--workflow-name` | Workflow name, such as `DailyIngestion`, `AdHocIngestion`, or `TestIngestion`. | `None` |
| `--workflow-result` | Workflow result. Choices: `success`, `failure`, `cancelled`, `skipped`. | `None` |
| `--trigger-source` | Diagnosis trigger label, for example `manual_cli` or `workflow_failure`. | `manual_cli` |
| `--session-status` | Optional session lifecycle status to include as evidence. | `None` |
| `--drift-verdict` | Optional D1 drift verdict to include as evidence, such as `CLEAN`, `SAFE_TO_APPLY`, or an escalation verdict. | `None` |
| `--log` | Log file to scan for error snippets. May be repeated. | `[]` |
| `--json` | Print JSON payload instead of a text summary. | `False` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |

Exit code `0` means no known incident type was detected. Exit code `1` means
a diagnosis was produced for a known incident type. Exit code `2` means the
required run/session identifier was missing, and `3` means an unexpected
diagnosis failure occurred.

### Examples

```bash
# Diagnose a failed workflow run and print JSON for downstream email/API use
python3 -m apps.cli.ops.diagnose_run \
  --trigger-source workflow_failure \
  --run-id 123456789 \
  --attempt 1 \
  --session-id 20260527T120000.000000Z-0001-0001 \
  --workflow-name DailyIngestion \
  --workflow-result failure \
  --json \
  --log logs/pipeline.log \
  --log logs/spider.log

# Record a clean drift check as evidence without classifying it as D1 drift
python3 -m apps.cli.ops.diagnose_run \
  --run-id 123456789 \
  --drift-verdict CLEAN
```

---

## Acquisition Reconcile CLI

**Module:** `apps.cli.ops.reconcile`

Runs the ADR-033 media closed-loop reconcile passes (Phase 1+2+3). By default it
runs all three passes in sequence (`--pass all`):

- **acquisition pass** — reads every configured qBittorrent instance (the primary
  endpoint and, when `QB_URL_ADHOC` is set, the dedicated adhoc endpoint) and
  updates `AcquisitionOutcome` rows from `queued` / `downloading` to
  `downloading`, `completed`, `stalled`, or `failed`. A `completed` /
  `in_library` row whose torrent qB re-added at least 12 hours after its
  `queued_at` (qB `added_on`) is re-queued: `queued_at` moves up to `added_on`,
  so its old completion no longer releases a dedup purge (BFR-052). A
  `completed` row goes back to `downloading` (or records a new completion when
  qB already reports the copy complete); an `in_library` row keeps its state, so
  its purge then waits for the rclone landing check.
- **ownership pass** — collects ownership observations from four sources
  (`gdrive` via `RcloneInventory`, `qb` via `AcquisitionOutcome` bridge, `pikpak`
  via `PikpakHistory` success rows, `nas` a forward-compat stub that is currently
  always a no-op regardless of `RCLONE_NAS_REMOTE`), upserts them into
  `OwnershipLedger`, runs a present sweep to flip
  absent rows to `present=0`, and advances matching `AcquisitionOutcome` rows
  from `completed` to `in_library`. Rows the PikPak bridge marked `offloaded`
  (moved to PikPak, deleted from qB) are never walked to `stalled` / `failed`;
  they can still advance to `in_library`, which does not count as a completion
  for the dedup purge.
- **consumption pass** — polls each media server configured in `MEDIA_SERVERS`
  (see [Media Servers Setup](../self-hoster/media-servers.md)), resolves each
  item's title to a `video_code` via the high/medium/low confidence join-key
  ladder, and writes `ConsumptionSignal` rows (resolved items) and
  `UnresolvedMediaItem` rows (items whose `video_code` could not be resolved).
  If `MEDIA_SERVERS` is empty, this pass is a no-op. If `MEDIA_SERVERS` is
  malformed, the pass exits with code `1`.

When `--pass all` outputs JSON with `--json`, the payload is wrapped:
`{"acquisition": {...}, "ownership": {...}, "consumption": {...}}`.

Run with `STORAGE_BACKEND=d1` in production because `AcquisitionOutcome`,
`OwnershipLedger`, `ConsumptionSignal`, and `UnresolvedMediaItem` are all
D1-canonical in the operations database.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--pass` | Which reconcile pass to run: `acquisition`, `ownership`, `consumption`, or `all` (all three in sequence). | `all` |
| `--source` | Source to reconcile (acquisition pass). Repeatable. Accepts `qb`. | `qb` |
| `--category` | qB category to scan on each configured qB instance (acquisition pass). Repeatable; disables absent-state inference. | All categories (absent-state inference enabled) |
| `--stalled-after-days` | Positive integer. Active outcomes unseen for this many days become `stalled`; after 2x this window they become `failed`. | `RECONCILE_STALLED_DAYS` or `7` |
| `--dry-run` | Compute transitions but write nothing. | `False` |
| `--json` | Print a JSON result payload. Under `--pass all` the payload is `{"acquisition": {...}, "ownership": {...}, "consumption": {...}}`. | `False` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |
| `--repair-failed-live` | One-off repair: count `failed` outcomes whose hash is live on any qB instance (any category). Runs no reconcile pass. | `False` |
| `--apply` | With `--repair-failed-live` only: reset those rows to `stalled` so the next pass re-tracks them. Cannot be combined with `--dry-run`. | `False` (count only) |

Exit code `0` means all requested passes completed without source or write errors.
Exit code `2` means a pass completed with recorded errors, and `1` means an
unexpected CLI failure occurred.

When `--category` is supplied (acquisition pass), the run is treated as a partial
scan: observed hashes can still advance to `downloading` / `completed`, but
outcomes absent from that subset are not marked `stalled` or `failed`.

The default scan covers every category (AdHoc can use `顶级` or a custom
category, and outcomes are keyed by hash). All configured qB instances must be read
successfully before an unseen outcome can be marked `stalled` or `failed`.
If instance construction/login, a category read, or a later malformed qB item
fails, observations already returned by successful instances, categories, or
items still advance outcomes, but absence inference is skipped for the entire
pass and the CLI records an instance-labelled error (exit code `2`). A hash
observed on more than one instance is counted once; a `completed` observation
takes precedence over `downloading`.

### Examples

```bash
# Production cron path: run all three passes against D1 and print JSON
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --pass all --json

# Run only the acquisition pass
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --pass acquisition --json

# Run only the ownership pass
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --pass ownership --json

# Run only the consumption pass (requires MEDIA_SERVERS in config.py)
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --pass consumption --json

# Preview stalled/failed transitions with a wider threshold (acquisition only)
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile \
  --pass acquisition \
  --stalled-after-days 14 \
  --dry-run \
  --json

# Reconcile only one qB category (acquisition pass); absent-state inference disabled
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile \
  --pass acquisition \
  --category "Daily Ingestion"

# One-off repair: count 'failed' rows still live in qB (no writes), then reset them
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --repair-failed-live --json
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --repair-failed-live --apply --json
```

The repair exists because older runs scanned only `TORRENT_CATEGORY` /
`TORRENT_CATEGORY_ADHOC` and walked live torrents in other categories to the
terminal `failed` state. It can also be dispatched from `ReconcileLibrary.yml`
(`repair_failed_live`: `dry-run` or `apply`).

---

## Content Filter CLI

**Module:** `apps.cli.ops.content_filter`

Manages ADR-040 content-filter rules in the `ContentFilterRule` table in the
reports database. The spider loads enabled rules once per run and evaluates
them after detail parsing, before CSV/report persistence and qBittorrent upload.

### Commands

| Command | Description |
|---------|-------------|
| `add` | Add a rule. |
| `list` | List all rules, including disabled rules. |
| `remove` | Delete a rule by id. |
| `enable` | Enable a rule by id, or disable it with `--off`. |

### Supported Rule Shapes

| Dimension | Mode | Value |
|-----------|------|-------|
| `actor` | `exclude` | Required: actor name or actor href. |
| `tag` | `exclude` | Required: tag name. |
| `tag` | `include` | Required: tag name. At least one include tag must match when include rules exist. A movie whose page lists no tags is kept. |
| `gender` | `require_lead` | Required: `female` or `male`. Kept when the lead's gender cannot be read; dropped when the page says it lists no actors. |
| `gender` | `exclude_all_male` | No value; `--value` is rejected. |
| `age` | `min_age` | Required: non-negative integer (drop if any known actor is younger). |
| `age` | `max_age` | Required: non-negative integer (drop if any known actor is older). |

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--dimension` | Rule dimension for `add`. Choices: `actor`, `tag`, `gender`, `age`. | Required |
| `--mode` | Rule mode for `add`. Choices: `exclude`, `include`, `require_lead`, `exclude_all_male`, `min_age`, `max_age`. | Required |
| `--value` | Rule value for `add`: actor name/href, tag name, lead gender, or non-negative integer (age modes) depending on the rule. Required except for `gender exclude_all_male`. | `""` |
| `--id` | Rule id for `remove` and `enable`. | Required |
| `--off` | Disable the rule in `enable` instead of enabling it. | `False` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |

### Examples

```bash
# Drop any movie whose actor name or href matches the value
python3 -m apps.cli.ops.content_filter add \
  --dimension actor \
  --mode exclude \
  --value "/actors/EvkJ"

# Require at least one included tag to be present
python3 -m apps.cli.ops.content_filter add \
  --dimension tag \
  --mode include \
  --value subtitle

# Require a female lead actor
python3 -m apps.cli.ops.content_filter add \
  --dimension gender \
  --mode require_lead \
  --value female

# Drop all-male detail pages
python3 -m apps.cli.ops.content_filter add \
  --dimension gender \
  --mode exclude_all_male

# Inspect and manage rules
python3 -m apps.cli.ops.content_filter list
python3 -m apps.cli.ops.content_filter enable --id 3 --off
python3 -m apps.cli.ops.content_filter enable --id 3
python3 -m apps.cli.ops.content_filter remove --id 3
```

#### Age rules (ADR-040 Phase 2, best-effort)

```bash
# Drop any movie featuring an actor known to be under 18 at the release date
python3 -m apps.cli.ops.content_filter add --dimension age --mode min_age --value 18

# Drop any movie featuring an actor known to be over 40
python3 -m apps.cli.ops.content_filter add --dimension age --mode max_age --value 40
```

Ages are resolved best-effort from minnano-av by actor name, cached in
`ActorMetadata`, and computed at the movie's release date. Actors with no resolved
birthdate have unknown age and never cause a drop.

```bash
python3 -m apps.cli.ops.actor_age list                       # inspect the cache
python3 -m apps.cli.ops.actor_age refresh --href /actors/EvkJ --name "<name>"  # force re-lookup
python3 -m apps.cli.ops.actor_age clear --href /actors/EvkJ   # drop a cached row
```

---

## Event Spine Consumer CLI

**Module:** `apps.cli.ops.events`

Runs the ADR-036 event-spine demonstrator consumer. It reads new `PipelineEvent`
rows by cursor and projects per-session, per-event-type counts into the
`RunEventSummary` table (both in the `javdb-reports` DB). This is the Phase 1
proof of the emit → consume → replay loop; it does not touch the authoritative
`pending→commit` path.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--replay` | For `run_event_summary`, atomically fence stale consumers, reset the cursor and clear the projection, then rebuild it from `seq` 0. | `False` |
| `--batch` | Number of events to read per `read_since` page. Must be `>= 1`. | `500` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |

Exit code is always `0` on a clean run; the number of projected events is logged.

### Examples

```bash
# Project any new events into RunEventSummary (advances the cursor)
python3 -m apps.cli.ops.events

# Rebuild the projection from scratch (idempotent — same result)
python3 -m apps.cli.ops.events --replay
```

`run_event_summary` records each contribution by consumer generation and event
sequence before rebuilding the additive summary rows of the page's sessions. Concurrent normal consumers
therefore deduplicate the same event and cannot move the cursor backwards; a
summary replay changes generation so a consumer that read before the reset
cannot publish stale work. This is replay-safe across D1 HTTP requests, not a
claim that independent requests form one transaction.

Under `STORAGE_BACKEND=dual`, D1 stays authoritative. If a summary write fails
on D1 and the dual connection only records it as drift, the run raises before
rebuilding the summary or advancing the cursor, and SQLite rolls back. Re-run
the command; contributions that already reached D1 are deduplicated.
`--replay` commits its reset before rebuilding, so a failed rebuild leaves D1
and the SQLite mirror on the same generation; re-run `--replay` to rebuild both
from `seq` 0. A mirror already left behind D1's generation rejoins on the next
`--replay`. The consumer reads its cursor, generation and events from D1 only:
a failed D1 read aborts the run instead of falling back to the SQLite mirror.

Before deploying this consumer upgrade, apply
`javdb/migrations/d1/2026_09_21_add_run_event_summary_idempotency.sql` to
`javdb-reports` (Wrangler or `POST /api/migrations/{migration_id}/run`). It
backfills the current-generation ledger from `PipelineEvent` through the
existing `run_event_summary` cursor, so the first ordinary incremental page
retains the historical summary without requiring `--replay`; a count inflated
before the upgrade is corrected when its session is next rebuilt, or everywhere
by `--replay`. Both consumers write the `generation` cursor column it adds, so
apply it before running either.
Do not run the pre-upgrade consumer between the migration and the deployment: it
advances the cursor without ledger rows, so the next rebuild of those sessions
would drop its contributions. If it did run, run `--replay` once after deploying.

---

## Site-Contract Sentinel CLI

**Module:** `apps.cli.ops.sentinel`

Evaluates a session's persisted parse field-health for site-contract drift
(ADR-035). It reads the `ParseRunFieldFill` rows recorded during the run and
scores each field against the declarative parse contract: `critical` fields are
checked against an absolute minimum fill-rate, `soft` fields against their
rolling baseline. The command is read-only and exits with code `4` when critical
drift is detected, so a workflow can gate on it.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--session-id` | Pipeline session ID in `YYYYMMDDTHHMMSS.ffffffZ-TTTT-SSSS` format whose field-health to evaluate. Required. | — |
| `--run-id` | GitHub Actions run ID to associate with the evaluation. | `None` |
| `--attempt` | GitHub Actions run attempt. Stored as `run_attempt`. | `None` |
| `--json` | Print the verdict as a JSON payload instead of a log summary. | `False` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |

Exit code `4` means critical drift was detected for the session; otherwise the
exit code is `0`.

### Examples

```bash
# Evaluate a session's field-health and log the verdict
python3 -m apps.cli.ops.sentinel --session-id 20260527T120000.000000Z-0001-0001

# Print the verdict as JSON for downstream email/API use
python3 -m apps.cli.ops.sentinel \
  --session-id 20260527T120000.000000Z-0001-0001 \
  --run-id 123456789 \
  --attempt 1 \
  --json
```

### Canary Mode (Phase 2)

Independent between-run fetch+parse over pinned pages (`SiteContractSentinel.yml`).
Configure `SENTINEL_CANARY_INDEX_URL` and `SENTINEL_CANARY_ANCHORS` in `config.py`.

```bash
# Phase 1: evaluate a run's fills (gate)
python3 -m apps.cli.ops.sentinel --session-id <id>

# Phase 2: independent canary over pinned pages
python3 -m apps.cli.ops.sentinel --canary

# Print current parsed anchor values as JSON (use output to populate SENTINEL_CANARY_ANCHORS)
python3 -m apps.cli.ops.sentinel --capture-anchors --url <detail-url> [--url ...]
```

Flags applicable to canary mode: `--run-id`, `--attempt`, `--json`, `--log-level`. Exit codes: `0` = clean; `4` = critical drift (recorded as a `site_drift` incident); `3` = the canary could not complete (it fetched/parsed nothing, or it detected drift but failed to persist the incident — the run fails so drift is never silently lost); `1` = internal error.

---

## Proxy Login Probe CLI

**Module:** `apps.cli.ops.login_probe`

Runs the JavDB login (up to 3 attempts) through each `PROXY_POOL` proxy and reports which pass. For each proxy it also records the status, `server` and `cf-mitigated` headers of a plain GET of the login page, so a Cloudflare block can be told apart from an origin-side rejection.

- Read-only: the session cookie is discarded; nothing is written to `config.py`, D1 or the login-state DO.
- Each probed proxy costs up to 3 login attempts (`login_with_retry`, including the CF-clearance retry) on the JavDB account, so proxies are spaced by `--delay`.
- In GitHub Actions, run `ProxyLoginProbe.yml` (manual dispatch); the results table lands in the job summary.

| Argument | Description | Default |
|---|---|---|
| `--only` | Comma-separated proxy names to probe | all of `PROXY_POOL` |
| `--delay` | Seconds between proxies | `20` |

```bash
python3 -m apps.cli.ops.login_probe --only Milan-ARM1,USEast-VA-Node5
```

---

## Session Share Probe CLI

**Module:** `apps.cli.ops.session_share_probe`

Sends the session cookie the coordinator already holds through the `PROXY_POOL` proxies and reports, per proxy, whether JavDB served a logged-in page. It answers whether one session works from several proxies.

- Never logs in, publishes or invalidates login state, or reports proxy health. Requests are direct only, since the bypass service cannot carry the cookie.
- Each proxy sends at most one request every 28–32 s. An `--stage concurrent` run takes about 20 minutes.
- Starts only when the runner registry lists no live runner, and stops when one appears. `SubscriptionMonitor.yml` and `BackfillTorrentQuality.yml` do not register, so check for those yourself.
- Also stops when the session is lost (confirmed once through the proxy that owns the login), on a ban page, when 3 proxies are blocked, or when the login-state version changes.
- In GitHub Actions, run `ProxyLoginProbe.yml` with `mode` set to `session-sequential` or `session-concurrent`.

| Argument | Description | Default |
|---|---|---|
| `--stage` | `sequential`: one request per proxy. `concurrent`: 2, then 5, then all proxies at once, the last step for 25 detail pages each | required |

---

## Subscription Monitor CLI

**Module:** `apps.cli.ops.subscription_monitor`

Scrapes every active `ActorSubscription` through the existing AdHoc spider path
and writes genuinely new releases into the `NewWorks` feed (ADR-054 WS2). It
does not add a new rating-threshold bypass path; AdHoc index selection already
ignores the phase-2 rating and comment gates.

Like `AdHocIngestion.yml`, each actor's spider CSV is uploaded to qBittorrent
via `apps.cli.qb.uploader --mode adhoc` (category `TORRENT_CATEGORY_ADHOC`)
before the session's pending history is committed, so only accepted magnets
land in `TorrentHistory`. If the upload fails (qBittorrent unreachable or
uploader exit != 0) the session is rolled back and the command exits non-zero.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--use-proxy` | Route actor scrapes through the configured proxy pool. | `False` |
| `--dry-run` | List active subscriptions without scraping. | `False` |
| `--log-level` | Logging level. Choices: `DEBUG`, `INFO`, `WARNING`, `ERROR`. | `INFO` |

### Examples

```bash
# List active subscriptions without scraping
python3 -m apps.cli.ops.subscription_monitor --dry-run

# Production-style run against D1, with spider proxying enabled
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.subscription_monitor --use-proxy
```

The scheduled production entrypoint is `SubscriptionMonitor.yml`, which runs
daily after the main ingestion window and can also be dispatched manually.

---

## CF Bypass Probe CLI

**Module:** `apps.cli.ops.cf_bypass_probe`

Diagnostic sweep over the proxy pool's Cloudflare bypass tier. Read-only: it
touches no database and writes no history.

Bypass requests follow the run's own `CF_BYPASS_VIA_PROXY` setting: tunnelled
**through the proxy** to `127.0.0.1` when it is `True`, dialled straight at
`{proxy_ip}:{port}` when it is `False`. Probing the topology production does
not use would report a healthy tier as down, or the reverse. Ports come from
`CF_BYPASS_PORT_MAP` where set, falling back to `CF_BYPASS_SERVICE_PORT`.
Proxies come from `PROXY_POOL` in `config.py`.

### Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--proxy` | Probe only this proxy name. Repeatable. | All of `PROXY_POOL` |
| `--limit` | Probe at most N proxies (`0` = all). Applied after `--proxy`. | `0` |
| `--target` | URL to ask the bypass service for. Must be `https://` on `javdb.com` or a subdomain. | `https://javdb.com/` |
| `--workers` | Thread pool size for probing proxies in parallel. Must be `> 0`. | `8` |
| `--verbose` | Print the first 300 chars of each response body. | `False` |
| `--json` | Emit machine-readable JSON instead of a table. | `False` |
| `--bench` | Benchmark mode: N sequential trials per proxy per port (`0` = protocol probe). | `0` |
| `--ports` | Comma-separated ports to benchmark. Benchmark mode only; overrides the resolved port for every proxy. | Per-proxy resolved port |

Exit code is `0` on a completed sweep, `1` when the proxy selection is empty,
and `2` when an argument is rejected. Invalid values are refused before any
request is made: a non-positive `--workers`, a negative `--limit` / `--bench`, a
`--ports` entry that is not an integer in `1..65535`, and any `--target` that is
not an `https://` URL on an allowed host. The target allowlist exists because
the value is fetched directly *and* handed to every proxy's bypass service,
with response bodies printed into a log the CI workflow uploads as an artifact.

**Port resolution.** Without `--ports`, each proxy is probed on the port
production would use for it — `CF_BYPASS_SERVICE_PORT`, or the
`CF_BYPASS_PORT_MAP` override keyed by that proxy's IP.

### Default mode -- protocol probe

Per proxy, four dialects are dialled and each is reported with status, body
size and content markers (`challenge`, `movie_list`, `json`, `blocked_1020`):

| Attempt | What it answers |
|---|---|
| `DIRECT javdb.com` | Whether the site is currently walled off for that egress IP |
| `GET :{port}/` | Service root — FlareSolverr returns a version banner here, CloudflareBypassForScraping does not |
| `GET :{port}/html?url=` | The dialect the spider actually speaks |
| `GET :8191/` + `POST :8191/v1` | Native FlareSolverr, unwrapping its JSON envelope |

A closing summary lists, per proxy, which attempts answered — or `NOTHING`.

### Benchmark mode (`--bench N`)

Runs N sequential trials per proxy per port against the `/html?url=` endpoint
and reports accuracy plus latency. Trials are sequential within one
(proxy, port) pair because these solvers drive a real browser, so concurrent
trials would measure contention rather than solve time.

A trial counts as good only when **all three** hold:

1. HTTP 200,
2. the body is not a challenge page, and
3. the body contains at least one `href="/v/"` entry link.

That third condition is the point: a solver returning the interstitial with a
200 looks like success by status and size alone. Output includes `ok/trials`,
p50 and max latency, median entry count, and the first failing response body
per port.

### Examples

```bash
# Protocol probe over every proxy in PROXY_POOL
python3 -m apps.cli.ops.cf_bypass_probe

# One proxy, with response bodies
python3 -m apps.cli.ops.cf_bypass_probe --proxy Singapore-ARM1 --verbose

# First 5 proxies against a specific page, as JSON
python3 -m apps.cli.ops.cf_bypass_probe --limit 5 --target "https://javdb.com/?page=1" --json

# Compare two solver ports on one proxy, 5 trials each
python3 -m apps.cli.ops.cf_bypass_probe --proxy Singapore-ARM1 --bench 5 --ports 8000,8002
```

The CI entrypoint is `CFBypassProbe.yml`; see
[GitHub Actions Setup](../self-hoster/github-actions-setup.md).

---

## Config Generator CLI

**Module:** `apps.cli.ops.config_generator`

Generates `config.py` from environment variables. Used by GitHub Actions workflows to materialize a runtime config from `VAR_*` env vars (which in turn come from repository secrets / variables). Not typically run manually except for debugging the GH Actions setup locally.

### Usage

```bash
# GitHub Actions mode — reads VAR_* env vars and writes config.py
python3 -m apps.cli.ops.config_generator --github-actions
```

| Flag | Description |
|---|---|
| `--output`, `-o` | Output path (default `config.py`) |
| `--github-actions` | GitHub Actions mode (empty `GIT_PASSWORD`) |
| `--dry-run` | Print the config without writing it |
| `--quiet`, `-q` | Do not print the masked config |
| `--proxy-pool required\|optional` | When `PROXY_POOL_JSON` is not set, load the pool from the [coordinator roster](../self-hoster/proxy-coordinator.md#22-proxy-roster-adr-065). On failure, `required` stops and `optional` continues without proxies |
| `--emit-masks` | Only register GitHub log masks for the proxies in the existing `--output` file; writes nothing |

### Behavior

- Reads every `VAR_*` env var (e.g. `VAR_QB_URL`, `VAR_QB_USERNAME`)
- Maps `VAR_FOO` → `FOO` in the output `config.py`
- Logs which variables were read (without values, for safety)
- Exits non-zero if any required variable is missing

See [GitHub Actions Setup](../self-hoster/github-actions-setup.md) for the full list of `VAR_*` mappings.

---

## Complete Spider Argument Reference

All arguments accepted by `apps.cli.spider`:

| Argument | Type | Description | Default | Example |
|----------|------|-------------|---------|---------|
| `--dry-run` | flag | Print items without writing CSV | `False` | `--dry-run` |
| `--output-file` | string | Custom CSV filename (without changing directory) | Auto-generated | `--output-file results.csv` |
| `--start-page` | int | Starting page number | `1` | `--start-page 5` |
| `--end-page` | int | Last page number. In daily mode a **floor**, not a limit — with `PAGE_SCAN_DYNAMIC` on the scan continues past it while pages carry today/yesterday badges, up to `PAGE_SCAN_MAX`. To cap a daily run, lower `PAGE_SCAN_MAX` or set `PAGE_SCAN_DYNAMIC=False` | `10` | `--end-page 10` |
| `--all` | flag | Parse until empty page (ignores `--end-page`) | `False` | `--all` |
| `--ignore-history` | flag | Ignore history for READING (scrape all pages) but still SAVE to history. Ad-hoc mode already ignores history for reading by default | `False` | `--ignore-history` |
| `--use-history` | flag | Enable history filter in ad-hoc mode (ad-hoc ignores history for reading by default) | `False` | `--use-history` |
| `--url` | string | Custom URL to scrape (enables ad-hoc mode; add `?page=x` for paginated URLs) | `None` | `--url "https://javdb.com/?vft=2"` |
| `--phase` | choice | Phase to run: `1` (subtitle+today), `2` (today only), `all` (both) | `all` | `--phase 1` |
| `--ignore-release-date` | flag | Ignore today/yesterday tags and download all entries matching phase criteria | `False` | `--ignore-release-date` |
| `--use-proxy` | flag | Force-enable proxy for this run | Auto (`PROXY_MODULES`) | `--use-proxy` |
| `--no-proxy` | flag | Force-disable proxy for this run | Auto (`PROXY_MODULES`) | `--no-proxy` |
| `--sequential` | flag | Force sequential detail processing in proxy pool mode | `False` | `--sequential` |
| `--always-bypass-time` | int (optional) | Minutes to keep using CF bypass after fallback success (omit value or 0 = whole session; omit flag = always direct-first) | `None` | `--always-bypass-time 30` |
| `--max-movies-phase1` | int | Limit phase 1 movies (testing) | `None` | `--max-movies-phase1 10` |
| `--max-movies-phase2` | int | Limit phase 2 movies (testing) | `None` | `--max-movies-phase2 5` |
| `--no-rclone-filter` | flag | Disable rclone inventory filter (do not skip entries already in rclone inventory) | `False` | `--no-rclone-filter` |
| `--href-file` | path | Backfill: process the detail pages listed in the file instead of index pages (daily rules; not with `--url`) | `None` | `--href-file hrefs.tsv` |
| `--replace-dead-torrents` | flag | Also fetch up to 20 movies whose torrent PikPak could not reach and [pick another torrent](history-system.md#dead-torrent-replacement) (scheduled daily runs). Not with `--phase 2` | `False` | `--replace-dead-torrents` |
| `--disable-all-filters` | flag | Disable all filters (history, rclone inventory, release date) -- process every entry from index | `False` | `--disable-all-filters` |
| `--enable-dedup` | flag | Enable rclone dedup detection (compare against rclone inventory) | `False` | `--enable-dedup` |
| `--enable-redownload` | flag | Enable torrent re-download when a same-category torrent is significantly larger | `ENABLE_REDOWNLOAD` config | `--enable-redownload` |
| `--redownload-threshold` | float | Size increase threshold for re-download (0.30 = 30%) | `0.30` | `--redownload-threshold 0.50` |
| `--from-pipeline` | flag | Internal: running from pipeline (uses GIT_USERNAME for commits) | `False` | `--from-pipeline` |
