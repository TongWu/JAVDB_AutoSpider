# BFR-054: Login walls soft-ban every cookie-less proxy

**Status**: Fixed
**Date**: 2026-11-24
**Severity**: High
**Affected**: `javdb/infra/request.py`, `javdb/spider/fetch/fetch_engine.py`
**Related**: [BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.md), [PR #355](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/355)

---

## Symptom

- BackfillTorrentQuality run 45355907976 (2026-11-24 08:25 UTC) soft-banned all 12 cookie-less proxies within two minutes: `Soft-banned after 2 consecutive None returns`.
- The bans propagated through the proxy coordinator with about 72 hours left. Only Milan-ARM1, the logged-in worker, stayed usable.
- The backfill still completed on Milan alone. DailyIngestion would have started with one proxy, so the pool was cleared manually with `apps.cli.ops.proxy_unban --all`.
- The titles in that range need a login. Cookie-less detail fetches got a 75-byte page on the direct path and a 226-byte login wall from the bypass service.

## Root Cause

`RequestHandler.get_page` returned `None` for a login wall in three places:

- the direct path, which retried a small `/v/` response and gave up;
- the first bypass attempt, which sent a small response into the fallback cascade;
- the end of the cascade, which logged "appears to be a login page" and returned `None`.

`FetchEngine` counts every `None` toward its soft-ban threshold of 2. The handler had classified the page as "session issue, not proxy-specific", but `None` dropped that verdict.

The site-wide challenge has the same problem and is exempted through `last_site_challenge`. Login walls had no exemption. Two login-only titles per worker were enough to ban it, and the ban took the coordinator's generic fallback TTL.

## Fix

A login wall is JavDB's answer, so `get_page` now returns it instead of `None`:

- **Direct path:** a small `/v/` response that `is_login_page` matches is returned. The direct request carries the cookie when one is sent, so the wall is meaningful in both cases.
- **First bypass attempt and end of the cascade:** the wall is returned only for cookie-less requests. The bypass service drops the cookie, so for a cookie request its wall says nothing about the session (BFR-053). That case keeps returning `None`.
- **Logging:** the small-response warning now includes the first 120 characters of the body. This is how the 75-byte page gets identified.

`FetchEngine.fetch` already raises `LoginRequired` for a login page. The task is routed to the logged-in worker without touching the soft-ban count.

## Side Effects

- **Sequential detail path:** `fetch_detail_page_with_fallback` treats a small login wall like a full one. It attempts a login refresh, gated by `can_attempt_login`, where it used to see a failed fetch.
- **Cookie-less index fetches through the bypass service:** a small login wall now reaches the existing index login handling, matching the direct path.

## Follow-Up

- [x] Confirm what the 75-byte direct response is. Verification run 45420291666 (100 login-only titles after #355) logged no small-response warning and no bypass attempt. All 98 cookie-less fetches went straight to the logged-in worker, with 0 soft-bans and 0 logins. So `is_login_page` already matches the 75-byte page, and no detector change is needed.
- [ ] Decide whether a maintenance page should be exempt from the soft-ban as well. It also returns `None`, which the engine counts.
