# BFR-055: URL-specific failures ban healthy proxies fleet-wide

**Status**: Fixed
**Date**: 2026-12-24
**Severity**: High
**Affected**: `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/fetch/fallback.py`, `javdb/infra/request.py`, `javdb/spider/app/run_service.py`, `javdb/rust_core/src/proxy/pool.rs`
**Related**: [BFR-005](../_archive/BFR-005-Proxy-None-Not-Tracked/), [BFR-024](../BFR-024-CF-Managed-Challenge-Blind-Spot/BFR-024-cf-managed-challenge-blind-spot.md), [BFR-025](../BFR-025-Site-Wide-Challenge-Bans-Pool-Via-Coordinator/BFR-025-site-wide-challenge-bans-pool-via-coordinator.md), [BFR-054](../BFR-054-Login-Wall-Soft-Bans-Proxies/BFR-054-login-wall-soft-bans-proxies.md), [ADR-043](../_archive/ADR-043-CF-Auto-Ban/ADR-043-cf-persistent-failure-auto-ban.md)

---

## Symptom

- On 2026-12-24 a read-only crawl of 86 listing URLs through `FetchEngine.simple` lost all 14 proxies in about 7 minutes.
- All 28 `Process returned None` lines were for 9 `/video_codes/` URLs. Actor, series, list and maker pages kept working on the same proxies.
- 10 proxies were soft-banned (`2 consecutive None returns`, about 72 h left on the coordinator). 4 were banned by the request handler (`CF Bypass has failed 6 consecutive times`, about 6 h left).
- The bans were false: afterwards every proxy fetched an actor page on the first try.

## Root Cause

**Trigger: the URLs do not exist.** The run did not save the bodies, so one URL was fetched again on 2026-12-24 through the bypass service: `/video_codes/Q0GWK` returned JavDB's "404, page not found" page at 3228 characters, the size in the log. `/video_codes/SNOS`, fetched the same way, returned 40 titles. The other eight failing URLs were not fetched again; their log pattern is the same.

- JavDB's own pages link to `/video_codes/<prefix>`, for example `/video_codes/SIRO`. The crawl used ID-like slugs such as `/video_codes/Q0GWK`.
- The tenth URL, `/video_codes/yA`, was listed as the prefix ABF. It succeeded and returned 40 titles that all start with `YA-`, so the slug is read as a prefix.
- The 404 explains the log. The direct attempt raises on the status and leaves only a debug line; the bypass service then renders the error page, 3228 characters on each proxy's first try and 1993 on every later one (the log calls them bytes). The 1993 variant was not captured.
- That page is not a login wall, a challenge or a maintenance page, so no detector matched it, and none should have. A login requirement or a stricter Cloudflare rule is not supported by the evidence.

**Design flaw: a failed fetch was charged to the proxy without evidence.** Two places did it:

1. `_EngineWorker` counted every `None`. The threshold of 2 was deliberate (BFR-005), but a `None` cannot tell a bad proxy from a bad URL. `task.failed_proxies` already showed the same URL failing elsewhere, and nothing read it.
2. `RequestHandler._get_page_with_cf_bypass` treated any page under 10,000 bytes as a bypass failure, even when the bypass service had answered. It added 2 per page, so three pages reached the threshold of 6. Only a bypass success reset the count, so the "consecutive" failures spanned successful direct fetches.

The second place also sent a `cf` event per page to the proxy's Durable Object, which bans by itself after 6 events with no success (ADR-043 D2).

BFR-024, BFR-025 and BFR-054 each exempted one kind of page. The next unrecognised page reopened the same hole.

## Fix

- **`fetch_engine.py`**: a worker remembers which entries it returned `None` for since its last success. An entry counts toward the soft-ban only after another proxy has fetched it. The threshold stays at 2. This needs no knowledge of what the page was.
- **`fetch_engine.py`**: a successful task also resets the handler's bypass failure count.
- **`request.py`**: when the last bypass attempt returned a usable page, a small body no longer adds to the failure count, sends a `cf` event or raises `ProxyBannedError`. A bypass that returns nothing, an error or a Cloudflare block page (error 1020, which targets the egress IP) is still charged.
- **`run_service.py`**: an ad-hoc run in which no index page could be read now fails with `index_pages_unread` (exit 1). A valid empty page counts as read. Before, such a run failed only because the pool got banned.

Two follow-ups landed on 2026-12-26:

- **A 404 is final.** `RequestHandler.get_page` stops at a direct HTTP 404, or at JavDB's 404 page rendered by the bypass service, and sets `last_page_missing`. The engine reports the task as `page not found (404)` without trying the bypass or another proxy, does not count it as a fetch when judging proxies that failed the same URL earlier, and `fallback.py` returns at once. An HTTP 404 from the bypass port itself does not count, because another service may be listening there. Requests to other sites (`validate_html=False`, the external indexers) keep their retries.
- **The sequential path only rotates.** `fallback.py` moved between proxies with `mark_failure_and_switch`, and for a daily index page it called that three times, so one unreadable page banned the proxy and announced the ban fleet-wide. Index and detail pages now use the new `switch_proxy`, which charges nobody. While it sweeps, it passes `keep_proxy` to `get_page`: otherwise each request would advance the pool once more, and a pool of three would never reach one of its proxies. Real bans still arrive as `ProxyBannedError`.

Regression tests are in `tests/unit/test_engine.py`, `tests/unit/test_request_handler.py`, `tests/unit/test_fallback_proxy_cascade.py`, `tests/unit/test_proxy_pool.py` and `tests/unit/test_index_run_guard.py`.

## Side Effects

- **A bad proxy is banned slightly later**, once two of its failed URLs have succeeded elsewhere.
- **An unreadable URL that is not a 404 is tried on every proxy** and ends as `all_proxies_failed`. That costs one attempt per proxy instead of the pool.
- **One 404 is trusted.** If JavDB ever answered a wrong 404 to a single proxy, that page would fail for the run without a second opinion. No such case is known, but earlier runs logged 404s only at `DEBUG`, so the logs cannot rule it out. Each 404 is now logged at `INFO`.
- **The sequential path never bans a proxy that merely fails.** The first attempt for each page still goes to the next proxy in turn, so a dead one costs a failed attempt every time its turn comes.
- **If every proxy is down, nobody is soft-banned.** The run fails through the index and detail guards, and takes longer because each task sweeps the pool.
- **A single-proxy pool is never soft-banned**, because there is nothing to compare with.
- Tasks submitted without an `entry_index` never count toward a soft-ban. Every caller in the repo sets one.

## Follow-Up

- [x] Fetch one failing URL and confirm the 404 (2026-12-24, see Root Cause).
- [x] Treat a direct 404 as a final answer, so a missing page does not sweep the pool (2026-12-26). ADR-067 had already stopped counting it as a `failure` in the coordinator's health data.
- [x] Stop the sequential path (`fallback.py`) from charging a failed page to the proxy pool (2026-12-26).
