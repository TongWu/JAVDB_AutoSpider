# BFR-053: Login storm — adopted session cookie never sent, then every proxy logs in

**Status**: Fixed
**Date**: 2026-11-24
**Severity**: Critical
**Affected**: `javdb/spider/fetch/fetch_engine.py`, `javdb/spider/fetch/login_coordinator.py`, `javdb/spider/fetch/session.py`
**Related**: [BFR-001](../_archive/BFR-001-Login-Proxy-Mismatch/BFR-001-login-do-publish-proxy-mismatch.md), [BFR-024](../BFR-024-CF-Managed-Challenge-Blind-Spot/BFR-024-cf-managed-challenge-blind-spot.md), [ADR-043](../_archive/ADR-043-CF-Auto-Ban/ADR-043-cf-persistent-failure-auto-ban.md), BackfillTorrentQuality runs 45112274206 / 45142832386 / 45155188913 / 45178292708, ProxyLoginProbe run 45323213819

---

## Symptom

From 2026-11-23, BackfillTorrentQuality runs stalled or failed:

- Run 45178292708 completed no batch. It logged a failed JavDB login about every 50 s for 40 minutes, then hit `RuntimeError: FetchEngine: all proxies are banned`.
- Earlier runs ended the same way after a few batches.
- The shared ban state then broke that day's DailyIngestion.

The run log shows a valid session being thrown away:

```
20:52:24  Engine startup: adopted cross-runtime login state from DO (proxy=Milan-ARM1, version=161)
20:52:24  Index login inherited: worker [Milan-ARM1] set as logged-in for login-required pages
20:53:12  [42/50][worker=USWest-OR-Node3] Login required, routing to logged-in worker [Milan-ARM1]
20:53:15  DO invalidated stale cookie (new version=162)
20:53:15  [45/50][worker=Milan-ARM1] Session stale, attempting re-login (stale: 1/3, logins: 0/6)
          LOGIN · attempt 1/78 · proxy Milan-ARM1
```

A login probe across all 13 proxies on 2026-11-24 returned these results:

- 12 proxies got `HTTP 403, cf-mitigated=challenge` on the signin POST.
- Only Milan-ARM1 logged in.
- GETs of the login page and the captcha image still returned 200 through every proxy, so Cloudflare was challenging the signin POST specifically.

## Root Cause

Three defects combined into a feedback loop. Each failed login made the next one more likely to be challenged.

**1. A cookie adopted from the GlobalLoginState DO is never sent.**

- Daily and backfill detail workers run with `use_cookie=False` (`run_service.py:850`, `backfill_torrent_quality.py:115`). `RequestHandler.get_page` only adds `_jdb_session` when `use_cookie` is true (`request.py:1198`).
- `_inherit_login_state` writes the adopted cookie into the logged-in worker's handler config (`fetch_engine.py:1750`), where nothing reads it.
- Fresh logins only appeared to work by accident. The fixed-page verification (`session.py`, `use_cookie=True`) receives a `Set-Cookie` that lands in the worker's curl_cffi cookie jar, and later requests carry the jar's cookie.
- An adopted cookie skips that verification, so the first login-required page hit the login wall.
- The coordinator then treated the valid session as stale. It invalidated it in the DO (`login_coordinator.py`, `_invalidate_do_state_if_owned`) and logged in again.
- Because JavDB allows one active session per account, every re-login also killed any peer's session.

**2. `LOGIN_PROXY_NAME` was only a preference.**

- Once the preferred proxy used up its attempts, or a stale session triggered a switch, `_find_and_login_next_worker` swept every other proxy in the pool.
- The budget allowed `active proxies × LOGIN_ATTEMPTS_PER_PROXY_LIMIT` = 78 refreshes per runtime.
- The backfill tool builds a new runtime per 50-movie chunk, so the budget reset many times per run.
- The repeated signin POSTs spread Cloudflare's penalty to every proxy IP.

**3. `attempt_login_refresh` hard-coded `max_retries=10`**, ignoring the `LOGIN_MAX_RETRIES` setting (default 8) that `login_with_retry` already reads.

## Fix

- **Send the cookie (`fetch_engine.py`):**
  - `_EngineWorker._fetch_html` now sends the session cookie when the worker is the coordinator's `logged_in_worker_id`, whatever the backend's `use_cookie`.
  - This matches the sequential path, which already forces `use_cookie=True` after a refresh (`fallback.py`).
  - Other workers are unchanged, so the cookie still only travels through the proxy it is bound to (BFR-001).
