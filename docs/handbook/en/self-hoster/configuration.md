# Configuration Reference

Complete reference for every configuration variable in JAVDB AutoSpider.

The primary configuration file is **`config.py`**. Copy `config.py.example` to
`config.py` and fill in your values. The file is git-ignored so credentials are
never committed.

Environment variables for the Web API and Docker are covered in
[Section 16](#16-environment-variables).

---

## Table of Contents

1. [Git Configuration](#1-git-configuration)
2. [qBittorrent Configuration](#2-qbittorrent-configuration)
3. [SMTP / Email](#3-smtp--email)
4. [Proxy Configuration](#4-proxy-configuration)
5. [CloudFlare Bypass](#5-cloudflare-bypass)
6. [Spider Configuration](#6-spider-configuration)
7. [JavDB Login](#7-javdb-login)
8. [AI Operations Diagnosis](#8-ai-operations-diagnosis)
9. [Logging](#9-logging)
10. [Parsing / Re-download](#10-parsing--re-download)
11. [File Paths / Database Paths](#11-file-paths--database-paths)
12. [PikPak](#12-pikpak)
13. [Rclone / Dedup](#13-rclone--dedup)
14. [qBittorrent File Filter](#14-qbittorrent-file-filter)
15. [Media Closed Loop](#15-media-closed-loop)
16. [Environment Variables](#16-environment-variables)

---

## 1. Git Configuration

Used for pushing reports and history files to a GitHub repository.

| Variable | Type | Default | Description |
|---|---|---|---|
| `GIT_USERNAME` | `str` | `''` | GitHub username. |
| `GIT_PASSWORD` | `str` | `''` | GitHub password or personal access token (PAT). A PAT with `repo` scope is recommended over a password. Generate one at *GitHub Settings > Developer settings > Personal access tokens*. |
| `GIT_REPO_URL` | `str` | `''` | Full HTTPS clone URL of the repository, e.g. `https://github.com/user/repo.git`. |
| `GIT_BRANCH` | `str` | `'main'` | Branch name to push to. |

---

## 2. qBittorrent Configuration

Controls how the uploader connects to the qBittorrent Web UI and adds torrents.

### Primary Instance

| Variable | Type | Default | Description |
|---|---|---|---|
| `QB_URL` | `str` | `''` | Full URL of the qBittorrent Web UI including scheme, e.g. `https://192.168.1.100:8080`. If the scheme is omitted the app tries HTTPS first then retries HTTP automatically. |
| `QB_ALLOW_INSECURE_HTTP` | `bool` | `False` | Set to `True` when either configured qB URL uses plain `http://`. Required for validation; `config_generator` sets this automatically when generating from either HTTP URL. For `ReconcileLibrary.yml` GitHub Actions, set repository Variable `QB_ALLOW_INSECURE_HTTP`; the workflow passes it as `VAR_QB_ALLOW_INSECURE_HTTP` to generated runtime configuration. |
| `QB_VERIFY_TLS` | `bool` | `True` | Whether to verify TLS certificates when connecting to qBittorrent. Set to `False` for self-signed certificates. For `ReconcileLibrary.yml` GitHub Actions, set repository Variable `QB_VERIFY_TLS`; the workflow passes it as `VAR_QB_VERIFY_TLS` to generated runtime configuration. Leave it unset to retain `True`. |
| `QB_USERNAME` | `str` | `''` | qBittorrent Web UI username. |
| `QB_PASSWORD` | `str` | `''` | qBittorrent Web UI password. |

### Torrent Settings

| Variable | Type | Default | Description |
|---|---|---|---|
| `TORRENT_CATEGORY` | `str` | `'Daily Ingestion'` | Category assigned to torrents added in daily mode. |
| `TORRENT_CATEGORY_ADHOC` | `str` | `'Ad Hoc'` | Category assigned to torrents added in ad-hoc mode. |
| `TORRENT_SAVE_PATH` | `str` | `''` | Custom download save path. Leave empty to use the qBittorrent default. |
| `AUTO_START` | `bool` | `True` | Start torrents immediately after adding. Set to `False` to add in paused state. |
| `SKIP_CHECKING` | `bool` | `False` | Skip hash checking when adding torrents. |

### Adhoc Instance (Optional)

A dedicated second qBittorrent instance for ad-hoc scraping. When configured,
`pikpak_bridge` and the acquisition reconciliation pass scan both the primary
and adhoc instances. Reconciliation scans every selected category on each
configured instance; it does not limit the adhoc instance to the "Ad Hoc"
category. If either configured instance cannot be constructed, logged in, or
read, reconciliation exits `2`, preserves successful observations, and skips
all absence-based `stalled` / `failed` inference for that pass.

`QB_ALLOW_INSECURE_HTTP` applies to both qB URLs and defaults to `False`.
Generated configuration enables it when either configured URL explicitly uses
`http://`; an explicit `QB_ALLOW_INSECURE_HTTP=False` remains authoritative and
will reject an HTTP endpoint instead of silently weakening the secure policy.

| Variable | Type | Default | Description |
|---|---|---|---|
| `QB_URL_ADHOC` | `str` | `''` | URL of the adhoc qBittorrent instance. Leave empty to disable. |
| `QB_USERNAME_ADHOC` | `str` | `''` | Username for the adhoc instance. Falls back to `QB_USERNAME` when empty. |
| `QB_PASSWORD_ADHOC` | `str` | `''` | Password for the adhoc instance. Falls back to `QB_PASSWORD` when empty. |

### Connection Settings

| Variable | Type | Default | Description |
|---|---|---|---|
| `REQUEST_TIMEOUT` | `int` | `30` | Timeout in seconds for qBittorrent API requests. For `ReconcileLibrary.yml` GitHub Actions, set repository Variable `REQUEST_TIMEOUT`; the workflow passes it as `VAR_REQUEST_TIMEOUT` to generated runtime configuration. |
| `DELAY_BETWEEN_ADDITIONS` | `int` | `1` | Delay in seconds between consecutive torrent additions. |

---

## 3. SMTP / Email

Email notification settings. Notifications are sent after pipeline runs with a
summary of new torrents found.

| Variable | Type | Default | Description |
|---|---|---|---|
| `SMTP_SERVER` | `str` | `'smtp.gmail.com'` | SMTP server hostname. |
| `SMTP_PORT` | `int` | `587` | SMTP server port. Use `587` for STARTTLS (Gmail default) or `465` for SSL. |
| `SMTP_USER` | `str` | `''` | SMTP login username (usually your email address). |
| `SMTP_PASSWORD` | `str` | `''` | SMTP login password. For Gmail, use an App Password (enable 2FA first, then generate at *Google Account > Security > App passwords*). |
| `EMAIL_FROM` | `str` | `''` | Sender address shown in notification emails. |
| `EMAIL_TO` | `str` | `''` | Recipient address for notification emails. |

### Notification Backends (ADR-039)

Pipeline run notifications fan out to one or more pluggable backends selected by
`NOTIFY_BACKENDS`, with per-backend failure isolation — one backend failing does
not block the others. The `email` backend sends the full HTML report (above); any
other active backend (e.g. `telegram`) receives a condensed run summary.

| Variable | Type | Default | Description |
|---|---|---|---|
| `NOTIFY_BACKENDS` | `list[str]` \| `str` | `['email']` | Active notify backends, tried in order. Defaults to email only, so existing setups are unchanged. Accepts a list (`['email', 'telegram']`) or a CSV string (`'email, telegram'`). Set `['telegram']` to disable the email report entirely. Unknown or unconfigured backends are skipped and reported in the returned results (`NotifyResult(ok=False)`). |
| `TELEGRAM_BOT_TOKEN` | `str` | `''` | Telegram bot token from [@BotFather](https://t.me/BotFather). Required when `'telegram'` is active. |
| `TELEGRAM_CHAT_ID` | `str` | `''` | Target chat or channel id the bot posts to (e.g. `-1001234567890`). Required when `'telegram'` is active. |

**Enabling Telegram:** create a bot via @BotFather to get a token, obtain your
chat id (message the bot, then read `https://api.telegram.org/bot<token>/getUpdates`),
set both values, and add `'telegram'` to `NOTIFY_BACKENDS`:

```python
NOTIFY_BACKENDS = ['email', 'telegram']
TELEGRAM_BOT_TOKEN = '123456:ABC-DEF...'
TELEGRAM_CHAT_ID = '987654321'
```

The pipeline notification step (`apps.cli.notify.email`) routes through this
fan-out: the `email` backend keeps its full HTML report, while secondary backends
(e.g. Telegram) receive the run verdict plus the condensed summary. When `email`
is not in `NOTIFY_BACKENDS`, the report is still computed for the summary but the
SMTP send is suppressed, and the exit code reflects the secondary fan-out rather
than email delivery.

### Downloader Backend (ADR-039)

Controls which torrent client receives `add-torrent` calls from the demonstrator
CLI (`apps.cli.download.add`). Single-select — only one backend is active at a
time. Defaults to `'qb'`, so existing deployments are unchanged.

| Variable | Type | Default | Description |
|---|---|---|---|
| `DOWNLOADER_BACKEND` | `str` | `'qb'` | Active downloader backend. `'qb'` routes to qBittorrent (existing client). `'transmission'` routes to Transmission via JSON-RPC. Unknown values are rejected at dispatch time with a `DownloadResult(ok=False)`. |
| `TRANSMISSION_HOST` | `str` | `'192.168.1.10'` | Transmission daemon host. Only used when `DOWNLOADER_BACKEND = 'transmission'`. |
| `TRANSMISSION_PORT` | `int` | `9091` | Transmission RPC port (default 9091). |
| `TRANSMISSION_USERNAME` | `str` | `''` | Transmission RPC username. Leave empty if authentication is disabled. |
| `TRANSMISSION_PASSWORD` | `str` | `''` | Transmission RPC password. |
| `TRANSMISSION_DOWNLOAD_DIR` | `str` | `'/downloads'` | Default save directory passed to Transmission on each torrent-add. |

**Switching to Transmission:**

```python
DOWNLOADER_BACKEND = 'transmission'
TRANSMISSION_HOST = '192.168.1.10'
TRANSMISSION_PORT = 9091
TRANSMISSION_USERNAME = 'admin'
TRANSMISSION_PASSWORD = 'secret'
TRANSMISSION_DOWNLOAD_DIR = '/media/downloads'
```

> **Note:** `DOWNLOADER_BACKEND` controls the demonstrator CLI only. The main
> pipeline upload path (`apps.cli.qb.uploader`) remains qB-only in Phase 2.

### Magnet Sources / Indexers (ADR-054 WS3)

External magnet aggregation is server-side and Python-backend only. The
`magnet_aggregation` capability is true only when `MAGNET_SOURCES` is non-empty;
the Cloudflare Worker backend reports it as false.

| Variable | Type | Default | Description |
|---|---|---|---|
| `MAGNET_SOURCES` | `list[str]` \| `str` | `[]` | Active external magnet indexers, queried in fan-out. Default empty means the feature is off. Accepts a list (`['javbus', 'sukebei']`) or a CSV string (`'javbus, sukebei'`). |
| `JAVBUS_BASE_URL` | `str` | `'https://www.javbus.com'` | JAVBUS indexer base URL. Override only for a trusted mirror. |
| `SUKEBEI_BASE_URL` | `str` | `'https://sukebei.nyaa.si'` | Sukebei indexer base URL. Override only for a trusted mirror. |
| `MAGNET_SOURCES_USE_PROXY` | `bool` | `True` | Route indexer fetches through the configured proxy pool. Recommended because external indexer fetches can trigger bans or legal/terms-of-service risk. Avoid aggressive crawling. |
| `MAGNET_SOURCE_TIMEOUT_SECONDS` | `float` | `10.0` | Per-source wall-clock budget for external indexer fan-out. A slow source returns a timeout result without blocking faster sources. |

---

## 4. Proxy Configuration

### Proxy Mode

| Variable | Type | Default | Description |
|---|---|---|---|
| `PROXY_MODE` | `str` | `'pool'` | Controls how proxies are used. **`'pool'`** (default) -- use all proxies in `PROXY_POOL` with automatic failover. **`'single'`** -- use only the first proxy in `PROXY_POOL`. **`'None'`** -- disable proxies entirely (direct connection). |

### Proxy Pool

| Variable | Type | Default | Description |
|---|---|---|---|
| `PROXY_POOL` | `list[dict]` | *(see below)* | List of proxy dictionaries. Each entry has keys `name` (optional; without it the spider uses `proxy-` and a hash of the host and port), `http`, and `https`. In `single` mode only the first entry is used. In `pool` mode all entries participate with automatic failover. Supported schemes: `http://`, `https://`, `socks5://` (requires `pip install requests[socks]`). Authenticated proxies use the format `http://user:pass@host:port` -- URL-encode special characters in the password (e.g. `@` becomes `%40`). |
| `PROXY_POOL_MAX_FAILURES` | `int` | `3` | Maximum consecutive failures before a proxy is banned for the current session. Ban records are session-scoped (in-memory only) and reset on each new run. Only applies when `PROXY_MODE = 'pool'`. |

**Default `PROXY_POOL` structure:**

```python
PROXY_POOL = [
    {
        'name': 'Main-Proxy',
        'http': 'http://127.0.0.1:7890',
        'https': 'http://127.0.0.1:7890'
    },
    {
        'name': 'Backup-Proxy-1',
        'http': 'http://127.0.0.1:7891',
        'https': 'http://127.0.0.1:7891'
    },
]
```

### Legacy Proxy Settings (Deprecated)

These are retained for backward compatibility. If set, they override the first
entry in `PROXY_POOL`.

| Variable | Type | Default | Description |
|---|---|---|---|
| `PROXY_HTTP` | `str \| None` | `None` | Deprecated. Use `PROXY_POOL` instead. |
| `PROXY_HTTPS` | `str \| None` | `None` | Deprecated. Use `PROXY_POOL` instead. |

### Proxy Module Control

| Variable | Type | Default | Description |
|---|---|---|---|
| `PROXY_MODULES` | `list[str]` | `['spider']` | Which modules route traffic through the proxy in auto mode. Available modules: `'spider'` (all JavDB requests including login/session refresh), `'qbittorrent'` (qBittorrent Web UI API), `'pikpak'` (PikPak bridge API). Use `['all']` to proxy every module, or `[]` to disable proxy for all modules by default. CLI flags `--use-proxy` / `--no-proxy` override this per-run. |

### Proxy Coordinator (Cloudflare Worker)

Cross-runner proxy coordination for throttle sync, ban sharing, login-state,
and movie-claim mutex. Leave both empty to disable.

In GitHub Actions, set the repo Variable `PROXY_COORDINATOR_URL` and Secret
`PROXY_COORDINATOR_TOKEN`; `config_generator` writes them into `config.py`.

| Variable | Type | Default | Description |
|---|---|---|---|
| `PROXY_COORDINATOR_URL` | `str` | `''` | URL of the Cloudflare Worker proxy coordinator. |
| `PROXY_COORDINATOR_TOKEN` | `str` | `''` | Bearer token for authenticating with the proxy coordinator. |

### Movie Claim Mutex

Per-day mutex that prevents duplicate work across concurrent runners.

| Variable | Type | Default | Description |
|---|---|---|---|
| `MOVIE_CLAIM_ENABLED` | `str` | `'auto'` | Three-state control (case-insensitive, whitespace-trimmed). **`'auto'`** (default) -- mount the claim mutex only when the Runner Registry reports enough active runners (controlled by the Worker variable `MOVIE_CLAIM_MIN_RUNNERS`, default 2). Single-runner deployments pay zero overhead. **`'true'` / `'1'` / `'yes'`** -- force-on, mount unconditionally. Useful during mixed rollout windows. **`'false'` / `'0'` / `'no'` / `''`** -- force-off, equivalent to "coordinator not configured". Note: *unset* defaults to `'auto'`; the *empty string* is an explicit force-off. Fed by GH Variable `MOVIE_CLAIM_ENABLED` via `config_generator`. |

### Runner Registry

| Variable | Type | Default | Description |
|---|---|---|---|
| `RUNNER_REGISTRY_ENABLED` | `str` | `'false'` | When `'true'`, the spider registers itself with the Cloudflare `RunnerRegistry` Durable Object at startup, sends 60-second heartbeats, and unregisters on exit. This makes the run visible to peers for MovieClaim auto mount/unmount, proxy-pool drift detection, and cohort summaries. Fed by GH Variable `RUNNER_REGISTRY_ENABLED` via `config_generator`. |

---

## 5. CloudFlare Bypass

Configuration for the [CloudflareBypassForScraping](https://github.com/sarperavci/CloudflareBypassForScraping)
service. The service must be deployed on each proxy server. Every proxy uses
`CF_BYPASS_SERVICE_PORT` unless `CF_BYPASS_PORT_MAP` overrides the port for
that proxy — so hosts do not all have to listen on the same port.

Requests use CloudflareBypassForScraping's URL-parameter API —
`GET {service_url}/html?url={urlencoded_target}` — with no custom headers. See
[CloudFlare Bypass](cloudflare-bypass.md#request-protocol) for the full protocol.

The full service URL is built dynamically at runtime:
- Without proxy: `http://localhost:{CF_BYPASS_SERVICE_PORT}`
- With proxy pool: `http://{PROXY_IP}:{CF_BYPASS_SERVICE_PORT}` (uses the IP
  of the current proxy)
- With proxy pool **and** `CF_BYPASS_VIA_PROXY=True`:
  `http://127.0.0.1:{CF_BYPASS_SERVICE_PORT}` reached *through* the current
  proxy — lets the bypass service bind to loopback only.

In all three cases the port is `CF_BYPASS_SERVICE_PORT` unless the proxy's IP
appears in `CF_BYPASS_PORT_MAP`, which wins for that proxy alone.

| Variable | Type | Default | Description |
|---|---|---|---|
| `CF_BYPASS_SERVICE_PORT` | `int` | `8000` | Port the CloudFlare bypass service listens on. Must match the port configured in the service's `docker-compose.yml`. |
| `CF_BYPASS_ENABLED` | `bool` | `True` | Master switch for the bypass tier. When `False`, every bypass attempt is skipped and challenge-protected pages simply fail on the direct path. Fed by GH Variable `CF_BYPASS_ENABLED`. |
| `CF_BYPASS_VIA_PROXY` | `bool` | `False` | When `True`, reach each proxy's bypass service by tunnelling through that proxy to `127.0.0.1:{port}` instead of dialling `{proxy_ip}:{port}` directly. Lets every bypass service bind to loopback only (off the public internet) without a firewall or VPN. Requires the proxy software to allow forwarding to `127.0.0.1` (Clash/mihomo: OK by default; Squid: allow `to_localhost`). |
| `CF_BYPASS_PORT_MAP` | `dict` | `{}` | Per-proxy port overrides keyed by proxy IP, e.g. `{'10.0.0.5': 9001}`. Only the listed proxies deviate from `CF_BYPASS_SERVICE_PORT`; useful during a staged rollout where some hosts run a solver on a different port. Fed by GH Variable `CF_BYPASS_PORT_MAP_JSON`, which no workflow currently sets. |

---

## 6. Spider Configuration

Controls page range and filtering thresholds for the scraping phases.

| Variable | Type | Default | Description |
|---|---|---|---|
| `PAGE_START` | `int` | `1` | First page number to scrape. |
| `PAGE_END` | `int` | `10` | Last page number to scrape (inclusive). In daily mode this is a **floor**, not a ceiling — see `PAGE_SCAN_DYNAMIC`. |
| `PAGE_SCAN_DYNAMIC` | `bool` | `True` | Keep scanning past `PAGE_END` while pages still carry today/yesterday new-torrent badges, so a heavy day is not truncated ([ADR-057](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/main/docs/design/ADR-057-Dynamic-Daily-Index-Pagination/ADR-057-dynamic-daily-index-pagination.md)). Set `False` for a plain fixed range. Inert for ad-hoc URLs, `--all`, `--ignore-release-date` and `IGNORE_RELEASE_DATE_FILTER`. |
| `PAGE_SCAN_MAX` | `int` | `30` | Hard ceiling for the dynamic scan. Reaching it logs a warning, because the day's new torrents may have been cut short. |
| `PAGE_SCAN_STOP_AFTER` | `int` | `2` | How many consecutive pages with no new-torrent badges end the scan. Pages that fail to load don't count as empty, but the same number of consecutive unreadable pages also ends it. In daily mode any page left unreadable fails the run (BFR-052). |
| `PHASE2_MIN_RATE` | `float` | `4.0` | Minimum user rating for a movie to qualify in Phase 2 (high-rated non-subtitle entries). |
| `PHASE2_MIN_COMMENTS` | `int` | `100` | Minimum comment count for a movie to qualify in Phase 2. |
| `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST` | `list[str]` | `['western_studio_date']` | Daily-only family blacklist applied after index parsing and sentinel accounting. The parser still recognizes these families, and ad-hoc ingestion bypasses this blacklist. In GitHub Actions, set repo Variable `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST_JSON` to a JSON array such as `[]` to opt out of the static default. |
| `BASE_URL` | `str` | `'https://javdb.com'` | Base URL for JavDB. Change only if using a mirror. |

### Hardcoded Blacklists

Two additional blacklists are hardcoded as plain Python constants — no env
var or `config.py` override, edit the source directly to change them:

- `BLACKLIST_CODE_KEYWORDS` in
  [`javdb/spider/runtime/config.py`](../../../../javdb/spider/runtime/config.py) —
  studio/label code prefixes (e.g. `IDBD` matches `IDBD-123`). Applied at
  index-parsing time, daily runs only (bypassed by ad-hoc/custom-URL
  ingestion, same as `DAILY_INDEX_VIDEO_CODE_FAMILY_BLACKLIST` above).
- `BLACKLIST_ACTOR_NAMES` in the same file — actor names to exclude.
  Applied as synthetic `actor` / `exclude` content-filter rules merged on
  top of the operator-managed rules in `ContentFilterRule` (see
  `apps/cli/ops/content_filter.py`), so it runs for every detail-page
  fetch (daily and ad-hoc alike) regardless of DB availability.

---

## 7. JavDB Login

Credentials and settings for automatic session cookie refresh. Required for
custom-URL scraping (e.g. actor pages, user watchlists).

### Credentials

| Variable | Type | Default | Description |
|---|---|---|---|
| `JAVDB_USERNAME` | `str` | `''` | JavDB email or username. |
| `JAVDB_PASSWORD` | `str` | `''` | JavDB password. |
| `JAVDB_SESSION_COOKIE` | `str` | `''` | JavDB `_jdb_session` cookie value. Can be set manually from browser DevTools (*Application > Cookies*) or auto-updated by the login script. |
| `SHARE_LOGIN_SESSION` | `bool` | `True` | Parallel detail workers all send the login session's cookie on direct detail-page requests. `False`: only the worker that owns the login does. On GitHub Actions, set the repository variable of the same name. See [JavDB Login](javdb-login.md#sharing-the-session-across-proxies). |

### GPT-Based Captcha Solving

The login flow uses GPT-4o Vision to solve captcha images. Any OpenAI-compatible
API endpoint is supported (e.g. `api.gpt.ge`, `api.openai.com`).

| Variable | Type | Default | Description |
|---|---|---|---|
| `GPT_API_URL` | `str` | `'https://api.gpt.ge/v1/chat/completions'` | OpenAI-compatible chat completions endpoint for captcha solving. |
| `GPT_API_KEY` | `str` | `''` | API key for the GPT endpoint (e.g. `sk-xxx`). Leave empty to fall back to manual captcha input. |

### Login Retry Policy

| Variable | Type | Default | Description |
|---|---|---|---|
| `LOGIN_ATTEMPTS_PER_PROXY_LIMIT` | `int` | `6` | Maximum login refresh attempts any single proxy may perform per run. The global budget is initially `len(PROXY_POOL) * LOGIN_ATTEMPTS_PER_PROXY_LIMIT` and is reduced when a proxy is banned. |
| `LOGIN_MAX_FAILURES_BEFORE_PROXY_SWITCH` | `int` | `3` | Number of stale-session failures that trigger a proxy switch. |

### Login Verification

| Variable | Type | Default | Description |
|---|---|---|---|
| `LOGIN_VERIFICATION_URLS` | `list[str]` | `['/users/want_watch_videos', '/users']` | URLs fetched after a successful login to verify the cookie works. Items can be absolute URLs or paths relative to `BASE_URL`. Login is only treated as verified when every URL returns a non-login response. Set to `[]` to disable verification (legacy behavior). |

### Sleep Tuning

Every job runs at one pace, whatever its size: each proxy waits a random
8.4 to 34.4 seconds before a page, which gives about 21 seconds per page
([ADR-067](../../../design/ADR-067-Crawl-Pacing/ADR-067-crawl-pacing.md)).
You generally do not need to configure this.

- A Cloudflare challenge or an HTTP 403, 429 or 503 from JavDB slows that one
  proxy down by up to 2x for 5 minutes. Nothing speeds the crawl up.
- `VAR_MOVIE_SLEEP="min,max"` (GitHub Actions variable `MOVIE_SLEEP`)
  overrides the range. A lower range is faster than anything tested and can
  get proxies banned for days.
- A hard limit applies on top: 3 requests in 30 seconds, 22 in 5 minutes and
  110 in 30 minutes per proxy. The Proxy Coordinator enforces it across
  runners; without one, each runner enforces it alone.
- All cooldowns (CloudFlare, fallback, login retry) are derived from the range.

### Bulk Jobs

The torrent quality backfill and the movie metadata backfill fetch far more
pages than a daily run and share its proxies. When they use a proxy, they
check these rules as they go:

| Condition | Reaction |
|---|---|
| 19:40 to 22:30 Singapore time (daily ingestion and subscription monitor) | Stop |
| 2,400 requests on one proxy since the job started | Stop |
| The job got a proxy banned | Stop |
| JavDB pushed back against two proxies within 10 minutes | Pause for 30 minutes; the second time, for most of the pool at once, or when the pause would end after 19:40, stop |

A stop is not an error: the job logs the reason, exits 0 and can be run again
to continue. After a ban, find the cause first.

A new run counts from zero, whatever the reason for the stop. Within 24 hours
of the last run, for example when you go on after 22:30:

- **Torrent quality backfill:** pass the count on, with `requests_so_far` in
  `BackfillTorrentQuality.yml` or `--requests-so-far` on the command line. The
  last run prints the value. After the request limit, wait 24 hours.
- **Movie metadata backfill:** it cannot take over a count, so wait 24 hours.

`BackfillTorrentQuality.yml` runs each batch as its own process. It passes the
request count from batch to batch, but each batch looks for push-back on its own.

The torrent quality backfill checks the rules between batches of 50 movies. On a
single proxy such a batch takes about 18 minutes, so use a smaller `--batch-size`
if the job may still be running at 19:40.

---

## 8. AI Operations Diagnosis

ADR-026 adds a read-only operations diagnosis assistant for failed ingestion
runs and D1 incidents. Phase 1 never executes rollback, rerun, drift apply,
qB cleanup, or recovery mutation; it only collects evidence, classifies it, and
persists an `OpsIncidents` record or JSONL fallback.

| Variable | Type | Default | Description |
|---|---|---|---|
| `OPS_DIAGNOSIS_AI_ENABLED` | `bool` | `False` | Enable the optional AI synthesis adapter. When disabled, the deterministic detector fallback still produces diagnoses. |
| `OPS_DIAGNOSIS_API_URL` | `str` | `''` | OpenAI-compatible chat completions endpoint for optional diagnosis synthesis. Leave empty to use deterministic fallback only. |
| `OPS_DIAGNOSIS_API_KEY` | `str` | `''` | API key for the optional diagnosis synthesis endpoint. Keep empty unless `OPS_DIAGNOSIS_AI_ENABLED` is enabled. |
| `OPS_DIAGNOSIS_MODEL` | `str` | `'deterministic-fallback-v1'` | Model identifier recorded in diagnosis output. The default documents that no remote model is used. |
| `OPS_DIAGNOSIS_MAX_LOG_SNIPPETS` | `int` | `20` | Maximum matching log lines collected into the compact evidence bundle. Invalid values fall back to `20`. |

### Site-Contract Drift Sentinel (ADR-035)

The drift sentinel records per-field parse fill-rates during the daily index
parse and gates the session commit when a critical field collapses (it reuses
the `OpsIncidents` surface above). Two `config.py` knobs tune it:

| Variable | Type | Default | Description |
|---|---|---|---|
| `SENTINEL_MIN_SAMPLE` | `int` | `30` | Skip drift evaluation when a run parsed fewer than this many items (avoids flapping on tiny runs). |
| `SENTINEL_BASELINE_WINDOW` | `int` | `14` | Soft-field baseline = median fill-rate over this many most-recent committed runs (self-calibrating; learns only from clean runs). |

---

## 9. Logging

| Variable | Type | Default | Description |
|---|---|---|---|
| `LOG_LEVEL` | `str` | `'INFO'` | Minimum log level. One of `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `SPIDER_LOG_FILE` | `str` | `'logs/spider.log'` | Log file path for the spider module. |
| `UPLOADER_LOG_FILE` | `str` | `'logs/qb_uploader.log'` | Log file path for the qBittorrent uploader. |
| `PIPELINE_LOG_FILE` | `str` | `'logs/pipeline.log'` | Log file path for the pipeline orchestrator. |
| `EMAIL_NOTIFICATION_LOG_FILE` | `str` | `'logs/email_notification.log'` | Log file path for email notifications. |

Additional logging behavior is controlled by environment variables (see
[Section 16](#16-environment-variables)):
`LOG_STYLE` (`compact` | `plain` | `verbose`) and
`LOG_GITHUB_GROUPS` (`on` | `off` | `auto`).

---

## 10. Parsing / Re-download

Controls which movies are included in reports and whether re-download (re-acquiring a higher-quality release of an already-downloaded movie, known as `洗版` in CN) logic is active.

| Variable | Type | Default | Description |
|---|---|---|---|
| `IGNORE_RELEASE_DATE_FILTER` | `bool` | `False` | When `True`, parse all entries with subtitle tags regardless of release date. When `False`, only parse entries that have both subtitle tags AND today/yesterday release tags. Can also be set via CLI flag `--ignore-release-date`. |
| `INCLUDE_DOWNLOADED_IN_REPORT` | `bool` | `False` | When `True`, include movies in the report even if all torrent categories are already downloaded (marked with `[DOWNLOADED PREVIOUSLY]`). When `False`, skip fully-downloaded movies. |
| `ENABLE_REDOWNLOAD` | `bool` | `False` | Enable re-download mode (acquiring a higher-quality release of an already-downloaded movie, `洗版`). When enabled, the spider checks if a same-category torrent is significantly larger than the previously downloaded one and triggers a re-download. An ordinary hacked torrent is also upgraded to an LTX one, whatever the sizes. |
| `REDOWNLOAD_SIZE_THRESHOLD` | `float` | `0.30` | Size increase threshold for re-download. `0.30` means a new torrent must be at least 30% larger than the existing one to trigger a re-download. Only applies when `ENABLE_REDOWNLOAD = True`. |

---

## 11. File Paths / Database Paths

All paths are relative to the repository root unless an absolute path is given.

### Directories

| Variable | Type | Default | Description |
|---|---|---|---|
| `REPORTS_DIR` | `str` | `'reports'` | Root directory for all reports, history files, and databases. |
| `DAILY_REPORT_DIR` | `str` | `'reports/DailyReport'` | Output directory for daily CSV reports. Reports are stored in `YYYY/MM/` subdirectories. |
| `AD_HOC_DIR` | `str` | `'reports/AdHoc'` | Output directory for ad-hoc CSV reports. Reports are stored in `YYYY/MM/` subdirectories. |

### Database Files

The system uses three separate SQLite databases for concurrency and isolation.

| Variable | Type | Default | Description |
|---|---|---|---|
| `HISTORY_DB_PATH` | `str` | `'reports/history.db'` | Path to the history database containing `MovieHistory` and `TorrentHistory` tables. |
| `REPORTS_DB_PATH` | `str` | `'reports/reports.db'` | Path to the reports database containing `ReportSessions`, `ReportMovies`, `ReportTorrents`, `SpiderStats`, `UploaderStats`, and `PikpakStats` tables. |
| `OPERATIONS_DB_PATH` | `str` | `'reports/operations.db'` | Path to the operations database containing `RcloneInventory`, `DedupRecords`, and `PikpakHistory` tables. |

### Legacy Files

| Variable | Type | Default | Description |
|---|---|---|---|
| `PARSED_MOVIES_CSV` | `str` | `'parsed_movies_history.csv'` | Filename of the legacy parsed-movies CSV (stored in `REPORTS_DIR`). |

---

## 12. PikPak

Configuration for the PikPak cloud download bridge. The bridge reads magnet
links from qBittorrent and submits them as offline downloads to PikPak.

A qBittorrent torrent (and its files) is deleted only after PikPak reports the
offline task complete. Every accepted task is first recorded in `PikpakHistory`
as `submitted` (with the task id), before anything is paused or deleted in
qBittorrent. Until the task completes the torrent stays paused. The bridge checks new tasks once, 30 seconds after the last submission, and each later run re-checks the rest — complete →
delete from qBittorrent and mark `success`, failed → resume the torrent and mark
`failed`. A task still not complete 7 days after submission is treated as failed
(torrent resumed), and that torrent is not submitted to PikPak again; it stays in
qBittorrent. The exception is an expiry recorded while the PikPak task list could
not be read, or with an empty task phase: that torrent is submitted (and paused) once more on the next run. A torrent whose PikPak task failed with `File deleted` (the file was removed on PikPak) is not submitted again either; it stays in qBittorrent. Re-adding the same torrent does not change this. To retry, append a newer `PikpakHistory` row for the hash (for example `TransferStatus` `failed`, `ErrorMessage` `manual retry`); deleting that `failed` row instead would revive the older `submitted` row, which only fails the same way again. A torrent that failed with `Task connection timeout` is not submitted again either: another torrent [replaces it](../developer/history-system.md#dead-torrent-replacement) (database mode only). Any failed submission also resumes the torrent, so nothing is
left paused without a pending PikPak task.
A `submitted` task with no copy left in any qBittorrent instance is marked `success` once PikPak reports it complete; one that PikPak does not confirm stays `submitted`. This updates the database only, not the CSV history.

Once the qBittorrent copy is deleted, the torrent's `AcquisitionOutcome` row
becomes `offloaded` (not `completed`). A PikPak-only copy does not release a
pending dedup purge: the old GDrive folder is purged only once the replacement
appears in the rclone inventory (and is confirmed on the remote). Until the
D1 migration `2026_11_22_acquisition_outcome_offloaded_state.sql` is applied,
D1 rejects `offloaded`; the bridge then revokes the row's completion instead
(clears `completed_at`; a `completed` row becomes `failed`). Only a failed
revoke fails the bridge (exit 1). If both writes fail (e.g. D1 unreachable),
the purge gate still ignores the row: a torrent whose latest `PikpakHistory`
row is `submitted` or `success`, or that ever reached `success` (its qB copy
was deleted), never counts as a completed replacement. This
backstop only sees `PikpakHistory` rows visible in D1: in non-strict dual mode a
`submitted` row that reached only SQLite is not covered (dual mode is for
migration validation, not for real purges).

| Variable | Type | Default | Description |
|---|---|---|---|
| `PIKPAK_EMAIL` | `str` | `''` | PikPak account email. |
| `PIKPAK_PASSWORD` | `str` | `''` | PikPak account password. |
| `PIKPAK_LOG_FILE` | `str` | `'logs/pikpak_bridge.log'` | Log file path for PikPak bridge operations. |
| `PIKPAK_REQUEST_DELAY` | `int` | `2` | Delay in seconds between PikPak offline download requests to avoid rate limiting. |
| `PIKPAK_ROOT_FOLDER` | `str` | `'/Javdb_AutoSpider'` | Root folder on PikPak for offline downloads. Torrents are stored under `{PIKPAK_ROOT_FOLDER}/{qB category}`, e.g. a torrent in qBittorrent category "Ad Hoc" lands in `/Javdb_AutoSpider/Ad Hoc`. Missing folders are auto-created. Override at runtime via `--root-folder` or the GitHub Variable `PIKPAK_ROOT_FOLDER`. |
| `LTX_ED2K_ENABLED` | `bool` | `False` | Queue LTX releases that JavDB lists only as `ed2k://` links, for [`apps.cli.pikpak.ltx_ed2k`](../developer/cli-reference.md#ltx-ed2k-links). Works only on detail pages fetched while logged in to JavDB. |

### aMule

Sends `ed2k://` links to aMule through amuleapi, the REST daemon of aMule 3.1+.
Used by [`apps.cli.amule.*`](../developer/cli-reference.md#amule) and, before PikPak, by [LTX ed2k links](../developer/cli-reference.md#ltx-ed2k-links).

| Variable | Type | Default | Description |
|---|---|---|---|
| `AMULE_API_URL` | `str` | `''` | Address of amuleapi, e.g. `https://amule.example.com`. A trailing `/api/v1` is optional. Must be `https://`; `http://` is accepted only for localhost. |
| `AMULE_API_PASSWORD` | `str` | `''` | amuleapi **admin** password. This is not the External Connections password. |

- Use aMule 3.2.0 or later: it fixes security problems in the remote-control port.
- amuleapi has no TLS. Keep it on localhost and put an HTTPS reverse proxy or tunnel in front.
- Do not expose the External Connections port (4712) or amuleweb (4711) to the internet.
- To keep these downloads in their own folder, create a category named exactly `JavDB LTX` in aMule and set its folder. New links go into it. Without it, they go into the default category.
- Submissions are recorded in `PikpakHistory` as `amule_submitted`, `amule_success` or `amule_failed`, so the PikPak queue page lists them too.

---

## 13. Rclone / Dedup

Settings for Google Drive inventory scanning and duplicate file cleanup.

### Rclone

| Variable | Type | Default | Description |
|---|---|---|---|
| `RCLONE_CONFIG_BASE64` | `str` | `''` | Base64-encoded `rclone.conf` content. Generate with: `base64 -w0 ~/.config/rclone/rclone.conf`. |
| `RCLONE_FOLDER_PATH` | `str` | `'gdrive:/...'` | Library root in `remote:path` format, e.g. `'gdrive:/Movies/JAV-Sync'`. A folder is required: unset or a bare `'gdrive:'` is rejected. When `--root-path` is passed (WeeklyDedup / RcloneManager `root_path`), it must name the same remote and folder (slashes ignored), or the run exits 1. The purge executors (`--execute`, inventory purge) exit 1 before purging anything when this folder is missing on the remote. WeeklyDedup and RcloneManager use this variable when `root_path` is left empty (the default). |

### Dedup

| Variable | Type | Default | Description |
|---|---|---|---|
| `RCLONE_INVENTORY_CSV` | `str` | `'rclone_inventory.csv'` | Filename for the rclone inventory CSV (stored in `REPORTS_DIR`). |
| `DEDUP_CSV` | `str` | `'dedup.csv'` | Filename for dedup records (stored in `REPORTS_DIR`, persistent across runs). |
| `DEDUP_LOG_FILE` | `str` | `'logs/rclone_dedup.log'` | Log file path for the rclone dedup executor. |

---

## 14. qBittorrent File Filter

The file filter sets small files (NFO, samples, screenshots, etc.) to "do not
download" priority inside torrents. For newly added torrents, it waits up to
90 seconds for qBittorrent metadata before filtering.

| Variable | Type | Default | Description |
|---|---|---|---|
| `QB_FILE_FILTER_MIN_SIZE_MB` | `int` | `100` | Minimum file size in MB. Files smaller than this threshold are set to "do not download" priority, except external subtitle files. |
| `QB_FILE_FILTER_LOG_FILE` | `str` | `'logs/qb_file_filter.log'` | Log file path for the file filter script. |

### Torrent Quality Evidence (ADR-024)

| Variable | Type | Default | Description |
|---|---|---|---|
| `TORRENT_QUALITY_EVIDENCE_ENABLED` | `bool` | `False` | Enable shadow evidence collection for production-selected/recently added torrents whose qBittorrent metadata is available. |
| `TORRENT_QUALITY_POLICY_MODE` | `str` | `'shadow'` | Phase 1 only honours `shadow`; `assist` and `enforce` are reserved for later phases. |
| `TORRENT_QUALITY_CATEGORIES` | `str` | `''` | Optional JSON array of qBittorrent categories to scan, e.g. `'["Daily Ingestion"]'`. Empty direct runs skip collection rather than scanning every category. |

See [Torrent Quality Evidence](../ops/torrent-quality-evidence.md).

---

## 15. Media Closed Loop

ADR-033 Phase 1 records acquisition outcomes and reconciles them against live
qBittorrent state. The CLI flag `--stalled-after-days` overrides the configured
default for a single reconcile run.

| Variable | Type | Default | Description |
|---|---|---|---|
| `RECONCILE_STALLED_DAYS` | `int` | `7` | Positive integer. Active `queued` / `downloading` outcomes that have not been observed in qB for this many days become `stalled`; after 2x this window they become `failed`. Tune it to the slowest expected qB download in your environment. |

---

## 16. Environment Variables

These variables are set in `.env` files rather than `config.py`.

### 16.1 Root `.env` (Docker / cron entrypoint)

Defined in `.env.example` at the repository root. **Bare-metal uvicorn does
not auto-load this file** — `apps/api/services/context.py` deliberately omits
`load_dotenv` so stale `.env` entries cannot silently override fresh
`config.py` values (see `apps/api/infra/auth.py::_resolve`, precedence
`env > config.py > override store > default`).

Consumers of this file:

- **Docker Compose** (`docker/docker-compose*.yml`) — `env_file: ../.env` plus
  `environment:` blocks expand these into the container's environment, where
  the FastAPI process reads them via `os.environ`.
- **Cron entrypoint** (`docker-entrypoint.sh`) — sources the file directly.

For self-hosting **without Docker**, put the Web API / Admin Console values in
`config.py` (see `config.py.example` § "API CONSOLE / BACKEND SERVICE"), or
`export VAR=...` in the shell before launching uvicorn.

#### Web API / Admin Console (Docker / shell-export)

| Variable | Type | Default | Description |
|---|---|---|---|
| `API_SECRET_KEY` | `str` | *(none)* | JWT signing secret. **Required in production.** Generate with: `openssl rand -base64 48`. |
| `ADMIN_USERNAME` | `str` | `'admin'` | Admin username for the web console. |
| `ADMIN_PASSWORD` | `str` | *(none)* | Admin password (plain text). Mutually exclusive with `ADMIN_PASSWORD_HASH`. |
| `ADMIN_PASSWORD_HASH` | `str` | *(none)* | Pre-computed bcrypt hash of the admin password. Alternative to `ADMIN_PASSWORD`. |
| `READONLY_USERNAME` | `str` | *(none)* | Optional read-only user username. |
| `READONLY_PASSWORD` | `str` | *(none)* | Optional read-only user password. |
| `SECRETS_ENCRYPTION_KEY` | `str` | *(none)* | Fernet key for encrypting sensitive config values at rest. Generate with: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |

#### Saved API overrides and local task launches

The API saves only fields explicitly changed through its configuration endpoint
in `reports/api_config_store.json`; it never regenerates `config.py`. The file
uses a versioned explicit-override envelope (`version`, `overrides`, and
optional `legacy`). If the next sparse API save encounters an older unversioned
dense snapshot, it retains that snapshot under `legacy` but activates only the
fields changed by that save. This deliberately stops ambiguous old snapshots
from silently overriding `config.py` in a child; it does not discard their
stored values. A present unsupported `version` is not legacy: the API validates
the store before `Popen`, and an opted-in child's `cfg()` raises a sanitized
error rather than falling back to `config.py` or defaults. Readers and writers
reject that store without modifying its bytes. To keep a previously API-managed
deployment bootable, the API
can read only its declared authentication keys (`API_SECRET_KEY`, administrator
or read-only names, passwords, and password hashes) from `legacy` as a
read-only fallback. Those values and unrelated dense defaults are never
promoted into child `overrides`. Encrypted supported authentication values use
the same `SECRETS_ENCRYPTION_KEY` Fernet semantics as child configuration; an
invalid key or ciphertext fails closed rather than falling through as a value.
Only a genuinely absent explicitly selected store takes the documented sparse
fallback. Once the selected path exists, an OS read failure, invalid JSON, a
non-mapping top-level value, or a version-1 `overrides` or `legacy` member that
is present but not a mapping is a corrupt store: parent launch validation and
an opted-in child both raise the
same sanitized stable error before reading `config.py` or defaults, and the
source bytes remain untouched.
`cfg()` reads that store only when the process is explicitly given
`JAVDB_API_CONFIG_STORE_PATH`. This limits store-first precedence to a
pipeline or spider child launched by the Python API; manual CLIs and the API
process continue to read `config.py` unless they explicitly opt in. Fields
not saved through the API — including custom fields outside the API schema —
continue to come from `config.py`.

An opted-in child resolves one store snapshot when it first calls `cfg()` and
uses that snapshot for the rest of its process lifetime, so related reads never
mix two store generations. Its core runtime-config accessor uses the same
snapshot when no application provider exists; a lazy cookie synchronization
therefore cannot install a live store reader and change network settings during
that job. A later API-launched job is a new process and reads the current
generation.

Every Python child launched by the API, including the public
`POST /api/jobs/spider` route, pipeline tasks, and health-check/login CLIs,
receives only the protected store path, not a configuration snapshot or secret
values in its command line. An owner-only cross-process lock covers every complete
read-modify-write transaction, including API configuration changes, direct
cookie saves, and a child refresh; sparse updates cannot overwrite one another.
On POSIX the lock uses `flock`; on Windows it uses `msvcrt` byte-range locking.
If neither platform primitive is available, writes fail closed rather than
acknowledging an unsafe update. The store is written atomically with owner-only
permissions. A non-empty invalid
`SECRETS_ENCRYPTION_KEY` rejects only sensitive fields added or replaced by the
current request, rather than creating an unreadable child-only ciphertext.
Unrelated sparse saves preserve existing plaintext, legacy entries, and opaque
encrypted ciphertext. An entry is encrypted whenever it contains an `enc` key,
not only when that payload is truthy: malformed falsy payloads remain opaque
and byte-exact through an unrelated sparse save, and the next opted-in child
continues to fail closed. This local Python-launch contract does not change the separate Worker backend,
storage backend selection, API auth precedence (`env > config.py > override
store > default`), or the API configuration-response redaction policy.

If an API-spawned parallel pipeline or spider refreshes its JavDB session,
the coordinator updates either durable cookie sink (`config.py` and its
explicit store override) through the protected sparse write only after every
fixed login-verification page succeeds. A failed verification clears the
current-run handlers and never persists the rejected cookie, so a later child
cannot reload it ahead of a repaired `config.py`.
A manually launched CLI without `JAVDB_API_CONFIG_STORE_PATH` continues to
update only `config.py`. If a permitted store write fails, the successful login
logs a sanitized diagnostic but still installs and returns the new cookie for
the active run, retaining the existing `config.py` update/direct-cookie fallback.

#### Docker Cron Schedules

All cron expressions use the standard five-field format:
`MINUTE HOUR DAY MONTH WEEKDAY`.

| Variable | Type | Default | Description |
|---|---|---|---|
| `CRON_SPIDER` | `str` | `'0 3 * * *'` | Cron schedule for the daily spider job (default: 3:00 AM). |
| `SPIDER_COMMAND` | `str` | *(see .env.example)* | Shell command executed by the spider cron job. |
| `CRON_PIPELINE` | `str` | `'0 4 * * *'` | Cron schedule for the pipeline job (default: 4:00 AM). |
| `PIPELINE_COMMAND` | `str` | *(see .env.example)* | Shell command executed by the pipeline cron job. |
| `CRON_QBTORRENT` | `str` | `'30 3 * * *'` | Cron schedule for the qBittorrent uploader (default: 3:30 AM). |
| `QBTORRENT_COMMAND` | `str` | *(see .env.example)* | Shell command executed by the qBittorrent cron job. |
| `CRON_PIKPAK` | `str` | `'0 5 * * *'` | Cron schedule for the PikPak bridge (default: 5:00 AM). |
| `PIKPAK_COMMAND` | `str` | *(see .env.example)* | Shell command executed by the PikPak cron job. |

#### Docker Job Toggles

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENABLE_SPIDER` | `str` | `'true'` | Enable or disable the spider cron job (`'true'` / `'false'`). |
| `ENABLE_PIPELINE` | `str` | `'true'` | Enable or disable the pipeline cron job. |
| `ENABLE_QBTORRENT` | `str` | `'true'` | Enable or disable the qBittorrent uploader cron job. |
| `ENABLE_PIKPAK` | `str` | `'true'` | Enable or disable the PikPak bridge cron job. |

#### Docker Miscellaneous

| Variable | Type | Default | Description |
|---|---|---|---|
| `TZ` | `str` | *(none)* | Container timezone, e.g. `Asia/Shanghai`, `America/New_York`. |
| `MAX_LOG_SIZE` | `str` | *(none)* | Maximum log file size before rotation, e.g. `100M`. |
| `MAX_LOG_FILES` | `int` | *(none)* | Maximum number of rotated log files to keep. |

### 16.2 Shell / CI Environment Variables

These are set in the shell or in GitHub Actions workflow files and are read at
runtime by various modules.

| Variable | Type | Default | Description |
|---|---|---|---|
| `STORAGE_BACKEND` | `str` | `'sqlite'` | Storage backend. `'sqlite'` -- local SQLite files. `'d1'` -- Cloudflare D1 (GitHub Actions). `'dual'` -- write to both, read from D1. |
| `WRITE_MODE` | `str` | `'pending'` | Write mode for session management. Only `'pending'` is supported; legacy `'audit'` requests fall back to pending. |
| `STRICT_DUAL_WRITE` | `str` | `''` | When set to `'1'`, fail the run if a D1 write fails in dual mode. |
| `COMMIT_SESSION_BULK` | `str` | enabled | Pending session commits use the bulk path by default. Set `'0'`, `'false'`, `'no'`, `'off'`, or an empty value to fall back to the per-href path. |
| `D1_RECOVERY_OUTBOX_ENABLED` | `str` | `''` | ADR-010 Phase 2 gate. Set `'1'` to allow safe D1 write failures to queue in `reports/D1/d1_recovery_outbox.jsonl`; D1 mode still fails the write, and dual mode blocks commit until the ordering key drains. |
| `D1_BATCHING_ENABLED` | `str` | `''` | Set `'1'` to enable ADR-010 Phase 3 safe-path micro-batching for explicitly batch-safe operations. Ordinary SQL remains synchronous. |
| `D1_CIRCUIT_BREAKER_ENABLED` | `bool` | `true` | ADR-056 circuit breaker master switch (parsed by `_env_bool`; accepts `1`/`true`/`yes`/`on`). Set `false` to disable the per-endpoint breaker entirely. Read at breaker construction time. |
| `D1_BREAKER_TRIP_THRESHOLD` | `int` | `3` | Consecutive transient 5xx responses required to trip the breaker OPEN. |
| `D1_BREAKER_PROBE_INTERVAL_SEC` | `float` | `5.0` | Interval in seconds between `SELECT 1` health-check probes while the breaker is OPEN. |
| `D1_BREAKER_MAX_OPEN_SEC` | `int` | `900` | Maximum seconds the breaker stays OPEN before raising `D1CircuitOpenError`. Recovery/cleanup workflows cap this to `120` via `D1_BREAKER_MAX_OPEN_SEC_RECOVERY`. |
| `D1_BREAKER_HALF_OPEN_SUCCESSES` | `int` | `1` | Successful probes needed to close the breaker and resume normal traffic. |
| `D1_INTERNAL_ERROR_FLOOR_SEC` | `float` | `2.0` | Minimum backoff floor (seconds) for inner-retry delays on D1 code-7500 internal errors. |
| `D1_FLUSH_INTERVAL_MS` | `int` | `250` | Maximum safe-batch wait window when D1 batching is enabled. |
| `D1_STARTUP_REPLAY_ENABLED` | `str` | `''` | ADR-010 Phase 4 gate. Set `'1'` to drain non-dead-lettered recovery work when a process first opens a D1 or Dual connection. |
| `D1_STARTUP_REPLAY_MAX_ORDERING_KEYS` | `int` | `25` | Maximum ordering keys drained during automatic startup replay. |
| `D1_STARTUP_REPLAY_MAX_EVENTS_PER_KEY` | `int` | `100` | Maximum events replayed per ordering key during automatic startup replay. |
| `LOG_LEVEL` | `str` | `'INFO'` | Overrides the `LOG_LEVEL` in `config.py` when set as an environment variable. |
| `LOG_STYLE` | `str` | `'compact'` | Log output format. `'compact'` -- concise single-line. `'plain'` -- standard format. `'verbose'` -- full 4-field format. |
| `LOG_GITHUB_GROUPS` | `str` | `'auto'` | GitHub Actions log grouping. `'on'` -- always emit `::group::` markers. `'off'` -- never. `'auto'` -- detect CI environment. |
| `VAR_MOVIE_SLEEP` | `str` | *(none)* | Override the sleep range as `"min,max"` in seconds. See [Sleep Tuning](#sleep-tuning). |

### 16.3 Docker-Specific `.env` (`docker/.env.example`)

The `docker/.env.example` file provides a simplified cron configuration format
for the Docker container. It uses the same variables described in
[Docker Cron Schedules](#docker-cron-schedules) above, with an alternative
inline format:

```bash
CRON_DAILY="0 8 * * * python3 pipeline.py --use-proxy"
```

This combines the schedule and command into a single variable. Refer to the
comments in `docker/.env.example` for additional examples and pipeline argument
reference.
