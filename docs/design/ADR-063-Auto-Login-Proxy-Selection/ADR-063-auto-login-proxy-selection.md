# ADR-063: Automatic Login-Proxy Selection

**Status:** Accepted
**Date:** 2026-11-24
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR063-01](IMP-ADR063-01-worker-login-block-state.md), [IMP-ADR063-02](IMP-ADR063-02-spider-auto-login-proxy.md)
**D1 Write Class:** diagnostic <!-- only the EmailNotificationHistory row that send_email already writes for the D9 alert; all new login state lives in the GlobalLoginState Durable Object -->

## Table of Contents

- [Context](#context)
- [Decision](#decision)
  - [Approaches Considered](#approaches-considered)
  - [Design Decisions](#design-decisions) (D1 to D10)
- [Scope](#scope)
- [Goals, Non-Goals, Anti-Goals](#goals-non-goals-anti-goals)
- [Consequences](#consequences)
- [Rollout](#rollout)
- [Implementation Notes for the Builder](#implementation-notes-for-the-builder)
- [Implementation Roadmap](#implementation-roadmap)
- [References](#references)
- [Status Log](#status-log)

## Context

JavDB allows one active session per account, and Cloudflare challenges the
signin POST per IP. On 2026-11-24 a probe across all 13 proxies found that 12
got `HTTP 403, cf-mitigated=challenge` on the signin POST while GETs still
passed. Only Milan-ARM1 could log in.

[BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.md)
stopped the login storm that caused this:

- Adopted cookies are now sent.
- `LOGIN_PROXY_NAME` became a hard pin: only the named proxy may log in.
- The GitHub variable `LOGIN_PROXY_NAME` is set to `Milan-ARM1`. The
  2026-11-24 backfill runs confirm it.

The pin works but has to be maintained by hand:

- When the pinned proxy gets challenged, every login-required page fails until
  someone edits the variable.
- Nobody knows which other proxy would pass without probing, and each probe is
  itself a signin POST.

The coordinator (`JAVDB_AutoSpider_Proxycoordinator`, `src/global_login_state.ts`)
already holds part of what an automatic choice needs:

| What | Where today | Gap |
| --- | --- | --- |
| Proxy of the active session | `proxy_name` | `invalidate` clears it, so the last good proxy is forgotten as soon as its cookie expires |
| Per-proxy attempt outcomes | `recent_attempts` (P2-C buffer) | Only `success`/`failure`, pruned after the cooldown window, no failure reason |
| Cross-runner brake | P2-C cooldown (default 5 failures in 3600 s) | Global only; says nothing about which proxy to avoid |
| Login lease | `lease` with `target_proxy_name` | TTL 60 s with no renewal; one target per lease; `publish` must match the target |
| Alerts | `alert_dispatcher.ts` (`alert_history`, webhooks) | Deduplicates by alert id; webhooks only, no email |

On the spider side, `login.py` recognises two failure kinds:

- a Cloudflare challenge on the login page GET or on the signin POST (with the
  `cf-mitigated` value in the message);
- a captcha error (HTTP 422).

Everything else is a generic failure, including a wrong password (a non-captcha
422). The `cf_clearance` retry after a challenged POST lives in
`login_with_retry`, not in `login_javdb`. Failures reach the coordinator only
as message strings.

Every signin POST has a cost. A failed one deepens Cloudflare's penalty on that
IP. A successful one kicks the session held by every other runner.

## Decision

When `LOGIN_PROXY_NAME` is empty, the spider picks the login proxy itself:

1. It tries the last proxy that logged in successfully.
2. If that proxy's signin POST is challenged by Cloudflare, it tries other
   candidates, up to 3 distinct proxies per process.
3. A challenged proxy is marked login-blocked in the GlobalLoginState DO for 24
   hours, and every runner skips it until then.
4. When every pool proxy is blocked, login-required pages fail and one alert
   email goes out per blocked episode.

When `LOGIN_PROXY_NAME` is set, it stays a hard pin as BFR-053 made it.

### Approaches Considered

When the remembered proxy is challenged, the run can try 1, 2 or N proxies:

| Option | Behaviour | Proxies tried per process | Recovery |
| --- | --- | --- | --- |
| A. Fail fast | Login-required pages fail; mark the proxy; the next run tries the next candidate | 1 | Next run (up to a day for the daily) |
| B. One fallback | Try one other candidate in the same process | ≤ 2 | Same run, if the second candidate passes |
| **C. Bounded sweep with per-proxy cooldown (chosen)** | Try up to N candidates, skipping any proxy blocked in the last 24 h | ≤ N | Same run, most of the time |

A challenged proxy costs at most 2 signin POSTs: the first POST and the
`cf_clearance` retry.

C was chosen: recovering within the run matters more than the extra attempts.
It stays far from the BFR-053 storm for three reasons:

- Block marks are shared across runners and runs, so a challenged proxy is
  retried at most once per TTL.
- N counts proxies per process, not per runtime.
- The lease and the P2-C cooldown still apply (D8).

### Design Decisions

D1. **`LOGIN_PROXY_NAME` becomes an override.**
- Set: hard pin, behaviour unchanged from BFR-053. The pinned proxy still
  reports `cf_challenge` (D4), so the block list and `last_success_proxy` fill
  in while the pin is in place. Blocks never stop the pinned proxy.
- Empty: automatic selection (D5–D9). This replaces today's empty behaviour,
  "any proxy may log in, sweep the pool".

D2. **The DO remembers the last successful login proxy.**
- New field `last_success_proxy`.
- Written on every `publish`.
- Not cleared by `invalidate`.
- A snapshot written before this change defaults it to the stored
  `proxy_name`.
- Returned by `GET /login_state`.

D3. **The DO keeps a login-block list.**
- New field `login_blocked: { [proxy_name]: blocked_until_ms }`.
- `blocked_until = now + LOGIN_PROXY_BLOCK_TTL_SEC`. This is a new
  `wrangler.toml [vars]` entry beside the P2-C tunables, default `86400`.
- Expired entries are pruned on read.
- A successful `publish` from a proxy clears its entry.
- `GET /login_state` returns the unexpired entries.

D4. **Blocks are reported through `record_attempt`.**
- `POST /login_state/record_attempt` accepts a new optional field
  `reason: "cf_challenge"`. With `outcome: "failure"` it sets the block entry.
- The existing free-text `detail` field is left alone.
- Without `reason`, the endpoint behaves as today. Old clients are unaffected.

D5. **Failure classification and what each failure does.**
- `login_with_retry` records the final failure reason on
  `runtime.login.last_login_failure_reason`, so no return signature changes.

| Failure | Marks block | Next step in auto mode |
| --- | --- | --- |
| Signin POST still answers `cf-mitigated=challenge` after the `cf_clearance` retry | Yes (`cf_challenge`) | Next candidate at once; no further POSTs through this proxy |
| Login page GET challenged | No (often a broken bypass host, BFR-053) | Stop this proxy for the rest of the process; next candidate |
| Transport error, proxy unreachable, fixed-page verification failed | No | Next candidate |
| Captcha error, any other 422 (including a wrong password), other 403 | No | Same proxy, within today's per-proxy limits; no move, since another proxy would not fix it |

D6. **Every auto-mode login follows one candidate order.**
- The order:
  1. `last_success_proxy`, if it is in the pool, not blocked, and its worker is
     usable.
  2. The other unblocked pool proxies. Sort them by
     `proxy_selection_signal.score_for` when the health signal is configured;
     otherwise keep pool order.
- This covers every branch in `LoginCoordinator` that logs in:
  - the sweep;
  - the triggering worker's own-proxy login in `handle_login_required`;
  - the stale-session switch and its retry.
- The block check goes in `_may_log_in`, so all branches respect it.
- Banned and exited workers stay excluded, as in BFR-053.

D7. **The budget is per process.**
- At most `LOGIN_PROXY_CANDIDATE_LIMIT = 3` distinct proxies attempt a login
  per Python process. This is a hard-coded constant, not a config key.
- Both this counter and the per-proxy attempt counters
  (`login_attempts_per_proxy`, `login_total_budget`) move from `runtime.login`
  to module-level state. Backfill builds a runtime per 50-movie chunk, so
  per-runtime counters reset on every chunk.
- `LOGIN_ATTEMPTS_PER_PROXY_LIMIT` and `LOGIN_MAX_RETRIES` keep their meaning.
- Workflows that run several processes get 3 per process:
  - BackfillTorrentQuality runs one per batch;
  - SubscriptionMonitor runs one per actor.
  The global bound comes from D3.

D8. **One lease per candidate.**
- Each candidate gets its own lease with `target_proxy_name` set to that
  candidate. The lease TTL rises from 60 s to 300 s, the Worker's maximum.
  This replaces one 60 s lease for the whole sweep.
- A login should finish inside the lease (best effort, see below). `login_with_retry` can run for longer
  than 300 s (`LOGIN_MAX_RETRIES` defaults to 8 and each captcha request can
  wait 60 s), so the coordinator passes it a deadline of 240 s after the lease
  was requested (measured before the request, so a slow response never
  extends it). `login_with_retry` starts no new attempt after the deadline,
  and `login_javdb` sends no signin POST after it; the login fails with reason
  `other`. A login that fails this way never blocks the proxy and never
  publishes. Requests already in flight are not cut short and the fixed-page
  verification after the POST is not bounded, so this is a best-effort bound:
  the 60 s between 240 s and the 300 s TTL is the margin.
- After acquiring each lease the coordinator calls `GET /login_state`:
  - If a newer cookie is published (version above the local one), it adopts
    that cookie and stops. Logging in would only kick the peer's fresh session.
  - If the candidate has become blocked, it skips it.
- `record_attempt` for each candidate (with `reason` when it applies) is sent
  before `release_lease`, so no peer can try the same proxy before the block
  lands.
- The single combined sweep failure, charged to the hint proxy today, is
  replaced by these per-candidate records.
- The P2-C cooldown and BFR-053's rules stay:
  - a sweep with no eligible proxy takes no lease and records no failure;
  - exited workers are never chosen.

D9. **All-blocked alert.**

When it fires:
- Auto mode only.
- A login-required page is waiting.
- `GET /login_state` shows every pool proxy blocked.

It does not fire on:
- budget exhaustion (D7);
- an unreachable DO (D10);
- pin mode;
- a dry run.

How it deduplicates:
- The spider calls a new `POST /login_state/report_all_blocked` with the
  proxy list.
- The DO keeps `last_all_blocked_alert_until` in its own snapshot: the
  latest `blocked_until` among the proxies of the last alert.
  `alert_history` lives in the RunnerRegistry DO, whose `/do/alerts` route
  answers success even for a repeated id, so it cannot say whether a row is
  new.
- The DO answers `first: true` only when that time has passed (or was never
  set). It stores the new value first, then records the alert (id
  `loginblk-{earliest blocked_until}`) through the existing
  `recordAndDispatch`, which feeds `alert_history` and the webhooks.
- A proxy re-tested and re-blocked inside the window, or a runner reporting a
  different proxy list, therefore sends nothing. A blocked window that
  outlasts the TTL alerts again, about once per TTL.
- So all processes and runners together send one email per blocked episode.

What it sends:
- When `first` is true, the spider emails through
  `javdb.integrations.notify.email.send_email`.
- The email lists each proxy with its `blocked_until` (UTC) and the run URL.
- The import is lazy, because importing the email package sets up logging.
- `send_email` writes its usual EmailNotificationHistory row (see D1 Write
  Class).
- An SMTP failure is logged and returns `False`; the run continues.

Workflow changes:
- SMTP settings are mapped in the workflows that run the spider without them:
  BackfillTorrentQuality, SubscriptionMonitor and TestIngestion.

D10. **Fail open when the coordinator is unavailable.**
- If the DO cannot be reached, or is an older Worker without these fields, the
  spider behaves as if no proxy is blocked and no last-success proxy is known.
- D7 still caps it at 3 proxies per process.

## Scope

**In scope:** `LoginCoordinator`, the concurrent login path used by daily,
ad-hoc, backfill and subscription runs.

**Out of scope:**
- The sequential `fallback.py` path.
- `apps.cli.login`.
- `ProxyLoginProbe`.
- The API login-refresh "pool" mode (`system_service.py`). It sweeps every
  pool proxy and conflicts with the anti-goals below; it is listed as a
  follow-up.

## Goals, Non-Goals, Anti-Goals

**Goals**

- No hand-maintained login proxy. `LOGIN_PROXY_NAME` can be emptied after
  rollout.
- When the remembered proxy is challenged and another proxy passes, the same
  run recovers.
- A challenged proxy gets at most one login per block TTL across all runners.
- When no proxy is left, a human hears about it once by email.

**Non-goals**

- Probing blocked proxies out of band. A block simply expires, and the next
  login that needs a proxy re-tests it.
- Seeding the block list by hand.
- Improving captcha accuracy.
- A dashboard view of the block list. `GET /login_state` exposes it for ops.

**Anti-goals**

- Any process that sends signin POSTs through every proxy in the pool.
- Concurrent logins from different runners.
- More than one alert email per blocked episode.

## Consequences

### Positive

- No manual pin is needed in normal operation. A blocked proxy is replaced
  automatically within the run.
- Signin traffic is bounded per process (3 proxies) and per proxy (one login
  per TTL across runners). Before BFR-053 the bound was 78 per runtime.
- The per-chunk budget reset in the backfill tool is fixed (D7). This closes
  BFR-053's follow-up.
- The 60 s lease gap is closed (D8). This closes another BFR-053 follow-up.

### Negative

- This needs a change and a manual `wrangler deploy` in the separate Worker
  repo, plus a Python client update. The Worker deploys first; D10 covers the
  gap.
- A proxy blocked by mistake sits out for 24 hours. D5 limits blocks to a POST
  that is still challenged after the `cf_clearance` retry.
- Each successful login on a new proxy still kicks the other runners' sessions,
  because the account has one session. D8's adopt-before-login keeps this to
  logins that are really needed.
- Challenged candidates across several processes can trip the P2-C cooldown
  (5 failures an hour) for all runners. This is intended as the global brake.

## Rollout

1. Deploy the Worker (D2–D4, D9 endpoint). These changes are additive.
2. Merge the spider change with `LOGIN_PROXY_NAME` still set. Pin-mode runs
   record `last_success_proxy` and any blocks (D1).
3. Empty `LOGIN_PROXY_NAME`. The first auto run starts from `last_success_proxy`.

## Implementation Notes for the Builder

Left to the implementation plan:

- Worker:
  - schema defaults for old snapshots;
  - `LOGIN_PROXY_BLOCK_TTL_SEC`;
  - the `report_all_blocked` route;
  - vitest coverage for publish, invalidate, `record_attempt` with `reason`,
    get, and `report_all_blocked`.
- Python client:
  - `LoginStateGetResult` gains `last_success_proxy` and `login_blocked`;
  - `record_attempt` gains `reason`;
  - a `report_all_blocked` method.
- Coordinator changes D5–D8, and the email body.
- Tests:
  - candidate order;
  - `cf_challenge` marks and skips;
  - a GET challenge skips without marking;
  - captcha stays on the same proxy;
  - counters hold across runtimes in one process;
  - per-candidate lease and record-before-release;
  - adopting a newer cookie instead of logging in;
  - the all-blocked email is sent once, and never on a dry run;
  - fail-open against an old Worker.
- Docs:
  - `javdb-login.md` and `github-actions-setup.md` (`LOGIN_PROXY_NAME` becomes
    an override);
  - `proxy-coordinator.md` (new DO fields and routes);
  - `config.py.example`;
  - CONTEXT.md term "login-blocked proxy";
  - en and zh updated together.

## Implementation Roadmap

| Phase | IMP | Ships | Deferred |
| --- | --- | --- | --- |
| Phase 1 | [IMP-ADR063-01](IMP-ADR063-01-worker-login-block-state.md) | Worker: D2–D4, `report_all_blocked` (additive, backward-compatible). The lease TTL needs no Worker change: the Worker already clamps to 300 s and the spider asks for it (Phase 2) | — |
| Phase 2 | [IMP-ADR063-02](IMP-ADR063-02-spider-auto-login-proxy.md) | Spider: D1, D5–D10, workflows, docs | Out-of-scope login paths, out-of-band probing |

## References

- [BFR-053](../BFR-053-Login-Storm-Unsent-Session-Cookie/BFR-053-login-storm-unsent-session-cookie.md): login storm and the hard pin
- [BFR-001](../_archive/BFR-001-Login-Proxy-Mismatch/BFR-001-login-do-publish-proxy-mismatch.md): cookie bound to the proxy it was issued through
- `JAVDB_AutoSpider_Proxycoordinator/src/global_login_state.ts`, `src/alert_dispatcher.ts`
- [Proxy Coordinator handbook](../../handbook/en/self-hoster/proxy-coordinator.md)

## Status Log

- 2026-11-24: Proposed
- 2026-11-25: Accepted (owner reviewed all decisions)
