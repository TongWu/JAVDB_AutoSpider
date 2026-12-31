# IMP-ADR067-02: Fixed Pace, Ceiling and Bulk Rules

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** Completed (merged 2026-12-26 in TongWu/JAVDB_AutoSpider_CICD#375; Worker part deployed the same day from TongWu/JAVDB_AutoSpider_Proxycoordinator#9)
**Related:** [ADR-067](ADR-067-crawl-pacing.md) (D1, D2, D3, D5, D6), [IMP-ADR067-01](IMP-ADR067-01-pacing-correctness.md)

**Goal:** Every job runs at 20.9 s per page and proxy, no job can exceed the tested ceiling, and bulk jobs stand aside for production.

**Architecture:** Delete the volume multiplier instead of retuning it. Lower the window limits in both places that define them. One small module, `javdb/spider/runtime/bulk.py`, holds all bulk rules; the two bulk tools ask it before they go on.

**Tech Stack:** as IMP-ADR067-01

**Spec:** [ADR-067](ADR-067-crawl-pacing.md)

## Global Constraints

- Base range 8.4–34.4 s. Windows 30 s/3, 300 s/22, 1800 s/110.
- Budget 2,400 requests per proxy in 24 h. Quiet window 19:40–22:30 SGT.
- `MOVIE_SLEEP_MIN` / `MOVIE_SLEEP_MAX` keep working as an override.

## Review Focus

- A proxy banned days ago, mirrored from the coordinator at start: not a new ban, must not stop the job.
- A bulk run started inside the quiet window: fetches nothing and says why, instead of looking finished.
- A job split over several processes (the backfill workflow): the budget must cover the whole job.
- A run without proxies: the rules do not apply.
- The first request of each engine: it must take a lease, or batch jobs slip past the ceiling.

## Tasks

### Task 1: Remove the volume multiplier (D1)

**Files:** `javdb/spider/runtime/sleep.py`, `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/fetch/index.py`, `javdb/migrations/tools/{backfill_movie_metadata,align_inventory_with_moviehistory,migrate_v7_to_v8}.py`, `.github/workflows/TestIngestion.yml`, and their tests

- [x] Tests: the default manager samples within 8.4–34.4 s (±0.5 s drift) and averages 18.5–21 s; a ban leaves the survivors' range unchanged.
- [x] Delete `VOLUME_ANCHORS`, `_interpolate_multiplier`, `apply_volume_multiplier`, `last_volume_total`, `tighten_short_window`, `_inherit_global_volume`, the ban rebalance and the overflow bonus (it existed only for volume × penalty).
- [x] Drop the `5,15` override in `TestIngestion.yml`: it would now run faster than anything tested.

### Task 2: Tested ceiling (D2)

**Files:** `javdb/spider/runtime/sleep.py`, `javdb/spider/fetch/fetch_engine.py`; Worker `wrangler.toml`, `src/types.ts`

**Interfaces:** `MovieSleepManager.plan_sleep(intended: Optional[float] = None)`; `ProxyRecord.requests: int`, one count per planned request.

- [x] Tests: local defaults are 3 / 22 / 110; an engine's first request asks for a lease with its startup jitter as the intended wait.
- [x] Set the same numbers in the Worker (`wrangler.toml` and the fallbacks in `types.ts`).

### Task 3: Bulk rules (D3, D5, D6)

**Files:** create `javdb/spider/runtime/bulk.py`, `tests/unit/test_bulk_guard.py`; modify `javdb/proxy/ban_manager.py`, `javdb/spider/runtime/sleep.py`, `javdb/spider/fetch/fetch_engine.py`

**Interfaces:**

- `class BulkStop(Exception)`
- `class BulkGuard(requests_so_far: int = 0)` with `requests_per_proxy() -> int` and `check(now: Optional[datetime] = None) -> float`. `check` raises `BulkStop(reason)`, or returns the seconds to pause (0 to go on).
- `ban_manager.local_bans: set[str]`: proxies this process banned; mirrored bans are not in it.
- `PenaltyTracker.last_event_at: Optional[float]`: last penalty event of the proxy, `time.monotonic()`.
- `FetchEngine.pause(seconds: float) -> None`

- [x] Tests: stop at 19:40 and 22:29 SGT, go on at 19:39 and 22:30; stop at 2,400 requests; stop on a local ban, not on a mirrored one; two proxies with a signal within 10 minutes return 1800 once, and a second time stop; more than half of the proxies in use stop at once (a site-wide challenge).

### Task 4: Use the rules in the bulk tools

**Files:** `apps/cli/ops/backfill_torrent_quality.py`, `.github/workflows/BackfillTorrentQuality.yml`, `javdb/migrations/tools/backfill_movie_metadata.py`, and their tests

- [x] Quality backfill: check before each batch of 50, so the cursor never passes an unfetched movie, and once after the last one, because the workflow's next batch is a new process that cannot see this one's bans. New option `--requests-so-far`; outputs `requests_per_proxy=` and `stop_reason=`.
- [x] Workflow: pass the running count to each batch, end the loop on a stop reason and show it in the summary.
- [x] Metadata backfill: check after each result, shut down through the existing interrupt path, exit 0.
- [x] One proxy without a pool (review of PR #375): the metadata backfill checks the same rules and paces its sequential loop with `MovieSleepManager`, and `SequentialFetchBackend` also waits before its first page. Without that wait a batch's first page was neither paced nor counted, so `--batch-size 1` never reached the budget.
- [x] Second review of PR #375:
  - The sequential path keeps its penalties per proxy (`CurrentProxyPenalty`), shared with the engine workers. Before, a penalty from an index page slowed every proxy and was unknown to the detail worker of the proxy that earned it.
  - `ProxyRecord` is keyed by the stable proxy id, so a proxy without a name keeps its record when a ban moves its index. `javdb.spider.runtime.config` gives such a proxy that id as its name, because the Rust pool, the startup ban check and the workers each called it something else.
  - A retry on the same proxy inside `get_page` waits first, which also counts it. Engine workers never retry there (`max_retries=1`).
  - A worker checks for a pause after its wait too. When one started, it waits the pause out and asks the coordinator for a new slot: several runners would otherwise leave the pause at once with slots that have passed. The metadata backfill asks `BulkGuard` right before the request.
  - `BulkGuard` stops instead of pausing when the pause would end in the quiet window, because the workers go on by themselves.
  - A Cloudflare challenge served with a 503 is handled like one with a 403: one event per page, never charged to the proxy. It still honours `Retry-After`.
  - `BackfillTorrentQuality.yml` takes `requests_so_far` from the previous run, next to `after_id`.

Left as they are:

- `TripleWindowThrottle` gives up after 60 s. Without a coordinator, a job without any sleep reaches 23 requests in 5 minutes and 115 in 30 minutes instead of 22 and 110, at 16.2 s per request on average. Waiting longer would block a worker that has been told to stop.
- `BulkGuard` starts from zero in a new process. The quality workflow passes the request count on, but not the push-back signals, and the metadata backfill passes nothing on. The handbook says what to do.
- A bulk job sends a few more requests after a stop condition is met, because the guard is asked between batches or results, not by each worker. Daily ingestion starts 20 minutes after 19:40 (simulated, 10,000 runs):
  - Quality backfill, a batch of 50 on 14 proxies: the last request goes out 1.6 minutes after 19:40 (median), at most 3.7 minutes with every proxy at the highest penalty. That is up to 4 requests per proxy beyond the budget.
  - Quality backfill on a single proxy: about 18 minutes, and up to 44 at the highest penalty, so it can overlap the daily run. Use a smaller `--batch-size` there.
  - Metadata backfill on 14 proxies: 2 requests in total (median), at most 8.

Left out: the inventory alignment tool. Its scheduled run follows `WeeklyDedup.yml` (Monday 04:00 SGT) and may take 600 minutes at most: normally over before the quiet window, and below the budget at about 1,700 requests per proxy.

### Task 5: Documentation

- [x] `configuration.md`, `proxy-coordinator.md`, `cli-reference.md`, `github-actions-setup.md` in `en` and `zh`; `CONTEXT.md`; `config.py.example`.

## Rollout

1. Deploy the Worker. Old clients then meet the new ceiling, which never binds at today's daily pace.
2. Merge the Python change.
3. Watch the next daily run: 19.5–22.5 s per proxy in the new pace line, no bans.

All three steps were done on 2026-12-26. The daily run had no bans and a measured 19.7 s per page, but its pace lines read 30–45 s: `ProxyRecord.pace_since` keeps running between phases. See the status log of [ADR-067](ADR-067-crawl-pacing.md#status-log). The fix is in TongWu/JAVDB_AutoSpider_CICD#383.

Rollback: set the repository variable `MOVIE_SLEEP`, and `LONG_MAX` / `EXTRA_MAX` in the Worker.