- **Hard pin (`login_coordinator.py`):**
  - New `LoginCoordinator._may_log_in(worker)`. When `LOGIN_PROXY_NAME` is set, only that proxy may log in.
  - The pool sweep skips every other proxy.
  - A non-pinned worker never logs in on its own proxy. When it is the logged-in worker and its session goes stale, it switches straight to the pinned proxy.
  - When the pinned proxy is exhausted, banned or missing, login-required tasks fail as `login_exhausted` for the run.
  - Workers whose thread started and then exited (e.g. per-worker task cap) are never chosen to log in, never receive delegated login tasks, and never count as the login-queue owner.
  - A pool sweep with no eligible proxy returns at once: it takes no DO lease and records no failure, so it cannot push every runner into the P2-C cooldown.
- **Bypass login wall (`fetch_engine.py`):** The bypass service sends no cookie. When it returns a login page to the logged-in worker, that page no longer counts as a stale session: the worker retries direct (which sends the cookie), or fails the fetch.
- **Retry setting (`session.py`):** `attempt_login_refresh` drops the hard-coded `max_retries=10`, so `LOGIN_MAX_RETRIES` applies.
- **Tests:**
  - `tests/unit/test_engine.py::TestLoggedInWorkerSendsCookie`
  - `tests/unit/test_login_coordinator_park.py::TestLoginProxyPin`
  - `tests/unit/test_engine.py::TestBypassLoginWallForLoggedInWorker`
  - The fix-dependent cases fail on the pre-fix code.
- **Docs:** `LOGIN_PROXY_NAME` is documented as a hard pin in `docs/handbook/{en,zh}/self-hoster/javdb-login.md`, `github-actions-setup.md` and `config.py.example`.

## Side Effects

- With `LOGIN_PROXY_NAME` set, a run whose pinned proxy is unusable fetches no login-required pages. Previously another proxy would have tried to log in. This trade is deliberate: a failed run is cheaper than an IP-wide Cloudflare penalty.
- With `LOGIN_PROXY_NAME` empty, login behaviour is unchanged apart from the retry count (10 → `LOGIN_MAX_RETRIES`, default 8).
- The logged-in worker now sends its cookie on every page, including pages that need no login. This matches what ad-hoc runs (`use_cookie=True`) have always done.

## Follow-Up

- [x] Set the GitHub variable `LOGIN_PROXY_NAME=Milan-ARM1`, the one proxy whose signin POST still passed on 2026-11-24.
- [x] Pin CloudflareBypassForScraping to one known-good version on all 13 proxy hosts. On 2026-11-24, five hosts answered `/html` with 500 "Failed to bypass Cloudflare protection": USEast-VA-Node2, Node3, Node5, France and Poland.
  - **Cause:** not the version. Containers restarted in place kept a stale X display lock, so Xvfb never started and the browser failed with `Missing X server or $DISPLAY`.
  - **Fix:** the 12 x86 hosts are pinned to digest `sha256:0e679c1c…` (pre-v3.0, the image the healthy hosts already ran) and clear the lock before start. Milan-ARM1 keeps its own healthy arm64 build, which runs the same Chrome 146.
- [x] Align the curl_cffi impersonation target (`chrome131`, `request.py:158`) with the browser the bypass service reports. The `/cookies` clearance retry swaps in that browser's User-Agent but keeps the chrome131 TLS fingerprint and `Sec-Ch-Ua` headers. Done in [PR #354](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/354): Chrome 146 on Windows.
- [ ] Re-test the 12 challenged proxies one at a time, at most once a day. Do not run a full ProxyLoginProbe sweep: each success also kills the shared session.
- [x] Backfill builds a new runtime per chunk, so the login counters reset every chunk. Fixed: per-proxy attempts, the total attempt count and the set of proxies tried now live in a process-wide ledger shared by every runtime (`login_total_budget` itself is still evaluated per runtime). See [ADR-063](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md) D7.
- [ ] A cookie adopted mid-run by the login-state poller can still be invalidated by an in-flight direct request that was sent without it and comes back as a login wall. The fix would tag each request with the session version it was sent under and skip DO invalidation on a mismatch. The narrow window was reported after merge by CodeRabbit on PR #353; startup adoption is unaffected.
- [ ] The DO login lease TTL is 60 s with no renewal, while a login with retries can take longer. A peer could start a concurrent login. Planned in [ADR-063](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md) D8.
- [ ] `secrets.JAVDB_SESSION_COOKIE` is empty in CI runs, so every run depends on the DO cookie. Decide whether a seed cookie should be kept there.
- [x] The fix kept the cookie on the proxy that logged in, on the assumption that it is bound to that proxy (BFR-001). A probe on 2026-12-24 ([PR #366](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/366)) got logged-in pages through all 14 proxies with one session, so `SHARE_LOGIN_SESSION` (default on) now lets every detail worker send it on direct requests. Only the login proxy still logs in.
- [x] The bypass-login-wall fix covered `WorkerContext.fetch` only. Detail pages run through `FetchEngine.simple`, which still treated that wall as a stale session and logged in again. It now follows the same rule.
