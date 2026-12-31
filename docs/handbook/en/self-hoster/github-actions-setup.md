# GitHub Actions Deployment Guide

A from-scratch guide for running JAVDB AutoSpider as an automated daily pipeline via GitHub Actions.

## Overview

The GitHub Actions deployment provides:

- **Daily automated scraping** via a cron-triggered workflow (12:00 UTC / 20:00 Beijing Time)
- **Ad-hoc scraping** of custom URLs (actors, tags, etc.) via manual dispatch
- **Encrypted artifact handling** -- config.py, logs, and reports are AES-256-CBC encrypted between jobs
- **Automatic rollback** on pipeline failure (pending-mode writes are deleted, not committed)
- **Email notifications** with run results, statistics, and log attachments

## Step 1 -- Fork or Clone the Repository

Fork `TongWu/JAVDB_AutoSpider` to your own GitHub account, or push your clone to a private repository.

## Step 2 -- Create the `Production` Environment

Go to **Settings > Environments > New environment** and create an environment named **`Production`**.

Both the `DailyIngestion` and `AdHocIngestion` workflows reference `environment: Production` in their job definitions. Secrets and variables scoped to this environment are injected at runtime.

> **Tip:** You can add protection rules (required reviewers, wait timers) to the Production environment for extra safety, but it is not required.

## Step 3 -- Configure Repository Secrets

Go to **Settings > Secrets and variables > Actions > Secrets** (or scope them to the `Production` environment).

The `config_generator` CLI (`python3 -m apps.cli.ops.config_generator --github-actions`) reads these from environment variables prefixed with `VAR_` and writes a `config.py` at the start of each workflow run. Every secret listed below maps to a `VAR_*` env var in the workflow YAML.

### Required Secrets

| Secret | Purpose | Example |
|---|---|---|
| `DEPLOY_KEY` | SSH deploy key (read/write) for git push from CI | Generate with `ssh-keygen -t ed25519` and add the public key as a deploy key on the repo |
| `ARTIFACT_KEY` | Passphrase for AES-256-CBC encryption of config/logs/reports artifacts between jobs | Any strong random string |
| `QB_URL` | qBittorrent Web UI URL (daily mode) | `https://192.168.1.100:8080` |
| `QB_USERNAME` | qBittorrent Web UI username | `admin` |
| `QB_PASSWORD` | qBittorrent Web UI password | |
| `SMTP_SERVER` | SMTP host | `smtp.gmail.com` |
| `SMTP_USER` | SMTP login username | `you@gmail.com` |
| `SMTP_PASSWORD` | SMTP app password | |
| `EMAIL_FROM` | Sender email address | `you@gmail.com` |
| `EMAIL_TO` | Recipient email address | `you@gmail.com` |
| `PROXY_POOL_JSON` | JSON array of proxy objects. Leave it unset to use the [coordinator's proxy roster](proxy-coordinator.md#22-proxy-roster-adr-065) | `[{"name":"Proxy-1","http":"http://1.2.3.4:7890","https":"http://1.2.3.4:7890"}]` |
| `JAVDB_USERNAME` | JavDB login email/username | |
| `JAVDB_PASSWORD` | JavDB login password | |
| `JAVDB_SESSION_COOKIE` | JavDB `_jdb_session` cookie value (auto-refreshed by login) | |
| `GPT_API_URL` | GPT-4o Vision API endpoint for captcha solving | `https://api.openai.com/v1/chat/completions` |
| `GPT_API_KEY` | API key for the GPT captcha solver | `sk-...` |
| `PIKPAK_EMAIL` | PikPak account email | |
| `PIKPAK_PASSWORD` | PikPak account password | |
| `AMULE_API_URL` | amuleapi address, for `AmuleLink.yml` and `LTX_ED2K_ENABLED` (optional) | `https://amule.example.com` |
| `AMULE_API_PASSWORD` | amuleapi admin password, for `AmuleLink.yml` and `LTX_ED2K_ENABLED` (optional) | |

### Optional Secrets (Cloudflare D1 Storage Backend)

Only required when `STORAGE_BACKEND` is set to `d1` or `dual`.

| Secret | Purpose |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID |
| `CLOUDFLARE_API_TOKEN` | Cloudflare API token with D1 read/write permissions |
| `D1_HISTORY_DB_ID` | D1 database ID for history.db |
| `D1_REPORTS_DB_ID` | D1 database ID for reports.db |
| `D1_OPERATIONS_DB_ID` | D1 database ID for operations.db |

### Optional Secrets (Cross-Runner Proxy Coordinator)

Only needed when using the Cloudflare Worker proxy coordinator for multi-runner deployments.

| Secret | Purpose |
|---|---|
| `PROXY_COORDINATOR_TOKEN` | Bearer token for the proxy coordinator Worker |

### Optional Secrets (Dedicated Ad-Hoc qBittorrent Instance)

When set, the ad-hoc workflow uses a separate qBittorrent instance.
`ReconcileLibrary.yml` also reads the primary and optional ad-hoc instances, and
PikPak bridge scans both instances.

| Secret | Purpose |
|---|---|
| `QB_URL_ADHOC` | qBittorrent Web UI URL for ad-hoc downloads |
| `QB_USERNAME_ADHOC` | Falls back to `QB_USERNAME` when empty |
| `QB_PASSWORD_ADHOC` | Falls back to `QB_PASSWORD` when empty |

### Optional Secrets (Rclone / Dedup)

| Secret | Purpose |
|---|---|
| `RCLONE_CONFIG_BASE64` | Base64-encoded `rclone.conf` content (for Google Drive inventory and dedup) |

### Optional Secrets (Telegram Notifications, ADR-039)

Only needed when `NOTIFY_BACKENDS_JSON` includes `"telegram"`.

| Secret | Purpose |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token from [@BotFather](https://t.me/BotFather), e.g. `123456:ABC-DEF...` |
| `TELEGRAM_CHAT_ID` | Target chat/channel id, e.g. `-1001234567890` |

## Step 4 -- Configure Repository Variables

Go to **Settings > Secrets and variables > Actions > Variables**.

These are non-sensitive values. The `config_generator` reads them via `VAR_*` env vars.

### Core Variables

| Variable | Default | Purpose |
|---|---|---|
| `GIT_REPO_URL` | -- | Repository HTTPS URL (e.g. `https://github.com/you/JAVDB_AutoSpider.git`) |
| `GIT_BRANCH` | `main` | Branch for git push |
| `NOTIFY_BACKENDS_JSON` | `["email"]` | JSON array of active notify backends (ADR-039). Add `"telegram"` for a Telegram run summary, or set `["telegram"]` to disable the email report. Requires the `TELEGRAM_*` secrets when telegram is active. |
| `PROXY_MODE` | `pool` | `pool`, `single`, or `None` |
| `PROXY_MODULES_JSON` | `["spider"]` | JSON array of modules that use proxy: `spider`, `qbittorrent`, `pikpak`, `all` |
| `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST_JSON` | `["western_studio_date"]` | JSON array of video-code families excluded from daily ingestion, default `["western_studio_date"]`. Set to `[]` to stop excluding the western studio/date family. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `CAPTCHA_MODEL` | `qwen-vl-ocr` | Vision model for the AI captcha solver (a Variable, not a Secret; optional), e.g. `qwen3.5-flash` |
| `STORAGE_BACKEND` | `sqlite` | `sqlite`, `d1`, or `dual` |
| `D1_RECOVERY_OUTBOX_ENABLED` | `false` | Enable ADR-010 recovery outbox handling for safe D1 write failures. Accepted truthy values include `1`, `true`, `yes`, and `on`. |
| `D1_BATCHING_ENABLED` | `false` | Enable ADR-010 safe-path D1 micro-batching. Accepted truthy values include `1`, `true`, `yes`, and `on`. |
| `D1_STARTUP_REPLAY_ENABLED` | `false` | Enable ADR-010 startup replay before the first D1/Dual operation. Accepted truthy values include `1`, `true`, `yes`, and `on`. |

### Optional Magnet Aggregation Variables (Python API)

These variables are only useful for custom GitHub Actions jobs that generate a
`config.py` for the Python API. The stock ingestion workflows do not serve the
Python API or call external indexer aggregation.

| Variable | Default | Purpose |
|---|---|---|
| `MAGNET_SOURCES_JSON` | `[]` | JSON array of active external magnet indexers, e.g. `["javbus", "sukebei"]`. Empty keeps the `magnet_aggregation` capability false. |
| `JAVBUS_BASE_URL` | `https://www.javbus.com` | JAVBUS indexer base URL. |
| `SUKEBEI_BASE_URL` | `https://sukebei.nyaa.si` | Sukebei indexer base URL. |
| `MAGNET_SOURCES_USE_PROXY` | `true` | Route external indexer fetches through the proxy pool. |
| `MAGNET_SOURCE_TIMEOUT_SECONDS` | `10.0` | Per-source wall-clock budget for external indexer fan-out. |

### Spider Tuning Variables

| Variable | Default | Purpose |
|---|---|---|
| `PAGE_START` | `1` | First page to scrape |
| `PAGE_END` | `10` | Last page to scrape (a floor in daily mode — see `PAGE_SCAN_DYNAMIC`) |
| `PAGE_SCAN_DYNAMIC` | `True` | Keep scanning past `PAGE_END` while pages still have today/yesterday new torrents |
| `PAGE_SCAN_MAX` | `30` | Hard page ceiling for that extension |
| `PAGE_SCAN_STOP_AFTER` | `2` | Consecutive pages with no new torrents that end the scan |
| `PHASE2_MIN_RATE` | `4.0` | Minimum rating for Phase 2 quality filter |
| `PHASE2_MIN_COMMENTS` | `100` | Minimum comment count for Phase 2 quality filter |
| `BASE_URL` | `https://javdb.com` | JavDB base URL |
| `IGNORE_RELEASE_DATE_FILTER` | `False` | Skip release date filtering |
| `INCLUDE_DOWNLOADED_IN_REPORT` | `False` | Include already-downloaded movies in reports |
| `MOVIE_SLEEP` | `8.4,34.4` | Override the spider sleep range in seconds. A lower range can get proxies banned; see [Sleep Tuning](configuration.md#sleep-tuning) |

### qBittorrent Variables

| Variable | Default | Purpose |
|---|---|---|
| `TORRENT_CATEGORY` | `Daily Ingestion` | qBittorrent category for daily mode torrents |
| `TORRENT_CATEGORY_ADHOC` | `Ad Hoc` | qBittorrent category for ad-hoc mode torrents |
| `TORRENT_SAVE_PATH` | (empty = default) | Override torrent save path |
| `AUTO_START` | `True` | Auto-start added torrents |
| `SKIP_CHECKING` | `False` | Skip hash checking |
| `QB_VERIFY_TLS` | `True` | Verify qBittorrent TLS certificates. Set `false` only for a self-signed or otherwise intentionally untrusted HTTPS endpoint. |
| `QB_ALLOW_INSECURE_HTTP` | `False` | Permit an explicitly configured qBittorrent `http://` endpoint. Keep `false` to reject HTTP. |
| `REQUEST_TIMEOUT` | `30` | API request timeout in seconds. `ReconcileLibrary.yml` forwards it to both the primary and optional ad-hoc qB clients. |
| `DELAY_BETWEEN_ADDITIONS` | `1` | Delay in seconds between torrent additions |
| `QB_FILE_FILTER_MIN_SIZE_MB` | `100` | Minimum file size threshold for the file filter |
| `TORRENT_QUALITY_EVIDENCE_ENABLED` | `false` | Run ADR-024 shadow evidence collection after the file filter |
| `TORRENT_QUALITY_POLICY_MODE` | `shadow` | Reserved rollout mode; Phase 1 remains shadow-only |
| `TORRENT_QUALITY_CATEGORIES` | (empty) | Optional JSON array used when the workflow dispatch `categories` input is omitted |

### Proxy Variables

| Variable | Default | Purpose |
|---|---|---|
| `PROXY_POOL_MAX_FAILURES` | `3` | Max consecutive failures before banning a proxy for the session |
| `CF_BYPASS_SERVICE_PORT` | `8000` | CloudFlare bypass service port |
| `CF_BYPASS_ENABLED` | `True` | Enable/disable CF bypass fallback |
| `CF_BYPASS_VIA_PROXY` | `False` | Reach each bypass service by tunnelling through its proxy to `127.0.0.1:{port}` |
| `CF_BYPASS_PORT_MAP_JSON` | `{}` | JSON per-proxy port overrides, e.g. `{"10.0.0.5": 9001}`. Not set by any workflow today |
| `LOGIN_PROXY_NAME` | (empty) | Set: only this proxy may log in (hard pin). Empty: automatic selection ([ADR-063](../../../design/ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md)) |
| `SHARE_LOGIN_SESSION` | `True` | Every parallel detail worker sends the login session's cookie. `False`: only the worker that owns the login does. See [JavDB Login](javdb-login.md#sharing-the-session-across-proxies) |

### Proxy Coordinator Variables

| Variable | Default | Purpose |
|---|---|---|
| `PROXY_COORDINATOR_URL` | (empty) | Cloudflare Worker URL for cross-runner coordination |
| `MOVIE_CLAIM_ENABLED` | `auto` | MovieClaim mutex: `auto`, `true`, or `false` |
| `RUNNER_REGISTRY_ENABLED` | `false` | Register runner in the RunnerRegistry DO |

### Path Variables

| Variable | Default | Purpose |
|---|---|---|
| `REPORTS_DIR` | `reports` | Root directory for all reports |
| `DAILY_REPORT_DIR` | `reports/DailyReport` | Daily CSV output directory |
| `AD_HOC_DIR` | `reports/AdHoc` | Ad-hoc CSV output directory |
| `PARSED_MOVIES_CSV` | `parsed_movies_history.csv` | History CSV filename |

### PikPak Variables

| Variable | Default | Purpose |
|---|---|---|
| `PIKPAK_LOG_FILE` | `logs/pikpak_bridge.log` | PikPak bridge log path |
| `PIKPAK_REQUEST_DELAY` | `2` | Delay in seconds between PikPak API calls |
| `PIKPAK_ROOT_FOLDER` | `/Javdb_AutoSpider` | PikPak root folder for offline downloads |
| `LTX_ED2K_ENABLED` | `false` | `true` makes `DailyIngestion.yml` queue LTX releases that exist only as ed2k links and submit them to aMule, with PikPak as fallback |

### Rclone Variables

| Variable | Default | Purpose |
|---|---|---|
| `RCLONE_FOLDER_PATH` | (empty) | Rclone remote path for inventory/dedup |

### Log File Variables

| Variable | Default |
|---|---|
| `SPIDER_LOG_FILE` | `logs/spider.log` |
| `UPLOADER_LOG_FILE` | `logs/qb_uploader.log` |
| `PIPELINE_LOG_FILE` | `logs/pipeline.log` |
| `EMAIL_NOTIFICATION_LOG_FILE` | `logs/email_notification.log` |
| `SMTP_PORT` | `587` |

## Step 5 -- How config.py is Generated

In CI, there is no persistent `config.py` file. Instead, the **setup job** in each workflow runs:

```bash
python3 -m apps.cli.ops.config_generator --github-actions
```

This script reads every `VAR_*` environment variable (populated from Secrets and Variables above) and writes a complete `config.py`. The file is then encrypted with `ARTIFACT_KEY` and passed between jobs as an encrypted artifact.

Each downstream job (run-pipeline, email-notification, commit-results, cleanup-on-failure) decrypts the artifact using the `restore-encrypted-config` composite action before it can run Python code that imports `config`.

## Step 6 -- Enable and Verify the Daily Ingestion Cron

The `DailyIngestion.yml` workflow has a `schedule` trigger:

```yaml
schedule:
  - cron: '00 12 * * *'   # 12:00 UTC = 20:00 Beijing Time
```

GitHub Actions crons can be delayed by up to 15 minutes during high-load periods. The cron is active on the **default branch** only.

To verify:

1. Go to **Actions > JavDB Daily Ingestion Pipeline**
2. Click **Run workflow** (manual dispatch) for a test run
3. Check the run completes successfully
4. Wait for the next scheduled trigger

### DailyIngestion Workflow Structure

| Job | Purpose |
|---|---|
| `setup` | Checkout, install dependencies, generate + encrypt config.py |
| `run-pipeline` | Health check, spider, qBittorrent uploader, file filter, PikPak bridge, rclone dedup, session commit |
| `cleanup-on-failure` | Rolls back uncommitted D1/pending writes on failure |
| `email-notification` | Sends result email, runs alert-and-pause on critical pending alerts |
| `commit-results` | Commits CSV reports and database files back to the repo |

### Concurrency Rules

GitHub keeps only **one pending run per concurrency group**; a newly queued run cancels the pending one, with no email.

- With `STORAGE_BACKEND=d1`, `DailyIngestion` uses one group per trigger (`daily-ingestion-<ref>-<event>`). A queued cron run only waits behind another cron run, so a manual dispatch can never cancel it. Manual dispatches serialise among themselves.
- With `sqlite` or `dual`, `DailyIngestion` keeps one shared group (`daily-ingestion-<ref>`). `commit-results` commits whole `reports/*.db` snapshots, and two overlapping runs would overwrite each other's rows. In these modes a manual dispatch can still cancel a pending cron run.
- With `d1`, a manual `DailyIngestion` run may run alongside the cron, as `AdHocIngestion` and `SubscriptionMonitor` already do. It writes its own `Javdb_Manual_<UTC time>.csv` so it never appends to the cron's `Javdb_TodayTitle_<date>.csv`.
- `WeeklyDedup` and `RcloneManager` share the `rclone-manager` group so two inventory scans never race. Operator rule: do not dispatch `RcloneManager` while one of these runs is active and the Sunday `WeeklyDedup` is pending, or the pending run is cancelled. Check the Actions list for scheduled runs that ended `cancelled`.

### Backfill Batches (DailyIngestion dispatch)

A manual `DailyIngestion` dispatch with `backfill_after_id` set runs a **backfill batch** instead of the index scan. It exports zero-torrent movies via `apps.cli.ops.backfill_hrefs` and passes them to the spider with `--href-file`. Everything else is the normal Daily pipeline: same rules, same qBittorrent category. It uses the manual-dispatch concurrency rules above: it serialises with other dispatches and, with `STORAGE_BACKEND=d1`, may run alongside the scheduled cron.

| Input | Default | Meaning |
|---|---|---|
| `backfill_after_id` | (empty) | Empty = normal daily run. Otherwise process movies with `MovieHistory.Id` greater than this value; start at `0` |
| `backfill_limit` | `300` | Movies per batch |
| `backfill_since` | `2026-09-07` | Only movies updated on/after this date |
| `href_list` | (empty) | Explicit detail pages to revisit instead of an exported batch: `<href> <video_code>` pairs separated by newlines or `;`. Takes precedence over `backfill_after_id`. Used for targeted recovery (e.g. BFR-051) |

How to run it:

- Each run writes its own `Javdb_Backfill_after<ID>_<UTC time>.csv`. An `href_list` run writes `Javdb_Recovery_<UTC time>.csv`.
- The run summary prints the next `backfill_after_id` to use. Dispatch again with that value.
- Stop when the summary says nothing is left.

### AdHocIngestion Workflow

Triggered only by **manual dispatch** (workflow_dispatch). Requires a target URL input.

Go to **Actions > JavDB Ad-Hoc Ingestion Pipeline > Run workflow** and fill in:

- **url** (required): Target URL (e.g. `https://javdb.com/actors/EvkJ`)
- **start_page** / **end_page**: Page range (leave end_page empty to scan all pages)
- **phase**: `all`, `1` (subtitle only), or `2` (non-subtitle only)
- **history_filter**: Check history before processing
- **date_filter**: Filter by release date
- **qb_category**: Custom qBittorrent category (empty = default "Ad Hoc"; see **qb_target** for how it affects the instance)
- **qb_target**: Which qBittorrent instance downloads the torrents, independent of the category:
  - `auto` (default): category `顶级` uses the primary instance (`QB_URL`); anything else uses `QB_URL_ADHOC`, or the primary instance when that is unset
  - `primary`: always use `QB_URL`; the run fails at setup if `QB_URL`, `QB_USERNAME` or `QB_PASSWORD` is unset
  - `adhoc`: always use `QB_URL_ADHOC`; the run fails at setup if that secret is unset
  - After the upload, the file filter works on that instance by category, not only on this run's torrents. For **qb_category** and `顶级`, it skips small files in torrents added in the last two days (and deletes their downloaded parts if the runner can reach them), and removes completed torrents of any age while keeping their files

### SubscriptionMonitor Workflow

`SubscriptionMonitor.yml` runs daily at **14:00 UTC** and can also be triggered
manually. It reads active `ActorSubscription` rows from D1, scrapes each actor
through the existing AdHoc spider path, uploads each actor's CSV to
qBittorrent (category `TORRENT_CATEGORY_ADHOC`, `QB_*_ADHOC` credentials with
fallback to `QB_*`), commits the session only after a successful upload, and
writes genuinely new releases into the `NewWorks` feed. A failed qBittorrent
upload rolls that session back and fails the job.

Manual inputs:

- **proxy_spider**: Enable proxy use for actor-page scrapes.
- **dry_run**: List active subscriptions without scraping.
- **runner**: Choose `ubuntu-latest` or `self-hosted`.
- **log_level**: CLI log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`).

The workflow uses the same `Production` environment secrets and variables as
the ingestion workflows, including the D1 credentials, JavDB login credentials,
proxy settings, and `DEPLOY_KEY`. It does not use `ARTIFACT_KEY` — logs are
uploaded as plaintext artifacts.

## Step 7 -- Monitoring

### Email Notifications

Both workflows send email notifications on every run (success, failure, or cancellation). The email includes:

- Pipeline status summary
- Spider statistics (pages, entries found, parsed, skipped)
- Log file attachments (encrypted, then decrypted for email)
- D1 drift advisory banner (if applicable)

### GitHub Actions UI

- **Step Summary**: The spider writes a Markdown summary table to `$GITHUB_STEP_SUMMARY` showing pages/found/parsed/skipped/failed counts
- **Artifacts**: Encrypted logs and reports are uploaded as run artifacts (7-day retention for logs/reports, 14-day for rollback logs)
- **Workflow status badge**: Add the badge to your README:
  ```markdown
  [![JavDB Daily Ingestion Pipeline](https://github.com/YOUR_USER/YOUR_REPO/actions/workflows/DailyIngestion.yml/badge.svg)](https://github.com/YOUR_USER/YOUR_REPO/actions/workflows/DailyIngestion.yml)
  ```

### Decrypting Artifacts Locally

To inspect encrypted artifacts downloaded from the Actions UI:

```bash
# Decrypt logs
openssl enc -aes-256-cbc -d -pbkdf2 -iter 100000 \
  -in logs.tar.gz.enc -pass pass:"YOUR_ARTIFACT_KEY" | tar -xzf -

# Decrypt reports
openssl enc -aes-256-cbc -d -pbkdf2 -iter 100000 \
  -in reports.tar.gz.enc -pass pass:"YOUR_ARTIFACT_KEY" | tar -xzf -
```

## Other Workflows

| Workflow | Trigger | Purpose |
|---|---|---|
| `QBFileFilter.yml` | Cron (2h after daily ingestion) | Filter small files from recently added torrents |
| `PurgeMissingFiles.yml` | Daily cron / manual dispatch | Delete `missingFiles` torrents from both qB instances: stop + recheck each, then delete the entry (with files only when content shrank past 50% and residue ≤ 100MB). Inputs: `dry_run`, `min_age_hours` (default 22) |
| `ReconcileLibrary.yml` | Hourly cron / manual dispatch | Run ADR-033 closed-loop passes: acquisition outcomes against live qB state + ownership ledger (gdrive/qb/pikpak/nas) + consumption signal from media servers |
| `SubscriptionMonitor.yml` | Daily cron / manual dispatch | Scrape followed actors through the AdHoc path, upload to qBittorrent, and write the New Works feed |
| `WeeklyDedup.yml` | Weekly cron | Rclone deduplication |
| `RollbackD1.yml` | Manual dispatch | Manual session rollback |
| `RestoreRunReports.yml` | Manual dispatch | Commit a failed run's reports from its encrypted artifact (Commit Results only runs on success). Only DailyIngestion/AdHocIngestion runs from the branch it is dispatched on are accepted, and it refuses while an ingestion run on that branch is still queued or running; files changed on the branch since that run's commit are skipped, and the D1 outbox/drift logs are never restored. Input: `run_id` |
| `StaleSessionCleanup.yml` | Daily cron | Auto-cleanup sessions stuck > 48h |
| `CFBypassProbe.yml` | Manual dispatch / scoped branch push | Read-only diagnostic sweep over the proxy pool's CloudFlare bypass tier. Inputs: `proxies`, `limit`, `target`, `verbose`, `bench`, `ports`, `runner` |
| `ProxyLoginProbe.yml` | Manual dispatch | Run the JavDB login (up to 3 attempts) through each proxy and report which pass, or test sharing the current session without logging in. Inputs: `mode`, `only`, `delay`, `runner` |
| `AmuleLink.yml` | Manual dispatch | Show aMule downloads, or send one ed2k link and record it in D1. Inputs: `action` (`status` / `submit`), `video_code`, `link`, `save` |
| `Migration.yml` | Manual dispatch | Database migration runner |
| `BackfillTorrentQuality.yml` | Manual dispatch | BFR-052 one-off: re-fetch detail pages to fill TorrentHistory `ResolutionType` / `FileCount` in batches. Dry run unless `dry_run=false` + `confirm_production=I-UNDERSTAND`. Inputs: `after_id`, `requests_so_far`, `limit`, `max_batches`, `since`, `no_proxy` |
| `TestIngestion.yml` | Push / PR / manual dispatch | Smoke-test the full ingestion path; rollback runs on cleanup |
| `build-rust-extension.yml` | On push/PR | Build Rust wheel for CI |
| `unit-tests.yml` | On push/PR | Impact-based test selection |

### ReconcileLibrary Workflow

`ReconcileLibrary.yml` runs the ADR-033 Phase 1+2+3 reconciliation passes. It
runs every hour and invokes:

```bash
STORAGE_BACKEND=d1 python3 -m apps.cli.ops.reconcile --pass all --json
```

It reads the primary qBittorrent instance and, when `QB_URL_ADHOC` is set, the
optional ad-hoc instance. Its qB connection policy comes from the repository
Variables `QB_VERIFY_TLS` and `QB_ALLOW_INSECURE_HTTP`; `REQUEST_TIMEOUT` is
forwarded to both clients.

`--pass all` runs all three passes in sequence:

1. **Acquisition pass** — reads live qBittorrent state and updates
   `AcquisitionOutcome` rows (`queued` / `downloading` → `downloading`,
   `completed`, `stalled`, or `failed`). A torrent reported in qB's
   `missingFiles` state (its files were deleted from disk after the download
   completed) is treated as `completed`. This pass does **not** delete
   anything from qB: `missingFiles` cannot distinguish "files genuinely gone"
   from "disk temporarily unavailable", so deleting on the strength of a state
   snapshot risks destroying content that is still on disk. Deletion belongs to
   `PurgeMissingFiles.yml`, which stops and rechecks each torrent first.
   Observations already read are retained as positive evidence. If any
   configured qB read is incomplete, the pass does not infer `stalled` or
   `failed` from absence; it preserves the positive evidence, reports the
   incomplete acquisition, and exits `2`.
2. **Ownership pass** — collects ownership observations from four sources and
   upserts them into `OwnershipLedger`:
   - `gdrive` — projects the existing `RcloneInventory` table (no extra rclone
     call required; populated by `WeeklyDedup.yml`).
   - `qb` — bridges completed `AcquisitionOutcome` rows as ownership evidence.
   - `pikpak` — reads `PikpakHistory` success rows.
   - `nas` — a forward-compat stub that currently always logs and yields nothing,
     regardless of any configuration. `RCLONE_NAS_REMOTE` in `config.py` is a
     placeholder for when NAS collection is implemented; setting it has no effect
     today. Leaving `nas` in the source list is harmless.

   After collecting, the ownership pass runs a **present sweep**: for each
   source, rows present in a previous snapshot but absent from the current one
   have their `present` flag set to `0` (audit-preserving; rows are never
   deleted). Finally, `AcquisitionOutcome` rows whose `video_code` now appears in
   a persistent (`gdrive` or `nas`) Ledger source are advanced to `in_library`.
3. **Consumption pass** — polls each media server in `MEDIA_SERVERS` (supplied
   via the `MEDIA_SERVERS_JSON` secret; see
   [Media Servers Setup](media-servers.md)), resolves item titles to
   `video_code` values via the join-key confidence ladder, and writes
   `ConsumptionSignal` and `UnresolvedMediaItem` rows. If `MEDIA_SERVERS_JSON`
   is not set, this pass is a no-op.

The whole workflow always runs on the `self-hosted` runner because qBittorrent
is typically reachable only from the operator's network.
The acquisition pass scans every qB category on each instance (outcomes are
keyed by hash, and AdHoc runs may use `顶级` or a custom category), so a live
torrent is never inferred absent because of its category.

Manual dispatch inputs:

| Input | Default | Purpose |
|---|---|---|
| `stalled_after_days` | `7` | Positive integer. Active outcomes unseen for this many days become `stalled`; after 2x this window they become `failed`. |
| `dry_run` | `false` | Compute transitions and print JSON without writing rows. |
| `repair_failed_live` | `off` | One-off repair run instead of the passes. `dry-run` prints how many `failed` outcomes are live in qB; `apply` resets them to `stalled` on D1 so the next hourly run re-tracks them. |

### CFBypassProbe Workflow

`CFBypassProbe.yml` runs `apps.cli.ops.cf_bypass_probe` against the proxy pool.
It answers three questions a normal ingestion run cannot, because failures on
the bypass tier are `DEBUG`-only:

1. Is JavDB currently serving a site-wide challenge, per proxy?
2. What protocol does each proxy's bypass service actually speak —
   CloudflareBypassForScraping (`GET /html?url=`) or FlareSolverr (`POST /v1`)?
3. When a solver does answer, is the payload a real page or the interstitial
   returned as a false success?

It is read-only: no database access, no history writes, no commits. The probe
log is uploaded as the `cf-bypass-probe-log` artifact.

Manual dispatch inputs:

| Input | Default | Purpose |
|---|---|---|
| `proxies` | `''` | Comma-separated proxy names. Empty = every proxy in `PROXY_POOL`. |
| `limit` | `0` | Probe at most N proxies (`0` = no cap). Applied after the name filter. |
| `target` | `https://javdb.com/` | URL to ask the bypass service for. Must be `https://` on `javdb.com` or a subdomain; anything else fails the step. |
| `verbose` | `true` | Print the first 300 chars of every response body. Protocol-probe mode only. |
| `bench` | `0` | Benchmark mode: N sequential trials per proxy per port (`0` = protocol probe instead). |
| `ports` | `''` | Comma-separated bypass ports to benchmark, e.g. `8000,8002`. Empty = the port resolved per proxy from `CF_BYPASS_PORT_MAP` / `CF_BYPASS_SERVICE_PORT`. |
| `runner` | `ubuntu-latest` | Runner type: `ubuntu-latest` or `self-hosted`. |

The workflow also runs on pushes to `claude/ingestion-cloudflare-bypass-debug-**`
branches that touch the probe or the workflow file. A push carries no dispatch
inputs, so that path falls back to its own in-workflow defaults rather than the
values above.

See the [CLI Reference](../developer/cli-reference.md#cf-bypass-probe-cli) for
what each mode reports.

### ProxyLoginProbe Workflow

In its default `login` mode, `ProxyLoginProbe.yml` runs `apps.cli.ops.login_probe`: the real JavDB login (up to 3 attempts) through each `PROXY_POOL` proxy. The `session-*` modes never log in; see `mode` below. In `login` mode:

- Per proxy it reports whether the login passed, the login page's status and `server` / `cf-mitigated` headers, and the login error message.
- A failed login POST reports its own `cf-mitigated` value: `none` means the 403 came from JavDB's origin rather than a Cloudflare block.
- Read-only: the cookie is discarded; nothing is written to config, D1 or the login-state DO. Results land in the job summary.
- Each `login` dispatch performs up to 3 login attempts per probed proxy on the JavDB account, so use `only` to probe a few at a time.

Manual dispatch inputs:

| Input | Default | Purpose |
|---|---|---|
| `mode` | `login` | `login` logs in per proxy. `session-sequential` / `session-concurrent` never log in: they run [`session_share_probe`](../developer/cli-reference.md#session-share-probe-cli) with the coordinator's current cookie. |
| `only` | `''` | `login` mode: comma-separated proxy names. Empty = every proxy in `PROXY_POOL`. |
| `delay` | `20` | `login` mode: seconds between proxies. |
| `runner` | `ubuntu-latest` | Runner type: `ubuntu-latest` or `self-hosted`. Use the tier `DailyIngestion` runs on. |

It needs the same secrets and variables as the daily login: the proxy pool (`PROXY_POOL_JSON`, or the coordinator roster), `JAVDB_USERNAME`, `JAVDB_PASSWORD`, and the `CF_BYPASS_*` variables. The `session-*` modes get no JavDB credentials and always need `PROXY_COORDINATOR_URL` and `PROXY_COORDINATOR_TOKEN`. See the [CLI Reference](../developer/cli-reference.md#proxy-login-probe-cli).

### Media Servers secret {#media-servers-secret}

The consumption pass reads `MEDIA_SERVERS` from `config.py`, which is generated
at runtime from the encrypted `config.py.enc` plus repository secrets. To enable
the consumption pass in `ReconcileLibrary.yml`, add the `MEDIA_SERVERS_JSON`
repository secret:

1. Go to **Settings → Secrets and variables → Actions → New repository secret**.
2. Name: `MEDIA_SERVERS_JSON`.
3. Value: the `MEDIA_SERVERS` list serialized as JSON, for example:

   ```json
   [{"type":"emby","instance":"emby-nas","base_url":"http://192.168.1.50:8096","token":"your_emby_api_key","libraries":["JAV"]}]
   ```

4. Save. The `config_generator` reads `VAR_MEDIA_SERVERS_JSON` and injects it as
   `MEDIA_SERVERS = <value>` in the generated `config.py`.

If the secret is absent or empty, `MEDIA_SERVERS` defaults to `[]` and the
consumption pass is a no-op. See [Media Servers Setup](media-servers.md) for
the full field reference and credential setup instructions.

## Troubleshooting

- **`ARTIFACT_KEY secret is not configured`**: Every job guards against a missing `ARTIFACT_KEY`. Add it as a repository secret.
- **`DEPLOY_KEY` errors**: The SSH deploy key must have write access. Add the public key under **Settings > Deploy keys** with "Allow write access" checked.
- **Config generation fails**: Check that all required `VAR_*` environment variables are populated. The `config_generator` logs which variables it reads.
- **Cron not firing**: GitHub disables scheduled workflows on repositories with no activity for 60 days. Push a commit or manually trigger a run to re-enable.
- **Email not sent**: Check `SMTP_*` secrets. Gmail requires an App Password (not your login password) and may require "Allow less secure apps" or an OAuth setup.

For more troubleshooting, see [../ops/troubleshooting.md](../ops/troubleshooting.md).
